"""Loopback-only NotifyHub views and optional single-use sign-in."""
from datetime import datetime, timezone
import hmac
import re

from aiohttp import web

from . import sso
from .auth import TICKET_TTL
from .http_support import RUNTIME
from .tasks.schedule import task_waves

PROXY_HEADERS = {'forwarded', 'x-real-ip',
                 'true-client-ip', 'via', 'x-client-ip', 'x-original-forwarded-for'}
STATUS = {'queued': '排队中', 'running': '执行中', 'submitted': '已提交',
          'succeeded': '已成功', 'failed': '已失败', 'cancelled': '已取消', 'unknown': '结果未知'}
PRIVATE = re.compile(
    r'(?i)phone|session|api[_ -]?hash|cookie|password|token|密码|手机号|令牌|'
    r'\+?\d[\d ().-]{5,}\d|[a-z0-9_-]{24,}')


def authorize(request, token):
    if not token:
        raise web.HTTPNotFound()
    peer = request.transport.get_extra_info('peername') if request.transport else None
    if not peer or peer[0] not in ('127.0.0.1', '::1'):
        raise web.HTTPForbidden()
    for key in request.headers:
        if key.lower() in PROXY_HEADERS or key.lower().startswith(('x-forwarded-', 'cf-')):
            raise web.HTTPForbidden()
    values = request.headers.getall('X-Bridge-Token', [])
    if len(values) != 1 or not hmac.compare_digest(values[0].encode(), token.encode()):
        raise web.HTTPForbidden()


async def issue_ticket(request):
    rt = request.app[RUNTIME]
    if not rt.settings.sso_available:
        raise web.HTTPNotFound()
    if (request.headers.getall('Host', []) != ['127.0.0.1:20228']
            or 'Origin' in request.headers
            or any(key.lower().startswith('sec-fetch-') for key in request.headers)):
        raise web.HTTPForbidden()
    if await sso.read_object(request):
        raise web.HTTPBadRequest()
    return web.json_response({'ticket': rt.auth.issue_ticket(), 'ttl': TICKET_TTL})


def label(value, settings):
    value = value or ''
    for secret in (settings.bridge_token, settings.control_bot_token, settings.api_hash,
                   settings.admin_password, settings.ai_key):
        if secret and secret in value:
            return '***'
    return '***' if PRIVATE.search(value) else value


def number(query, key, default):
    try:
        return max(1, int(query.get(key, default)))
    except ValueError:
        return default


def task_item(task, account, latest, settings):
    schedule = ''
    if task.get('schedule'):
        times = '、'.join(wave.time for wave in task_waves(task))
        schedule = f"每天 {times} · {task['schedule']['timezone']}"
    return dict(id=task['id'], name=label(task.get('name'), settings), kind=task.get('kind') or '',
                enabled=bool(task.get('enabled')), schedule=schedule,
                account_label=label(account.get('name'), settings), last_status=latest.get('status') or '',
                last_run_at=latest.get('created_at'))


def run_item(run, settings):
    status = run['status'] or ''
    return dict(id=run['id'], task_name=label(run['task_name'], settings), status=status,
                summary=STATUS.get(status, ''), started_at=run['created_at'], finished_at=run['finished_at'])


async def read(request):
    rt = request.app[RUNTIME]
    result = dict(ok=True, generated_at=datetime.now(timezone.utc).isoformat())
    resource = request.path.rsplit('/', 1)[-1]
    page = number(request.query, 'page', 1)
    limit = min(20, number(request.query, 'limit', 8))
    offset = (page - 1) * limit
    if resource == 'runs':
        total, runs = rt.store.bridge_runs(limit, min(offset, 2**63 - 1))
        items = [run_item(run, rt.settings) for run in runs]
    else:
        accounts = {a['id']: a for a in rt.store.list_accounts()}
        tasks = rt.store.list_tasks()
        total = len(tasks)
        enabled = sum(bool(task['enabled']) for task in tasks)
        online = sum(a['status'] == 'online' and rt.gateway.is_connected(a['id']) for a in accounts.values())
        result.update(accounts=dict(total=len(accounts), online=online),
                      tasks=dict(enabled=enabled, disabled=total - enabled))
        if resource == 'summary':
            result['tasks']['total'] = total
            return web.json_response(result)
        latest = rt.store.latest_runs_by_task()
        items = [task_item(task, accounts.get(task['account_id'], {}), latest.get(task['id'], {}), rt.settings)
                 for task in tasks[offset:offset + limit]]
    result.update(page=page, total_pages=max(1, (total + limit - 1) // limit), total=total, items=items)
    return web.json_response(result)


routes = [web.get('/api/bridge/' + name, read, allow_head=False) for name in ('summary', 'tasks', 'runs')]
routes.append(web.post('/api/bridge/sso/ticket', issue_ticket))
