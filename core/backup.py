"""Shared helpers for database and media backup/restore management commands."""

import hashlib
import sqlite3
import tarfile
from pathlib import Path

from django.conf import settings
from django.core.management.base import CommandError
from django.utils import timezone

CHECKSUM_SUFFIX = ".sha256"
BACKUP_PREFIXES = ("backup_", "media_", "pre_restore_backup_")
BACKUP_SUFFIXES = (
    ".dump",
    ".sql",
    ".sql.gz",
    ".sqlite3",
    ".sqlite3.gz",
    ".tar.gz",
)


def backup_dir(output_dir=None):
    """Resolve the backup directory, preferring an explicit override."""
    if output_dir:
        return Path(output_dir)
    configured = getattr(settings, "BACKUP_DIR", None)
    if configured:
        return Path(configured)
    return Path(settings.BASE_DIR) / "backups"


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def checksum_path_for(path):
    path = Path(path)
    return path.with_name(path.name + CHECKSUM_SUFFIX)


def write_checksum(path):
    path = Path(path)
    target = checksum_path_for(path)
    target.write_text(
        f"{sha256_file(path)}  {path.name}\n",
        encoding="utf-8",
    )
    return target


def verify_checksum(path):
    """Verify the sidecar checksum if present.

    Returns ``True`` when a sidecar existed and matched, ``False`` when no
    sidecar is present (older backups), and raises ``CommandError`` on mismatch.
    """
    path = Path(path)
    target = checksum_path_for(path)
    if not target.exists():
        return False
    parts = target.read_text(encoding="utf-8").split()
    if not parts:
        raise CommandError(f"Checksum file is empty: {target}")
    expected = parts[0].lower()
    actual = sha256_file(path)
    if actual != expected:
        raise CommandError(
            f"Checksum mismatch for {path.name}: expected {expected}, got {actual}"
        )
    return True


def prune_backups(directory, retention_days, now=None):
    """Delete backup files older than ``retention_days``; returns removed paths."""
    directory = Path(directory)
    if not retention_days or retention_days <= 0 or not directory.exists():
        return []
    moment = now or timezone.now()
    cutoff = moment.timestamp() - (retention_days * 86400)
    removed = []
    for path in sorted(directory.iterdir()):
        if not path.is_file():
            continue
        if not path.name.startswith(BACKUP_PREFIXES):
            continue
        if not (
            path.name.endswith(BACKUP_SUFFIXES) or path.name.endswith(CHECKSUM_SUFFIX)
        ):
            continue
        if path.stat().st_mtime < cutoff:
            path.unlink()
            removed.append(path)
    return removed


def backup_sqlite(db_file, destination):
    """Copy a SQLite database consistently, including committed WAL pages."""
    db_file = Path(db_file)
    destination = Path(destination)
    if not db_file.exists():
        raise CommandError(f"SQLite database not found: {db_file}")
    if not db_file.is_file():
        raise CommandError(f"Database path is not a file: {db_file}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    source = sqlite3.connect(str(db_file))
    try:
        target = sqlite3.connect(str(destination))
        try:
            source.backup(target)
        finally:
            target.close()
    finally:
        source.close()


def restore_sqlite(source_path, db_file):
    """Restore a SQLite database via the backup API (atomic page copy)."""
    source_path = Path(source_path)
    db_file = Path(db_file)
    db_file.parent.mkdir(parents=True, exist_ok=True)
    try:
        if not source_path.exists() or not source_path.is_file():
            raise CommandError(f"SQLite backup not found: {source_path}")
        source = sqlite3.connect(str(source_path))
        try:
            target = sqlite3.connect(str(db_file))
            try:
                source.backup(target)
            finally:
                target.close()
        finally:
            source.close()
    except sqlite3.Error as exc:
        raise CommandError(f"SQLite restore failed: {exc}") from exc


def create_media_archive(media_root, destination):
    """Archive all regular files under MEDIA_ROOT into a tar.gz; None if empty."""
    media_root = Path(media_root)
    destination = Path(destination)
    if not media_root.exists() or not media_root.is_dir():
        return None
    files = sorted(path for path in media_root.rglob("*") if path.is_file())
    if not files:
        return None
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(destination, "w:gz") as archive:
        for path in files:
            archive.add(path, arcname=str(path.relative_to(media_root)))
    return destination


def extract_media_archive(archive_path, media_root):
    """Safely extract a media archive into MEDIA_ROOT."""
    archive_path = Path(archive_path)
    media_root = Path(media_root)
    media_root.mkdir(parents=True, exist_ok=True)
    try:
        with tarfile.open(archive_path, "r:*") as archive:
            archive.extractall(path=media_root, filter="data")
    except (tarfile.TarError, tarfile.FilterError, OSError) as exc:
        raise CommandError(f"Media restore failed: {exc}") from exc
