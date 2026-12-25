"""Private Telegram controls for the live workspace."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
import logging
import re
import secrets
import time

from .bot_creator import (
    CANCEL_WORDS, SLASH_MENU_COMMANDS, BotTaskCreator,
)
from .execution.events import event_key
from .models import DomainError, task_activity
from .tasks.configuration import update_task
from .tasks.message_links import parse_message_link
from .tasks.packet_requests import PacketPreview, confirm_packet, preview_packet
from .tasks.schedule import default_wave_index, task_waves, today_wave_keys
from .transport import GatewayRejected
from .transport.submission import is_message_id

log = logging.getLogger(__name__)
PAGE_SIZE = 6
TASKS_KEY = '📋 任务列表'
RUNS_KEY = '🕓 最近运行'
ADD_KEY = '➕ 添加任务'
CONSOLE_KEY = '🌐 网页控制台'
SETTINGS_KEY = '⚙️ 设置'  # Historical compatibility only; not on the 4-key keyboard.
MENU_COMMANDS = {'/start', '/settings', '设置', '⚙️', SETTINGS_KEY}
PRIMARY_KEYS = {TASKS_KEY, RUNS_KEY, ADD_KEY, CONSOLE_KEY, SETTINGS_KEY}
CONSOLE_PATH = '/tasks'
STATUSES = {
    'queued': '排队中', 'running': '执行中', 'submitted': '已提交',
    'succeeded': '已成功', 'failed': '已失败', 'cancelled': '已取消', 'unknown': '结果未知',
}


@dataclass(frozen=True)
class Confirmation:
    task_id: str
    revision: int
    action: str
    message_id: int
    expires: float
    packet: PacketPreview | None = None
    wave_index: int | None = None


def tracked(handler):
    async def run(self, event):
        if getattr(self.runtime, 'draining', False):
            return
        has_inflight = hasattr(self.runtime, 'inflight')
        if has_inflight:
            self.runtime.inflight += 1
        try:
            return await handler(self, event)
        finally:
            if has_inflight:
                self.runtime.inflight -= 1
    return run


class ControlBot:
    def __init__(self, runtime):
        self.runtime = runtime
        self.settings = runtime.settings
        self.online = False
        self.confirmations: dict[str, Confirmation] = {}
        self._keyboard_synced = False
        self.creator = BotTaskCreator(runtime, keyboard=self.menu_keyboard)

    def authorized(self, event):
        owner = self.settings.control_bot_admin_id
        return event.is_private and event.sender_id == owner and event.chat_id == owner

    async def run(self):
        delay = 2
        while True:
            client = None
            try:
                # Telethon probes for system libraries on import.
                from telethon import TelegramClient, events

                client = TelegramClient(
                    str(self.settings.data_dir / 'control-bot'), self.settings.api_id, self.settings.api_hash,
                    catch_up=False, sequential_updates=True, connection_retries=2,
                    request_retries=0, flood_sleep_threshold=0,
                )
                async with asyncio.timeout(20):
                    await client.start(bot_token=self.settings.control_bot_token)
                    identity = await client.get_me()
                expected = int(self.settings.control_bot_token.partition(':')[0])
                if not identity or identity.bot is not True or identity.id != expected:
                    raise RuntimeError('management bot identity mismatch')
                client.add_event_handler(self.on_message, events.NewMessage(incoming=True))
                client.add_event_handler(self.on_callback, events.CallbackQuery())
                self.online = True
                await self.reset_commands(client)
                delay = 2
                log.info('V3 management bot connected as @%s', identity.username or '')
                await client.run_until_disconnected()
            except Exception as error:
                log.warning('V3 management bot unavailable: %s', type(error).__name__)
            finally:
                self.online = False
                self.confirmations.clear()
                self.creator.cancel()
                self._keyboard_synced = False
                if client is not None:
                    try:
                        await asyncio.wait_for(client.disconnect(), 8)
                    except Exception as error:
                        log.warning('V3 management bot close failed: %s', type(error).__name__)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)

    async def reset_commands(self, client):
        from telethon.tl.functions.bots import ResetBotCommandsRequest
        from telethon.tl.types import BotCommandScopeDefault

        try:
            async with asyncio.timeout(10):
                await client(ResetBotCommandsRequest(
                    scope=BotCommandScopeDefault(), lang_code='',
                ))
            return True
        except Exception as error:
            log.warning('V3 bot command menu reset failed (%s)', type(error).__name__)
            return False

    @staticmethod
    def menu():
        from telethon import Button

        return [[Button.inline('任务列表', b'v3:tasks:0'), Button.inline('最近运行', b'v3:runs')]]

    @staticmethod
    def menu_keyboard():
        # Reply keyboards must be sent on messages without inline buttons.
        from telethon import Button

        return [
            [Button.text(TASKS_KEY, resize=True), Button.text(RUNS_KEY, resize=True)],
            [Button.text(ADD_KEY, resize=True), Button.text(CONSOLE_KEY, resize=True)],
        ]

    def console_url(self):
        origin = (self.settings.public_origin or '').strip().rstrip('/')
        if origin.startswith(('https://', 'http://')):
            return origin + CONSOLE_PATH
        return None

    def console_reply(self):
        url = self.console_url()
        if url:
            return f'网页控制台\n{url}'
        return '网页控制台暂未配置公网访问地址，请稍后再试或联系管理员。'

    async def _send_with_keyboard(self, event, text):
        await event.respond(text, buttons=self.menu_keyboard(), parse_mode=None, link_preview=False)
        self._keyboard_synced = True

    async def _ensure_keyboard_synced(self, event):
        if not self._keyboard_synced:
            await self._send_with_keyboard(event, '底部小键盘已同步为 V3 新版菜单。')

    @staticmethod
    def title(task):
        return ' '.join(task['name'].split())

    def task_list(self, page):
        from telethon import Button

        items = self.runtime.store.list_tasks()
        pages = max(1, (len(items) + PAGE_SIZE - 1) // PAGE_SIZE)
        page = min(page, pages - 1)
        rows = []
        for task in items[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]:
            mark = '启用' if task['enabled'] else '停用'
            rows.append([Button.inline(f'{mark} · {self.title(task)[:42]}', f"v3:task:{task['id']}")])
        navigation = []
        if page:
            navigation.append(Button.inline('上一页', f'v3:tasks:{page - 1}'))
        if page + 1 < pages:
            navigation.append(Button.inline('下一页', f'v3:tasks:{page + 1}'))
        if navigation:
            rows.append(navigation)
        return f'V3 任务 · {len(items)} 项 · 第 {page + 1}/{pages} 页', rows + self.menu()

    def recent_runs(self):
        store = self.runtime.store
        runs = store.list_runs(limit=8)
        names = store.task_names({run['task_id'] for run in runs})
        zone = self.runtime.engine.timezone
        lines = []
        for run in runs:
            date = datetime.fromisoformat(run['created_at']).astimezone(zone)
            name = ' '.join(names.get(run['task_id'], run['task_name']).split())
            lines.append(f"{date:%m-%d %H:%M} · {STATUSES[run['status']]} · {name}")
        return '最近运行\n\n' + ('\n'.join(lines) or '暂无记录'), self.menu()

    def task_details(self, task):
        from telethon import Button

        account = self.runtime.store.get_account(task['account_id'])
        activity = task_activity(task)
        kind = {
            'sign': '签到', 'reply': '自动回复',
            'red_packet': '群组抢红包', 'giveaway': '群组抽奖',
        }.get(activity or task['kind'], {'sign': '签到', 'monitor': '消息监听', 'reply': '自动回复'}[task['kind']])
        enabled = '已启用' if task['enabled'] else '已停用'
        account_state = '在线' if account['status'] == 'online' else '离线'
        schedule = task['schedule']
        if schedule:
            zone = '北京时间' if schedule['timezone'] == 'Asia/Shanghai' else schedule['timezone']
            waves = task_waves(task)
            times = [wave.time for wave in waves]
            if len(times) > 3:
                clock_text = f'{times[0]} 等 {len(times)} 个时段'
            else:
                clock_text = '、'.join(times) if times else schedule['time']
            plan = f"每天 {clock_text} · {zone}"
        else:
            plan = '手动执行' if task['kind'] == 'sign' else '收到匹配消息时'
        text = f"{self.title(task)}\n\n{kind} · {enabled}\n账号{account_state}\n目标 {task['target']}\n{plan}"
        key = f"{task['id']}:{task['revision']}"
        buttons = [Button.inline('停用任务' if task['enabled'] else '启用任务', f'v3:toggle:{key}')]
        if task['kind'] == 'sign' and task['enabled'] and account['enabled'] and account_state == '在线':
            buttons.append(Button.inline('执行签到', f'v3:run:{key}'))
        return text, [buttons] + self.menu()

    def _task_at_revision(self, task_id, revision):
        task = self.runtime.store.get_task(task_id)
        if task['revision'] != revision:
            raise DomainError('revision_conflict', '任务已修改，请重新打开任务列表', 409)
        return task

    def _check_sign(self, task):
        if task['kind'] != 'sign' or not task['enabled']:
            raise DomainError('invalid_sign', '请先启用签到任务', 409)

    def _new_confirmation(self):
        now = time.monotonic()
        self.confirmations = {key: value for key, value in self.confirmations.items() if value.expires > now}
        if len(self.confirmations) >= 32:
            raise DomainError('confirmation_limit', '确认操作过多，请稍后再试', 429)
        return secrets.token_urlsafe(12), now + 120

    def _prepare(self, event, action, task_id, revision):
        from telethon import Button

        task = self._task_at_revision(task_id, int(revision))
        wave_index = None
        extra = ''
        if action == 'run':
            self._check_sign(task)
            label = '执行签到并提交真实消息'
            waves = task_waves(task)
            if len(waves) > 1:
                keys = today_wave_keys(task, datetime.now(timezone.utc))
                reserved = self.runtime.store.reserved_sign_keys(keys)
                wave_index = default_wave_index(task, reserved)
                wave = waves[wave_index]
                extra = f'\n时段 {wave.time}（第 {wave_index + 1}/{len(waves)} 时段）'
        else:
            label = '停用任务' if task['enabled'] else '启用任务'
        token, expires = self._new_confirmation()
        self.confirmations[token] = Confirmation(task_id, task['revision'], action, event.message_id, expires,
                                                 wave_index=wave_index)
        return (
            f'确认{label}？\n\n{self.title(task)}\n目标 {task["target"]}{extra}',
            [[Button.inline('确认' + label, f'v3:confirm:{token}'),
              Button.inline('返回', f'v3:task:{task_id}')]],
        )

    async def _confirm(self, event, token):
        record = self.confirmations.get(token)
        if not record or record.message_id != event.message_id or record.expires <= time.monotonic():
            raise DomainError('confirmation_expired', '确认已失效，请重新发送链接或打开任务列表', 409)
        del self.confirmations[token]
        if record.packet:
            return self.packet_result(await confirm_packet(self.runtime, record.packet))
        task = self._task_at_revision(record.task_id, record.revision)
        rt = self.runtime
        if record.action == 'run':
            self._check_sign(task)
            run = await rt.engine.enqueue(task['id'], task['revision'], 'manual:bot:' + token, 'manual',
                                          wave_index=record.wave_index)
            suffix = ''
            if record.wave_index is not None:
                waves = task_waves(task)
                if record.wave_index < len(waves):
                    suffix = f"\n时段 {waves[record.wave_index].time}"
            return f"{self.title(task)}\n执行状态 · {STATUSES[run['status']]}{suffix}\n可在最近运行查看记录。", self.menu()
        result = await update_task(rt, task['id'], task['revision'], {'enabled': not task['enabled']}, lambda: None)
        return self.task_details(result)

    def packet_result(self, run):
        from telethon import Button

        rt = self.runtime
        name = rt.store.task_names([run['task_id']]).get(run['task_id'], run['task_name'])
        text = f"{name}\n执行状态 · {STATUSES[run['status']]}"
        if run['reason']:
            text += '\n' + run['reason']
        if rt.engine.mini_apps.details(run['id']):
            text += '\n请在工作台的运行记录中确认打开小程序。'
        buttons = [[Button.inline('查看本次进度', f"v3:packet-run:{run['id']}")]]
        return text, buttons + self.menu()

    @staticmethod
    def packet_source(forward, text):
        if forward is None:
            return parse_message_link(text)
        from telethon import types, utils

        peer = forward.from_id
        message_id = forward.channel_post
        if isinstance(peer, types.PeerChannel) and is_message_id(message_id) and message_id < 2 ** 31:
            return str(utils.get_peer_id(peer)), message_id
        raise DomainError('forward_source_missing', '这条转发没有附带可定位的原群和消息编号，请复制原消息链接发给我', 422)

    async def packet_message(self, event, forward, text):
        from telethon import Button

        source, message_id = self.packet_source(forward, text)
        preview = await preview_packet(self.runtime, source, message_id)
        task = preview.task
        prior = self.runtime.store.run_by_key(event_key(task, preview.event))
        if prior:
            status, buttons = self.packet_result(prior)
            await event.respond('这条消息已有执行记录。\n\n' + status,
                                buttons=buttons, parse_mode=None, link_preview=False)
            return
        token, expires = self._new_confirmation()
        activity = task_activity(task)
        label = {'red_packet': '领取红包', 'giveaway': '参与抽奖'}.get(activity, '领取／参与')
        text = (f"{self.title(task)}\n原消息 #{message_id}\n按钮「{task['steps'][-1]['text']}」\n\n"
                f'点击下方按钮才会提交{label}。')
        sent = await event.respond(text, buttons=[[Button.inline(label, f'v3:confirm:{token}')]],
                                   parse_mode=None, link_preview=False)
        self.confirmations[token] = Confirmation(task['id'], task['revision'], 'packet', sent.id, expires, preview)

    @tracked
    async def on_message(self, event):
        if not self.authorized(event):
            log.info('V3 bot ignored unauthorized message (private=%s)', bool(event.is_private))
            return
        raw_text = event.raw_text or ''
        command = raw_text.strip()
        lower = command.lower()
        forward = getattr(event, 'fwd_from', None)
        try:
            # P1: explicit cancel while a wizard session exists (active or expired).
            if self.creator.session is not None and lower in CANCEL_WORDS:
                self.creator.cancel()
                await self._send_with_keyboard(event, '已取消新建，未创建任务。')
                return
            # P2: primary reply keyboard buttons always switch out of the wizard.
            if command in PRIMARY_KEYS:
                if self.creator.cancel():
                    log.info('V3 wizard interrupted by primary keyboard')
                if command == ADD_KEY:
                    outcome = await self.creator.start(event, console_url=self.console_url())
                    if outcome.kind == 'keyboard':
                        await self._send_with_keyboard(event, outcome.text)
                    else:
                        await self._ensure_keyboard_synced(event)
                        sent = await event.respond(outcome.text, buttons=outcome.buttons, parse_mode=None, link_preview=False)
                        self.creator.bind_message(getattr(sent, 'id', None))
                    return
                if command == TASKS_KEY:
                    await self._ensure_keyboard_synced(event)
                    text, buttons = self.task_list(0)
                elif command == RUNS_KEY:
                    await self._ensure_keyboard_synced(event)
                    text, buttons = self.recent_runs()
                elif command == CONSOLE_KEY:
                    await self._send_with_keyboard(event, self.console_reply())
                    return
                else:  # SETTINGS_KEY
                    await self._send_with_keyboard(event, '底部小键盘已同步为 V3 新版菜单。')
                    text, buttons = (
                        'Telegram Task Manager V3\n\n领取红包或参与抽奖时，可发送原消息链接或转发原消息。',
                        self.menu(),
                    )
                await event.respond(text, buttons=buttons, parse_mode=None, link_preview=False)
                return
            # P3: legacy slash/text commands, except when entering sign or reply content.
            if command in SLASH_MENU_COMMANDS and self.creator.raw_step() not in {'sign_content', 'reply_text'}:
                if self.creator.cancel():
                    log.info('V3 wizard interrupted by command')
                if command in {'/tasks', '/runs'}:
                    await self._ensure_keyboard_synced(event)
                    text, buttons = self.task_list(0) if command == '/tasks' else self.recent_runs()
                else:
                    await self._send_with_keyboard(event, '底部小键盘已同步为 V3 新版菜单。')
                    text, buttons = (
                        'Telegram Task Manager V3\n\n领取红包或参与抽奖时，可发送原消息链接或转发原消息。',
                        self.menu(),
                    )
                await event.respond(text, buttons=buttons, parse_mode=None, link_preview=False)
                return
            # P4: expired session still attached to non-exempt input.
            if self.creator.has_expired_session():
                self.creator.cancel()
                await self._send_with_keyboard(
                    event, '新建任务向导已过期，未创建任务；请点击「➕ 添加任务」重新开始。')
                return
            # P5: active wizard consumes input.
            if self.creator.session is not None:
                if await self.creator.handle_message(event, raw_text, forward):
                    return
            # P6: activity link preview.
            if forward is not None or re.match(r'^(?:https?://)?t\.me/', command, re.I):
                try:
                    await self.packet_message(event, forward, command)
                except (DomainError, GatewayRejected) as error:
                    await event.respond(error.message, buttons=self.menu(), parse_mode=None, link_preview=False)
                except Exception as error:
                    log.warning('V3 packet preview failed: %s', type(error).__name__)
                    await event.respond('暂时无法核对原消息，请稍后重试。', parse_mode=None, link_preview=False)
                return
            # P7: unknown text fallback.
            log.info('V3 bot unknown text from admin (length=%d)', len(command))
            await self._send_with_keyboard(
                event,
                '未识别的内容。请点击下方小键盘或发送 /start 打开菜单；领取红包或抽奖可发送 t.me 原消息链接。',
            )
        except Exception as error:
            log.warning('V3 management bot reply failed: %s', type(error).__name__)

    @tracked
    async def on_callback(self, event):
        if not self.authorized(event):
            log.info('V3 bot ignored unauthorized callback (private=%s)', bool(event.is_private))
            return
        data = event.data.decode('ascii', errors='replace')
        answered = False

        async def answer(*args, **kwargs):
            nonlocal answered
            answered = True
            await self._answer_callback(event, *args, **kwargs)

        try:
            if data.startswith('v3:new:'):
                outcome = await self.creator.handle_callback(event, data)
                await answer(*((outcome.alert,) if outcome.alert else ()))
                if outcome.kind == 'keyboard':
                    await self._ensure_keyboard_synced(event)
                    await event.edit(outcome.text, buttons=None, parse_mode=None, link_preview=False)
                    return
                if outcome.created_task is not None:
                    text, buttons = self.task_details(outcome.created_task)
                else:
                    text, buttons = outcome.text, outcome.buttons
                await event.edit(text, buttons=buttons, parse_mode=None, link_preview=False)
                return
            if data == 'v3:runs':
                text, buttons = self.recent_runs()
            elif match := re.fullmatch(r'v3:tasks:([0-9]{1,6})', data):
                text, buttons = self.task_list(int(match[1]))
            elif match := re.fullmatch(r'v3:task:([0-9a-f]{32})', data):
                text, buttons = self.task_details(self.runtime.store.get_task(match[1]))
            elif match := re.fullmatch(r'v3:(run|toggle):([0-9a-f]{32}):([1-9][0-9]{0,18})', data):
                text, buttons = self._prepare(event, *match.groups())
            elif match := re.fullmatch(r'v3:confirm:([A-Za-z0-9_-]{16})', data):
                text, buttons = await self._confirm(event, match[1])
            elif match := re.fullmatch(r'v3:packet-run:([0-9a-f]{32})', data):
                text, buttons = self.packet_result(self.runtime.store.get_run(match[1]))
            else:
                log.info('V3 bot legacy/unknown callback (v3=%s, length=%d)', data.startswith('v3:'), len(data))
                await answer('该按钮属于旧版菜单，请使用下方新版小键盘或发送 /start。', alert=True)
                await self._send_with_keyboard(
                    event, '旧版内联按钮已停用。请点击下方新版小键盘，或发送 /start 打开管理主菜单。')
                return
            await answer()
            await event.edit(text, buttons=buttons, parse_mode=None, link_preview=False)
        except (DomainError, GatewayRejected) as error:
            if not answered:
                await answer(error.message, alert=True)
        except Exception as error:
            if type(error).__name__ != 'MessageNotModifiedError':
                log.warning('V3 management bot callback failed: %s', type(error).__name__)
            if not answered:
                await answer('操作暂时失败，请稍后重试。', alert=True)

    @staticmethod
    async def _answer_callback(event, *args, **kwargs):
        try:
            await event.answer(*args, **kwargs)
        except Exception as error:
            log.warning('V3 callback answer failed: %s', type(error).__name__)
