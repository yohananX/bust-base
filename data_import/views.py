import csv
import logging
import os
import tempfile
from contextlib import contextmanager

from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import render, redirect
from django.urls import reverse
from django.views.generic.base import View
from django.contrib import messages

from accounts.mixins import RoleRequiredMixin
from accounts.models import Roles
from core.models import AcademicSession, Term
from data_import.forms import CSVImportForm
from data_import.importers import IMPORTERS, TEMPLATES
from data_import.models import ImportLog

logger = logging.getLogger(__name__)


@contextmanager
def _temp_csv_path(rows):
    """Write rows to a temporary CSV file and yield its path.

    The file is automatically deleted when the context exits.
    """
    tmp = tempfile.NamedTemporaryFile(
        mode="w",
        newline="",
        suffix=".csv",
        delete=False,
        encoding="utf-8",
    )
    try:
        if rows:
            writer = csv.DictWriter(tmp, fieldnames=rows[0].keys())
            writer.writeheader()
            writer.writerows(rows)
        tmp.close()
        yield tmp.name
    finally:
        os.unlink(tmp.name)


def _import_logs(school):
    return (
        ImportLog.objects.filter(school=school)
        .select_related(
            "imported_by",
        )
        .order_by("-imported_at")[:20]
    )


def _page_context(request):
    sessions = list(
        AcademicSession.objects.filter(
            school=request.school,
        ).order_by("-is_current", "-start_date", "-pk")
    )
    default_session = next(
        (session for session in sessions if session.is_current), None
    )
    return {
        "logs": _import_logs(request.school),
        "import_types": ImportLog.IMPORT_TYPES,
        "academic_sessions": sessions,
        "default_session": default_session,
        "selected_session_id": default_session.pk if default_session else "",
        "selected_import_type": "",
        "selected_enrol_students": True,
        "selected_generate_invoices": False,
    }


def _render_step(request, template, context):
    if request.headers.get("HX-Request") == "true":
        return render(request, template, context)
    page_context = _page_context(request)
    page_context.update(context)
    page_context["step_template"] = template
    page_context["selected_import_type"] = context.get("import_type", "")
    if "enrol_students" in context:
        page_context["selected_enrol_students"] = context["enrol_students"]
    if "generate_invoices" in context:
        page_context["selected_generate_invoices"] = context["generate_invoices"]
    selected_session = context.get("academic_session")
    if context.get("import_type") == "subjects":
        page_context["selected_session_id"] = (
            selected_session.pk if selected_session else ""
        )
    return render(request, "data_import/import.html", page_context)


def _import_error(request, errors):
    if request.headers.get("HX-Request") == "true":
        return render(
            request,
            "data_import/partials/_error.html",
            {
                "error_messages": errors,
            },
        )
    for error in errors:
        messages.error(request, error)
    return redirect("data_import:import")


class DataImportView(RoleRequiredMixin, View):
    """Show upload form with import history."""

    allowed_roles = [Roles.ADMIN]

    def get(self, request):
        return render(request, "data_import/import.html", _page_context(request))

    def post(self, request):
        # A failed replacement upload must not leave an older file confirmable.
        request.session.pop("import_data", None)
        form = CSVImportForm(request.POST, request.FILES, school=request.school)
        if not form.is_valid():
            return _import_error(
                request,
                [str(error) for errors in form.errors.values() for error in errors],
            )
        csv_file = form.cleaned_data["csv_file"]
        import_type = form.cleaned_data["import_type"]
        all_rows = form.cleaned_data["rows"]
        academic_session = form.cleaned_data["academic_session_id"]
        enrol_students = bool(form.cleaned_data.get("enrol_students"))
        generate_invoices = bool(form.cleaned_data.get("generate_invoices"))
        if import_type != "students":
            enrol_students = False
            generate_invoices = False
        if not enrol_students:
            generate_invoices = False

        importer_kwargs = {}
        if import_type == "subjects":
            importer_kwargs["academic_session"] = academic_session
        if import_type == "students":
            importer_kwargs["enrol_students"] = enrol_students
            importer_kwargs["generate_invoices"] = generate_invoices

        current_session = None
        current_term = None
        if import_type == "students":
            current_session = AcademicSession.objects.filter(
                school=request.school,
                is_current=True,
            ).first()
            current_term = Term.objects.filter(
                school=request.school,
                is_current=True,
            ).first()

        # Run the real import path inside a rolled-back transaction so the
        # preview counts and errors match what confirmation will do.
        try:
            with _temp_csv_path(all_rows) as tmp_path:
                importer_class = IMPORTERS[import_type]
                importer = importer_class(
                    school=request.school,
                    dry_run=True,
                    verbose=False,
                    **importer_kwargs,
                )
                dry_result = importer.import_csv(tmp_path)
        except Exception:
            logger.exception("Import preview failed for %s", csv_file.name)
            return _import_error(
                request,
                [
                    "The preview could not check this file. Nothing has been imported. "
                    "Check the file and try again."
                ],
            )

        # Store data in session for confirmation
        request.session["import_data"] = {
            "type": import_type,
            "filename": csv_file.name,
            "rows": [dict(r) for r in all_rows],
            "school_id": request.school.pk,
            "academic_session_id": academic_session.pk if academic_session else None,
            "enrol_students": enrol_students,
            "generate_invoices": generate_invoices,
            "can_confirm": dry_result["created"] > 0,
        }

        headers = form.cleaned_data["headers"]
        # Convert to list of lists for template rendering (dict key access is tricky in Django templates)
        preview_rows = []
        for row in all_rows[:10]:
            preview_rows.append([row.get(h, "") for h in headers])

        error_rows = [e["row"] for e in dry_result.get("errors", [])]

        context = {
            "import_type": import_type,
            "filename": csv_file.name,
            "total_rows": len(all_rows),
            "preview_rows": preview_rows,
            "headers": headers,
            "dry_result": dry_result,
            "error_rows": error_rows,
            "academic_session": academic_session,
            "has_row_sessions": any(
                row.get("session_name", "").strip() for row in all_rows
            ),
            "enrol_students": enrol_students,
            "generate_invoices": generate_invoices,
            "current_session": current_session,
            "current_term": current_term,
            "can_confirm": dry_result["created"] > 0,
            "step_state": "preview",
        }

        return _render_step(request, "data_import/partials/_preview.html", context)


