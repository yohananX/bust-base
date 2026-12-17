"""Create or update Django-Q2 schedules for routine maintenance."""

from datetime import datetime, timedelta, timezone as dt_timezone

from django.core.management.base import BaseCommand
from django.utils import timezone


def _next_daily_run(hour, now):
    now_utc = now.astimezone(dt_timezone.utc)
    candidate = now_utc.replace(hour=hour, minute=0, second=0, microsecond=0)
    if candidate <= now_utc:
        candidate += timedelta(days=1)
    return candidate


class Command(BaseCommand):
    help = "Create or update Django-Q2 schedules for daily backups and rankings."

    def handle(self, *args, **options):
        from django_q.models import Schedule

        now = timezone.now()
        definitions = [
            {
                "name": "daily-backup-and-media",
                "func": "core.tasks.scheduled_backup",
                "schedule_type": Schedule.DAILY,
                "repeats": -1,
                "next_run": _next_daily_run(2, now),
            },
            {
                "name": "daily-rankings-recompute",
                "func": "core.tasks.scheduled_rankings",
                "schedule_type": Schedule.DAILY,
                "repeats": -1,
                "next_run": _next_daily_run(3, now),
            },
        ]

        for definition in definitions:
            name = definition["name"]
            defaults = {
                key: value for key, value in definition.items() if key != "name"
            }
            Schedule.objects.update_or_create(name=name, defaults=defaults)
            self.stdout.write(f"Schedule ensured: {name} ({definition['func']})")
