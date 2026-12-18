"""One durable external action. Never retry a network mutation."""
import asyncio
from datetime import datetime, timedelta, timezone
import logging

from ..gateway import GatewayRejected, submission_guard
from ..models import DomainError

log = logging.getLogger(__name__)


class ActionStopped(Exception):
    def __init__(self, status, reason):
        super().__init__(reason)
        self.status = status
        self.reason = reason


class ActionExecutor:
    def __init__(self, store, gateway, concurrency):
        if type(concurrency) is not int or concurrency < 1:
            raise ValueError('concurrency must be positive')
        self.store = store
        self.gateway = gateway
        self._slots = asyncio.Semaphore(concurrency)

    async def submit(self, pending, index, step, last_sent, guard):
        async with self._slots:
            task = guard()
            event = pending.event or {}
            message_id = event.get('message_id')
            command = None
            if step['type'] == 'click' and message_id is None:
                if last_sent is None:
                    raise ActionStopped('failed', '点击缺少本次发送的关联来源，请先配置发送步骤')
                command = last_sent
                try:
                    message_id = await self.gateway.find_button_message(
                        task['account_id'], task['target'], step['text'], command)
                except Exception as error:
                    raise ActionStopped('failed', '未找到明确回复本次消息的唯一回调按钮，未点击旧消息') from error
                guard()
            action = self.store.begin_action(pending.id, index, step['type'])
            if not action.get('created', True):
                raise ActionStopped('unknown', '动作意图已存在，停止自动重放')
            try:
                with submission_guard(guard, task=task, event=event, reply_to_message_id=command):
                    if step['type'] == 'send':
                        result = await self.gateway.send(task['account_id'], task['target'], step['text'],
                                                         reply_to=message_id if task['kind'] == 'reply' else None)
                    else:
                        result = await self.gateway.click(task['account_id'], task['target'], step['text'],
                                                          message_id=message_id)
            except DomainError as error:
                self._stop(action, 'cancelled', error.message)
            except GatewayRejected as error:
                self._stop(action, 'failed', error.message)
            except (Exception, asyncio.CancelledError):
                self._stop(action, 'unknown', '请求结果不确定，请核对目标消息，不会自动重发')

        # Release the network slot during local commit retries, while retaining target order.
        completion = None
        try:
            message_id = result['message_id']
            retraction = None
            if task['kind'] == 'reply' and task['reply']['retract_after'] is not None:
                due = datetime.now(timezone.utc) + timedelta(seconds=task['reply']['retract_after'])
                retraction = dict(account_id=task['account_id'], target=task['target'],
                                  message_id=message_id, due_at=due.isoformat())
            completion = dict(message_id=message_id, retraction=retraction)
            cancelled = await self._commit_known_completion(action['id'], completion)
        except (Exception, asyncio.CancelledError) as error:
            self._best_effort_action(action['id'], completion)
            raise ActionStopped('unknown', '动作后的状态保存失败，请核对，不会自动重发') from error
        if cancelled:
            raise asyncio.CancelledError
        return message_id if step['type'] == 'send' else last_sent

    async def packet_action(self, run_id, index, kind, reason, operation, guard):
        """Give each packet RPC its own durable intent, including private actions."""
        async with self._slots:
            guard()
            action = self.store.begin_action(run_id, index, kind)
            if not action.get('created', True):
                raise ActionStopped('unknown', '已有领取动作记录，未重复提交')
            try:
                async with asyncio.timeout(15):
                    message_id, response = await operation()
            except asyncio.CancelledError:
                # The gateway converts cancellation inside a mutating RPC to
                # GatewayUncertain. Only preparation can be cancelled cleanly.
                self._stop(action, 'cancelled', '提交前已取消')
            except TimeoutError:
                self._stop(action, 'failed', '提交前复核超时，未执行该动作')
            except DomainError as error:
                self._stop(action, 'cancelled', error.message)
            except GatewayRejected as error:
                self._stop(action, 'failed', error.message)
            except Exception:
                self._stop(action, 'unknown', '机器人请求结果不确定，请核对后再操作')
        completion = {'message_id': message_id}
        try:
            cancelled = await self._commit_known_completion(action['id'], completion, reason)
        except (Exception, asyncio.CancelledError) as error:
            self._best_effort_action(action['id'], completion)
            raise ActionStopped('unknown', '机器人动作记录无法保存，请核对本次操作') from error
        if cancelled:
            raise asyncio.CancelledError
        guard()
        return response

    def _stop(self, action, status, reason):
        try:
            self.store.finish_action(action['id'], status, reason)
        except Exception as error:
            self._best_effort_action(action['id'])
            raise ActionStopped('unknown', '动作记录无法保存，请核对，不会自动重发') from error
        raise ActionStopped(status, reason)

    async def _commit_known_completion(self, action_id, completion, reason='动作接口已返回'):
        # Retry the local transaction, never the successful external action.
        async def commit():
            for delay in (0, .02, .1):
                if delay:
                    await asyncio.sleep(delay)
                try:
                    self.store.finish_action(action_id, 'submitted', reason, **completion)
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
