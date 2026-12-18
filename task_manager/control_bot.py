"""Private Telegram controls for the live workspace."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime
import logging
import re
import secrets
import time

from telethon import Button, TelegramClient, events

from .models import DomainError
from .tasks.configuration import update_task
from .transport import GatewayRejected

log = logging.getLogger(__name__)
PAGE_SIZE = 6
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


class ControlBot:
    def __init__(self, runtime):
        self.runtime = runtime
        self.settings = runtime.settings
        self.online = False
        self.confirmations: dict[str, Confirmation] = {}

    def authorized(self, event):
        owner = self.settings.control_bot_admin_id
        return event.is_private and event.sender_id == owner and event.chat_id == owner

    async def run(self):
        delay = 2
        while True:
            client = None
            try:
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
                delay = 2
                log.info('V3 management bot connected as @%s', identity.username or '')
                await client.run_until_disconnected()
            except Exception as error:
                log.warning('V3 management bot unavailable: %s', type(error).__name__)
            finally:
                self.online = False
                self.confirmations.clear()
                if client is not None:
                    try:
                        await asyncio.wait_for(client.disconnect(), 8)
                    except Exception as error:
                        log.warning('V3 management bot close failed: %s', type(error).__name__)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)

    @staticmethod
    def menu():
        return [[Button.inline('任务列表', b'v3:tasks:0'), Button.inline('最近运行', b'v3:runs')]]

    @staticmethod
    def title(task):
        return ' '.join(task['name'].split())

    def task_list(self, page):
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
        account = self.runtime.store.get_account(task['account_id'])
        kind = {'sign': '签到', 'monitor': '消息监听', 'reply': '自动回复'}[task['kind']]
        enabled = '已启用' if task['enabled'] else '已停用'
        account_state = '在线' if account['status'] == 'online' else '离线'
        schedule = task['schedule']
        if schedule:
            zone = '北京时间' if schedule['timezone'] == 'Asia/Shanghai' else schedule['timezone']
            plan = f"每天 {schedule['time']} · {zone}"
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

    def _prepare(self, event, action, task_id, revision):
        task = self._task_at_revision(task_id, int(revision))
        if action == 'run':
            self._check_sign(task)
            label = '执行签到并提交真实消息'
        else:
            label = '停用任务' if task['enabled'] else '启用任务'
        now = time.monotonic()
        self.confirmations = {key: value for key, value in self.confirmations.items() if value.expires > now}
        if len(self.confirmations) >= 32:
            raise DomainError('confirmation_limit', '确认操作过多，请稍后再试', 429)
        token = secrets.token_urlsafe(12)
        self.confirmations[token] = Confirmation(task_id, task['revision'], action, event.message_id, now + 120)
        return (
            f'确认{label}？\n\n{self.title(task)}\n目标 {task["target"]}',
            [[Button.inline('确认' + label, f'v3:confirm:{token}'),
              Button.inline('返回', f'v3:task:{task_id}')]],
        )

    async def _confirm(self, event, token):
        record = self.confirmations.get(token)
        if not record or record.message_id != event.message_id or record.expires <= time.monotonic():
            raise DomainError('confirmation_expired', '确认已失效，请返回任务列表', 409)
        del self.confirmations[token]
        task = self._task_at_revision(record.task_id, record.revision)
        rt = self.runtime
        if record.action == 'run':
            self._check_sign(task)
            run = await rt.engine.enqueue(task['id'], task['revision'], 'manual:bot:' + token, 'manual')
            return f"{self.title(task)}\n执行状态 · {STATUSES[run['status']]}\n可在最近运行查看记录。", self.menu()
        result = await update_task(rt, task['id'], task['revision'], {'enabled': not task['enabled']}, lambda: None)
        return self.task_details(result)

    async def on_message(self, event):
        if not self.authorized(event):
            return
        command = (event.raw_text or '').strip()
        if command in {'/start', '/settings', '设置', '⚙️'}:
            text, buttons = 'Telegram Task Manager V3', self.menu()
        elif command == '/tasks':
            text, buttons = self.task_list(0)
        elif command == '/runs':
            text, buttons = self.recent_runs()
        else:
            return
        try:
            await event.respond(text, buttons=buttons, parse_mode=None, link_preview=False)
        except Exception as error:
            log.warning('V3 management bot reply failed: %s', type(error).__name__)

    async def on_callback(self, event):
        if not self.authorized(event):
            return
        data = event.data.decode('ascii', errors='replace')
        try:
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
            else:
                await event.answer('请发送「设置」，打开新版菜单。', alert=True)
                return
            await event.edit(text, buttons=buttons, parse_mode=None, link_preview=False)
        except (DomainError, GatewayRejected) as error:
            await event.answer(error.message, alert=True)
        except Exception as error:
            if type(error).__name__ != 'MessageNotModifiedError':
                log.warning('V3 management bot callback failed: %s', type(error).__name__)
