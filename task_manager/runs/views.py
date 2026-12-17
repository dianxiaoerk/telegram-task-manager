"""Public run information excludes snapshots, source events and deduplication keys."""

SAFE_RUN = {'id', 'task_id', 'task_name', 'account_id', 'account_name', 'target', 'kind', 'trigger', 'status',
            'reason', 'created_at', 'started_at', 'finished_at', 'task_revision'}
SAFE_ACTION = {'id', 'run_id', 'step_index', 'type', 'status', 'created_at', 'finished_at', 'message_id', 'reason'}


def run_view(run):
    return {key: value for key, value in run.items() if key in SAFE_RUN}
