"""Task projections share the scheduler's notion of a reserved local day."""
from datetime import datetime, timezone

from ..runs.views import run_view
from .schedule import default_wave_index, next_run_at, task_waves, today_wave_keys, wave_key

_UNSET = object()


def _wave_keys(task, now):
    return today_wave_keys(task, now) if task.get('schedule') and task.get('kind') == 'sign' else []


def default_wave_for(rt, task, now=None):
    if not task.get('schedule'):
        return None
    now = now or datetime.now(timezone.utc)
    keys = today_wave_keys(task, now)
    reserved = rt.store.reserved_sign_keys(keys) if keys else set()
    return default_wave_index(task, reserved, now)


def wave_previews(task, reserved, day):
    items = []
    for wave in task_waves(task):
        steps = task['steps'][wave.start_step:wave.end_step]
        sends = [s['choices'][0] if 'choices' in s else s['text'] for s in steps if s['type'] == 'send']
        first = (sends[0].strip().splitlines()[0] if sends and sends[0].strip() else '指定消息')[:24]
        summary = f'{first} 等 {len(sends)} 条消息' if len(sends) > 1 else first
        items.append({
            'index': wave.index, 'time': wave.time, 'jitter_seconds': wave.jitter_seconds,
            'message_count': len(sends), 'summary': summary,
            'reserved_today': wave_key(task, day, wave) in reserved,
        })
    return items


def task_view(rt, task, latest_run=_UNSET, *, now=None, reserved=None):
    now = now or datetime.now(timezone.utc)
    if latest_run is _UNSET:
        latest = rt.store.list_runs(task_id=task['id'], limit=1)
        latest_run = latest[0] if latest else None
    if reserved is None:
        reserved = rt.store.reserved_sign_keys(_wave_keys(task, now))
    return dict(task, last_run=run_view(latest_run, current_task_name=task['name']) if latest_run else None,
                next_run_at=next_run_at(task, now, reserved))


def task_views(rt):
    now = datetime.now(timezone.utc)
    items = rt.store.list_tasks()
    latest = rt.store.latest_runs_by_task()
    reserved = rt.store.reserved_sign_keys(
        key for item in items if item['enabled'] for key in _wave_keys(item, now))
    return [task_view(rt, item, latest.get(item['id']), now=now, reserved=reserved) for item in items]
