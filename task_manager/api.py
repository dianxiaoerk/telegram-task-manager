"""HTTP is an adapter: all state changes pass through the store and engine."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import logging
import secrets
import time
from zoneinfo import ZoneInfo

from aiohttp import web

from .auth import COOKIE, Auth
from .gateway import GatewayRejected
from .models import DomainError, VERSION, TASK_FIELDS, match_message, validate_task
from .runtime import Runtime

log = logging.getLogger(__name__)
RUNTIME = web.AppKey('runtime', Runtime)
SESSION = web.RequestKey('session', dict)
SAFE_ACCOUNT = {'id', 'name', 'username', 'enabled', 'status', 'revision', 'created_at', 'updated_at', 'mode'}
SAFE_RUN = {'id', 'task_id', 'task_name', 'account_id', 'account_name', 'target', 'kind', 'trigger', 'status',
            'reason', 'created_at', 'started_at', 'finished_at', 'task_revision'}
SAFE_ACTION = {'id', 'run_id', 'step_index', 'type', 'status', 'created_at', 'finished_at', 'message_id', 'reason'}
_LATEST_RUN_UNSET = object()


def clean(data, allowed):
    return {key: value for key, value in data.items() if key in allowed}


def strict_json(text):
    def reject(value):
        raise ValueError('non-finite number')
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('duplicate field')
            result[key] = value
        return result
    return json.loads(text, parse_constant=reject, object_pairs_hook=unique)


async def body(request):
    if request.content_type != 'application/json':
        raise DomainError('json_required', '请提交 JSON 格式', 415)
    try:
        data = await request.json(loads=strict_json)
    except (ValueError, UnicodeDecodeError, RecursionError) as error:
        raise DomainError('invalid_json', '请求内容不是有效 JSON', 422) from error
    if not isinstance(data, dict):
        raise DomainError('object_required', '请求内容应为对象', 422)
    if SESSION in request and not request.app[RUNTIME].auth.is_active(request[SESSION]['id']):
        raise DomainError('unauthenticated', '登录已失效，请重新登录', 401)
    return data


def revision(data):
    value = data.get('revision')
    if type(value) is not int or value < 1:
        raise DomainError('revision_required', '缺少有效版本，请刷新后重试', 422)
    return value


def exact(data, allowed):
    if set(data) - set(allowed):
        raise DomainError('unknown_field', '请求包含不支持的字段', 422)


def session_payload(runtime, session):
    result = dict(authenticated=session is not None, mode=runtime.settings.mode, version=VERSION)
    if session:
        result.update(csrf_token=session['csrf_token'], user={'username': session['username']})
    return result


@web.middleware
async def boundaries(request, handler):
    try:
        rt = request.app[RUNTIME]
        path = request.path
        if path.startswith('/api/'):
            if request.method not in ('GET', 'HEAD', 'OPTIONS'):
                rt.auth.check_origin(request)
            public = path in ('/api/health', '/api/session', '/api/auth/login', '/api/auth/demo')
            if not public:
                session = rt.auth.require(request)
                request[SESSION] = session
                if request.method not in ('GET', 'HEAD', 'OPTIONS'):
                    rt.auth.csrf(request, session)
            response = await handler(request)
            response.headers['Cache-Control'] = 'no-store'
        else:
            response = await handler(request)
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers['Content-Security-Policy'] = "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'"
        return response
    except (DomainError, GatewayRejected) as error:
        details = dict(code=error.code, message=error.message)
        if error.fields:
            details['fields'] = error.fields
        return web.json_response({'error': details}, status=error.status, headers={'Cache-Control': 'no-store'})
    except web.HTTPException as error:
        return web.json_response({'error': {'code': 'http_error', 'message': '请求的资源不存在' if error.status == 404 else error.reason}}, status=error.status)
    except asyncio.CancelledError:
        raise
    except Exception as error:
        log.error('HTTP request failed: %s', type(error).__name__)
        return web.json_response({'error': {'code': 'internal_error', 'message': '服务暂时无法完成操作，请刷新后核对状态'}}, status=500, headers={'Cache-Control': 'no-store'})


def task_view(rt, task, latest_run=_LATEST_RUN_UNSET):
    task = dict(task)
    if latest_run is _LATEST_RUN_UNSET:
        runs = rt.store.list_runs(task_id=task['id'], limit=1)
        latest_run = runs[0] if runs else None
    task['last_run'] = clean(latest_run, SAFE_RUN) if latest_run else None
    task['next_run_at'] = None
    schedule = task.get('schedule')
    if schedule and task['enabled']:
        zone = ZoneInfo(schedule['timezone'])
        now = datetime.now(zone)
        hour, minute = map(int, schedule['time'].split(':'))
        future = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if future <= now:
            future += timedelta(days=1)
        task['next_run_at'] = future.astimezone(timezone.utc).isoformat()
    return task


async def session(request):
    rt = request.app[RUNTIME]
    return web.json_response(session_payload(rt, rt.auth.get(request)))


async def login(request):
    rt = request.app[RUNTIME]
    data = await body(request)
    exact(data, {'username', 'password'})
    username, password = data.get('username'), data.get('password')
    if not isinstance(username, str) or not isinstance(password, str) or len(username) > 80 or len(password) > 1024:
        raise DomainError('credentials_required', '请填写用户名和密码', 422)
    record = await asyncio.to_thread(rt.auth.login, username, password, request.remote or 'unknown')
    return logged_in(rt, record)


def logged_in(rt, record):
    response = web.json_response(session_payload(rt, record))
    response.set_cookie(COOKIE, record['id'], httponly=True, samesite='Strict',
                        secure=rt.settings.secure_cookie, max_age=12 * 3600, path='/')
    return response


async def demo_login(request):
    rt = request.app[RUNTIME]
    if rt.settings.mode != 'demo':
        raise DomainError('demo_unavailable', '正式环境不可使用演示登录', 404)
    old = rt.auth.get(request)
    return logged_in(rt, old or rt.auth.create_session())


async def logout(request):
    rt = request.app[RUNTIME]
    owner = request[SESSION]['id']
    # Revoke synchronously before the first await; cleanup may be slow.
    rt.auth.remove(owner)
    for token, record in list(rt.previews.items()):
        if record['owner'] == owner:
            rt.previews.pop(token, None)
    if hasattr(rt.qr, 'cancel_owner'):
        await rt.qr.cancel_owner(owner)
    response = web.json_response({'ok': True})
    response.del_cookie(COOKIE, path='/')
    return response


async def health(request):
    rt = request.app[RUNTIME]
    return web.json_response(dict(status='ok', version=VERSION, mode=rt.settings.mode))


async def overview(request):
    rt = request.app[RUNTIME]
    start = datetime.now(ZoneInfo(rt.settings.timezone)).replace(hour=0, minute=0, second=0, microsecond=0)
    task_items = rt.store.list_tasks()
    latest_runs = rt.store.latest_runs_by_task()
    tasks = [task_view(rt, task, latest_runs.get(task['id'])) for task in task_items]
    upcoming = sorted((task for task in tasks if task['next_run_at']), key=lambda task: task['next_run_at'])[:6]
    return web.json_response(dict(stats=rt.store.stats(start.astimezone(timezone.utc).isoformat()),
                                  recent_runs=[clean(run, SAFE_RUN) for run in rt.store.list_runs(limit=8)],
                                  upcoming=upcoming, mode=rt.settings.mode))


async def accounts(request):
    rt = request.app[RUNTIME]
    return web.json_response({'items': [clean(a, SAFE_ACCOUNT) for a in rt.store.list_accounts()]})


async def demo_account(request):
    rt = request.app[RUNTIME]
    if rt.settings.mode != 'demo':
        raise DomainError('demo_unavailable', '正式环境不可创建虚拟账号', 404)
    data = await body(request)
    exact(data, {'name'})
    name = data.get('name', '')
    if not isinstance(name, str) or not name.strip() or len(name) > 80:
        raise DomainError('name_required', '请输入 1–80 字的账号名称', 422)
    account = rt.store.create_account(name.strip(), 'demo_' + secrets.token_hex(3))
    await rt.sync_account(account['id'])
    return web.json_response(clean(rt.store.get_account(account['id']), SAFE_ACCOUNT), status=201)


async def change_account(request):
    rt = request.app[RUNTIME]
    data = await body(request)
    rev = revision(data)
    account_id = request.match_info['id']
    if request.method == 'DELETE':
        exact(data, {'revision'})
        rt.store.delete_account(account_id, rev)
        await rt.gateway.disconnect(account_id)
        return web.json_response({'ok': True})
    exact(data, {'revision', 'name', 'enabled'})
    updated = rt.store.update_account(account_id, rev, {k: v for k, v in data.items() if k != 'revision'})
    await rt.engine.invalidate(account_id=account_id)
    if not updated['enabled']:
        await rt.gateway.disconnect(account_id)
    await rt.sync_account(account_id)
    return web.json_response(clean(rt.store.get_account(account_id), SAFE_ACCOUNT))


async def qr_create(request):
    rt = request.app[RUNTIME]
    return web.json_response(await rt.qr.create(request[SESSION]['id']), status=201)


async def qr_change(request):
    rt = request.app[RUNTIME]
    owner, challenge_id = request[SESSION]['id'], request.match_info['id']
    if request.method == 'DELETE':
        await rt.qr.cancel(owner, challenge_id)
        return web.json_response({'ok': True})
    if request.method == 'POST':
        data = await body(request)
        exact(data, {'password'})
        password = data.get('password')
        if not isinstance(password, str) or not password or len(password) > 1024:
            raise DomainError('password_required', '请输入两步验证密码', 422)
        result = await rt.qr.password(owner, challenge_id, password)
    else:
        result = await rt.qr.get(owner, challenge_id)
    return web.json_response(result)


async def tasks(request):
    rt = request.app[RUNTIME]
    if request.method == 'POST':
        payload = validate_task(await body(request))
        if rt.settings.mode == 'live':
            payload['target'] = await rt.gateway.resolve_target(payload['account_id'], payload['target'])
            if payload['match']['sender']:
                payload['match']['sender'] = await rt.gateway.resolve_target(payload['account_id'], payload['match']['sender'])
            rt.auth.require(request)
        return web.json_response(task_view(rt, rt.store.create_task(payload)), status=201)
    task_items = rt.store.list_tasks()
    latest_runs = rt.store.latest_runs_by_task()
    return web.json_response({'items': [task_view(rt, task, latest_runs.get(task['id'])) for task in task_items]})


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
    if rt.settings.mode == 'live' and any(key in patch for key in ('target', 'account_id', 'match')):
        current = rt.store.get_task(task_id)
        if current['revision'] != rev:
            raise DomainError('revision_conflict', '任务已更新，请刷新后再保存', 409)
        draft = validate_task({**{k: v for k, v in current.items() if k in TASK_FIELDS}, **patch})
        if 'target' in patch or 'account_id' in patch:
            patch['target'] = await rt.gateway.resolve_target(draft['account_id'], draft['target'])
        if draft['match']['sender']:
            sender = await rt.gateway.resolve_target(draft['account_id'], draft['match']['sender'])
            patch['match'] = {**draft['match'], 'sender': sender}
        rt.auth.require(request)
    result = rt.store.update_task(task_id, rev, patch)
    await rt.engine.invalidate(task_id=task_id)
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
    if not rt.gateway.is_connected(task['account_id']):
        raise DomainError('account_offline', '账号离线，请先连接', 409)
    now = time.monotonic()
    for token, record in list(rt.previews.items()):
        if record['expires'] <= now:
            rt.previews.pop(token, None)
    if len(rt.previews) >= 1024:
        raise DomainError('confirmation_limit', '待确认操作过多，请稍后重试', 429)
    token = secrets.token_urlsafe(32)
    rt.previews[token] = dict(owner=request[SESSION]['id'], task_id=task['id'], revision=task['revision'],
                              expires=now + 300, run_id=None)
    warnings = ['执行将使用已保存的动作配置。']
    if rt.settings.mode == 'demo':
        warnings = ['演示环境：只调用虚拟客户端，不发送真实 Telegram 消息。']
    if task.get('schedule'):
        warnings.append('有每日计划的任务，当天手动与定时共用一次执行预留，不会重复发送。')
    expires = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
    return web.json_response(dict(token=token, expires_at=expires, task=task_view(rt, task), warnings=warnings))


async def run_task(request):
    rt = request.app[RUNTIME]
    data = await body(request)
    exact(data, {'revision', 'token'})
    token = data.get('token')
    if not isinstance(token, str):
        raise DomainError('confirmation_required', '请先预览并确认执行', 422)
    record = rt.previews.get(token)
    if not record or record['owner'] != request[SESSION]['id'] or record['expires'] <= time.monotonic():
        raise DomainError('confirmation_expired', '确认已失效，请重新预览', 409)
    if record['task_id'] != request.match_info['id'] or revision(data) != record['revision']:
        raise DomainError('confirmation_mismatch', '确认不属于当前任务版本', 409)
    if record['run_id']:
        run = rt.store.get_run(record['run_id'])
    else:
        run = await rt.engine.enqueue(record['task_id'], record['revision'], 'manual:' + token, 'manual')
        record['run_id'] = run['id']
    return web.json_response({'run': clean(run, SAFE_RUN)})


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


async def simulate(request):
    rt = request.app[RUNTIME]
    data = await body(request)
    exact(data, {'text', 'buttons', 'sender'})
    task = rt.store.get_task(request.match_info['id'])
    return web.json_response(match_message(task, *event_body(data)))


async def demo_event(request):
    rt = request.app[RUNTIME]
    if rt.settings.mode != 'demo':
        raise DomainError('demo_unavailable', '正式环境不可发送模拟事件', 404)
    data = await body(request)
    exact(data, {'task_id', 'text', 'buttons', 'sender', 'message_id'})
    task = rt.store.get_task(data.get('task_id'))
    text, buttons, sender = event_body(data)
    message_id = data.get('message_id', secrets.randbelow(2 ** 30) + 1)
    if type(message_id) is not int or message_id <= 0:
        raise DomainError('invalid_message_id', '消息标识应为正整数', 422)
    result = match_message(task, text, buttons, sender)
    runs = await rt.engine.handle_event(task['account_id'], dict(target=task['target'], message_id=message_id,
                          text=text, buttons=buttons, sender=sender, edited=False))
    selected = next((run for run in runs if run['task_id'] == task['id']), None)
    return web.json_response({'matched': result['matched'], 'run': clean(selected, SAFE_RUN) if selected else None})


async def runs(request):
    rt = request.app[RUNTIME]
    try:
        limit = int(request.query.get('limit', '50'))
    except ValueError as error:
        raise DomainError('invalid_limit', '记录条数无效', 422) from error
    if not 1 <= limit <= 100:
        raise DomainError('invalid_limit', '每页记录为 1–100 条', 422)
    status = request.query.get('status') or None
    if status and status not in {'queued', 'running', 'submitted', 'succeeded', 'failed', 'cancelled', 'unknown'}:
        raise DomainError('invalid_status', '记录状态无效', 422)
    items = rt.store.list_runs(task_id=request.query.get('task_id') or None, status=status, limit=limit, before=request.query.get('before') or None)
    result = {'items': [clean(run, SAFE_RUN) for run in items]}
    if len(items) == limit:
        result['next_cursor'] = items[-1]['id']
    return web.json_response(result)


async def run_detail(request):
    rt = request.app[RUNTIME]
    run_id = request.match_info['id']
    if request.method == 'POST':
        return web.json_response(clean(await rt.engine.cancel(run_id), SAFE_RUN))
    return web.json_response(dict(run=clean(rt.store.get_run(run_id), SAFE_RUN),
                                  actions=[clean(a, SAFE_ACTION) for a in rt.store.list_actions(run_id)]))


async def settings_view(request):
    rt = request.app[RUNTIME]
    return web.json_response(dict(mode=rt.settings.mode, timezone=rt.settings.timezone,
        telegram_configured=bool(rt.settings.api_id and rt.settings.api_hash),
        capabilities=dict(qr_login=True, live_execution=rt.settings.mode == 'live', ai=False, bot_management=False, backup=False),
        storage=dict(engine='sqlite', schema_version=1)))


async def static(request):
    rt = request.app[RUNTIME]
    path = request.match_info.get('path', '')
    if path.startswith('api/'):
        raise web.HTTPNotFound()
    root = rt.settings.web_dir.resolve()
    destination = (root / path).resolve()
    if not destination.is_relative_to(root) or any(part.startswith('.') for part in path.split('/') if part):
        raise web.HTTPNotFound()
    if path and destination.is_file():
        response = web.FileResponse(destination)
        response.headers['Cache-Control'] = 'public,max-age=31536000,immutable' if path.startswith('assets/') else 'no-cache'
        return response
    if path and '.' in path.rsplit('/', 1)[-1]:
        raise web.HTTPNotFound()
    if (root / 'index.html').is_file():
        response = web.FileResponse(root / 'index.html')
        response.headers['Cache-Control'] = 'no-cache'
        return response
    return web.Response(text='新版前端尚未构建。请在 web/ 运行 npm ci 和 npm run build，然后刷新。', content_type='text/plain', status=503)


def create_app(settings, gateway=None):
    app = web.Application(middlewares=[boundaries], client_max_size=64 * 1024)
    rt = Runtime(settings, gateway=gateway)
    app[RUNTIME] = rt

    async def lifecycle(application):
        await rt.start()
        try:
            yield
        finally:
            await rt.close()

    app.cleanup_ctx.append(lifecycle)
    app.add_routes([
        web.get('/api/session', session), web.post('/api/auth/login', login),
        web.post('/api/auth/demo', demo_login), web.post('/api/auth/logout', logout),
        web.get('/api/health', health), web.get('/api/overview', overview),
        web.get('/api/accounts', accounts), web.post('/api/accounts/demo', demo_account),
        web.post('/api/accounts/qr', qr_create), web.get('/api/accounts/qr/{id}', qr_change),
        web.delete('/api/accounts/qr/{id}', qr_change), web.post('/api/accounts/qr/{id}/password', qr_change),
        web.patch('/api/accounts/{id}', change_account), web.delete('/api/accounts/{id}', change_account),
        web.get('/api/tasks', tasks), web.post('/api/tasks', tasks),
        web.patch('/api/tasks/{id}', change_task), web.delete('/api/tasks/{id}', change_task),
        web.post('/api/tasks/{id}/preview', preview), web.post('/api/tasks/{id}/run', run_task),
        web.post('/api/tasks/{id}/simulate', simulate), web.post('/api/demo/events', demo_event),
        web.get('/api/runs', runs), web.get('/api/runs/{id}', run_detail),
        web.post('/api/runs/{id}/cancel', run_detail), web.get('/api/settings', settings_view),
        web.get('/{path:.*}', static),
    ])
    return app
