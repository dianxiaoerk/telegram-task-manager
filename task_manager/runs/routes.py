"""Execution history and cancellation routes."""
from aiohttp import web

from ..http_support import RUNTIME, body, clean, exact
from ..models import DomainError
from ..store import RUN_STATUSES
from ..transport.submission import is_message_id
from .views import SAFE_ACTION, run_views


async def runs(request):
    rt = request.app[RUNTIME]
    try:
        limit = int(request.query.get('limit', '50'))
    except ValueError as error:
        raise DomainError('invalid_limit', '记录条数无效', 422) from error
    if not 1 <= limit <= 100:
        raise DomainError('invalid_limit', '每页记录为 1–100 条', 422)
    status = request.query.get('status') or None
    if status and status not in RUN_STATUSES:
        raise DomainError('invalid_status', '记录状态无效', 422)
    items = rt.store.list_runs(task_id=request.query.get('task_id') or None, status=status, limit=limit, before=request.query.get('before') or None)
    result = {'items': run_views(rt.store, items)}
    if len(items) == limit:
        result['next_cursor'] = items[-1]['id']
    return web.json_response(result)


async def run_detail(request):
    rt = request.app[RUNTIME]
    run_id = request.match_info['id']
    cancelling = request.method == 'POST'
    prompt = None if cancelling else rt.engine.mini_apps.details(run_id)
    run = await rt.engine.cancel(run_id) if cancelling else rt.store.get_run(run_id)
    view, = run_views(rt.store, [run])
    if cancelling:
        return web.json_response(view)
    result = dict(run=view,
                  actions=[clean(a, SAFE_ACTION) for a in rt.store.list_actions(run_id)],
                  retractions=rt.store.run_retractions(run_id))
    if prompt:
        result['mini_app'] = prompt
    if run['kind'] == 'monitor' and run['event'] and run['target'].startswith('-'):
        channel = -int(run['target']) - 10**12
        message = run['event'].get('message_id')
        if channel > 0 and is_message_id(message):
            result['source_url'] = f'https://t.me/c/{channel}/{message}'
    return web.json_response(result)


async def pending_apps(request):
    prompts = request.app[RUNTIME].engine.mini_apps.pending()
    return web.json_response({'items': [clean(item, {'run_id', 'task_name'}) for item in prompts]})


async def open_app(request):
    rt = request.app[RUNTIME]
    data = await body(request)
    exact(data, {'request_id'})
    url = await rt.engine.mini_apps.open(request.match_info['id'], data.get('request_id'),
                                         lambda: rt.auth.require(request))
    return web.json_response({'url': url})



routes = [
    web.get('/api/runs', runs), web.get('/api/runs/pending-apps', pending_apps),
    web.get('/api/runs/{id}', run_detail),
    web.post('/api/runs/{id}/open-app', open_app),
    web.post('/api/runs/{id}/cancel', run_detail),
]
