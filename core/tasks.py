"""Callables invoked by the in-container maintenance scheduler."""

from django.core.management import call_command


def scheduled_backup():
    """Daily backup of the database and MEDIA_ROOT into BACKUP_DIR."""
    call_command("backup_database")
    return "Database and media backup complete."


def scheduled_rankings():
    """Full ranking/summary rebuild from APPROVED scores (safe to re-run)."""
    call_command("compute_rankings")
    return "Rankings and term summaries recomputed."
