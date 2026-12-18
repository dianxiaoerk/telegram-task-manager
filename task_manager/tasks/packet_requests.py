"""Preview and confirm one identifiable source message against a saved packet task."""
import asyncio
from dataclasses import dataclass, field

from ..accounts.binding import same_revision
from ..execution.events import event_key, matches
from ..models import DomainError
from ..packets.telegram import require_ordinary_activity
from ..transport import GatewayRejected


@dataclass(frozen=True)
class PacketPreview:
    task: dict
    source: str
    event: dict = field(repr=False)
    account_revision: int
    generation: int


def _eligible(task):
    if task['kind'] != 'monitor' or not task['enabled'] or not task['steps']:
        return False
    entry = task['steps'][-1]
    return (entry['type'] == 'click' and task['match']['buttons'] == [entry['text']]
            and all(step['type'] == 'wait' for step in task['steps'][:-1]))


async def _read(rt, task, source, message_id):
    account_id = task['account_id']
    gateway = rt.gateway
    account = rt.store.get_account(account_id)
    if not account['enabled'] or not gateway.is_connected(account_id):
        raise DomainError('account_offline', '任务账号离线，请先连接账号', 409)
    generation = gateway.generation(account_id)
    try:
        async with asyncio.timeout(8):
            sample = await gateway.read_message_sample(account_id, task['target'], source, message_id)
    except TimeoutError:
        raise DomainError('message_timeout', '读取 Telegram 原消息超时，请稍后重试', 504) from None
    require_ordinary_activity(sample['text'])
    event = dict(sample, target=task['target'], message_id=message_id, edited=False)
    if not matches(task, event) or sample['buttons'].count(task['steps'][-1]['text']) != 1:
        raise DomainError('packet_not_matched', '原消息不符合任务规则，或没有唯一的领取按钮', 422)
    if rt.store.get_task(task['id'])['revision'] != task['revision']:
        raise DomainError('revision_conflict', '任务已修改，请重新发送原消息', 409)
    if (not same_revision(rt.store.get_account(account_id), account)
            or gateway.generation(account_id) != generation or not gateway.is_connected(account_id)):
        raise DomainError('account_changed', '账号或连接已变化，请重新发送原消息', 409)
    return PacketPreview(task, source, event, account['revision'], generation)


async def preview_packet(rt, source, message_id):
    eligible = [task for task in rt.store.list_tasks() if _eligible(task)
                and (source.startswith('@') or task['target'] == source or task['target'].startswith('@'))]
    matching = []
    failure = None
    try:
        async with asyncio.timeout(12):
            for task in eligible:
                try:
                    matching.append(await _read(rt, task, source, message_id))
                except (DomainError, GatewayRejected) as error:
                    if error.code == 'message_rate_limited':
                        raise
                    if error.code not in {'message_chat_mismatch', 'packet_not_matched'}:
                        failure = failure or error
                if len(matching) > 1:
                    raise DomainError('ambiguous_packet', '有多个启用的领取任务符合，请先在工作台区分规则', 409)
    except TimeoutError:
        raise DomainError('message_timeout', '核对原消息超时，请稍后重试', 504) from None
    if matching:
        return matching[0]
    if failure:
        raise failure
    raise DomainError('packet_not_matched', '没有启用的领取或抽奖任务匹配这条原消息，请检查目标群、关键词和按钮文字', 422)


async def confirm_packet(rt, preview):
    task = rt.store.get_task(preview.task['id'])
    if not _eligible(task) or task['revision'] != preview.task['revision']:
        raise DomainError('revision_conflict', '领取任务已修改或停用，请重新发送原消息', 409)
    account = rt.store.get_account(task['account_id'])
    if (account['revision'] != preview.account_revision
            or rt.gateway.generation(account['id']) != preview.generation):
        raise DomainError('account_changed', '账号或连接已变化，请重新发送原消息', 409)
    key = event_key(task, preview.event)
    prior = rt.store.run_by_key(key)
    if prior:
        return prior
    current = await _read(rt, task, preview.source, preview.event['message_id'])
    if current.event != preview.event:
        raise DomainError('message_changed', '原消息已修改，请重新发送原消息并确认', 409)
    if current.account_revision != preview.account_revision or current.generation != preview.generation:
        raise DomainError('account_changed', '账号或连接已变化，请重新发送原消息', 409)
    return await rt.engine.enqueue(task['id'], task['revision'], key, 'event', current.event)
