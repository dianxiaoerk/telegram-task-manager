"""Conversational new-task wizard for the private management bot."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import logging
import re
import secrets
import time

from .accounts.binding import find_account, same_revision
from .models import DomainError, _target, task_activity, validate_task
from .tasks.configuration import create_task
from .tasks.message_links import parse_message_link
from .transport import GatewayRejected

log = logging.getLogger(__name__)

ACCOUNT_PAGE_SIZE = 5
DIALOG_PAGE_SIZE = 5
SESSION_TTL = 600
CONFIRM_TTL = 120
ACTION_TIMEOUT = 8

PRESETS = {
    'sign': ('🗓 定时签到', '签到'),
    'red_packet': ('🧧 群组抢红包', '抢红包'),
    'giveaway': ('🎁 群组抽奖', '抽奖'),
    'reply': ('💬 关键词回复', '自动回复'),
}
TASK_KIND_LABELS = {
    'sign': '定时签到',
    'red_packet': '群组抢红包',
    'giveaway': '群组抽奖',
    'reply': '关键词回复',
}
ACTIVITY_DEFAULTS = {
    'red_packet': {
        'button': '领取红包', 'keyword': '红包',
        'exclude': ['已领完', '已抢完', '已结束'],
        'flow_direct': '⚡ 直接领取',
    },
    'giveaway': {
        'button': '参与抽奖', 'keyword': '抽奖',
        'exclude': ['已开奖', '已结束'],
        'flow_direct': '⚡ 直接参与',
    },
}
RESERVED_LINK_WORDS = frozenset({'c', 's', 'joinchat', 'share', 'addstickers', 'proxy', 'socks'})
PROFILE_LINK_RE = re.compile(r'^(?:https?://)?t\.me/([a-z][a-z0-9_]{0,31})/?$', re.IGNORECASE | re.ASCII)
INVITE_LINK_RE = re.compile(r'^(?:https?://)?t\.me/(?:\+|joinchat/)', re.IGNORECASE | re.ASCII)
TIME_RE = re.compile(r'^(?:[01][0-9]|2[0-3]):[0-5][0-9]$')
BUTTON_STEPS = frozenset({'kind', 'account', 'dialogs', 'sign_mode', 'packet_flow', 'review'})
TARGET_STEPS = frozenset({'target', 'packet_bot', 'sender'})
CANCEL_WORDS = frozenset({'/cancel', '/取消', '取消'})
SLASH_MENU_COMMANDS = frozenset({'/start', '/tasks', '/runs', '/settings', '设置', '⚙️'})

CALLBACK_RE = re.compile(
    r'^v3:new:([A-Za-z0-9_-]{8}):([A-Za-z0-9_-]{8}):([a-z_]{1,12})(?::([A-Za-z0-9_]{1,12}))?$'
)
_STALE_MESSAGES = frozenset({'wizard_stale', 'wizard_expired'})


@dataclass
class WizardSession:
    sid: str
    nonce: str
    step: str
    expires: float
    message_id: int | None = None
    confirm_expires: float = 0.0
    busy: bool = False
    preset: str | None = None
    auto_account: bool = False
    account_id: str | None = None
    account_name: str = ''
    account_revision: int = 0
    account_generation: int = 0
    account_snapshot: dict | None = None
    target_kind: str | None = None
    target_label: str = ''
    values: dict = field(default_factory=dict)
    accounts_cache: list[dict] = field(default_factory=list)
    dialogs_cache: list[dict] = field(default_factory=list)
    page: int = 0


@dataclass(frozen=True)
class CreatorOutcome:
    text: str
    buttons: list
    kind: str = 'inline'  # 'inline' | 'keyboard'
    created_task: dict | None = None
    alert: str | None = None


class _Rejected(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def _short(text: str, limit: int = 48) -> str:
    compact = ' '.join(str(text or '').split())
    return compact if len(compact) <= limit else compact[:limit - 1] + '…'


def _err_message(error) -> str:
    return getattr(error, 'message', None) or str(error)


class BotTaskCreator:
    def __init__(self, runtime, *, clock=time.monotonic, keyboard=None):
        self.runtime = runtime
        self.clock = clock
        self.keyboard = keyboard
        self.session: WizardSession | None = None

    # -------------------- lifecycle --------------------

    def _expired(self, session: WizardSession) -> bool:
        return session.expires <= self.clock()

    def is_active(self) -> bool:
        session = self.session
        if session is not None and self._expired(session):
            self.session = None
            return False
        return session is not None

    def has_expired_session(self) -> bool:
        return self.session is not None and self._expired(self.session)

    def active_step(self) -> str | None:
        return self.session.step if self.is_active() else None

    def raw_step(self) -> str | None:
        return self.session.step if self.session is not None else None

    def cancel(self) -> bool:
        had = self.session is not None
        self.session = None
        return had

    def bind_message(self, message_id) -> None:
        if self.session is not None and isinstance(message_id, int):
            self.session.message_id = message_id

    def cancel_outcome(self, expired: bool = False) -> CreatorOutcome:
        self.cancel()
        text = (
            '新建任务向导已过期，未创建任务；请点击「➕ 添加任务」重新开始。'
            if expired else '已取消新建，未创建任务。'
        )
        return CreatorOutcome(text, self._keyboard(), kind='keyboard')

    def _keyboard(self):
        if self.keyboard is not None:
            return self.keyboard()
        from .control_bot import ControlBot
        return ControlBot.menu_keyboard()

    def _touch(self, session: WizardSession, step: str, event=None, *, keep_message: bool = False):
        session.step = step
        session.nonce = secrets.token_urlsafe(6)
        session.page = 0
        session.confirm_expires = 0.0
        session.expires = self.clock() + SESSION_TTL
        if not keep_message and event is not None and getattr(event, 'message_id', None) is not None:
            session.message_id = event.message_id

    def _cb(self, session: WizardSession, action: str, arg: str | None = None) -> bytes:
        raw = f'v3:new:{session.sid}:{session.nonce}:{action}' + (f':{arg}' if arg is not None else '')
        assert len(raw.encode('ascii')) <= 64
        return raw.encode('ascii')

    def _buttons(self, session: WizardSession, rows) -> list:
        from telethon import Button
        return [[Button.inline(label, self._cb(session, action, arg))
                 for label, action, arg in row] for row in rows]

    def _nav_rows(self, *, back: bool = True):
        row = []
        if back:
            row.append(('⬅️ 上一步', 'back', None))
        row.append(('❌ 取消新建', 'cancel', None))
        return [row]

    # -------------------- start & helpers --------------------

    def _available_accounts(self):
        accounts = self.runtime.store.list_accounts()
        available = [
            a for a in accounts
            if a['enabled'] and a['status'] == 'online' and self.runtime.gateway.is_connected(a['id'])
        ]
        return accounts, available

    def _console_url(self) -> str | None:
        origin = (self.runtime.settings.public_origin or '').strip().rstrip('/')
        if origin.startswith(('https://', 'http://')):
            return origin + '/tasks'
        return None

    def _account_unavailable_outcome(self) -> CreatorOutcome:
        accounts, _ = self._available_accounts()
        url = self._console_url()
        if not accounts:
            text = '暂无已登录的 Telegram 账号，请先前往网页控制台扫码登录后再添加任务。'
        else:
            text = '当前没有在线且已启用的账号，请先在网页控制台连接或启用账号后再添加任务。'
        if url:
            text += '\n' + url
        return CreatorOutcome(text, self._keyboard(), kind='keyboard')

    async def start(self, event, *, console_url: str | None = None) -> CreatorOutcome:
        self.cancel()
        _, available = self._available_accounts()
        if not available:
            return self._account_unavailable_outcome()
        session = WizardSession(
            sid=secrets.token_urlsafe(6), nonce=secrets.token_urlsafe(6), step='kind',
            expires=self.clock() + SESSION_TTL,
            message_id=getattr(event, 'message_id', None),
            accounts_cache=list(available),
        )
        self.session = session
        log.info('V3 wizard started')
        return self._render(session)

    def _account_line(self, session: WizardSession) -> str:
        if not session.account_id:
            return ''
        suffix = '（已自动选中）' if session.auto_account else ''
        return f'执行账号：{_short(session.account_name, 40)}{suffix}\n'

    def _default_name(self, session: WizardSession) -> str:
        label = session.target_label or '任务'
        return f"{label} {PRESETS[session.preset][1]}"[:80]

    # -------------------- rendering --------------------

    def _render(self, session: WizardSession) -> CreatorOutcome:
        from telethon import Button
        step = session.step
        prefix = self._account_line(session)
        rows: list = []

        if step == 'kind':
            text = '新建任务 · 选择类型\n\n请选择要创建的任务类型（发送 /cancel 或点击小键盘可随时退出）：'
            buttons = [
                [Button.inline(PRESETS['sign'][0], self._cb(session, 'k', 'sign')),
                 Button.inline(PRESETS['red_packet'][0], self._cb(session, 'k', 'red_packet'))],
                [Button.inline(PRESETS['giveaway'][0], self._cb(session, 'k', 'giveaway')),
                 Button.inline(PRESETS['reply'][0], self._cb(session, 'k', 'reply'))],
                [Button.inline('❌ 取消新建', self._cb(session, 'cancel'))],
            ]
            return CreatorOutcome(text, buttons)

        if step == 'account':
            items = session.accounts_cache
            pages = max(1, (len(items) + ACCOUNT_PAGE_SIZE - 1) // ACCOUNT_PAGE_SIZE)
            page = min(max(0, session.page), pages - 1)
            session.page = page
            text = f'选择执行账号（在线且已启用，第 {page + 1}/{pages} 页）：'
            chunk = items[page * ACCOUNT_PAGE_SIZE:(page + 1) * ACCOUNT_PAGE_SIZE]
            for offset, account in enumerate(chunk):
                index = page * ACCOUNT_PAGE_SIZE + offset
                rows.append([(_short(f"{account['name']} · 在线", 48), 'acc', str(index))])
            if pages > 1:
                nav = []
                if page > 0:
                    nav.append(('上一页', 'pg', str(page - 1)))
                if page + 1 < pages:
                    nav.append(('下一页', 'pg', str(page + 1)))
                rows.append(nav)
            rows.extend(self._nav_rows())
            return CreatorOutcome(text, self._buttons(session, rows))

        if step == 'target':
            hint = '发送 @用户名、数字 ID、公开主页或消息 t.me 链接，也可直接转发一条消息。'
            if session.preset in ('red_packet', 'giveaway'):
                hint = '抢红包/抽奖目标须为群组或频道：' + hint
            text = f'{prefix}设置目标\n\n{hint}'
            rows.append([('📋 从最近会话选择', 'dlg_open', None)])
            rows.extend(self._nav_rows())
            return CreatorOutcome(text, self._buttons(session, rows))

        if step == 'dialogs':
            items = session.dialogs_cache
            pages = max(1, (len(items) + DIALOG_PAGE_SIZE - 1) // DIALOG_PAGE_SIZE)
            page = min(max(0, session.page), pages - 1)
            session.page = page
            text = f'{prefix}选择目标会话（第 {page + 1}/{pages} 页）' + (
                '：' if items else '：未找到符合条件的最近会话，请返回手动输入。'
            )
            chunk = items[page * DIALOG_PAGE_SIZE:(page + 1) * DIALOG_PAGE_SIZE]
            for offset, item in enumerate(chunk):
                index = page * DIALOG_PAGE_SIZE + offset
                label = _short(item.get('title') or item['id'], 48)
                rows.append([(label, 'dlg', str(index))])
            if pages > 1:
                nav = []
                if page > 0:
                    nav.append(('上一页', 'pg', str(page - 1)))
                if page + 1 < pages:
                    nav.append(('下一页', 'pg', str(page + 1)))
                rows.append(nav)
            rows.extend(self._nav_rows())
            return CreatorOutcome(text, self._buttons(session, rows))

        if step == 'sign_mode':
            text = f'{prefix}目标：{session.target_label}\n\n选择签到动作方式：'
            rows.append([('💬 发送固定内容/指令', 'm', 'send')])
            rows.append([('🎲 随机发言词库（2–20 行）', 'm', 'random_send')])
            if self._can_send_click(session):
                rows.append([('🔘 发送指令后点击按钮（Bot 私聊）', 'm', 'send_click')])
            rows.extend(self._nav_rows())
            return CreatorOutcome(text, self._buttons(session, rows))

        if step == 'sign_content':
            mode = session.values.get('sign_mode')
            if mode == 'random_send':
                guide = '请逐行输入 2–20 条备选消息（每条不超过 4096 字，空行忽略）。'
            elif mode == 'send_click':
                guide = '请输入要发送给机器人的指令（如 /start 或 /sign，不超过 4096 字）。'
            else:
                guide = '请输入签到内容或指令（支持 / 开头指令，不超过 4096 字）。'
            text = f'{prefix}输入签到内容\n\n{guide}'
            rows.extend(self._nav_rows())
            return CreatorOutcome(text, self._buttons(session, rows))

        if step == 'sign_button':
            text = f'{prefix}输入签到按钮文字\n\n请输入签到后要点击的按钮完整文字（不超过 120 字）。'
            rows.extend(self._nav_rows())
            return CreatorOutcome(text, self._buttons(session, rows))

        if step == 'schedule':
            text = (
                f'{prefix}设置每日签到时间（时区 {self.runtime.settings.timezone}）\n\n'
                '点击快捷时间，或直接输入 HH:MM（如 08:30）。'
            )
            rows.append([('08:00', 't', '0800'), ('08:30', 't', '0830'), ('09:00', 't', '0900')])
            rows.append([('12:00', 't', '1200'), ('20:00', 't', '2000'), ('仅手动（不定时）', 't', 'manual')])
            rows.extend(self._nav_rows())
            return CreatorOutcome(text, self._buttons(session, rows))

        if step == 'button_text':
            default_btn = ACTIVITY_DEFAULTS[session.preset]['button']
            text = f'{prefix}设置按钮关键词\n\n消息中需匹配的按钮文字（包含匹配，≤120 字），默认「{default_btn}」。'
            rows.append([(f'使用「{default_btn}」', 'kbd', 'default')])
            rows.extend(self._nav_rows())
            return CreatorOutcome(text, self._buttons(session, rows))

        if step == 'include_keywords':
            if session.preset == 'reply':
                text = f'{prefix}设置触发关键词\n\n多个关键词用换行或中英文逗号分隔（必填，最多 40 个，每个 ≤120 字）。'
            else:
                default_kw = ACTIVITY_DEFAULTS[session.preset]['keyword']
                text = f'{prefix}设置正文关键词\n\n按换行或逗号分隔（最多 40 个，每个 ≤120 字），或选择默认/不限。'
                rows.append([
                    (f'默认关键词（{default_kw}）', 'kw', 'default'),
                    ('不限正文关键词（跳过）', 'kw', 'skip'),
                ])
            rows.extend(self._nav_rows())
            return CreatorOutcome(text, self._buttons(session, rows))

        if step == 'packet_flow':
            defaults = ACTIVITY_DEFAULTS[session.preset]
            text = f'{prefix}选择活动参与流程：'
            rows.append([(defaults['flow_direct'], 'fl', 'direct'), ('🤖 自动识别（配合机器人）', 'fl', 'auto')])
            if session.preset == 'giveaway':
                rows.append([('📱 小程序抽奖（配合机器人）', 'fl', 'mini_app')])
            rows.extend(self._nav_rows())
            return CreatorOutcome(text, self._buttons(session, rows))

        if step == 'packet_bot':
            text = (
                f'{prefix}设置领取/抽奖机器人\n\n'
                '发送机器人的 @用户名、正整数 ID、t.me 主页链接，或转发一条该 Bot 的消息。'
            )
            rows.extend(self._nav_rows())
            return CreatorOutcome(text, self._buttons(session, rows))

        if step == 'sender':
            text = f'{prefix}限定发送者（可选）\n\n仅处理指定发送者的消息；不限可直接跳过。'
            if session.values.get('packet_bot'):
                rows.append([('同上述机器人', 'snd', 'bot'), ('不限发送者（跳过）', 'snd', 'skip')])
            else:
                rows.append([('不限发送者（跳过）', 'snd', 'skip')])
            rows.extend(self._nav_rows())
            return CreatorOutcome(text, self._buttons(session, rows))

        if step == 'reply_text':
            text = f'{prefix}设置回复内容\n\n触发关键词后发送的文字内容（不超过 4096 字）。'
            rows.extend(self._nav_rows())
            return CreatorOutcome(text, self._buttons(session, rows))

        if step == 'daily_limit':
            text = f'{prefix}设置每日回复上限\n\n选择快捷次数或输入 1–1000 的整数：'
            rows.append([('1 次', 'lim', '1'), ('3 次', 'lim', '3'), ('10 次', 'lim', '10')])
            rows.extend(self._nav_rows())
            return CreatorOutcome(text, self._buttons(session, rows))

        if step == 'name':
            default_name = self._default_name(session)
            text = f'{prefix}设置任务名称\n\n输入名称（不超过 80 字），或使用默认名称：{default_name}'
            rows.append([('使用默认名称', 'nm', 'default')])
            rows.extend(self._nav_rows())
            return CreatorOutcome(text, self._buttons(session, rows))

        if step == 'review':
            text = self._review_text(session)
            rows = [
                [('✅ 创建并启用', 'sv', 'on'), ('⏸ 创建为停用', 'sv', 'off')],
                [('⬅️ 上一步', 'back', None), ('❌ 取消新建', 'cancel', None)],
            ]
            return CreatorOutcome(text, self._buttons(session, rows))

        raise RuntimeError('unknown wizard step')

    def _can_send_click(self, session: WizardSession) -> bool:
        target = session.values.get('target') or ''
        if session.target_kind in ('group', 'channel'):
            return False
        return not str(target).startswith('-')

    def _build_draft(self, session: WizardSession, enabled: bool) -> dict:
        values = session.values
        target = values['target']
        timezone = self.runtime.settings.timezone
        if session.preset == 'sign':
            mode = values['sign_mode']
            if mode == 'random_send':
                steps = [{'type': 'send', 'choices': list(values['choices'])}]
            elif mode == 'send_click':
                steps = [
                    {'type': 'send', 'text': values['sign_text']},
                    {'type': 'click', 'text': values['sign_button']},
                ]
            else:
                steps = [{'type': 'send', 'text': values['sign_text']}]
            schedule_time = values.get('schedule')
            return {
                'name': values['name'], 'kind': 'sign', 'account_id': session.account_id,
                'target': target, 'enabled': enabled,
                'schedule': {'time': schedule_time, 'timezone': timezone} if schedule_time else None,
                'steps': steps,
                'match': {'include': [], 'exclude': [], 'buttons': [], 'sender': None},
                'reply': {'text': '', 'daily_limit': 1, 'retract_after': None},
            }
        if session.preset in ('red_packet', 'giveaway'):
            activity = session.preset
            defaults = ACTIVITY_DEFAULTS[activity]
            btn = values['button_text']
            step = {'type': 'click', 'text': btn, 'activity': activity}
            flow = values.get('packet_flow', 'direct')
            if flow in ('auto', 'mini_app'):
                packet = {
                    'mode': flow, 'bot': values['packet_bot'], 'timeout': 30,
                    'questions': 1, 'join_text': btn,
                }
                if flow == 'auto':
                    packet['private_only'] = True
                step['packet'] = packet
            include = values.get('include_keywords')
            if include is None:
                include = [defaults['keyword']]
            return {
                'name': values['name'], 'kind': 'monitor', 'account_id': session.account_id,
                'target': target, 'enabled': enabled, 'schedule': None, 'steps': [step],
                'match': {
                    'include': list(include), 'exclude': list(defaults['exclude']),
                    'buttons': [btn], 'button_mode': 'contains',
                    'sender': values.get('sender'),
                },
                'reply': {'text': '', 'daily_limit': 1, 'retract_after': None},
            }
        return {
            'name': values['name'], 'kind': 'reply', 'account_id': session.account_id,
            'target': target, 'enabled': enabled, 'schedule': None, 'steps': [],
            'match': {
                'include': list(values['include_keywords']), 'exclude': [],
                'buttons': [], 'sender': None,
            },
            'reply': {'text': values['reply_text'], 'daily_limit': int(values['daily_limit']), 'retract_after': None},
        }

    def _review_text(self, session: WizardSession) -> str:
        draft = self._build_draft(session, True)
        validate_task(draft)
        kind_label = TASK_KIND_LABELS.get(session.preset, draft['kind'])
        lines = [
            '新建任务预览',
            f'名称：{draft["name"]}',
            f'类型：{kind_label}',
            self._account_line(session).rstrip('\n'),
            f'目标：{draft["target"]}',
        ]
        if draft['kind'] == 'sign':
            action = draft['steps'][0]
            if 'choices' in action:
                desc = f'随机发言（{len(action["choices"])} 条备选）'
            elif len(draft['steps']) == 2:
                desc = f'发送「{action["text"]}」后点击「{draft["steps"][1]["text"]}」'
            else:
                desc = f'发送「{action["text"]}」'
            when = f"每天 {draft['schedule']['time']}（{draft['schedule']['timezone']}）" if draft['schedule'] else '仅手动执行'
            lines.extend([f'动作：{desc}', f'计划：{when}'])
        elif draft['kind'] == 'monitor':
            rule = draft['match']
            step = draft['steps'][-1]
            packet = step.get('packet')
            mode = packet['mode'] if packet else 'direct'
            mode_label = {'direct': ('直接参与' if session.preset == 'giveaway' else '直接领取'),
                          'auto': '自动识别', 'mini_app': '小程序抽奖'}.get(mode, mode)
            lines.append(f'按钮关键词：{step["text"]}（包含匹配）')
            lines.append('正文关键词：' + ('、'.join(rule['include']) if rule['include'] else '不限'))
            lines.append('排除词：' + '、'.join(rule['exclude']))
            lines.append(f'参与流程：{mode_label}')
            if packet:
                lines.append(f'机器人：{packet["bot"]}')
            lines.append('发送者：' + (rule['sender'] or '不限'))
        else:
            rule = draft['match']
            lines.append('触发关键词：' + '、'.join(rule['include']))
            lines.append(f'回复内容：{_short(draft["reply"]["text"], 120)}')
            lines.append(f'每日上限：{draft["reply"]["daily_limit"]} 次')

        activity = task_activity({**draft, 'steps': draft['steps']})
        for existing in self.runtime.store.list_tasks():
            same = (
                existing['target'] == draft['target']
                and existing.get('kind') == draft['kind']
                and (draft['kind'] != 'monitor' or task_activity(existing) == activity)
            )
            if same:
                lines.append('提醒：该目标下已存在同类任务，请确认避免重复执行。')
                break
        lines.extend(['', '确认窗口 120 秒。创建后可在网页控制台微调高级选项。'])
        return '\n'.join(lines)

    # -------------------- callback handling --------------------

    def _check_callback(self, event, data: str) -> tuple[WizardSession, str, str | None]:
        session = self.session
        if session is None:
            raise DomainError('wizard_stale', '新建任务会话已结束或失效，请点击「➕ 添加任务」重新开始', 409)
        if self._expired(session):
            self.cancel()
            raise DomainError('wizard_expired', '新建任务会话已过期，请点击「➕ 添加任务」重新开始', 409)
        match = CALLBACK_RE.fullmatch(data)
        if not match:
            raise DomainError('wizard_stale', '无效的新建任务按钮，请重新打开向导', 409)
        sid, nonce, action, arg = match.groups()
        if sid != session.sid or nonce != session.nonce or getattr(event, 'message_id', None) != session.message_id:
            raise DomainError('wizard_stale', '该按钮属于旧步骤，请点击最新卡片上的按钮或重新开始', 409)
        return session, action, arg

    @staticmethod
    def _index(arg: str | None, length: int) -> int:
        if arg is None or not arg.isdigit() or len(arg) > 6:
            raise DomainError('wizard_stale', '选择项已失效，请刷新当前步骤', 409)
        index = int(arg)
        if not 0 <= index < length:
            raise DomainError('wizard_stale', '选择项超出范围，请刷新当前步骤', 409)
        return index

    def _lock_account(self, session: WizardSession, account: dict, *, auto: bool):
        session.account_id = account['id']
        session.account_name = account['name']
        session.account_revision = account['revision']
        session.account_generation = self.runtime.gateway.generation(account['id'])
        session.account_snapshot = dict(account)
        session.auto_account = auto

    def _reverify_account(self, session: WizardSession) -> None:
        current = find_account(self.runtime.store, session.account_id)
        if (current is None or not same_revision(current, session.account_snapshot)
                or not current['enabled'] or current['status'] != 'online'
                or not self.runtime.gateway.is_connected(session.account_id)
                or self.runtime.gateway.generation(session.account_id) != session.account_generation):
            raise DomainError('account_changed', '所选账号已离线或设置变更，请重新开始新建', 409)

    def _choose_kind(self, session: WizardSession, preset: str) -> CreatorOutcome:
        if preset not in PRESETS:
            raise DomainError('invalid_choice', '未知的任务类型', 422)
        session.preset = preset
        session.values = {}
        session.target_kind = None
        session.target_label = ''
        _, available = self._available_accounts()
        if not available:
            self.cancel()
            return self._account_unavailable_outcome()
        if len(available) == 1:
            self._lock_account(session, available[0], auto=True)
            self._touch(session, 'target')
        else:
            session.accounts_cache = available
            session.auto_account = False
            self._touch(session, 'account')
        return self._render(session)

    def _back(self, session: WizardSession) -> CreatorOutcome:
        prev_map = {
            'account': 'kind',
            'target': 'account' if not session.auto_account else 'kind',
            'dialogs': 'target',
            'sign_mode': 'target',
            'sign_content': 'sign_mode',
            'sign_button': 'sign_content',
            'schedule': 'sign_button' if session.values.get('sign_mode') == 'send_click' else 'sign_content',
            'button_text': 'target',
            'include_keywords': 'button_text' if session.preset in ('red_packet', 'giveaway') else 'target',
            'packet_flow': 'include_keywords',
            'packet_bot': 'packet_flow',
            'sender': 'packet_flow' if session.values.get('packet_flow') == 'direct' else 'packet_bot',
            'reply_text': 'include_keywords',
            'daily_limit': 'reply_text',
            'name': {'sign': 'schedule', 'reply': 'daily_limit'}.get(session.preset, 'sender'),
            'review': 'name',
        }
        target_step = prev_map.get(session.step, 'kind')
        if target_step == 'account':
            _, available = self._available_accounts()
            session.accounts_cache = available
        self._touch(session, target_step)
        return self._render(session)

    async def handle_callback(self, event, data: str) -> CreatorOutcome:
        session, action, arg = self._check_callback(event, data)
        if session.busy:
            raise DomainError('wizard_busy', '操作正在处理中，请稍候', 409)
        if action == 'cancel':
            self.cancel()
            log.info('V3 wizard cancelled (preset=%s)', session.preset)
            return CreatorOutcome('已取消新建，未创建任务。', self._keyboard(), kind='keyboard', alert='已取消新建')
        if action == 'back':
            return self._back(session)

        try:
            return await self._route_callback(session, action, arg)
        except _Rejected as error:
            return self._stay(session, error.message)
        except (DomainError, GatewayRejected):
            raise
        except asyncio.TimeoutError:
            log.warning('V3 wizard callback timeout (step=%s, preset=%s)', session.step, session.preset)
            return self._stay(session, '请求超时，请稍后重试或从最近会话选择。')
        except Exception as error:
            log.warning('V3 wizard callback failed (step=%s, preset=%s, error=%s)',
                        session.step, session.preset, type(error).__name__)
            return self._stay(session, '操作暂时失败，请稍后重试。')

    def _stay(self, session: WizardSession, message: str) -> CreatorOutcome:
        rendered = self._render(session)
        text = f'提示：{message}\n\n{rendered.text}'
        return CreatorOutcome(text, rendered.buttons, kind=rendered.kind, alert=message[:180])

    async def _route_callback(self, session: WizardSession, action: str, arg: str | None) -> CreatorOutcome:
        step = session.step
        if step == 'kind' and action == 'k' and arg in PRESETS:
            return self._choose_kind(session, arg)

        if step == 'account' and action == 'pg' and arg is not None:
            pages = max(1, (len(session.accounts_cache) + ACCOUNT_PAGE_SIZE - 1) // ACCOUNT_PAGE_SIZE)
            if arg.isdigit() and int(arg) < pages:
                session.page = int(arg)
            return self._render(session)

        if step == 'account' and action == 'acc':
            index = self._index(arg, len(session.accounts_cache))
            chosen = session.accounts_cache[index]
            current = find_account(self.runtime.store, chosen['id'])
            if (current is None or not current['enabled'] or current['status'] != 'online'
                    or not self.runtime.gateway.is_connected(chosen['id'])):
                raise _Rejected('该账号当前不在线，请选择其他在线账号。')
            self._lock_account(session, current, auto=False)
            self._touch(session, 'target')
            return self._render(session)

        if step == 'target' and action == 'dlg_open':
            return await self._load_dialogs(session)

        if step == 'dialogs' and action == 'pg' and arg is not None:
            pages = max(1, (len(session.dialogs_cache) + DIALOG_PAGE_SIZE - 1) // DIALOG_PAGE_SIZE)
            if arg.isdigit() and int(arg) < pages:
                session.page = int(arg)
            return self._render(session)

        if step == 'dialogs' and action == 'dlg':
            index = self._index(arg, len(session.dialogs_cache))
            chosen = session.dialogs_cache[index]
            self._reverify_account(session)
            self._set_target(session, chosen['id'], title=chosen.get('title') or '', target_kind=chosen.get('kind'))
            self._touch(session, self._after_target_step(session))
            return self._render(session)

        if step == 'sign_mode' and action == 'm' and arg in ('send', 'random_send', 'send_click'):
            if arg == 'send_click' and not self._can_send_click(session):
                raise _Rejected('群组签到不支持点击按钮，请选择发送消息或随机发言。')
            session.values['sign_mode'] = arg
            self._touch(session, 'sign_content')
            return self._render(session)

        if step == 'schedule' and action == 't' and arg:
            value = None if arg == 'manual' else f'{arg[:2]}:{arg[2:]}'
            session.values['schedule'] = self._parse_time(value) if value else None
            self._touch(session, 'name')
            return self._render(session)

        if step == 'button_text' and action == 'kbd' and arg == 'default':
            session.values['button_text'] = ACTIVITY_DEFAULTS[session.preset]['button']
            self._touch(session, 'include_keywords')
            return self._render(session)

        if step == 'include_keywords' and action == 'kw' and session.preset in ('red_packet', 'giveaway'):
            if arg == 'skip':
                session.values['include_keywords'] = []
            elif arg == 'default':
                session.values['include_keywords'] = [ACTIVITY_DEFAULTS[session.preset]['keyword']]
            else:
                raise DomainError('wizard_stale', '请选择默认关键词或不限', 422)
            self._touch(session, 'packet_flow')
            return self._render(session)

        if step == 'packet_flow' and action == 'fl' and arg in ('direct', 'auto', 'mini_app'):
            if arg == 'mini_app' and session.preset != 'giveaway':
                raise _Rejected('小程序流程仅用于抽奖任务。')
            session.values['packet_flow'] = arg
            self._touch(session, 'sender' if arg == 'direct' else 'packet_bot')
            return self._render(session)

        if step == 'sender' and action == 'snd':
            if arg == 'skip':
                session.values['sender'] = None
            elif arg == 'bot' and session.values.get('packet_bot'):
                session.values['sender'] = session.values['packet_bot']
            else:
                raise DomainError('wizard_stale', '请选择不限发送者或发送目标', 422)
            self._touch(session, 'name')
            return self._render(session)

        if step == 'daily_limit' and action == 'lim' and arg in ('1', '3', '10'):
            session.values['daily_limit'] = int(arg)
            self._touch(session, 'name')
            return self._render(session)

        if step == 'name' and action == 'nm' and arg == 'default':
            session.values['name'] = self._default_name(session)
            self._touch(session, 'review')
            session.confirm_expires = min(session.expires, self.clock() + CONFIRM_TTL)
            return self._render(session)

        if step == 'review' and action == 'sv' and arg in ('on', 'off'):
            return await self._submit(session, enabled=(arg == 'on'))

        raise DomainError('wizard_stale', '当前步骤不支持该按钮，请点击最新卡片按钮', 422)

    async def _load_dialogs(self, session: WizardSession) -> CreatorOutcome:
        self._reverify_account(session)
        session.busy = True
        account_id = session.account_id
        snapshot = dict(session.account_snapshot)
        generation = session.account_generation

        def verify_access():
            current = find_account(self.runtime.store, account_id)
            if (current is None or not same_revision(current, snapshot) or not current['enabled']
                    or current['status'] != 'online'
                    or generation != self.runtime.gateway.generation(account_id)
                    or not self.runtime.gateway.is_connected(account_id)):
                raise DomainError('account_changed', '账号或连接已变化，请重新加载会话', 409)

        try:
            async with asyncio.timeout(ACTION_TIMEOUT):
                page = await self.runtime.gateway.list_dialogs(account_id, guard=verify_access)
        except (DomainError, GatewayRejected):
            raise
        except Exception as error:
            log.warning('V3 wizard dialogs failed (error=%s)', type(error).__name__)
            raise GatewayRejected('暂时无法读取最近会话，请稍后重试或手动输入。', status=502) from None
        finally:
            session.busy = False
        self._reverify_account(session)
        allowed = {'group', 'channel'} if session.preset in ('red_packet', 'giveaway') else {'group', 'channel', 'bot'}
        session.dialogs_cache = [item for item in (page.get('items') or []) if item.get('kind') in allowed]
        self._touch(session, 'dialogs', keep_message=True)
        return self._render(session)

    async def _submit(self, session: WizardSession, *, enabled: bool) -> CreatorOutcome:
        if self.clock() >= session.confirm_expires:
            self.cancel()
            raise DomainError('wizard_expired', '预览确认已过期（120 秒），未创建任务；请重新添加', 409)
        session.busy = True
        draft = self._build_draft(session, enabled)
        idem_key = f"bot_{session.sid}_{session.nonce}_{'on' if enabled else 'off'}"
        snapshot = session.account_snapshot

        def verify_owner():
            if getattr(self.runtime, 'draining', False):
                raise DomainError('draining', '服务正在升级，请稍后重试', 503)
            if self.session is not session or self.clock() >= session.confirm_expires:
                raise DomainError('wizard_expired', '确认已过期或向导已取消，未创建任务', 409)
            current = find_account(self.runtime.store, session.account_id)
            if (current is None or not same_revision(current, snapshot)
                    or not current['enabled']
                    or self.runtime.gateway.generation(session.account_id) != session.account_generation
                    or not self.runtime.gateway.is_connected(session.account_id)):
                raise DomainError('account_changed', '账号设置或连接已变化，请重新开始新建', 409)

        try:
            created = await create_task(self.runtime, draft, [idem_key], verify_owner)
        except (DomainError, GatewayRejected) as error:
            code = getattr(error, 'code', None)
            if self.session is not session or code in {'wizard_expired', 'wizard_stale', 'account_changed', 'draining'}:
                if self.session is session:
                    self.cancel()
                log.info('V3 wizard submit rejected (code=%s)', code)
                raise DomainError(code or 'wizard_expired', _err_message(error), 409) from None
            log.info('V3 wizard submit validation failed (code=%s)', code)
            return self._stay(session, _err_message(error))
        except Exception as error:
            log.warning('V3 wizard create failed (preset=%s, error=%s)', session.preset, type(error).__name__)
            return self._stay(session, '创建失败，请稍后重试。')
        finally:
            if self.session is session:
                session.busy = False

        self.cancel()
        log.info('V3 wizard task created (preset=%s, enabled=%s)', session.preset, enabled)
        return CreatorOutcome('任务创建成功', self._keyboard(), kind='inline', created_task=created)

    # -------------------- message handling --------------------

    async def handle_message(self, event, text: str, forward) -> bool:
        session = self.session
        if session is None or self._expired(session):
            return False
        raw = text if isinstance(text, str) else ''
        stripped = raw.strip()

        if session.busy:
            await event.respond('正在处理上一步操作，请稍候再输入…', parse_mode=None, link_preview=False)
            return True

        try:
            outcome = await self._handle_input(session, raw, stripped, forward)
        except (_Rejected, DomainError) as error:
            outcome = self._stay(session, _err_message(error))
        except GatewayRejected as error:
            outcome = self._stay(session, _err_message(error))
        except asyncio.TimeoutError:
            log.warning('V3 wizard input timeout (step=%s, preset=%s)', session.step, session.preset)
            outcome = self._stay(session, '核对目标超时，请稍后重试或改用「从最近会话选择」。')
        except Exception as error:
            log.warning('V3 wizard input failed (step=%s, preset=%s, error=%s)',
                        session.step, session.preset, type(error).__name__)
            outcome = self._stay(session, '输入处理失败，请重试或发送 /cancel 退出。')

        reply = await event.respond(outcome.text, buttons=outcome.buttons, parse_mode=None, link_preview=False)
        if self.session is session and outcome.kind == 'inline':
            session.message_id = getattr(reply, 'id', None) or session.message_id
        return True

    async def _handle_input(self, session: WizardSession, raw: str, stripped: str, forward):
        step = session.step
        if step in TARGET_STEPS:
            return await self._handle_target_input(session, stripped, forward)
        if forward is not None and not stripped:
            raise _Rejected('当前步骤请先完成输入或按钮选择；如需转发活动链接，请先完成当前步或发送 /cancel 退出后再转发。')
        if step in BUTTON_STEPS:
            raise _Rejected('请点击上方最新一步的按钮选择；取消可发送 /cancel 或点击小键盘切换。')

        if step == 'sign_content':
            mode = session.values.get('sign_mode')
            if mode == 'random_send':
                choices = [line.strip() for line in raw.splitlines() if line.strip()]
                if not 2 <= len(choices) <= 20:
                    raise _Rejected('请填写 2 至 20 条随机备选消息（每行一条）。')
                if any(len(c) > 4096 for c in choices):
                    raise _Rejected('每条备选消息不能超过 4096 字。')
                session.values['choices'] = choices
            else:
                if not stripped or len(stripped) > 4096:
                    raise _Rejected('签到内容不能为空且不能超过 4096 字。')
                session.values['sign_text'] = stripped
            self._touch(session, 'sign_button' if mode == 'send_click' else 'schedule')
            return self._render(session)

        if step == 'sign_button':
            if not stripped or len(stripped) > 120:
                raise _Rejected('按钮文字不能为空且不能超过 120 字。')
            session.values['sign_button'] = stripped
            self._touch(session, 'schedule')
            return self._render(session)

        if step == 'schedule':
            session.values['schedule'] = self._parse_time(stripped)
            self._touch(session, 'name')
            return self._render(session)

        if step == 'button_text':
            if not stripped or len(stripped) > 120:
                raise _Rejected('按钮关键词不能为空且不能超过 120 字。')
            session.values['button_text'] = stripped
            self._touch(session, 'include_keywords')
            return self._render(session)

        if step == 'include_keywords':
            words = self._parse_keywords(stripped, required=(session.preset == 'reply'))
            session.values['include_keywords'] = words
            self._touch(session, 'reply_text' if session.preset == 'reply' else 'packet_flow')
            return self._render(session)

        if step == 'reply_text':
            if not stripped or len(stripped) > 4096:
                raise _Rejected('回复内容不能为空且不能超过 4096 字。')
            session.values['reply_text'] = stripped
            self._touch(session, 'daily_limit')
            return self._render(session)

        if step == 'daily_limit':
            if not re.fullmatch(r'[0-9]{1,4}', stripped) or not 1 <= int(stripped) <= 1000:
                raise _Rejected('请输入 1 至 1000 之间的整数次数。')
            session.values['daily_limit'] = int(stripped)
            self._touch(session, 'name')
            return self._render(session)

        if step == 'name':
            if not stripped or len(stripped) > 80:
                raise _Rejected('名称不能为空且不能超过 80 字。')
            session.values['name'] = stripped
            self._touch(session, 'review')
            session.confirm_expires = min(session.expires, self.clock() + CONFIRM_TTL)
            return self._render(session)

        raise _Rejected('请使用上方按钮继续，或发送 /cancel 退出。')

    @staticmethod
    def _parse_time(text: str) -> str | None:
        if text.strip() in ('仅手动', '手动', '不定时', '仅手动（不定时）'):
            return None
        value = text.strip().replace('：', ':')
        if not TIME_RE.fullmatch(value):
            raise _Rejected('时间格式应为 HH:MM（00:00–23:59），或点击「仅手动」。')
        return value

    @staticmethod
    def _parse_keywords(text: str, *, required: bool) -> list[str]:
        parts = [p.strip() for p in re.split(r'[,，\n]', text) if p.strip()]
        deduped = list(dict.fromkeys(parts))
        if required and not deduped:
            raise _Rejected('关键词回复至少需要一个触发关键词。')
        if len(deduped) > 40:
            raise _Rejected('关键词最多 40 个。')
        if any(len(w) > 120 for w in deduped):
            raise _Rejected('每个关键词不能超过 120 字。')
        return deduped

    def _after_target_step(self, session: WizardSession) -> str:
        if session.preset == 'sign':
            return 'sign_mode'
        if session.preset in ('red_packet', 'giveaway'):
            return 'button_text'
        return 'include_keywords'

    async def _handle_target_input(self, session: WizardSession, text: str, forward):
        self._reverify_account(session)
        peer_kind = None
        raw_target = None

        if forward is not None:
            from telethon import types, utils
            peer = getattr(forward, 'from_id', None)
            if peer is None:
                raise _Rejected('该转发未附带来源标识，请复制群消息链接、输入 @用户名/数字 ID，或从最近会话选择。')
            if isinstance(peer, types.PeerChannel):
                raw_target = str(utils.get_peer_id(peer))
                peer_kind = 'group'
            elif isinstance(peer, types.PeerChat):
                raw_target = str(utils.get_peer_id(peer))
                peer_kind = 'group'
            elif isinstance(peer, types.PeerUser):
                raw_target = str(utils.get_peer_id(peer))
                peer_kind = 'user'
            else:
                raise _Rejected('无法识别该转发消息的来源类型，请改用 @用户名、数字 ID 或最近会话。')

        if raw_target is None:
            value = (text or '').strip()
            if not value:
                raise _Rejected('请输入目标 @用户名、数字 ID 或链接，或选择最近会话。')
            if INVITE_LINK_RE.match(value) or re.match(r'^https?://(?!t\.me/)', value, re.I):
                raise _Rejected('不支持邀请链接或外部链接（不会自动加群），请发送 @用户名、数字 ID、群消息链接，或从最近会话选择。')
            match_profile = PROFILE_LINK_RE.fullmatch(value)
            if match_profile:
                username = match_profile.group(1).lower()
                if username in RESERVED_LINK_WORDS:
                    raise _Rejected('该链接不是有效的公开会话用户名，请使用群消息链接或从最近会话选择。')
                raw_target = '@' + username
            elif re.match(r'^(?:https?://)?t\.me/', value, re.I):
                try:
                    source, _msg_id = parse_message_link(value)
                except DomainError:
                    raise _Rejected('不支持邀请链接或话题链接（不会自动加群），请发送 @用户名、数字 ID 或普通消息链接。') from None
                raw_target = source
            else:
                try:
                    raw_target = _target(value, 'target')
                except DomainError:
                    raise _Rejected('请输入 @用户名、非零数字 ID 或 t.me 链接；不接受裸用户名。') from None

        if session.step == 'packet_bot':
            if raw_target.startswith('-') or peer_kind == 'group':
                raise _Rejected('请填写机器人的 @用户名或正整数 ID（不能是群组/频道）。')
            if raw_target == session.values.get('target'):
                raise _Rejected('领取机器人不能与目标群组相同，请单独填写机器人。')
            resolved = await self._resolve_if_live(session, raw_target, require_bot=True, role='bot')
            if resolved == session.values.get('target'):
                raise _Rejected('领取机器人不能与目标群组相同，请单独填写机器人。')
            session.values['packet_bot'] = resolved
            self._touch(session, 'sender')
            return self._render(session)

        if session.step == 'sender':
            if raw_target.startswith('-') or peer_kind == 'group':
                raise _Rejected('发送者应为个人或机器人的 @用户名/正整数 ID，不能是群组。')
            resolved = await self._resolve_if_live(session, raw_target, require_bot=False, role='sender')
            session.values['sender'] = resolved
            self._touch(session, 'name')
            return self._render(session)

        is_activity = session.preset in ('red_packet', 'giveaway')
        if is_activity and (raw_target.isdigit() or peer_kind == 'user'):
            raise _Rejected('抢红包/抽奖目标必须是群组或频道，请转发群消息或从最近会话选择。')

        resolved = await self._resolve_if_live(session, raw_target, require_bot=False, role='target')
        self._set_target(session, resolved, title=session.target_label or resolved, target_kind=None)
        self._touch(session, self._after_target_step(session))
        return self._render(session)

    @staticmethod
    def _set_target(session: WizardSession, target: str, *, title: str, target_kind: str | None):
        session.values['target'] = str(target)
        session.target_label = _short(title or target, 40)
        if target_kind:
            session.target_kind = target_kind
        elif str(target).startswith('-'):
            session.target_kind = 'group'
        else:
            session.target_kind = None

    async def _resolve_if_live(self, session: WizardSession, candidate: str, *, require_bot: bool, role: str) -> str:
        if self.runtime.settings.mode != 'live':
            return str(candidate)
        self._reverify_account(session)
        try:
            async with asyncio.timeout(ACTION_TIMEOUT):
                return await self.runtime.gateway.resolve_target(session.account_id, candidate, require_bot=require_bot)
        except GatewayRejected:
            if role == 'bot':
                raise _Rejected('无法核实该机器人，请确认它是有效的 Telegram 机器人且当前账号可访问。') from None
            if role == 'target':
                raise _Rejected('无法核实目标，请确认账号已加入该群组或改用「从最近会话选择」。') from None
            raise _Rejected('无法核实发送者，请检查 @用户名或数字 ID 是否正确。') from None
