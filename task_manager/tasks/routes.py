"""Task configuration, manual confirmation and message simulation routes."""
import asyncio
from datetime import datetime, timedelta, timezone
import secrets
import time
from zoneinfo import ZoneInfo

from aiohttp import web

from ..accounts.binding import same_revision
from ..http_support import RUNTIME, SESSION, body, exact, revision
from ..models import DomainError, TASK_FIELDS, match_message
from ..packets.arithmetic import choose_arithmetic_option, numeric_reply
from ..runs.views import run_view, run_views
from .configuration import create_task, update_task
from .message_links import parse_message_link
from .schedule import default_wave_index, task_waves, today_wave_keys
from .views import default_wave_for, task_view, task_views, wave_previews


async def tasks(request):
    rt = request.app[RUNTIME]
    if request.method == 'POST':
        task = await create_task(rt, await body(request), request.headers.getall('Idempotency-Key', []),
                                 lambda: rt.auth.require(request))
        return web.json_response(task_view(rt, task), status=201)
    return web.json_response({'items': task_views(rt)})


async def change_task(request):
    rt = request.app[RUNTIME]
    task_id = request.match_info['id']
    data = await body(request)
    rev = revision(data)
    if request.method == 'DELETE':
        exact(data, {'revision'})
        rt.store.delete_task(task_id, rev)
        await rt.engine.invalidate(task_id=task_id)
        return web.json_response({'ok': True})
    patch = {k: v for k, v in data.items() if k != 'revision'}
    exact(patch, TASK_FIELDS)
    result = await update_task(rt, task_id, rev, patch, lambda: rt.auth.require(request))
    return web.json_response(task_view(rt, result))


async def preview(request):
    rt = request.app[RUNTIME]
    data = await body(request)
    exact(data, {'revision'})
    task = rt.store.get_task(request.match_info['id'])
    if revision(data) != task['revision']:
        raise DomainError('revision_conflict', '任务已更新，请刷新后重新确认', 409)
    if task['kind'] != 'sign':
        raise DomainError('event_required', '监听和回复任务由匹配消息触发，可先使用匹配试算', 409)
    if not task['enabled']:
        raise DomainError('task_disabled', '请先启用任务，再确认执行', 409)
    account = rt.store.get_account(task['account_id'])
    if not account['enabled'] or not rt.gateway.is_connected(task['account_id']):
        raise DomainError('account_offline', '账号离线，请先连接', 409)
    now = time.monotonic()
    for token, record in list(rt.previews.items()):
        if record['expires'] <= now:
            rt.previews.pop(token, None)
    if len(rt.previews) >= 1024:
        raise DomainError('confirmation_limit', '待确认操作过多，请稍后重试', 429)
    token = secrets.token_urlsafe(32)
    rt.previews[token] = dict(owner=request[SESSION]['id'], task_id=task['id'], revision=task['revision'],
                              account_id=account['id'], account_revision=account['revision'],
                              generation=rt.gateway.generation(account['id']), expires=now + 300, run_id=None,
                              wave_index=None)
    warnings = ['执行将使用已保存的动作配置。']
    if rt.settings.mode == 'demo':
        warnings = ['演示环境：只调用虚拟客户端，不发送真实 Telegram 消息。']
    extra = {}
    waves = task_waves(task) if task.get('schedule') else []
    if len(waves) > 1:
        now_utc = datetime.now(timezone.utc)
        day = now_utc.astimezone(ZoneInfo(task['schedule']['timezone'])).date()
        reserved = rt.store.reserved_sign_keys(today_wave_keys(task, now_utc))
        extra = {
            'waves': wave_previews(task, reserved, day),
            'default_wave_index': default_wave_index(task, reserved, now_utc),
        }
        warnings.append('多时段任务按所选时段单独执行；所选时段当日与定时共用一次预留，其余时段不受影响。手动执行将跳过该时段的定时随机延迟。')
    elif task.get('schedule'):
        warnings.append('有每日计划的任务，当天手动与定时共用一次执行预留，不会重复发送。')
    expires = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
    return web.json_response(dict(token=token, expires_at=expires, task=task_view(rt, task), warnings=warnings, **extra))


