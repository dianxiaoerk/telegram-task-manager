"""Task projections share the scheduler's notion of a reserved local day."""
from datetime import datetime, timezone

from ..runs.views import run_view
from .schedule import next_run_at, sign_key

_UNSET = object()


def task_view(rt, task, latest_run=_UNSET, *, now=None, reserved=None):
    now = now or datetime.now(timezone.utc)
    if latest_run is _UNSET:
        latest = rt.store.list_runs(task_id=task['id'], limit=1)
        latest_run = latest[0] if latest else None
    if reserved is None:
        reserved = rt.store.reserved_sign_keys([sign_key(task, now)]) if task.get('schedule') else set()
    return dict(task, last_run=run_view(latest_run, current_task_name=task['name']) if latest_run else None,
                next_run_at=next_run_at(task, now, reserved))


def task_views(rt):
    now = datetime.now(timezone.utc)
    items = rt.store.list_tasks()
    latest = rt.store.latest_runs_by_task()
    reserved = rt.store.reserved_sign_keys(
        sign_key(item, now) for item in items if item['enabled'] and item.get('schedule'))
    return [task_view(rt, item, latest.get(item['id']), now=now, reserved=reserved) for item in items]
