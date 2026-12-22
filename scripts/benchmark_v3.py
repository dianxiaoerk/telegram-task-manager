"""Synthetic, bounded measurements. Never reads the application's data directory."""
import json
from pathlib import Path
import statistics
import tempfile
import time
import sys
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from task_manager.store import Store


def main():
    with tempfile.TemporaryDirectory(prefix='tgm-benchmark-') as directory:
        store = Store(Path(directory) / 'benchmark.sqlite3')
        try:
            account = store.create_account('合成压测账号')
            for index in range(1000):
                store.create_task(dict(name=f'合成任务{index}', kind='sign', account_id=account['id'],
                                       target=str(-1002000000000 - index), steps=[{'type': 'send', 'text': '/checkin'}]))
            timings = []
            for _ in range(30):
                started = time.perf_counter()
                tasks = store.list_tasks()
                timings.append((time.perf_counter() - started) * 1000)
            serialized = json.dumps(tasks, ensure_ascii=False).encode()
            from task_manager.api import task_view
            runtime = SimpleNamespace(store=store)
            api_timings = []
            for _ in range(10):
                started = time.perf_counter()
                latest_runs = store.latest_runs_by_task()
                [task_view(runtime, task, latest_runs.get(task['id'])) for task in store.list_tasks()]
                api_timings.append((time.perf_counter() - started) * 1000)
            print(json.dumps(dict(tasks=len(tasks), samples=len(timings),
                                  list_median_ms=round(statistics.median(timings), 2),
                                  list_p95_ms=round(sorted(timings)[28], 2),
                                  api_task_projection_median_ms=round(statistics.median(api_timings), 2),
                                  payload_bytes=len(serialized)), ensure_ascii=False))
        finally:
            store.close()


if __name__ == '__main__':
    main()
