"""Time-based triggering of reboot jobs (APScheduler)."""
from __future__ import annotations

import logging
import re
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from apscheduler.jobstores.base import JobLookupError
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger

from . import db
from .runner import AlreadyRunning, Runner

log = logging.getLogger("urs.scheduler")

APS_DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]          # APScheduler: 0 = Monday
CRON_DAY_NAMES = {"sun": 0, "mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6}


def get_tz(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        log.warning("Unknown timezone %r, falling back to UTC", name)
        return ZoneInfo("UTC")


def _parse_time(value: str) -> tuple[int, int]:
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", (value or "").strip())
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        raise ValueError("Ungültige Uhrzeit (Format HH:MM)")
    return int(m.group(1)), int(m.group(2))


def _cron_dow(value: str) -> int:
    value = value.strip().lower()[:3]
    if value.isdigit():
        n = int(value)
        if n > 7:
            raise ValueError("Wochentag im Cron-Ausdruck muss 0-7 sein")
        return n
    if value in CRON_DAY_NAMES:
        return CRON_DAY_NAMES[value]
    raise ValueError(f"Unbekannter Wochentag im Cron-Ausdruck: {value}")


def convert_cron_dow(field: str) -> str:
    """Translate a standard cron day-of-week field (0/7 = Sunday) to APScheduler names."""
    if field in ("*", "?"):
        return "*"
    days: set[int] = set()
    for part in field.split(","):
        step = 1
        if "/" in part:
            part, step_s = part.split("/", 1)
            step = int(step_s)
            if step < 1:
                raise ValueError("Ungültige Schrittweite im Cron-Ausdruck")
        if part in ("*", ""):
            lo, hi = 0, 6
        elif "-" in part:
            a, b = part.split("-", 1)
            lo, hi = _cron_dow(a), _cron_dow(b)
            if hi < lo:
                raise ValueError("Ungültiger Wochentagsbereich im Cron-Ausdruck")
        else:
            lo = hi = _cron_dow(part)
            if step > 1:
                hi = 6
        days.update(d % 7 for d in range(lo, hi + 1, step))
    # cron 0=Sun..6=Sat  ->  APScheduler index (Mon=0)
    return ",".join(APS_DAYS[(d - 1) % 7] for d in sorted(days, key=lambda d: (d - 1) % 7))


def build_trigger(schedule: dict, tz: ZoneInfo):
    """Return an APScheduler trigger, None for manual-only jobs; raises ValueError if invalid."""
    kind = (schedule or {}).get("type")
    if kind == "manual":
        return None
    if kind in ("daily", "weekly", "monthly"):
        hour, minute = _parse_time(schedule.get("time", ""))
        if kind == "daily":
            return CronTrigger(hour=hour, minute=minute, timezone=tz)
        if kind == "weekly":
            days = sorted({int(d) for d in schedule.get("days") or []})
            if not days or any(d < 0 or d > 6 for d in days):
                raise ValueError("Bitte mindestens einen Wochentag auswählen")
            return CronTrigger(day_of_week=",".join(APS_DAYS[d] for d in days),
                               hour=hour, minute=minute, timezone=tz)
        day = str(schedule.get("day", "1")).strip().lower()
        if day != "last" and (not day.isdigit() or not 1 <= int(day) <= 31):
            raise ValueError("Tag im Monat muss 1-31 oder 'last' sein")
        return CronTrigger(day=day, hour=hour, minute=minute, timezone=tz)
    if kind == "cron":
        fields = (schedule.get("expr") or "").split()
        if len(fields) != 5:
            raise ValueError("Cron-Ausdruck braucht 5 Felder: Minute Stunde Tag Monat Wochentag")
        minute, hour, day, month, dow = fields
        return CronTrigger(minute=minute, hour=hour, day=day, month=month,
                           day_of_week=convert_cron_dow(dow), timezone=tz)
    if kind == "once":
        try:
            run_at = datetime.fromisoformat((schedule.get("datetime") or "").strip())
        except ValueError as exc:
            raise ValueError("Ungültiges Datum/Uhrzeit") from exc
        if run_at.tzinfo is None:
            run_at = run_at.replace(tzinfo=tz)
        return DateTrigger(run_date=run_at, timezone=tz)
    raise ValueError("Unbekannter Zeitplan-Typ")


class Scheduler:
    def __init__(self, runner: Runner):
        self.runner = runner
        self.tz = ZoneInfo("UTC")
        self._sched: AsyncIOScheduler | None = None

    def start(self) -> None:
        self.tz = get_tz(db.get_settings()["timezone"])
        self._sched = AsyncIOScheduler(timezone=self.tz)
        self._sched.start()
        self._sched.add_job(Runner.cleanup_history, CronTrigger(hour=4, minute=17, timezone=self.tz),
                            id="__cleanup__", replace_existing=True)
        Runner.cleanup_history()
        self.reload_all()

    def shutdown(self) -> None:
        if self._sched:
            self._sched.shutdown(wait=False)

    def set_timezone(self, name: str) -> None:
        self.tz = get_tz(name)
        self.reload_all()

    def reload_all(self) -> None:
        for job in db.list_jobs():
            self.sync(job)

    def validate(self, schedule: dict) -> None:
        build_trigger(schedule, self.tz)

    def sync(self, job: dict) -> None:
        assert self._sched is not None
        self.remove(job["id"])
        if not job["enabled"]:
            return
        try:
            trigger = build_trigger(job["schedule"], self.tz)
        except ValueError as exc:
            log.warning("Job %s has an invalid schedule: %s", job["id"], exc)
            return
        if trigger is None:
            return
        if isinstance(trigger, DateTrigger) and trigger.run_date <= datetime.now(self.tz):
            return  # one-off date already in the past
        self._sched.add_job(self._fire, trigger, args=[job["id"]], id=f"job-{job['id']}",
                            name=job["name"], misfire_grace_time=600, coalesce=True,
                            max_instances=1, replace_existing=True)

    def remove(self, job_id: int) -> None:
        if not self._sched:
            return
        try:
            self._sched.remove_job(f"job-{job_id}")
        except JobLookupError:
            pass

    def next_run(self, job_id: int) -> str | None:
        if not self._sched:
            return None
        job = self._sched.get_job(f"job-{job_id}")
        if job and job.next_run_time:
            return job.next_run_time.isoformat()
        return None

    async def _fire(self, job_id: int) -> None:
        job = db.get_job(job_id)
        if not job or not job["enabled"]:
            return
        try:
            self.runner.start(job, "schedule")
        except AlreadyRunning as exc:
            log.warning("Skipping scheduled run: %s", exc)