class DataImportConfirmView(RoleRequiredMixin, View):
    """Execute the actual import after user confirms."""

    allowed_roles = [Roles.ADMIN]

    def post(self, request):
        import_data = request.session.get("import_data")
        if not import_data:
            return _import_error(
                request, ["No import preview found. Upload a file again."]
            )

        if (
            import_data.get("school_id", request.school.pk) != request.school.pk
            or import_data.get("type") not in IMPORTERS
            or not import_data.get("can_confirm", True)
        ):
            request.session.pop("import_data", None)
            return _import_error(
                request,
                [
                    "This preview cannot be imported. Check your file and preview it again.",
                ],
            )

        import_type = import_data["type"]
        filename = import_data["filename"]
        rows = import_data["rows"]
        academic_session = None
        importer_kwargs = {}
        enrol_students = bool(import_data.get("enrol_students", True))
        generate_invoices = bool(import_data.get("generate_invoices", False))
        if import_type != "students":
            enrol_students = False
            generate_invoices = False
        if not enrol_students:
            generate_invoices = False
        if import_type == "students":
            importer_kwargs["enrol_students"] = enrol_students
            importer_kwargs["generate_invoices"] = generate_invoices
        if import_type == "subjects":
            session_field = CSVImportForm(school=request.school).fields[
                "academic_session_id"
            ]
            try:
                academic_session = session_field.clean(
                    import_data.get("academic_session_id")
                )
            except ValidationError:
                request.session.pop("import_data", None)
                return _import_error(
                    request,
                    [
                        "The selected academic session is no longer available. "
                        "Choose a session and preview your file again.",
                    ],
                )
            importer_kwargs["academic_session"] = academic_session

        from notifications.utils import notify_admins

        # Write rows to a temporary CSV file for the importer. The import and
        # success log share one transaction so a fatal failure never leaves
        # partial records behind, and a terminal log is always written.
        failed_message = (
            "Import failed before any records were saved. "
            "Check the file and try again, or contact support with the file name."
        )
        try:
            with transaction.atomic():
                with _temp_csv_path(rows) as tmp_path:
                    importer_class = IMPORTERS[import_type]
                    importer = importer_class(
                        school=request.school,
                        dry_run=False,
                        verbose=False,
                        **importer_kwargs,
                    )
                    result = importer.import_csv(tmp_path)
                log = ImportLog.objects.create(
                    school=request.school,
                    import_type=import_type,
                    filename=filename,
                    status=ImportLog.Status.COMPLETED,
                    total_rows=result["total"],
                    created_count=result["created"],
                    skipped_count=result["skipped"],
                    error_count=len(result["errors"]),
                    errors=result["errors"],
                    dry_run=False,
                    imported_by=request.user,
                )
        except Exception:
            logger.exception("Import failed for %s", filename)
            failure_errors = [{"row": 0, "message": failed_message}]
            result = {
                "total": len(rows),
                "created": 0,
                "skipped": 0,
                "errors": failure_errors,
                "credentials": [],
            }
            log = ImportLog.objects.create(
                school=request.school,
                import_type=import_type,
                filename=filename,
                status=ImportLog.Status.FAILED,
                total_rows=len(rows),
                created_count=0,
                skipped_count=0,
                error_count=1,
                errors=failure_errors,
                dry_run=False,
                imported_by=request.user,
            )
            try:
                notify_admins(
                    school=request.school,
                    subject=f"Import failed: {filename}",
                    message=(
                        f"Import of {filename} failed. No records from this file were saved. "
                        "Check the file and try again."
                    ),
                    reference=f"import:{log.id}",
                    url=reverse("data_import:import"),
                )
            except Exception:
                logger.exception("Failed to notify admins of import failure")
        else:
            try:
                notify_admins(
                    school=request.school,
                    subject=f"Import complete: {result['created']} {import_type} records",
                    message=(
                        f"Import of {filename}: {result['created']} created, "
                        f"{result['skipped']} skipped, {len(result['errors'])} errors."
                    ),
                    reference=f"import:{log.id}",
                    url=reverse("data_import:import"),
                )
            except Exception:
                logger.exception("Failed to notify admins of import completion")

        # Clear session data
        request.session.pop("import_data", None)

        context = {
            "log": log,
            "result": result,
            "import_type": import_type,
            "academic_session": academic_session,
            "enrol_students": enrol_students,
            "generate_invoices": generate_invoices,
            "step_state": "complete",
            "logs": _import_logs(request.school),
            "refresh_history": request.headers.get("HX-Request") == "true",
        }
        return _render_step(request, "data_import/partials/_results.html", context)


class DataImportTemplateDownloadView(RoleRequiredMixin, View):
    """Serve downloadable CSV template files."""

    allowed_roles = [Roles.ADMIN]

    def get(self, request, type):
        if type not in TEMPLATES:
            messages.error(request, "Invalid template type.")
            return redirect("data_import:import")

        content = TEMPLATES[type]
        from core.utils import csv_response

        response = csv_response(f"{type}_template.csv")
        response.write(content)
        return response
