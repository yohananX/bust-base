"""Database restore management command for PostgreSQL and SQLite.

Restores verify the SHA-256 sidecar when present, support custom-format
PostgreSQL dumps, plain SQL, gzip-compressed SQL and gzip-compressed SQLite
backups, and restore inside a single transaction where the engine allows it.
Production restores require DEBUG=False to be explicitly acknowledged with
ALLOW_PRODUCTION_RESTORE=1, and the caller must stop the web and scheduler
services first.
"""

import gzip
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from core.backup import (
    backup_dir,
    backup_sqlite,
    restore_sqlite,
    verify_checksum,
    write_checksum,
)


class Command(BaseCommand):
    help = "Restore a database backup (PostgreSQL via pg_restore/psql or SQLite)."

    def add_arguments(self, parser):
        parser.add_argument(
            "backup_file",
            type=str,
            help="Path to the backup file to restore from",
        )
        parser.add_argument(
            "--confirm",
            action="store_true",
            help="Required to confirm the restore operation",
        )
        parser.add_argument(
            "--output-dir",
            default=None,
            help="Directory where backups are stored (default: settings.BACKUP_DIR)",
        )

    def handle(self, *args, **options):
        if not options["confirm"]:
            raise CommandError(
                "Refusing to restore without --confirm. "
                "This will overwrite the current database."
            )
        if not settings.DEBUG and os.environ.get("ALLOW_PRODUCTION_RESTORE") != "1":
            raise CommandError(
                "Refusing to restore in production without ALLOW_PRODUCTION_RESTORE=1. "
                "Stop the web and scheduler services before restoring."
            )

        output_dir = backup_dir(options["output_dir"])
        backup_path = Path(options["backup_file"])

        if not backup_path.is_absolute():
            backup_path = output_dir / backup_path

        if not backup_path.exists():
            raise CommandError(f"Backup file not found: {backup_path}")

        if not backup_path.is_file():
            raise CommandError(f"Backup path is not a file: {backup_path}")

        if backup_path.stat().st_size == 0:
            raise CommandError(f"Backup file is empty: {backup_path}")

        if verify_checksum(backup_path):
            self.stdout.write(f"Checksum verified: {backup_path.name}")
        else:
            self.stderr.write(
                f"Warning: no checksum sidecar found for {backup_path.name}; "
                "restoring without integrity verification."
            )

        engine = settings.DATABASES["default"].get("ENGINE", "")

        if "postgresql" in engine:
            self._restore_postgresql(backup_path)
        elif "sqlite" in engine:
            self._restore_sqlite(backup_path)
        else:
            raise CommandError(f"Unsupported database engine: {engine}")

        self.stdout.write(self.style.SUCCESS("Restore completed successfully."))

    def _pg_env(self):
        config = settings.DATABASES["default"]
        return {
            **subprocess.os.environ,
            "PGDATABASE": config["NAME"],
            "PGUSER": config.get("USER", ""),
            "PGPASSWORD": config.get("PASSWORD", ""),
            "PGHOST": config.get("HOST", "localhost"),
            "PGPORT": str(config.get("PORT", "5432")),
        }

    def _require_tool(self, tool):
        try:
            subprocess.run([tool, "--version"], capture_output=True, check=True)
        except (subprocess.CalledProcessError, FileNotFoundError) as exc:
            raise CommandError(
                f"{tool} not found. Install PostgreSQL client tools "
                "(postgresql-client-16 in the runtime image)."
            ) from exc

    def _restore_postgresql(self, backup_path):
        """Restore PostgreSQL from a custom-format dump, SQL or gzipped SQL."""
        name = backup_path.name.lower()
        if name.endswith(".dump"):
            self._restore_postgresql_custom(backup_path)
        else:
            self._restore_postgresql_plain(backup_path, name.endswith(".gz"))

    def _safety_backup_or_warn(self):
        safety_backup = None
        try:
            safety_backup = self._create_safety_backup()
            self.stdout.write(f"Safety backup created: {safety_backup}")
        except CommandError as exc:
            self.stderr.write(f"Warning: could not create safety backup: {exc}")
        return safety_backup

    def _restore_postgresql_custom(self, backup_path):
        self._require_tool("pg_restore")
        self.stdout.write(f"Restoring PostgreSQL database from {backup_path}...")
        safety_backup = self._safety_backup_or_warn()
        env = self._pg_env()
        cmd = [
            "pg_restore",
            "--clean",
            "--if-exists",
            "--no-owner",
            "--no-acl",
            "--single-transaction",
            "--exit-on-error",
            str(backup_path),
        ]
        result = subprocess.run(cmd, capture_output=True, env=env)
        if result.returncode != 0:
            error_msg = result.stderr.decode(errors="replace") if result.stderr else ""
            self._restore_failed(error_msg, safety_backup)

    def _restore_postgresql_plain(self, backup_path, is_gzip):
        self._require_tool("psql")
        self.stdout.write(f"Restoring PostgreSQL database from {backup_path}...")
        safety_backup = self._safety_backup_or_warn()
        env = self._pg_env()
        cmd = [
            "psql",
            "--no-owner",
            "--no-acl",
            "--single-transaction",
            "-v",
            "ON_ERROR_STOP=1",
        ]
        try:
            if is_gzip:
                with gzip.open(backup_path, "rb") as stream:
                    result = subprocess.run(
                        cmd, stdin=stream, capture_output=True, env=env
                    )
            else:
                with open(backup_path, "rb") as stream:
                    result = subprocess.run(
                        cmd, stdin=stream, capture_output=True, env=env
                    )
        except OSError as exc:
            raise CommandError(f"Could not read backup file: {exc}") from exc
        if result.returncode != 0:
            error_msg = result.stderr.decode(errors="replace") if result.stderr else ""
            self._restore_failed(error_msg, safety_backup)

    def _restore_failed(self, error_msg, safety_backup):
        if safety_backup and safety_backup.exists():
            self.stderr.write(
                f"Restore failed: {error_msg}\n"
                f"A safety backup is available at: {safety_backup}"
            )
        else:
            self.stderr.write(f"Restore failed: {error_msg}")
        raise CommandError("Restore failed. Check the error message above.")

    def _restore_sqlite(self, backup_path):
        """Restore SQLite from a backup file, decompressing .gz if needed."""
        db_file = Path(settings.DATABASES["default"]["NAME"])
        self.stdout.write(f"Restoring SQLite database from {backup_path}...")
        self.stdout.write(f"Current database will be overwritten: {db_file}")

        safety_backup = None
        if db_file.exists():
            safety_backup = self._safety_backup_or_warn()
        else:
            self.stdout.write(
                "Current SQLite database does not exist; no safety backup made."
            )

        temp_path = None
        source_path = backup_path
        try:
            if backup_path.name.lower().endswith(".gz"):
                with tempfile.NamedTemporaryFile(
                    delete=False, suffix=".sqlite3"
                ) as temp_handle:
                    temp_path = Path(temp_handle.name)
                with gzip.open(backup_path, "rb") as gz:
                    with open(temp_path, "wb") as out:
                        shutil.copyfileobj(gz, out)
                source_path = temp_path

            restore_sqlite(source_path, db_file)
        except OSError as exc:
            self._restore_failed(str(exc), safety_backup)
        except CommandError as exc:
            self._restore_failed(str(exc), safety_backup)
        finally:
            if temp_path and temp_path.exists():
                temp_path.unlink()

        size = db_file.stat().st_size / 1024 / 1024
        self.stdout.write(f"Restore complete: {db_file} ({size:.1f} MB)")

    def _create_safety_backup(self):
        """Create a safety backup of the current database before restore."""
        output_dir = backup_dir()
        output_dir.mkdir(parents=True, exist_ok=True)
        timestamp = timezone.now().strftime("%Y%m%d_%H%M%S")
        engine = settings.DATABASES["default"].get("ENGINE", "")

        if "postgresql" in engine:
            safety_path = output_dir / f"pre_restore_backup_{timestamp}.dump"
            env = self._pg_env()
            cmd = [
                "pg_dump",
                "--format=custom",
                "--compress=6",
                "--no-owner",
                "--no-acl",
                "--file",
                str(safety_path),
            ]
            try:
                result = subprocess.run(cmd, capture_output=True, env=env)
            except OSError as exc:
                raise CommandError(f"Safety backup failed: {exc}") from exc
            if result.returncode != 0:
                if safety_path.exists():
                    safety_path.unlink()
                stderr = result.stderr.decode(errors="replace") if result.stderr else ""
                raise CommandError(f"Safety backup failed: {stderr}")
            write_checksum(safety_path)
        elif "sqlite" in engine:
            db_file = Path(settings.DATABASES["default"]["NAME"])
            safety_path = output_dir / f"pre_restore_backup_{timestamp}.sqlite3"
            backup_sqlite(db_file, safety_path)
            write_checksum(safety_path)
        else:
            raise CommandError(f"Unsupported engine for safety backup: {engine}")

        return safety_path
