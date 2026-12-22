"""Short-lived user confirmations. Launch URLs and payloads never enter SQLite."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import secrets
import time

from ..models import DomainError
from ..execution.dispatch import PendingRun
from ..transport import GatewayRejected
from ..transport.submission import submission_guard
from .telegram import Entry, PacketSession, web_origin


@dataclass
class Confirmation:
    pending: PendingRun
    session: PacketSession = field(repr=False)
    entry: Entry = field(repr=False)
    source: Entry = field(repr=False)
    details: dict
    timer: asyncio.TimerHandle
    expires: float
    opening: bool = False


class MiniApps:
    lifetime = 300

    def __init__(self, store, guard):
        self.store = store
        self.guard = guard
        self.requests: dict[str, Confirmation] = {}

    def offer(self, pending, session, entry, source):
        task = self.guard(pending)
        if len(self.requests) >= 128 or pending.id in self.requests:
            raise GatewayRejected('待打开的小程序过多，请先处理运行记录中的请求')
        expires = datetime.now(timezone.utc) + timedelta(seconds=self.lifetime)
        details = dict(run_id=pending.id, task_name=task['name'], bot=session.bot_id,
                       username=getattr(session.bot, 'username', '') or '',
                       origin=web_origin(entry.data), telegram=entry.kind == 'mini_app',
                       request_id=secrets.token_urlsafe(24), expires_at=expires.isoformat())
        self.store.run_progress(pending.id, '小程序等待确认，请在执行详情中核对入口后打开')
        timer = asyncio.get_running_loop().call_later(
            self.lifetime, self.cancel, pending.id, '小程序入口已过期，请到 Telegram 内核对活动')
        self.requests[pending.id] = Confirmation(pending, session, entry, source, details, timer,
                                                time.monotonic() + self.lifetime)

    def _require(self, item):
        pending = item.pending
        if self.requests.get(pending.id) is not item or item.expires <= time.monotonic():
            raise DomainError('app_expired', '小程序入口已失效，请在 Telegram 核对', 409)
        return self.guard(pending)

    def details(self, run_id):
        item = self.requests.get(run_id)
        if not item:
            return None
        try:
            self._require(item)
        except DomainError:
            self.cancel(run_id, '任务或账号状态变化，小程序入口已失效')
            return None
        return dict(item.details, opening=item.opening)

    def pending(self):
        return [value for run_id in list(self.requests)
                if (value := self.details(run_id)) and not value['opening']]

    def cancel(self, run_id, reason='已取消打开小程序'):
        item = self.requests.pop(run_id, None)
        if item:
            item.timer.cancel()
            if item.session.launch_sent:
                self.store.set_run_status(run_id, 'unknown', '打开请求被中断，请在 Telegram 核对')
            else:
                self.store.set_run_status(run_id, 'cancelled', reason)

    def invalidate(self, task_id=None, account_id=None):
        for run_id, item in list(self.requests.items()):
            if item.pending.task_id == task_id or item.pending.target[0] == account_id:
                self.cancel(run_id, '任务或账号状态变化，小程序入口已失效')

    def close(self):
        for run_id in list(self.requests):
            self.cancel(run_id, '服务已停止，小程序入口已失效')

    async def open(self, run_id, request_id, authorize):
        item = self.requests.get(run_id)
        if not item or item.opening or request_id != item.details['request_id']:
            raise DomainError('app_expired', '小程序入口已失效或已使用', 409)

        def check():
            authorize()
            return self._require(item)

        task = check()
        item.opening = True
        try:
            with submission_guard(check, task=task, event=item.pending.event):
                async with asyncio.timeout(15):
                    url = await item.session.open_app(item.entry, item.source, check)
                check()
            self.store.set_run_status(run_id, 'submitted', '已交给浏览器打开，请到小程序核对参与结果')
            return url
        except (DomainError, GatewayRejected):
            if item.session.launch_sent:
                self.store.set_run_status(run_id, 'unknown', '小程序请求已发出，未能确认结果')
            else:
                self.store.set_run_status(run_id, 'cancelled', '小程序入口校验未通过，请手动核对')
            raise
        except (Exception, asyncio.CancelledError) as error:
            if item.session.launch_sent:
                self.store.set_run_status(run_id, 'unknown', '小程序打开结果不确定，请手动核对')
            else:
                self.store.set_run_status(run_id, 'cancelled', '核对小程序入口时中断，未打开')
            if isinstance(error, asyncio.CancelledError):
                raise
            if not item.session.launch_sent:
                raise DomainError('app_unavailable', '未能核对小程序入口，请前往 Telegram 查看', 502) from None
            raise DomainError('app_unknown', '小程序打开结果不确定，请到 Telegram 核对', 502) from None
        finally:
            item.timer.cancel()
            self.requests.pop(run_id, None)
