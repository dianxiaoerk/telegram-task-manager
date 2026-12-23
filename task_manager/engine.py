"""Durable orchestration. One ordered queue per account and conversation."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
import random
from zoneinfo import ZoneInfo

from .execution.actions import ActionExecutor, ActionStopped
from .execution.dispatch import RunQueue
from .execution.events import event_key, matches, refresh_pending
from .execution.retractions import retract_due
from .models import DomainError, task_activity
from .packets.mini_apps import MiniApps
from .packets.workflow import PacketFlows
from .store import TERMINAL
from .tasks.schedule import due_key, sign_key

log = logging.getLogger(__name__)


class Engine:
    def __init__(self, store, gateway, concurrency=4, retraction_timeout=20, *,
                 max_pending=256, timezone='Asia/Shanghai', ai=None):
        self.store = store
        self.gateway = gateway
        self._actions = ActionExecutor(store, gateway, concurrency)
        self.mini_apps = MiniApps(store, self._guard)
        self._packets = PacketFlows(self._actions, self.mini_apps, ai)
        self._queue = RunQueue(self._execute, self._cancel_pending, max_pending)
        self._accepting = False
        self._stopping = False
        self.retraction_timeout = retraction_timeout
        self.timezone = ZoneInfo(timezone)
        self.draining = lambda: False
        self._retracting = False

    @property
    def idle(self):
        return not self._queue.entries and not self._retracting

    async def start(self, *, paused=False):
        if self._accepting or self._stopping:
            return
        recovered = self.store.recover_runs()
        for run_id in recovered['queued']:
            self._queue.add(self.store.get_run(run_id))
        self._accepting = True
        if not paused:
            self.resume()

    def resume(self):
        if self._accepting:
            self._queue.resume()

    def stop_accepting(self):
        self._stopping = True
        self._accepting = False
        self._queue.paused = True

    async def enqueue(self, task_id, revision, key, trigger, event=None):
        if not self._accepting or self.draining():
            raise DomainError('stopping', '执行器正在停止，请稍后重试', 409)
        task = self.store.get_task(task_id)
        account_id = task['account_id']
        if not self.gateway.is_connected(account_id):
            raise DomainError('account_offline', '账号离线，请先连接账号', 409)
        if task['kind'] == 'sign' and task.get('schedule') and trigger == 'manual':
            key = sign_key(task, datetime.now(timezone.utc))
        run, created = self.store.reserve_run(task_id, revision, key, trigger, event, queue_full=self._queue.full)
        if created and run['status'] == 'queued':
            self._queue.add(run, self.gateway.generation(account_id))
        return run

    def _guard(self, pending):
        if not self._accepting:
            raise DomainError('stopping', '执行器正在停止，后续动作已取消', 409)
        run = self.store.get_run(pending.id)
        if run['status'] in TERMINAL:
            raise DomainError('run_stopped', '执行已结束或取消', 409)
        try:
            task = self.store.get_task(run['task_id'])
            account = self.store.get_account(run['account_id'])
        except DomainError as error:
            raise DomainError('configuration_changed', '任务或账号已删除', 409) from error
        if not task['enabled'] or task['revision'] != run['task_revision']:
            raise DomainError('configuration_changed', '任务已停用或修改，旧执行已取消', 409)
        if not account['enabled'] or account['revision'] != run['account_revision']:
            raise DomainError('account_changed', '账号设置已变更，旧执行已取消', 409)
        if not self.gateway.is_connected(account['id']) or self.gateway.generation(account['id']) != pending.generation:
            raise DomainError('account_offline', '账号连接已变化，旧执行已取消', 409)
        if pending.event and not matches(task, pending.event):
            raise DomainError('event_changed', '原消息已变更，不再符合触发条件', 409)
        return task

    async def _execute(self, pending):
        if pending.generation is None:
            pending.generation = self.gateway.generation(pending.target[0])
        run_id = pending.id

        def guard():
            return self._guard(pending)

        try:
            task = guard()
            self.store.set_run_status(run_id, 'running')
            steps = task['steps']
            if task['kind'] == 'reply':
                day = self._quota_day()
                if not self.store.reserve_quota(task['id'], task['account_id'], day, task['reply']['daily_limit'], run_id):
                    self.store.set_run_status(run_id, 'cancelled', '今日回复额度已用完')
                    return
                steps = [{'type': 'send', 'text': task['reply']['text']}]
            last_sent = None
            packet_flow = task_activity(task) or task['match'].get('button_mode') == 'contains'
            index = 0
            for step in steps:
                if step.get('delay_max_seconds', step.get('delay_seconds', 0)):
                    delay = {'seconds': step.get('delay_seconds', 0)}
                    if 'delay_max_seconds' in step:
                        delay['max_seconds'] = step['delay_max_seconds']
                    await self._wait(run_id, index, delay, activity=True)
                    guard()
                    index += 1
                if step['type'] == 'wait':
                    await self._wait(run_id, index, step)
                elif 'packet' in step or (step['type'] == 'click' and packet_flow):
                    reason = await self._packets.execute(pending, index, step, guard)
                    if reason is not None:
                        self.store.set_run_status(run_id, 'submitted', reason)
                    return
                else:
                    if 'choices' in step:
                        step = {'type': 'send', 'text': random.choice(step['choices'])}
                    last_sent = await self._actions.submit(pending, index, step, last_sent, guard)
                guard()
                index += 1
            self.store.set_run_status(run_id, 'submitted', '动作已提交，等待可关联回执')
        except ActionStopped as error:
            self._best_effort_status(run_id, error.status, error.reason)
        except asyncio.CancelledError:
            self._best_effort_status(run_id, 'cancelled', '执行已取消，已提交的动作保留在记录中')
        except DomainError as error:
            self._best_effort_status(run_id, 'cancelled', error.message)
        except Exception as error:
            log.error('Execution stopped: %s', type(error).__name__)
            self._best_effort_status(run_id, 'failed', '执行状态无法保存，已停止后续动作')

    async def _wait(self, run_id, index, step, *, activity=False):
        seconds = step['seconds']
        if 'max_seconds' in step:
            seconds = random.uniform(seconds, step['max_seconds'])
        description = ('领取前' if activity else '') + f'等待 {seconds:g} 秒'
        action = self.store.begin_action(run_id, index, 'wait', reason=description)
        if not action['created']:
            raise ActionStopped('unknown', '等待步骤已有记录，已停止重复执行')
        try:
            self.store.run_progress(run_id, f'第 {index + 1} 步，{description}')
            await asyncio.sleep(seconds)
        except asyncio.CancelledError:
            self.store.finish_action(action['id'], 'cancelled', description + '，已取消')
            raise
        self.store.finish_action(action['id'], 'succeeded', description)

    def _best_effort_status(self, run_id, status, reason):
        try:
            self.store.set_run_status(run_id, status, reason)
        except Exception as error:
            log.error('Could not preserve run state: %s', type(error).__name__)

    def _quota_day(self, now=None):
        now = now or datetime.now(timezone.utc)
        return now.astimezone(self.timezone).date().isoformat()

    def _cancel_pending(self, run_id):
        self._best_effort_status(run_id, 'cancelled', '执行已取消，未启动')

    async def cancel(self, run_id):
        run = self.store.get_run(run_id)
        if run['status'] in TERMINAL:
            return run
        self.mini_apps.cancel(run_id)
        await self._queue.cancel(run_id)
        run = self.store.get_run(run_id)
        if run['status'] not in TERMINAL:
            return self.store.set_run_status(run_id, 'cancelled', '执行已取消')
        return run

    async def invalidate(self, task_id=None, account_id=None):
        self.mini_apps.invalidate(task_id, account_id)
        for pending in list(self._queue.entries.values()):
            if pending.task_id == task_id or pending.target[0] == account_id:
                await self.cancel(pending.id)

    async def handle_event(self, account_id, event):
        if not self._accepting or self.draining():
            return []
        for pending, updated_event in refresh_pending(self._queue.entries.values(), account_id, event):
            pending.event = updated_event
            try:
                self.store.update_pending_event(pending.id, updated_event)
            except Exception as error:
                log.error('Could not preserve edited trigger: %s', type(error).__name__)
                await self.cancel(pending.id)
        runs = {}
        for task in self.store.list_tasks():
            if task['account_id'] != account_id or task['kind'] == 'sign' or not task['enabled']:
                continue
            if not matches(task, event):
                continue
            try:
                run = await self.enqueue(task['id'], task['revision'], event_key(task, event), 'event', event)
                runs[run['id']] = run
            except DomainError:
                continue
        return list(runs.values())

    async def tick(self, now=None):
        if not self._accepting or self.draining():
            return
        now = now or datetime.now(timezone.utc)
        for task in self.store.list_tasks():
            key = due_key(task, now)
            if key:
                try:
                    await self.enqueue(task['id'], task['revision'], key, 'schedule')
                except DomainError:
                    continue

    async def retract_due(self):
        if self.draining():
            return
        self._retracting = True
        try:
            await retract_due(self.store, self.gateway, self.retraction_timeout, lambda: self._accepting)
        finally:
            self._retracting = False

    async def close(self):
        self.stop_accepting()
        self.mini_apps.close()
        await self._queue.close()
