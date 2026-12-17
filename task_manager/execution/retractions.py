"""Withdraw only messages whose send receipt was durably recorded."""
import asyncio

from ..gateway import GatewayRejected, submission_guard
from ..models import utcnow


async def retract_due(store, gateway, timeout, accepting):
    if not accepting():
        return
    for item in store.due_retractions(utcnow()):
        if not accepting():
            return
        account_id = item['account_id']
        if not gateway.is_connected(account_id) or not store.claim_retraction(item['id']):
            continue
        generation = gateway.generation(account_id)

        def guard():
            if (not accepting() or not store.get_account(account_id)['enabled']
                    or gateway.generation(account_id) != generation):
                raise GatewayRejected('账号已停用或连接已改变，暂缓撤回', code='retraction_paused')

        try:
            with submission_guard(guard):
                async with asyncio.timeout(timeout):
                    await gateway.delete(account_id, item['target'], item['message_id'])
            if asyncio.current_task().cancelling():
                raise asyncio.CancelledError
        except asyncio.CancelledError:
            store.finish_retraction(item['id'], 'unknown', '撤回时中断，请核对')
            raise
        except Exception as error:
            # A transport can turn cancellation of an in-flight RPC into an uncertain result.
            if asyncio.current_task().cancelling():
                store.finish_retraction(item['id'], 'unknown', '撤回时中断，请核对')
                raise asyncio.CancelledError from error
            if isinstance(error, GatewayRejected):
                status = 'pending' if error.code == 'retraction_paused' else 'failed'
                store.finish_retraction(item['id'], status, error.message)
            else:
                store.finish_retraction(item['id'], 'unknown', '撤回结果不确定，请核对，不会自动重试')
        else:
            store.finish_retraction(item['id'], 'done', '')
