"""Restore a MEDIA_ROOT archive written by backup_database."""

import os
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from core.backup import backup_dir, extract_media_archive, verify_checksum


class Command(BaseCommand):
    help = "Restore media files from a media_<timestamp>.tar.gz archive."

    def add_arguments(self, parser):
        parser.add_argument(
            "archive_file",
            type=str,
            help="Path to the media archive to restore from",
        )
        parser.add_argument(
            "--confirm",
            action="store_true",
            help="Required to confirm the media restore operation",
        )
        parser.add_argument(
            "--output-dir",
            default=None,
            help="Directory where backups are stored (default: settings.BACKUP_DIR)",
        )
        parser.add_argument(
            "--media-root",
            default=None,
            help="Destination media directory (default: settings.MEDIA_ROOT)",
        )

    def handle(self, *args, **options):
        if not options["confirm"]:
            raise CommandError(
                "Refusing to restore media without --confirm. "
                "Existing files with the same paths will be overwritten."
            )
        if not settings.DEBUG and os.environ.get("ALLOW_PRODUCTION_RESTORE") != "1":
            raise CommandError(
                "Refusing to restore media in production without "
                "ALLOW_PRODUCTION_RESTORE=1. Stop the web and scheduler services "
                "before restoring."
            )

        output_dir = backup_dir(options["output_dir"])
        archive_path = Path(options["archive_file"])
        if not archive_path.is_absolute():
            archive_path = output_dir / archive_path
        if not archive_path.exists() or not archive_path.is_file():
            raise CommandError(f"Media archive not found: {archive_path}")
        if archive_path.stat().st_size == 0:
            raise CommandError(f"Media archive is empty: {archive_path}")

        if verify_checksum(archive_path):
            self.stdout.write(f"Checksum verified: {archive_path.name}")
        else:
            self.stderr.write(
                f"Warning: no checksum sidecar found for {archive_path.name}; "
                "restoring without integrity verification."
            )

        media_root = Path(options["media_root"] or settings.MEDIA_ROOT)
        extract_media_archive(archive_path, media_root)
        self.stdout.write(
            self.style.SUCCESS(f"Media restore completed into {media_root}.")
        )
