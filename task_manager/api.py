"""Composition root for V3 HTTP. Feature routes own their write operations."""
import asyncio
from datetime import datetime, timezone
import logging
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from aiohttp import web

from . import bridge, sso
from .accounts import routes as accounts
from .auth import COOKIE, SESSION_TTL
from .build import COMMIT
from .gateway import GatewayRejected
from .http_support import RUNTIME, SESSION, body, exact
from .models import DomainError, VERSION
from .packets.diagnostics import test_ai
from .runs import routes as runs
from .runs.views import run_views
from .runtime import Runtime
from .tasks import routes as tasks
from .tasks.views import task_view, task_views

log = logging.getLogger(__name__)


def session_payload(runtime, session):
    result = dict(authenticated=session is not None, mode=runtime.settings.mode, version=VERSION)
    if session:
        result.update(csrf_token=session['csrf_token'], user={'username': session['username']})
    return result


DEFAULT_CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
               "img-src 'self' data:; connect-src 'self'; object-src 'none'; "
               "base-uri 'self'; frame-ancestors 'none'")


async def dispatch_api(request, handler):
    rt = request.app[RUNTIME]
    path = request.path
    if handler is static:
        raise web.HTTPNotFound()
    write = request.method not in ('GET', 'HEAD', 'OPTIONS')
    if write:
        rt.auth.check_origin(request)
    public = path in ('/api/health', '/api/session', '/api/auth/login', '/api/auth/demo')
    if handler is bridge.read or handler is bridge.issue_ticket:
        bridge.authorize(request, rt.settings.bridge_token)
    elif not public and handler is not sso.consume:
        session = rt.auth.require(request)
        request[SESSION] = session
        if write:
            rt.auth.csrf(request, session)
    if path == '/api/health':
        return await handler(request)
    if rt.draining:
        raise DomainError('draining', '工作台正在升级，请稍后重试', 503)
    rt.inflight += 1
    try:
        return await handler(request)
    finally:
        rt.inflight -= 1


@web.middleware
async def boundaries(request, handler):
    api = request.path == '/api' or request.path.startswith('/api/')
    try:
        response = await dispatch_api(request, handler) if api else await handler(request)
    except (DomainError, GatewayRejected) as error:
        details = dict(code=error.code, message=error.message)
        if error.fields:
            details['fields'] = error.fields
        response = web.json_response({'error': details}, status=error.status)
    except web.HTTPException as error:
        message = '请求的资源不存在' if error.status == 404 else error.reason
        response = web.json_response({'error': {'code': 'http_error', 'message': message}}, status=error.status)
    except asyncio.CancelledError:
        raise
    except Exception as error:
        log.error('HTTP request failed: %s', type(error).__name__)
        response = web.json_response({'error': {'code': 'internal_error',
                                                'message': '服务暂时无法完成操作，请刷新后核对状态'}}, status=500)
    return response


async def security_headers(request, response):
    # Also cover responses produced before middleware, e.g. rejected Expect.
    if request.path in ('/api', '/sso') or request.path.startswith('/api/') or response.status >= 400:
        response.headers['Cache-Control'] = 'no-store'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['Referrer-Policy'] = 'no-referrer'
    response.headers['X-Frame-Options'] = 'DENY'
    response.headers['Content-Security-Policy'] = sso.CSP if request.path == '/sso' else DEFAULT_CSP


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
                        secure=rt.settings.secure_cookie, max_age=SESSION_TTL, path='/')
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
    return web.json_response(dict(status='ok', version=VERSION, commit=COMMIT, mode=rt.settings.mode, **rt.health()))


async def overview(request):
    rt = request.app[RUNTIME]
    start = datetime.now(ZoneInfo(rt.settings.timezone)).replace(hour=0, minute=0, second=0, microsecond=0)
    tasks = task_views(rt)
    upcoming = sorted((task for task in tasks if task['next_run_at']), key=lambda task: task['next_run_at'])[:6]
    return web.json_response(dict(stats=rt.store.stats(start.astimezone(timezone.utc).isoformat()),
                                  recent_runs=run_views(rt.store, rt.store.list_runs(limit=8)),
                                  upcoming=upcoming, mode=rt.settings.mode))


async def settings_view(request):
    rt = request.app[RUNTIME]
    return web.json_response(dict(mode=rt.settings.mode, timezone=rt.settings.timezone,
        telegram_configured=bool(rt.settings.api_id and rt.settings.api_hash),
        ai=dict(configured=rt.ai is not None, host=urlsplit(rt.ai.base_url).hostname if rt.ai else '',
                model=rt.ai.model if rt.ai else '', timeout=rt.settings.ai_timeout,
                vision=bool(rt.ai and rt.ai.vision)),
        capabilities=dict(qr_login=True, live_execution=rt.settings.mode == 'live', ai=rt.ai is not None,
                          bot_management=bool(rt.control_bot and rt.control_bot.online), backup=False),
        storage=dict(engine='sqlite', schema_version=rt.store.schema_version)))


async def static(request):
    rt = request.app[RUNTIME]
    path = request.match_info.get('path', '')
    root = rt.settings.web_dir.resolve()
    destination = (root / path).resolve()
    if not destination.is_relative_to(root) or any(part.startswith('.') for part in path.split('/') if part):
        raise web.HTTPNotFound()
    if path and destination.is_file():
        response = web.FileResponse(destination)
        response.headers['Cache-Control'] = 'public,max-age=31536000,immutable' if path.startswith('assets/') else 'no-cache'
        return response
    if path.partition('/')[0] == 'assets' or '.' in path.rstrip('/').rsplit('/', 1)[-1]:
        raise web.HTTPNotFound()
    index = (root / 'index.html').resolve()
    if not index.is_relative_to(root):
        raise web.HTTPNotFound()
    if index.is_file():
        response = web.FileResponse(index)
        response.headers['Cache-Control'] = 'no-cache'
        return response
    return web.Response(text='新版前端尚未构建。请在 web/ 运行 npm ci 和 npm run build，然后刷新。', content_type='text/plain', status=503)


class ProtocolLogger(logging.LoggerAdapter):
    def process(self, msg, kwargs):
        # Parser exceptions can contain raw request lines, headers or body bytes.
        kwargs['exc_info'] = None
        return msg, kwargs


def create_app(settings, gateway=None):
    app = web.Application(middlewares=[boundaries], client_max_size=2 * 1024 * 1024,
                          handler_args={'access_log': None, 'logger': ProtocolLogger(log, {})})
    rt = Runtime(settings, gateway=gateway)
    app[RUNTIME] = rt

    async def lifecycle(application):
        await rt.start()
        try:
            yield
        finally:
            await rt.close()

    app.cleanup_ctx.append(lifecycle)
    app.on_response_prepare.append(security_headers)
    app.add_routes([
        web.get('/api/session', session), web.post('/api/auth/login', login),
        web.post('/api/auth/demo', demo_login), web.post('/api/auth/logout', logout),
        web.get('/api/health', health), web.get('/api/overview', overview),
        *bridge.routes, *accounts.routes, *tasks.routes, *runs.routes,
        web.get('/api/settings', settings_view),
        web.post('/api/ai/test', test_ai),
        web.post('/api/auth/sso/consume', sso.consume),
        web.get('/sso', sso.landing),
        web.get('/{path:.*}', static),
    ])
    return app
