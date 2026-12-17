"""Database backup management command for PostgreSQL and SQLite.

PostgreSQL backups use the custom archive format with pg_dump, so pg_restore
can restore them in a single transaction. Every backup also writes a SHA-256
sidecar and prunes files older than the configured retention window. A
snapshot of MEDIA_ROOT is written alongside the database backup by default.
"""

import subprocess
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from core.backup import (
    backup_dir,
    backup_sqlite,
    create_media_archive,
    prune_backups,
    write_checksum,
)


class Command(BaseCommand):
    help = (
        "Create a database backup plus media snapshot (PostgreSQL pg_dump or SQLite)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--output-dir",
            default=None,
            help="Directory to store backups (default: settings.BACKUP_DIR)",
        )
        parser.add_argument(
            "--compress",
            action="store_true",
            help="Use maximum compression (custom-format dumps are already compressed)",
        )
        parser.add_argument(
            "--skip-media",
            action="store_true",
            help="Do not create a MEDIA_ROOT archive alongside the database backup",
        )
        parser.add_argument(
            "--retention-days",
            type=int,
            default=None,
            help="Delete backups older than this many days (0 disables pruning)",
        )

    def handle(self, *args, **options):
        output_dir = backup_dir(options["output_dir"])
        output_dir.mkdir(parents=True, exist_ok=True)
        retention_days = options["retention_days"]
        if retention_days is None:
            retention_days = getattr(settings, "BACKUP_RETENTION_DAYS", 30)

        timestamp = timezone.now().strftime("%Y%m%d_%H%M%S")
        engine = settings.DATABASES["default"].get("ENGINE", "")

        if "postgresql" in engine:
            self._backup_postgresql(output_dir, timestamp, options["compress"])
        elif "sqlite" in engine:
            self._backup_sqlite(output_dir, timestamp)
        else:
            raise CommandError(f"Unsupported database engine: {engine}")

        if not options["skip_media"]:
            self._backup_media(output_dir, timestamp)

        removed = prune_backups(output_dir, retention_days)
        if removed:
            self.stdout.write(
                f"Pruned {len(removed)} backup file(s) older than {retention_days} day(s)."
            )

    def _backup_postgresql(self, output_dir, timestamp, compress):
        """Run pg_dump in custom format using Django's connection settings."""
        pg_dump = "pg_dump"
        try:
            subprocess.run([pg_dump, "--version"], capture_output=True, check=True)
        except (subprocess.CalledProcessError, FileNotFoundError) as exc:
            raise CommandError(
                "pg_dump not found. Install PostgreSQL client tools "
                "(postgresql-client-16 in the runtime image)."
            ) from exc

        config = settings.DATABASES["default"]
        output_path = output_dir / f"backup_{timestamp}.dump"

        self.stdout.write(f"Backing up PostgreSQL database to {output_path}...")

        env = {
            **subprocess.os.environ,
            "PGDATABASE": config["NAME"],
            "PGUSER": config.get("USER", ""),
            "PGPASSWORD": config.get("PASSWORD", ""),
            "PGHOST": config.get("HOST", "localhost"),
            "PGPORT": str(config.get("PORT", "5432")),
        }

        level = 9 if compress else 6
        cmd = [
            pg_dump,
            "--format=custom",
            f"--compress={level}",
            "--no-owner",
            "--no-acl",
            "--file",
            str(output_path),
        ]
        try:
            result = subprocess.run(cmd, capture_output=True, env=env)
        except OSError as exc:
            raise CommandError(f"Could not run pg_dump: {exc}") from exc

        if result.returncode != 0:
            if output_path.exists():
                output_path.unlink()
            stderr = result.stderr.decode(errors="replace") if result.stderr else ""
            raise CommandError(f"Backup failed: {stderr}")

        write_checksum(output_path)
        size = output_path.stat().st_size / 1024 / 1024
        self.stdout.write(f"Backup complete: {output_path} ({size:.1f} MB)")

    def _backup_sqlite(self, output_dir, timestamp):
        """Create a consistent SQLite backup using the sqlite3 backup API."""
        db_file = Path(settings.DATABASES["default"]["NAME"])
        output_path = output_dir / f"backup_{timestamp}.sqlite3"
        self.stdout.write(f"Backing up SQLite database to {output_path}...")

        backup_sqlite(db_file, output_path)
        write_checksum(output_path)

        size = output_path.stat().st_size / 1024 / 1024
        self.stdout.write(f"Backup complete: {output_path} ({size:.1f} MB)")

    def _backup_media(self, output_dir, timestamp):
        media_root = Path(settings.MEDIA_ROOT)
        output_path = output_dir / f"media_{timestamp}.tar.gz"
        try:
            created = create_media_archive(media_root, output_path)
        except OSError as exc:
            raise CommandError(f"Media backup failed: {exc}") from exc
        if created is None:
            self.stdout.write("Media backup skipped: MEDIA_ROOT is empty or missing.")
            return
        write_checksum(created)
        size = created.stat().st_size / 1024 / 1024
        self.stdout.write(f"Media backup complete: {created} ({size:.1f} MB)")
