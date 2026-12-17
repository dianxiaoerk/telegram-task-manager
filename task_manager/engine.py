"""Durable execution. No Telegram or filesystem work occurs at import time."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .gateway import submission_guard
from .models import DomainError, match_message, utcnow

log = logging.getLogger(__name__)
TERMINAL = {'submitted', 'succeeded', 'failed', 'cancelled', 'unknown'}


class Engine:
    def __init__(self, store, gateway, concurrency=4, retraction_timeout=20):
        self.store = store
        self.gateway = gateway
        self._semaphore = asyncio.Semaphore(concurrency)
        self._targets: dict[tuple[str, str], asyncio.Lock] = {}
        self._jobs: dict[str, asyncio.Task] = {}
        self._generations: dict[str, int] = {}
        self._accepting = False
        self.retraction_timeout = retraction_timeout

    async def start(self):
        recovered = self.store.recover_runs()
        self._accepting = True
        for run_id in recovered.get('queued', []):
            self._launch(run_id)

    def _launch(self, run_id, generation=None):
        if run_id in self._jobs:
            return
        if generation is None:
            generation = self.gateway.generation(self.store.get_run(run_id)['account_id'])
        self._generations[run_id] = generation
        job = asyncio.create_task(self._execute(run_id), name=f'run:{run_id}')
        self._jobs[run_id] = job
        def finished(completed):
            self._jobs.pop(run_id, None)
            self._generations.pop(run_id, None)
        job.add_done_callback(finished)

    async def enqueue(self, task_id, revision, key, trigger, event=None):
        if not self._accepting:
            raise DomainError('stopping', '执行器正在停止，请稍后重试', 409)
        task = self.store.get_task(task_id)
        account = self.store.get_account(task['account_id'])
        if not self.gateway.is_connected(account['id']):
            raise DomainError('account_offline', '账号离线，请先连接账号', 409)
        if task['kind'] == 'sign' and task.get('schedule') and trigger == 'manual':
            tz = ZoneInfo(task['schedule']['timezone'])
            day = datetime.now(tz).date().isoformat()
            key = f'sign:{task_id}:{day}'
        run, created = self.store.reserve_run(task_id, revision, key, trigger, event)
        if created:
            self._launch(run['id'], self.gateway.generation(account['id']))
        return run

    def _guard(self, run_id, generation):
        run = self.store.get_run(run_id)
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
        if not self.gateway.is_connected(account['id']) or self.gateway.generation(account['id']) != generation:
            raise DomainError('account_offline', '账号连接已变化，旧执行已取消', 409)
        return task

    async def _execute(self, run_id):
        active_action = None
        known_completion = None
        sent = False
        try:
            run = self.store.get_run(run_id)
            generation = self._generations[run_id]
            self._guard(run_id, generation)
            target_key = (run['account_id'], run['target'].casefold())
            lock = self._targets.setdefault(target_key, asyncio.Lock())
            # Acquire the target first so jobs for one target do not occupy every slot.
            async with lock:
                async with self._semaphore:
                    task = self._guard(run_id, generation)
                    self.store.set_run_status(run_id, 'running')
                    event = run.get('event') or {}
                    last_own_message_id = None
                    steps = list(task['steps'])
                    if task['kind'] == 'reply':
                        zone = ZoneInfo((task.get('schedule') or {}).get('timezone', 'Asia/Shanghai'))
                        day = datetime.now(zone).date().isoformat()
                        if not self.store.reserve_quota(task['id'], task['account_id'], day, task['reply']['daily_limit'], run_id):
                            self.store.set_run_status(run_id, 'cancelled', '今日回复额度已用完')
                            return
                        steps = [{'type': 'send', 'text': task['reply']['text']}]
                    for index, step in enumerate(steps):
                        self._guard(run_id, generation)
                        if step['type'] == 'wait':
                            await asyncio.sleep(step['seconds'])
                            self._guard(run_id, generation)
                            continue
                        button_message_id = event.get('message_id')
                        if step['type'] == 'click' and button_message_id is None:
                            if last_own_message_id is None:
                                self.store.set_run_status(run_id, 'failed', '点击缺少本次发送的关联来源，请先配置发送步骤')
                                return
                            try:
                                button_message_id = await self.gateway.find_button_message(
                                    task['account_id'], task['target'], step['text'], last_own_message_id)
                            except asyncio.CancelledError:
                                raise
                            except Exception:
                                self.store.set_run_status(run_id, 'failed', '未找到明确回复本次消息的唯一回调按钮，未点击旧消息')
                                return
                            self._guard(run_id, generation)
                        # begin_action commits the intent; a failed commit prevents the RPC.
                        action = self.store.begin_action(run_id, index, step['type'])
                        if not action.get('created', True):
                            self.store.set_run_status(run_id, 'unknown', '动作意图已存在，停止自动重放')
                            return
                        active_action = action['id']
                        try:
                            # The gateway may perform internal network reads (target
                            # resolution and button refresh) before its mutating RPC.
                            # Keep the live configuration guard in that context so
                            # every post-read, pre-submit lease check observes the
                            # same run snapshot and client generation.
                            with submission_guard(lambda: self._guard(run_id, generation)):
                                if step['type'] == 'send':
                                    reply_to = event.get('message_id') if task['kind'] == 'reply' else None
                                    result = await self.gateway.send(task['account_id'], task['target'], step['text'], reply_to=reply_to)
                                else:
                                    result = await self.gateway.click(task['account_id'], task['target'], step['text'], message_id=button_message_id)
                        except asyncio.CancelledError:
                            raise
                        except Exception as error:
                            rejected = type(error).__name__ == 'GatewayRejected'
                            status = 'failed' if rejected else 'unknown'
                            reason = '目标无法提交该动作' if rejected else '请求结果不确定，请核对目标消息；不会自动重发'
                            self.store.finish_action(active_action, status, reason)
                            active_action = None
                            self.store.set_run_status(run_id, status, reason)
                            return
                        # Persist our own message id before advancing to another action.
                        message_id = result.get('message_id')
                        if step['type'] == 'send':
                            last_own_message_id = message_id
                        retraction = None
                        if task['kind'] == 'reply' and message_id and task['reply'].get('retract_after') is not None:
                            due = datetime.now(timezone.utc) + timedelta(seconds=task['reply']['retract_after'])
                            retraction = dict(account_id=task['account_id'], target=task['target'],
                                              message_id=message_id, due_at=due.isoformat())
                        known_completion = dict(message_id=message_id, retraction=retraction)
                        cancelled = await self._commit_known_completion(active_action, known_completion)
                        active_action = None
                        known_completion = None
                        sent = True
                        if cancelled:
                            raise asyncio.CancelledError
                        # A change while the RPC was in flight stops all following steps.
                        self._guard(run_id, generation)
                    self.store.set_run_status(run_id, 'submitted' if sent else 'succeeded',
                                              '动作已提交，等待可关联回执' if sent else '等待步骤完成')
        except asyncio.CancelledError:
            if active_action:
                self._best_effort_action(active_action, known_completion)
                self._best_effort_status(run_id, 'unknown', '取消时动作可能已提交，请核对；不会自动重发')
            else:
                self._best_effort_status(run_id, 'cancelled', '执行已取消；已提交的动作保留在记录中')
        except DomainError as error:
            self._best_effort_status(run_id, 'cancelled', error.message)
        except Exception as error:
            log.error('Execution stopped: %s', type(error).__name__)
            if active_action:
                self._best_effort_action(active_action, known_completion)
                self._best_effort_status(run_id, 'unknown', '动作后的状态保存失败，请核对；不会自动重发')
            else:
                self._best_effort_status(run_id, 'failed', '执行状态无法保存，已停止后续动作')
        finally:
            # Bounded by active jobs rather than by every target ever seen.
            for key, lock in list(self._targets.items()):
                if not lock.locked() and not getattr(lock, '_waiters', None):
                    self._targets.pop(key, None)

    async def _commit_known_completion(self, action_id, completion):
        # Retry the local transaction, never the successful external action.
        async def commit():
            for delay in (0, .02, .1):
                if delay:
                    await asyncio.sleep(delay)
                try:
                    self.store.finish_action(action_id, 'submitted', '动作接口已返回', **completion)
                    return
                except Exception:
                    if delay == .1:
                        raise
        job = asyncio.create_task(commit(), name=f'completion:{action_id}')
        cancelled = False
        while not job.done():
            try:
                await asyncio.shield(job)
            except asyncio.CancelledError:
                cancelled = True
        job.result()
        return cancelled

    def _best_effort_action(self, action_id, known_completion=None):
        try:
            if known_completion:
                self.store.finish_action(action_id, 'submitted', '动作接口已返回，停止后续步骤', **known_completion)
            else:
                self.store.finish_action(action_id, 'unknown', '网络结果或持久化结果不确定')
        except Exception as error:
            log.error('Could not preserve action state: %s', type(error).__name__)

    def _best_effort_status(self, run_id, status, reason):
        try:
            self.store.set_run_status(run_id, status, reason)
        except Exception as error:
            log.error('Could not preserve run state: %s', type(error).__name__)

    async def cancel(self, run_id):
        run = self.store.get_run(run_id)
        if run['status'] in TERMINAL:
            return run
        job = self._jobs.get(run_id)
        if job:
            job.cancel()
            await asyncio.gather(job, return_exceptions=True)
        run = self.store.get_run(run_id)
        if run['status'] not in TERMINAL:
            self.store.set_run_status(run_id, 'cancelled', '执行已取消')
        return self.store.get_run(run_id)

    async def invalidate(self, task_id=None, account_id=None):
        for run_id in list(self._jobs):
            run = self.store.get_run(run_id)
            if (task_id and run['task_id'] == task_id) or (account_id and run['account_id'] == account_id):
                await self.cancel(run_id)

    async def handle_event(self, account_id, event):
        runs = []
        for task in self.store.list_tasks():
            if task['account_id'] != account_id or task['kind'] == 'sign' or not task['enabled']:
                continue
            if task['target'].casefold() != str(event.get('target', '')).casefold():
                continue
            sender = event.get('sender')
            if (task.get('match', {}).get('sender') or '').startswith('@') and event.get('sender_username'):
                sender = '@' + event['sender_username'].lstrip('@')
            result = match_message(task, event.get('text', ''), event.get('buttons', []), sender)
            if not result['matched']:
                continue
            event_key = f"event:{task['kind']}:{account_id}:{task['target'].casefold()}:{event['message_id']}"
            try:
                runs.append(await self.enqueue(task['id'], task['revision'], event_key, 'event', event))
            except DomainError:
                continue
        return runs

    async def tick(self, now=None):
        now = now or datetime.now(timezone.utc)
        for task in self.store.list_tasks():
            schedule = task.get('schedule')
            if not task['enabled'] or task['kind'] != 'sign' or not schedule:
                continue
            local = now.astimezone(ZoneInfo(schedule['timezone']))
            if local.strftime('%H:%M') != schedule['time']:
                continue
            minute_start = local.replace(second=0, microsecond=0)
            updated = datetime.fromisoformat(task['updated_at'].replace('Z', '+00:00'))
            if updated > minute_start:
                continue
            key = f"sign:{task['id']}:{local.date().isoformat()}"
            try:
                await self.enqueue(task['id'], task['revision'], key, 'schedule')
            except DomainError:
                continue

    async def retract_due(self):
        for item in self.store.due_retractions(utcnow()):
            if not self.gateway.is_connected(item['account_id']):
                continue
            try:
                # Mark in flight durably; startup never blindly replays deleting.
                self.store.finish_retraction(item['id'], 'deleting', '')
                await asyncio.wait_for(self.gateway.delete(item['account_id'], item['target'], item['message_id']),
                                       timeout=self.retraction_timeout)
                self.store.finish_retraction(item['id'], 'done', '')
            except asyncio.CancelledError:
                self.store.finish_retraction(item['id'], 'unknown', '撤回时中断，请核对')
                raise
            except Exception as error:
                rejected = type(error).__name__ == 'GatewayRejected'
                self.store.finish_retraction(item['id'], 'failed' if rejected else 'unknown', '撤回未完成，请核对')

    async def close(self):
        self._accepting = False
        jobs = list(self._jobs.values())
        for job in jobs:
            job.cancel()
        if jobs:
            await asyncio.gather(*jobs, return_exceptions=True)
        self._jobs.clear()
        self._generations.clear()
