"""Execution history and cancellation routes."""
from aiohttp import web

from ..http_support import RUNTIME, clean
from ..models import DomainError
from ..store import RUN_STATUSES
from .views import SAFE_ACTION, run_view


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
    result = {'items': [run_view(run) for run in items]}
    if len(items) == limit:
        result['next_cursor'] = items[-1]['id']
    return web.json_response(result)


async def run_detail(request):
    rt = request.app[RUNTIME]
    run_id = request.match_info['id']
    if request.method == 'POST':
        return web.json_response(run_view(await rt.engine.cancel(run_id)))
    return web.json_response(dict(run=run_view(rt.store.get_run(run_id)),
                                  actions=[clean(a, SAFE_ACTION) for a in rt.store.list_actions(run_id)],
                                  retractions=rt.store.run_retractions(run_id)))



routes = [
    web.get('/api/runs', runs), web.get('/api/runs/{id}', run_detail),
    web.post('/api/runs/{id}/cancel', run_detail),
]
