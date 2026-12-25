"""Shared wall-clock rules for reservations, scheduler ticks and task views."""
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
import re
from zoneinfo import ZoneInfo

_AT_SUFFIX = re.compile(r':at:(([01][0-9]|2[0-3]):[0-5][0-9])$')
_DAY_KEY = re.compile(r'^sign:[^:]+:\d{4}-\d{2}-\d{2}$')


@dataclass(frozen=True)
class ScheduleWave:
    index: int
    time: str
    start_step: int
    end_step: int
    jitter_seconds: float = 0


def _key(task, day):
    return f"sign:{task['id']}:{day.isoformat()}"


def task_waves(task: dict) -> list[ScheduleWave]:
    if task.get('kind') != 'sign' or not task.get('schedule') or not task.get('steps'):
        return []
    steps = task['steps']
    waves = []
    cur_start, cur_time, cur_jitter = 0, task['schedule']['time'], 0
    for index, step in enumerate(steps):
        if step.get('type') == 'send' and 'at' in step and index > 0:
            waves.append(ScheduleWave(len(waves), cur_time, cur_start, index, cur_jitter))
            cur_start, cur_time = index, step['at']
            cur_jitter = step.get('jitter_seconds', 0)
    waves.append(ScheduleWave(len(waves), cur_time, cur_start, len(steps), cur_jitter))
    return waves


def wave_key(task: dict, day: date, wave: ScheduleWave) -> str:
    base = _key(task, day)
    return base if wave.index == 0 else f'{base}:at:{wave.time}'


def today_wave_keys(task: dict, now: datetime) -> list[str]:
    schedule = task.get('schedule')
    if task.get('kind') != 'sign' or not schedule:
        return []
    day = now.astimezone(ZoneInfo(schedule['timezone'])).date()
    return [wave_key(task, day, wave) for wave in task_waves(task)]


def resolve_wave(task: dict, dedup_key: str | None) -> ScheduleWave | None:
    waves = task_waves(task)
    if not waves or not isinstance(dedup_key, str):
        return None
    suffix = _AT_SUFFIX.search(dedup_key)
    if suffix:
        clock = suffix.group(1)
        return next((wave for wave in waves if wave.time == clock), None)
    if len(waves) == 1:
        return waves[0]
    if _DAY_KEY.match(dedup_key):
        return waves[0]
    return None


def resolve_run_wave(snapshot: dict, dedup_key: str | None) -> dict | None:
    """Return a public wave summary only for multi-wave snapshots."""
    waves = task_waves(snapshot)
    if len(waves) <= 1:
        return None
    wave = resolve_wave(snapshot, dedup_key)
    if wave is None:
        return None
    return {'index': wave.index, 'total': len(waves), 'time': wave.time}


def default_wave_index(task: dict, reserved: set[str], now: datetime | None = None) -> int:
    now = now or datetime.now(timezone.utc)
    day = now.astimezone(ZoneInfo(task['schedule']['timezone'])).date()
    for wave in task_waves(task):
        if wave_key(task, day, wave) not in reserved:
            return wave.index
    return 0


def sign_key(task: dict, now: datetime) -> str:
    zone = ZoneInfo(task['schedule']['timezone'])
    return _key(task, now.astimezone(zone).date())


def due_waves(task: dict, now: datetime) -> list[tuple[ScheduleWave, str]]:
    schedule = task.get('schedule')
    if not task['enabled'] or task['kind'] != 'sign' or not schedule:
        return []
    local = now.astimezone(ZoneInfo(schedule['timezone']))
    minute_start = local.replace(second=0, microsecond=0).astimezone(timezone.utc)
    if datetime.fromisoformat(task['updated_at']) > minute_start:
        return []
    clock = local.strftime('%H:%M')
    waves = task_waves(task) or ([ScheduleWave(0, schedule['time'], 0, 0, 0)] if 'steps' not in task else [])
    return [(wave, wave_key(task, local.date(), wave))
            for wave in waves if wave.time == clock]


def due_key(task: dict, now: datetime) -> str | None:
    due = due_waves(task, now)
    return due[0][1] if due else None


def _wave_instants(zone, day, clock):
    wall = datetime.combine(day, time.fromisoformat(clock))
    for fold in (0, 1):
        candidate = wall.replace(tzinfo=zone, fold=fold).astimezone(timezone.utc)
        # A spring-forward gap round-trips to a different wall time.
        if candidate.astimezone(zone).replace(tzinfo=None) == wall:
            yield candidate


def next_run_at(task: dict, now: datetime, reserved: set[str]) -> str | None:
    schedule = task.get('schedule')
    if not task['enabled'] or task['kind'] != 'sign' or not schedule:
        return None
    waves = task_waves(task) or ([ScheduleWave(0, schedule['time'], 0, 0, 0)] if 'steps' not in task else [])
    if not waves:
        return None
    zone = ZoneInfo(schedule['timezone'])
    day = now.astimezone(zone).date()
    updated = datetime.fromisoformat(task['updated_at'])
    while True:
        candidates = []
        for wave in waves:
            if wave_key(task, day, wave) in reserved:
                continue
            for candidate in _wave_instants(zone, day, wave.time):
                if candidate > now and candidate >= updated:
                    candidates.append(candidate)
                    break
        if candidates:
            return min(candidates).isoformat()
        day += timedelta(days=1)
