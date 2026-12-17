"""Run the daily maintenance tasks (backup and rankings) inside the scheduler service.

The scheduler does not use an asynchronous broker; it wakes on a short interval
and runs each defined job at most once per UTC day when its target hour has
passed.
"""

import importlib
import time
from datetime import timezone as dt_timezone

from django.core.management import BaseCommand, CommandError
from django.utils import timezone

# (name, target UTC hour, dotted callable path)
DAILY_TASKS = (
    ("daily-backup-and-media", 2, "core.tasks.scheduled_backup"),
    ("daily-rankings-recompute", 3, "core.tasks.scheduled_rankings"),
)


def _utc_date(now):
    if timezone.is_naive(now):
        now = now.replace(tzinfo=dt_timezone.utc)
    return now.astimezone(dt_timezone.utc).date()


def due_tasks(now, last_run):
    """Return task definitions due at ``now`` and not yet completed today."""
    if timezone.is_naive(now):
        now = now.replace(tzinfo=dt_timezone.utc)
    now_utc = now.astimezone(dt_timezone.utc)
    current_date = now_utc.date()
    due = []
    for name, hour, func_path in DAILY_TASKS:
        if now_utc.hour >= hour and last_run.get(name) != current_date:
            due.append((name, func_path))
    return due


def _load_task(func_path):
    module_path, func_name = func_path.rsplit(".", 1)
    return getattr(importlib.import_module(module_path), func_name)


class Command(BaseCommand):
    help = "Run daily maintenance tasks (backup_database and compute_rankings)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--poll-seconds",
            type=int,
            default=60,
            help="Seconds between due-task checks (default: 60).",
        )
        parser.add_argument(
            "--once",
            action="store_true",
            help="Check once and exit (useful for tests and manual runs).",
        )

    def handle(self, *args, **options):
        poll_seconds = max(1, int(options["poll_seconds"]))
        once = bool(options["once"])
        last_run = {}

        while True:
            now = timezone.now()
            for name, func_path in due_tasks(now, last_run):
                self.stdout.write(f"Running scheduled task: {name}")
                try:
                    _load_task(func_path)()
                except Exception as exc:
                    raise CommandError(f"Scheduled task {name} failed: {exc}") from exc
                last_run[name] = _utc_date(now)

            if once:
                return
            time.sleep(poll_seconds)