def _requested_wave(data, task):
    waves = task_waves(task) if task.get('schedule') else []
    value = data.get('wave_index')
    if value is None:
        if len(waves) > 1:
            return None
        return 0 if waves else None
    if type(value) is not int or value < 0 or (waves and value >= len(waves)) or (not waves and value != 0):
        raise DomainError('invalid_wave', '指定的执行时段不在当前任务配置中', 422,
                          {'wave_index': '执行时段超出范围'})
    return value


async def run_task(request):
    rt = request.app[RUNTIME]
    data = await body(request)
    exact(data, {'revision', 'token', 'wave_index'})
    token = data.get('token')
    if not isinstance(token, str):
        raise DomainError('confirmation_required', '请先预览并确认执行', 422)
    record = rt.previews.get(token)
    if not record or record['owner'] != request[SESSION]['id'] or record['expires'] <= time.monotonic():
        raise DomainError('confirmation_expired', '确认已失效，请重新预览', 409)
    if record['task_id'] != request.match_info['id'] or revision(data) != record['revision']:
        raise DomainError('confirmation_mismatch', '确认不属于当前任务版本', 409)
    if record['run_id']:
        requested = data.get('wave_index')
        if requested is not None:
            bound = record.get('wave_index')
            same_wave = type(requested) is int and (requested == bound or (bound is None and requested == 0))
            if not same_wave:
                raise DomainError('confirmation_mismatch', '确认的执行时段与首次提交不一致，请重新预览', 409)
        run = rt.store.get_run(record['run_id'])
        view, = run_views(rt.store, [run])
        return web.json_response({'run': view})
    task = rt.store.get_task(record['task_id'])
    if task['revision'] != record['revision']:
        raise DomainError('revision_conflict', '任务已更新，请刷新后重新确认', 409)
    requested_wave = _requested_wave(data, task)
    if requested_wave is None and task.get('schedule'):
        requested_wave = default_wave_for(rt, task)
    account = rt.store.get_account(record['account_id'])
    if (account['revision'] != record['account_revision'] or not account['enabled']
            or rt.gateway.generation(account['id']) != record['generation']):
        raise DomainError('confirmation_expired', '账号设置或连接已变化，请重新预览', 409)
    run = await rt.engine.enqueue(record['task_id'], record['revision'], 'manual:' + token, 'manual',
                                  wave_index=requested_wave)
    record['wave_index'] = requested_wave
    record['run_id'] = run['id']
    view, = run_views(rt.store, [run])
    return web.json_response({'run': view})


def event_body(data):
    text, buttons = data.get('text', ''), data.get('buttons', [])
    if not isinstance(text, str) or len(text) > 4096 or not isinstance(buttons, list) or len(buttons) > 30:
        raise DomainError('invalid_message', '消息正文或按钮列表无效', 422)
    if any(not isinstance(b, str) or len(b) > 120 for b in buttons):
        raise DomainError('invalid_buttons', '按钮文字最多 120 字', 422)
    sender = data.get('sender')
    if sender is not None and (not isinstance(sender, str) or len(sender) > 80):
        raise DomainError('invalid_sender', '发送者标识无效', 422)
    return text, buttons, sender


async def simulate_quiz(request):
    data = await body(request)
    exact(data, {'text', 'buttons'})
    text, buttons, _ = event_body(data)
    selected = choose_arithmetic_option(text, buttons)
    return web.json_response({'selected_button': selected, 'reply_text': None if buttons else numeric_reply(text)})


async def simulate_draft(request):
    """Check an unsaved rule with the same matcher as a saved task."""
    data = await body(request)
    exact(data, {'match', 'text', 'buttons', 'sender'})
    return web.json_response(match_message({'match': data.get('match')}, *event_body(data)))


async def simulate(request):
    rt = request.app[RUNTIME]
    data = await body(request)
    exact(data, {'text', 'buttons', 'sender'})
    task = rt.store.get_task(request.match_info['id'])
    return web.json_response(match_message(task, *event_body(data)))


