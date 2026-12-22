"""Normalize drafts before target resolution and persist each creation once."""
import hashlib
import json
import re

from ..models import DomainError, TASK_FIELDS, validate_task
from ..transport import GatewayRejected


def creation_request(keys: list[str], draft: dict) -> tuple[str, str] | None:
    if not keys:
        return None
    if len(keys) != 1 or not re.fullmatch(r'[A-Za-z0-9_-]{8,128}', keys[0]):
        raise DomainError('invalid_idempotency_key', '创建请求标识无效，请重新预览', 422)
    encoded = json.dumps(draft, sort_keys=True, separators=(',', ':')).encode()
    return keys[0], hashlib.sha256(encoded).hexdigest()


def needs_bot(draft):
    return draft['kind'] == 'sign' and any(step['type'] == 'click' for step in draft['steps'])


async def resolve_fields(rt, draft, fields):
    """Resolve against one connection, including the optional sender filter."""
    require_bot = needs_bot(draft)
    if require_bot and draft['target'].startswith('-'):
        message = '群组签到请使用发送消息。签到后点击按钮仅支持与机器人私聊。'
        raise DomainError('invalid_sign_target', message, 422, {'target': message})
    packet = draft['steps'][-1].get('packet') if draft['steps'] else None
    if packet:
        ai = packet.get('ai', 'off')
        if ai != 'off' and (rt.ai is None or (ai == 'vision' and not rt.ai.vision)):
            message = '当前 AI 答题服务不可用，请检查工作空间设置或选择本地算术。'
            raise DomainError('ai_unavailable', message, 422,
                              {f"steps.{len(draft['steps']) - 1}.packet.ai": message})
    if rt.settings.mode != 'live':
        return
    gateway = rt.gateway
    account_id = draft['account_id']
    generation = gateway.generation(account_id)
    target_changed = bool(fields.keys() & {'target', 'account_id'})
    if require_bot:
        fields['target'] = await gateway.resolve_target(account_id, draft['target'], require_bot=True)
    elif target_changed:
        fields['target'] = await gateway.resolve_target(account_id, draft['target'])
    if (target_changed or 'match' in fields) and draft['match']['sender']:
        sender = await gateway.resolve_target(account_id, draft['match']['sender'])
        fields['match'] = {**draft['match'], 'sender': sender}
    if packet:
        # Bind the bot to a stable Telegram user ID. Never follow a replacement
        # account that acquired the same public username after configuration.
        try:
            packet['bot'] = await gateway.resolve_target(account_id, packet['bot'], require_bot=True)
        except GatewayRejected as error:
            message = '无法核实领取机器人，请检查机器人的 @用户名或 ID，确认账号可访问。'
            raise DomainError('invalid_packet_bot', message, 422,
                              {f"steps.{len(draft['steps']) - 1}.packet.bot": message}) from error
        if packet['bot'] == fields.get('target', draft['target']):
            message = '请选择发红包的群组，把领取机器人单独填入设置。'
            raise DomainError('invalid_packet_target', message, 422, {'target': message})
        fields['steps'] = draft['steps']
    if gateway.generation(account_id) != generation:
        raise DomainError('account_changed', '解析目标时账号连接已变化，请重新预览', 409)


async def create_task(rt, data, keys, verify_owner):
    draft = validate_task(data)
    request = creation_request(keys, draft)
    if request:
        # A lost response is recoverable even when the account subsequently went offline.
        existing = rt.store.created_task(request)
        if existing:
            return existing
    await resolve_fields(rt, draft, draft)
    verify_owner()
    # Store checks again inside the write transaction, after any concurrent requests.
    return rt.store.create_task(draft, request=request)


async def update_task(rt, task_id, revision, patch, verify_owner):
    if patch.keys() & {'target', 'account_id', 'match', 'kind', 'steps'} or patch.get('enabled') is True:
        current = rt.store.get_task(task_id)
        if current['revision'] != revision:
            raise DomainError('revision_conflict', '任务已更新，请刷新后再保存', 409)
        draft = validate_task({**{k: current[k] for k in TASK_FIELDS}, **patch})
        await resolve_fields(rt, draft, patch)
        verify_owner()
    result = rt.store.update_task(task_id, revision, patch)
    if result['revision'] != revision:
        await rt.engine.invalidate(task_id=task_id)
    return result
