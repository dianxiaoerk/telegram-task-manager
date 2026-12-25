"""FIFO per conversation, with at most one active coroutine per target."""
from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass


@dataclass
class PendingRun:
    id: str
    task_id: str
    target: tuple[str, str]
    generation: int | None
    event: dict | None
    following: bool = False
    trigger: str = ''
    dedup_key: str = ''


class RunQueue:
    """Synchronous admission on the event loop. No await between reservation and add."""

    def __init__(self, execute, cancelled, limit):
        if type(limit) is not int or limit < 1:
            raise ValueError('max_pending must be positive')
        self.limit = limit
        self._execute = execute
        self._cancelled = cancelled
        self._targets: dict[tuple[str, str], deque[str]] = {}
        self.entries: dict[str, PendingRun] = {}
        self.jobs: dict[str, asyncio.Task] = {}
        self.paused = True

    @property
    def full(self):
        return len(self.entries) >= self.limit

    def add(self, run, generation=None):
        key = (run['account_id'], run['target'].casefold())
        pending = PendingRun(run['id'], run['task_id'], key, generation, run.get('event'),
                             trigger=run.get('trigger', ''), dedup_key=run.get('dedup_key', ''))
        self.entries[pending.id] = pending
        self._targets.setdefault(key, deque()).append(pending.id)
        self._start_next(key)

    def resume(self):
        self.paused = False
        for key in self._targets:
            self._start_next(key)

    def _start_next(self, key):
        if self.paused or len(self.jobs) >= self.limit:
            return
        run_id = self._targets[key][0]
        if run_id in self.jobs:
            return
        task = asyncio.create_task(self._execute(self.entries[run_id]), name=f'run:{run_id}')
        self.jobs[run_id] = task
        task.add_done_callback(lambda result: self._finish(run_id, result.cancelled()))

    def _finish(self, run_id, cancelled):
        pending = self.entries.pop(run_id, None)
        if pending is None:
            # Shutdown and a task's scheduled completion may both finalize it.
            return
        was_full = len(self.jobs) == self.limit
        self.jobs.pop(run_id, None)
        key = pending.target
        queue = self._targets[key]
        queue.remove(run_id)
        if cancelled:  # Also covers cancelling before the first coroutine turn.
            self._cancelled(run_id)
        if not queue:
            del self._targets[key]
        else:
            self._start_next(key)
        if was_full and len(self.jobs) < self.limit and not self.paused:
            # Recovery may encounter a database with a larger former limit.
            for target in self._targets:
                self._start_next(target)
                if len(self.jobs) >= self.limit:
                    break

    async def cancel(self, run_id):
        job = self.jobs.get(run_id)
        if job:
            job.cancel()
            await asyncio.gather(job, return_exceptions=True)
        elif run_id in self.entries:
            self._finish(run_id, True)

    async def close(self):
        self.paused = True
        jobs = list(self.jobs.values())
        for job in jobs:
            job.cancel()
        if jobs:
            await asyncio.gather(*jobs, return_exceptions=True)
        for run_id in list(self.entries):
            self._finish(run_id, True)
