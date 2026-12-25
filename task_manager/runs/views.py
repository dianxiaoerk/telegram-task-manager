"""Public run information excludes snapshots, source events and deduplication keys."""
from ..models import task_activity
from ..tasks.schedule import resolve_run_wave

SAFE_RUN = {'id', 'task_id', 'task_name', 'account_id', 'account_name', 'target', 'kind', 'trigger', 'status',
            'reason', 'created_at', 'started_at', 'finished_at', 'task_revision'}
SAFE_ACTION = {'id', 'run_id', 'step_index', 'type', 'status', 'created_at', 'finished_at', 'message_id', 'reason'}


def run_view(run, *, current_task_name=None):
    result = {key: value for key, value in run.items() if key in SAFE_RUN}
    activity = task_activity(run.get('snapshot') or {})
    if activity is not None:
        result['activity'] = activity
    wave = resolve_run_wave(run.get('snapshot') or {}, run.get('dedup_key'))
    if wave is not None:
        result['wave'] = wave
    if current_task_name is not None and current_task_name != run['task_name']:
        result['current_task_name'] = current_task_name
    return result


def run_views(store, runs):
    names = store.task_names({run['task_id'] for run in runs})
    return [run_view(run, current_task_name=names.get(run['task_id'])) for run in runs]