async def message_sample(request):
    rt = request.app[RUNTIME]
    if rt.settings.mode != 'live':
        raise DomainError('demo_unavailable', '演示环境请手动填写消息正文和按钮', 404)
    data = await body(request)
    exact(data, {'link'})
    source, message_id = parse_message_link(data.get('link'))
    task = rt.store.get_task(request.match_info['id'])
    account = rt.store.get_account(task['account_id'])
    gateway = rt.gateway
    account_id = account['id']
    if not account['enabled'] or not gateway.is_connected(account_id):
        raise DomainError('account_offline', '请先连接任务使用的 Telegram 账号', 409)
    generation = gateway.generation(account_id)
    try:
        async with asyncio.timeout(8):
            sample = await gateway.read_message_sample(account_id, task['target'], source, message_id)
    except TimeoutError:
        raise DomainError('message_timeout', '读取原消息超时，请稍后重试', 504) from None
    rt.auth.require(request)
    if rt.store.get_task(task['id'])['revision'] != task['revision']:
        raise DomainError('revision_conflict', '任务已更新，请刷新后重新读取消息', 409)
    if (not same_revision(rt.store.get_account(account_id), account)
            or generation != gateway.generation(account_id) or not gateway.is_connected(account_id)):
        raise DomainError('account_changed', '账号或连接已变化，请重新读取消息', 409)
    sender = sample['sender']
    username = sample['sender_username']
    if (task['match']['sender'] or '').startswith('@') and username:
        sender = '@' + username.lstrip('@')
    text, buttons, sender = event_body(dict(text=sample['text'], buttons=sample['buttons'], sender=sender))
    return web.json_response(dict(text=text, buttons=buttons, sender=sender))


async def demo_event(request):
    rt = request.app[RUNTIME]
    if rt.settings.mode != 'demo':
        raise DomainError('demo_unavailable', '正式环境不可发送模拟事件', 404)
    data = await body(request)
    exact(data, {'task_id', 'text', 'buttons', 'sender', 'message_id', 'quiz', 'entry'})
    fixture = {}
    if 'entry' in data:
        if data['entry'] not in ('start', 'callback_start', 'callback_dm', 'callback_direct', 'callback_silent'):
            raise DomainError('invalid_entry', '模拟私聊入口无效', 422)
        fixture['demo_entry'] = data['entry']
    if 'quiz' in data:
        quiz = data['quiz']
        if not isinstance(quiz, dict):
            raise DomainError('invalid_quiz', '模拟验证题格式无效', 422)
        exact(quiz, {'text', 'buttons'})
        prompt, labels, _ = event_body(quiz)
        if not prompt.strip() or len(prompt) > 256:
            raise DomainError('invalid_quiz', '请填写 1–256 字的模拟验证题', 422)
        fixture['demo_quiz'] = dict(text=prompt, buttons=labels)
    task = rt.store.get_task(data.get('task_id'))
    text, buttons, sender = event_body(data)
    message_id = data.get('message_id', secrets.randbelow(2 ** 30) + 1)
    if type(message_id) is not int or message_id <= 0:
        raise DomainError('invalid_message_id', '消息标识应为正整数', 422)
    result = match_message(task, text, buttons, sender)
    runs = await rt.engine.handle_event(task['account_id'], dict(target=task['target'], message_id=message_id,
                          text=text, buttons=buttons, sender=sender, edited=False, **fixture))
    selected = next((run for run in runs if run['task_id'] == task['id']), None)
    return web.json_response({'matched': result['matched'],
                              'run': run_view(selected, current_task_name=task['name']) if selected else None})


routes = [
    web.get('/api/tasks', tasks), web.post('/api/tasks', tasks),
    web.post('/api/tasks/simulate', simulate_draft),
    web.post('/api/tasks/simulate-quiz', simulate_quiz),
    web.patch('/api/tasks/{id}', change_task), web.delete('/api/tasks/{id}', change_task),
    web.post('/api/tasks/{id}/preview', preview), web.post('/api/tasks/{id}/run', run_task),
    web.post('/api/tasks/{id}/simulate', simulate), web.post('/api/tasks/{id}/message-sample', message_sample),
    web.post('/api/demo/events', demo_event),
]
