import gzip
import hashlib
import io
import os
import sqlite3
import tarfile
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase, override_settings
from datetime import datetime, timezone as dt_timezone

from core.backup import (
    checksum_path_for,
    prune_backups,
    sha256_file,
    verify_checksum,
)


def create_sqlite_db(path, value="original"):
    connection = sqlite3.connect(str(path))
    try:
        connection.execute("CREATE TABLE marker (value TEXT)")
        connection.execute("INSERT INTO marker VALUES (?)", (value,))
        connection.commit()
    finally:
        connection.close()


def read_sqlite_marker(path):
    connection = sqlite3.connect(str(path))
    try:
        return connection.execute("SELECT value FROM marker").fetchone()[0]
    finally:
        connection.close()


@contextmanager
def sqlite_database(path, engine="django.db.backends.sqlite3"):
    with patch.dict(
        settings.DATABASES["default"],
        {"ENGINE": engine, "NAME": str(path)},
    ):
        yield


@contextmanager
def postgres_database():
    with patch.dict(
        settings.DATABASES["default"],
        {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": "testdb",
            "USER": "testuser",
            "PASSWORD": "secret",
            "HOST": "db",
            "PORT": "5432",
        },
    ):
        yield


class BackupCommandTests(SimpleTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.db_path = self.root / "app.sqlite3"
        self.media_root = self.root / "media"
        self.backups = self.root / "backups"
        create_sqlite_db(self.db_path)
        (self.media_root / "students").mkdir(parents=True)
        (self.media_root / "students" / "passport.jpg").write_bytes(b"passport-bytes")
        (self.media_root / "proofs").mkdir(parents=True)
        (self.media_root / "proofs" / "transfer.png").write_bytes(b"proof-bytes")

    def tearDown(self):
        self.temp.cleanup()

    def _run_backup(self, **kwargs):
        with (
            sqlite_database(self.db_path),
            override_settings(MEDIA_ROOT=self.media_root, BACKUP_DIR=self.backups),
        ):
            call_command("backup_database", **kwargs)

    def test_backup_writes_dump_media_and_checksums(self):
        self._run_backup(retention_days=0)

        db_backups = list(self.backups.glob("backup_*.sqlite3"))
        media_backups = list(self.backups.glob("media_*.tar.gz"))
        self.assertEqual(len(db_backups), 1)
        self.assertEqual(len(media_backups), 1)
        self.assertEqual(read_sqlite_marker(db_backups[0]), "original")

        for artifact in (db_backups[0], media_backups[0]):
            sidecar = checksum_path_for(artifact)
            self.assertTrue(sidecar.exists())
            self.assertEqual(
                sidecar.read_text(encoding="utf-8").split()[0],
                hashlib.sha256(artifact.read_bytes()).hexdigest(),
            )
            self.assertTrue(verify_checksum(artifact))

        with tarfile.open(media_backups[0], "r:gz") as archive:
            names = set(archive.getnames())
        self.assertIn("students/passport.jpg", names)
        self.assertIn("proofs/transfer.png", names)

    def test_skip_media_only_writes_database_backup(self):
        self._run_backup(skip_media=True, retention_days=0)
        self.assertEqual(len(list(self.backups.glob("backup_*.sqlite3"))), 1)
        self.assertEqual(list(self.backups.glob("media_*")), [])

    def test_retention_prunes_old_artifacts_and_keeps_recent(self):
        self.backups.mkdir(parents=True)
        old_db = self.backups / "backup_20200101_000000.sqlite3"
        old_checksum = checksum_path_for(old_db)
        old_media = self.backups / "media_20200101_000000.tar.gz"
        recent = self.backups / "pre_restore_backup_keep.sqlite3"
        unrelated = self.backups / "notes.txt"
        for path in (old_db, old_checksum, old_media, recent, unrelated):
            path.write_bytes(b"x")
        old_time = time.time() - (40 * 86400)
        for path in (old_db, old_checksum, old_media):
            os.utime(path, (old_time, old_time))

        self._run_backup(retention_days=30)

        self.assertFalse(old_db.exists())
        self.assertFalse(old_checksum.exists())
        self.assertFalse(old_media.exists())
        self.assertTrue(recent.exists())
        self.assertTrue(unrelated.exists())
        self.assertEqual(len(list(self.backups.glob("backup_*.sqlite3"))), 1)

    def test_prune_disabled_when_retention_zero(self):
        self.backups.mkdir(parents=True)
        old = self.backups / "backup_20200101_000000.dump"
        old.write_bytes(b"x")
        old_time = time.time() - (400 * 86400)
        os.utime(old, (old_time, old_time))
        self.assertEqual(prune_backups(self.backups, 0), [])
        self.assertTrue(old.exists())

    def test_postgres_backup_uses_custom_format_and_matches_dump(self):
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            if "--version" in cmd:
                return type("Result", (), {"returncode": 0, "stderr": b""})()
            output_path = Path(cmd[cmd.index("--file") + 1])
            output_path.write_bytes(b"PGDMP-custom")
            return type("Result", (), {"returncode": 0, "stderr": b""})()

        with (
            postgres_database(),
            override_settings(
                MEDIA_ROOT=self.root / "empty-media", BACKUP_DIR=self.backups
            ),
            patch(
                "core.management.commands.backup_database.subprocess.run",
                side_effect=fake_run,
            ),
        ):
            call_command("backup_database", retention_days=0)

        dump_path = list(self.backups.glob("backup_*.dump"))[0]
        dump_call = next(cmd for cmd in calls if "--format=custom" in cmd)
        self.assertIn("--format=custom", dump_call)
        self.assertIn("--compress=6", dump_call)
        self.assertTrue(verify_checksum(dump_path))


@override_settings(DEBUG=True)
class RestoreCommandTests(SimpleTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.db_path = self.root / "app.sqlite3"
        self.media_root = self.root / "media"
        self.backups = self.root / "backups"
        create_sqlite_db(self.db_path, "backup-value")
        (self.media_root / "proofs").mkdir(parents=True)
        (self.media_root / "proofs" / "transfer.png").write_bytes(b"proof-bytes")
        with (
            sqlite_database(self.db_path),
            override_settings(MEDIA_ROOT=self.media_root, BACKUP_DIR=self.backups),
        ):
            call_command("backup_database", retention_days=0)
        self.backup_path = list(self.backups.glob("backup_*.sqlite3"))[0]
        self.media_archive = list(self.backups.glob("media_*.tar.gz"))[0]

    def tearDown(self):
        self.temp.cleanup()

    def test_restore_sqlite_verifies_checksum_and_creates_safety_backup(self):
        # Replace the current database contents with a different value.
        connection = sqlite3.connect(str(self.db_path))
        connection.execute("UPDATE marker SET value = 'mutated'")
        connection.commit()
        connection.close()

        output = io.StringIO()
        with (
            sqlite_database(self.db_path),
            override_settings(MEDIA_ROOT=self.media_root, BACKUP_DIR=self.backups),
        ):
            call_command(
                "restore_database",
                str(self.backup_path),
                confirm=True,
                stdout=output,
            )

        self.assertEqual(read_sqlite_marker(self.db_path), "backup-value")
        self.assertIn("Checksum verified", output.getvalue())
        self.assertTrue(list(self.backups.glob("pre_restore_backup_*.sqlite3")))
        self.assertTrue(list(self.backups.glob("pre_restore_backup_*.sqlite3.sha256")))

    def test_restore_rejects_checksum_mismatch(self):
        with open(self.backup_path, "ab") as handle:
            handle.write(b"tampered")
        with (
            sqlite_database(self.db_path),
            override_settings(MEDIA_ROOT=self.media_root, BACKUP_DIR=self.backups),
        ):
            with self.assertRaisesMessage(CommandError, "Checksum mismatch"):
                call_command("restore_database", str(self.backup_path), confirm=True)
        self.assertEqual(read_sqlite_marker(self.db_path), "backup-value")

    def test_restore_gzip_sqlite_backup(self):
        gz_path = self.backups / "backup_gz.sqlite3.gz"
        with open(self.backup_path, "rb") as source, gzip.open(gz_path, "wb") as dest:
            dest.write(source.read())
        connection = sqlite3.connect(str(self.db_path))
        connection.execute("UPDATE marker SET value = 'changed'")
        connection.commit()
        connection.close()

        with (
            sqlite_database(self.db_path),
            override_settings(MEDIA_ROOT=self.media_root, BACKUP_DIR=self.backups),
        ):
            call_command("restore_database", str(gz_path), confirm=True)

        self.assertEqual(read_sqlite_marker(self.db_path), "backup-value")

    def test_production_restore_requires_explicit_environment_acknowledgement(self):
        with (
            override_settings(DEBUG=False),
            sqlite_database(self.db_path),
            override_settings(MEDIA_ROOT=self.media_root, BACKUP_DIR=self.backups),
            patch.dict(os.environ, {"ALLOW_PRODUCTION_RESTORE": ""}),
        ):
            with self.assertRaisesMessage(CommandError, "ALLOW_PRODUCTION_RESTORE=1"):
                call_command("restore_database", str(self.backup_path), confirm=True)

        with (
            override_settings(DEBUG=False),
            sqlite_database(self.db_path),
            override_settings(MEDIA_ROOT=self.media_root, BACKUP_DIR=self.backups),
            patch.dict(os.environ, {"ALLOW_PRODUCTION_RESTORE": "1"}),
        ):
            call_command("restore_database", str(self.backup_path), confirm=True)
        self.assertEqual(read_sqlite_marker(self.db_path), "backup-value")

    def test_restore_requires_confirm(self):
        with (
            sqlite_database(self.db_path),
            override_settings(MEDIA_ROOT=self.media_root, BACKUP_DIR=self.backups),
        ):
            with self.assertRaisesMessage(CommandError, "--confirm"):
                call_command("restore_database", str(self.backup_path))

    def test_restore_media_extracts_files_and_verifies_checksum(self):
        destination = self.root / "recovered-media"
        with override_settings(MEDIA_ROOT=self.media_root, BACKUP_DIR=self.backups):
            call_command(
                "restore_media",
                self.media_archive.name,
                confirm=True,
                output_dir=str(self.backups),
                media_root=str(destination),
            )
        self.assertEqual(
            (destination / "proofs" / "transfer.png").read_bytes(),
            b"proof-bytes",
        )

    def test_restore_media_rejects_path_traversal(self):
        archive_path = self.backups / "media_evil.tar.gz"
        payload = self.root / "evil.txt"
        payload.write_bytes(b"nope")
        with tarfile.open(archive_path, "w:gz") as archive:
            archive.add(payload, arcname="../evil.txt")
        outside = self.root / "evil.txt"
        if outside.exists():
            outside.unlink()

        with override_settings(MEDIA_ROOT=self.media_root, BACKUP_DIR=self.backups):
            with self.assertRaises(CommandError):
                call_command(
                    "restore_media",
                    str(archive_path),
                    confirm=True,
                    media_root=str(self.root / "extract-here"),
                )
        self.assertFalse(outside.exists())

    def test_postgres_restore_uses_single_transaction_and_on_error_stop(self):
        dump_path = self.backups / "backup_20260101_000000.dump"
        dump_path.write_bytes(b"PGDMP")
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append((cmd, kwargs))
            if "--version" in cmd:
                return type("Result", (), {"returncode": 0, "stderr": b""})()
            if "--file" in cmd:
                Path(cmd[cmd.index("--file") + 1]).write_bytes(b"PGDMP")
            return type("Result", (), {"returncode": 0, "stderr": b""})()

        with (
            postgres_database(),
            override_settings(MEDIA_ROOT=self.media_root, BACKUP_DIR=self.backups),
            patch(
                "core.management.commands.restore_database.subprocess.run",
                side_effect=fake_run,
            ),
        ):
            call_command("restore_database", str(dump_path), confirm=True)

        restore_call = next(
            cmd for cmd, _ in calls if "pg_restore" in cmd and "--version" not in cmd
        )
        self.assertIn("--single-transaction", restore_call)
        self.assertIn("--exit-on-error", restore_call)
        self.assertIn("--clean", restore_call)

    def test_postgres_gzip_sql_restore_uses_psql_single_transaction(self):
        gz_path = self.backups / "backup_20260101_000000.sql.gz"
        with gzip.open(gz_path, "wb") as handle:
            handle.write(b"SELECT 1;\n")
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append((cmd, kwargs))
            if "--version" in cmd:
                return type("Result", (), {"returncode": 0, "stderr": b""})()
            if "--file" in cmd:
                Path(cmd[cmd.index("--file") + 1]).write_bytes(b"PGDMP")
            return type("Result", (), {"returncode": 0, "stderr": b""})()

        with (
            postgres_database(),
            override_settings(MEDIA_ROOT=self.media_root, BACKUP_DIR=self.backups),
            patch(
                "core.management.commands.restore_database.subprocess.run",
                side_effect=fake_run,
            ),
        ):
            call_command("restore_database", str(gz_path), confirm=True)

        psql_call, kwargs = next(
            (cmd, kw) for cmd, kw in calls if "psql" in cmd and "--version" not in cmd
        )
        self.assertIn("--single-transaction", psql_call)
        self.assertIn("ON_ERROR_STOP=1", psql_call)
        self.assertIn("stdin", kwargs)


class ScheduleTests(TestCase):
    def test_due_tasks_respect_utc_hour_and_daily_dedupe(self):
        from core.management.commands.run_scheduler import due_tasks

        early = datetime(2026, 1, 5, 1, 30, tzinfo=dt_timezone.utc)
        self.assertEqual(due_tasks(early, {}), [])

        backup_hour = datetime(2026, 1, 5, 2, 0, tzinfo=dt_timezone.utc)
        due = due_tasks(backup_hour, {})
        self.assertEqual([name for name, _ in due], ["daily-backup-and-media"])

        later = datetime(2026, 1, 5, 3, 0, tzinfo=dt_timezone.utc)
        last_run = {
            "daily-backup-and-media": later.date(),
        }
        due = due_tasks(later, last_run)
        self.assertEqual([name for name, _ in due], ["daily-rankings-recompute"])
        self.assertEqual(due_tasks(later, {
            "daily-backup-and-media": later.date(),
            "daily-rankings-recompute": later.date(),
        }), [])

    def test_scheduled_tasks_call_commands(self):
        from core import tasks

        with patch.object(tasks, "call_command") as mock_call:
            tasks.scheduled_backup()
            mock_call.assert_called_once_with("backup_database")
        with patch.object(tasks, "call_command") as mock_call:
            tasks.scheduled_rankings()
            mock_call.assert_called_once_with("compute_rankings")

    def test_run_scheduler_once_runs_due_task(self):
        from unittest.mock import MagicMock
        from core import tasks
        from core.management.commands import run_scheduler

        now = datetime(2026, 1, 5, 3, 0, tzinfo=dt_timezone.utc)
        with patch.object(run_scheduler.timezone, "now", return_value=now), \
             patch.object(tasks, "scheduled_backup", MagicMock()) as backup, \
             patch.object(tasks, "scheduled_rankings", MagicMock()) as rankings:
            call_command("run_scheduler", "--once")

        backup.assert_called_once_with()
        rankings.assert_called_once_with()


class RecoveryDeploymentArtifactTests(SimpleTestCase):
    def test_runtime_image_ships_postgresql_16_client_tools(self):
        dockerfile = (Path(settings.BASE_DIR) / "Dockerfile").read_text(
            encoding="utf-8"
        )
        self.assertIn("postgresql-client-16", dockerfile)
        self.assertIn("/app/backups", dockerfile)

    def test_compose_persists_backups_and_references_image_tag(self):
        compose = (Path(settings.BASE_DIR) / "docker-compose.yml").read_text(
            encoding="utf-8"
        )
        self.assertIn("backup_data:/app/backups", compose)
        self.assertIn("ghcr.io/yohananx/bust-base:${IMAGE_TAG:-latest}", compose)
        self.assertIn("restart: on-failure:3", compose)
        self.assertNotIn("qcluster", compose)
        self.assertIn("manage.py\", \"run_scheduler", compose)

    def test_entrypoint_backs_up_before_migrating(self):
        entrypoint = (Path(settings.BASE_DIR) / "entrypoint.sh").read_text(
            encoding="utf-8"
        )
        backup_index = entrypoint.index("backup_database")
        migrate_index = entrypoint.index("migrate --noinput")
        self.assertLess(backup_index, migrate_index)
        self.assertNotIn("setup_schedules", entrypoint)
