"""Shared wall-clock rules for reservations, scheduler ticks and task views."""
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo


def _key(task, day):
    return f"sign:{task['id']}:{day.isoformat()}"


def sign_key(task: dict, now: datetime) -> str:
    zone = ZoneInfo(task['schedule']['timezone'])
    return _key(task, now.astimezone(zone).date())


def due_key(task: dict, now: datetime) -> str | None:
    schedule = task.get('schedule')
    if not task['enabled'] or task['kind'] != 'sign' or not schedule:
        return None
    local = now.astimezone(ZoneInfo(schedule['timezone']))
    if local.strftime('%H:%M') != schedule['time']:
        return None
    start = local.replace(second=0, microsecond=0).astimezone(timezone.utc)
    if datetime.fromisoformat(task['updated_at']) > start:
        return None
    return _key(task, local.date())


def next_run_at(task: dict, now: datetime, reserved: set[str]) -> str | None:
    schedule = task.get('schedule')
    if not task['enabled'] or task['kind'] != 'sign' or not schedule:
        return None
    zone = ZoneInfo(schedule['timezone'])
    clock = time.fromisoformat(schedule['time'])
    day = now.astimezone(zone).date()
    updated = datetime.fromisoformat(task['updated_at'])
    while True:
        if _key(task, day) not in reserved:
            wall = datetime.combine(day, clock)
            for fold in (0, 1):
                candidate = wall.replace(tzinfo=zone, fold=fold).astimezone(timezone.utc)
                # A spring-forward gap round-trips to a different wall time.
                if (candidate > now and candidate >= updated
                        and candidate.astimezone(zone).replace(tzinfo=None) == wall):
                    return candidate.isoformat()
        day += timedelta(days=1)
