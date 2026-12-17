import os

from django.core.management.base import BaseCommand, CommandError

from core.models import AcademicSession, School
from data_import.importers import ClassImporter, SubjectImporter, StudentImporter, StaffImporter
from data_import.models import ImportLog


IMPORTERS = {
    'classes': ClassImporter,
    'subjects': SubjectImporter,
    'students': StudentImporter,
    'staff': StaffImporter,
}


class Command(BaseCommand):
    help = 'Import data from a CSV file'

    def add_arguments(self, parser):
        parser.add_argument('--file', required=True, help='Path to CSV file')
        parser.add_argument('--type', required=True, choices=IMPORTERS.keys(), help='Import type')
        parser.add_argument('--school', required=True, help='School name or short_code')
        parser.add_argument('--dry-run', action='store_true', help='Preview without committing')
        parser.add_argument('--verbose', action='store_true', help='Show each row')
        parser.add_argument(
            '--session',
            help='Academic session name for subject rows that omit session_name',
        )
        parser.add_argument(
            '--no-enrol',
            action='store_true',
            help='Do not enrol imported students or generate invoices',
        )
        parser.add_argument(
            '--no-invoice',
            action='store_true',
            help='Do not generate current-term invoices for imported students',
        )

    def handle(self, *args, **opts):
        # Resolve school by name or short_code
        school = School.objects.filter(short_code=opts['school']).first()
        if not school:
            school = School.objects.filter(name__iexact=opts['school']).first()
        if not school:
            self.stderr.write(self.style.ERROR(f"School '{opts['school']}' not found"))
            return

        file_path = opts['file']
        if not os.path.exists(file_path):
            self.stderr.write(self.style.ERROR(f"File '{file_path}' does not exist"))
            return

        import_type = opts['type']
        dry_run = opts['dry_run']
        verbose = opts['verbose']

        importer_class = IMPORTERS[import_type]
        importer_kwargs = {
            'school': school,
            'dry_run': dry_run,
            'verbose': verbose,
        }
        if import_type == 'subjects' and opts.get('session'):
            try:
                importer_kwargs['academic_session'] = AcademicSession.objects.get(
                    school=school,
                    name__iexact=opts['session'],
                )
            except AcademicSession.DoesNotExist as exc:
                raise CommandError(
                    f"Academic session '{opts['session']}' not found for {school.name}"
                ) from exc
        if import_type == 'students':
            enrol_students = not opts.get('no_enrol', False)
            importer_kwargs['enrol_students'] = enrol_students
            importer_kwargs['generate_invoices'] = (
                enrol_students and not opts.get('no_invoice', False)
            )
        importer = importer_class(**importer_kwargs)

        self.stdout.write(f"Importing {import_type} from {file_path} for school '{school.name}'...")
        if dry_run:
            self.stdout.write(self.style.WARNING("DRY RUN — no changes will be saved"))

        try:
            result = importer.import_csv(file_path)
        except Exception:
            failure_message = (
                "Import failed before any records were saved. "
                "Check the file and try again."
            )
            if not dry_run:
                log = ImportLog.objects.create(
                    school=school,
                    import_type=import_type,
                    filename=os.path.basename(file_path),
                    status=ImportLog.Status.FAILED,
                    total_rows=0,
                    created_count=0,
                    skipped_count=0,
                    error_count=1,
                    errors=[{'row': 0, 'message': failure_message}],
                    dry_run=False,
                )
                from notifications.utils import notify_admins

                notify_admins(
                    school=school,
                    subject=f"Import failed: {log.filename}",
                    message=(
                        f"Import of {log.filename} failed. "
                        "No records from this file were saved."
                    ),
                    reference=f"import:{log.id}",
                )
            raise CommandError(failure_message)

        # Print summary
        self.stdout.write("")
        self.stdout.write(f"Total rows:   {result['total']}")
        self.stdout.write(self.style.SUCCESS(f"Created:      {result['created']}"))
        self.stdout.write(self.style.WARNING(f"Skipped:      {result['skipped']}"))
        self.stdout.write(self.style.ERROR(f"Errors:       {len(result['errors'])}"))

        if result['errors']:
            self.stdout.write("")
            self.stdout.write("Errors:")
            for err in result['errors']:
                self.stdout.write(f"  Row {err['row']}: {err['message']}")

        # Create import log (not during dry runs)
        if not dry_run:
            ImportLog.objects.create(
                school=school,
                import_type=import_type,
                filename=os.path.basename(file_path),
                status=ImportLog.Status.COMPLETED,
                total_rows=result['total'],
                created_count=result['created'],
                skipped_count=result['skipped'],
                error_count=len(result['errors']),
                errors=result['errors'],
                dry_run=dry_run,
            )

        if dry_run:
            self.stdout.write(self.style.SUCCESS("Dry run complete — no changes made"))
        else:
            self.stdout.write(self.style.SUCCESS("Import complete"))
