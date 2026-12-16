"""Authenticated, tenant-scoped serving for uploaded media.

Replaces django.views.static.serve in every environment. Paths are resolved
against MEDIA_ROOT with safe_join and authorised by prefix:

- ``school_logos/``  public read-only image paths (used on the login page).
- ``fees/proofs/``  same-school ADMIN, or the parent/student linked to the
  Payment that owns the proof.
- ``passports/``    same-school ADMIN/TEACHER, or a user's own passport and a
  parent's linked children's passports.

Everything else, including orphaned files and cross-tenant hits, returns 404
so filenames cannot be enumerated.
"""

import mimetypes
import os
import posixpath

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import SuspiciousFileOperation
from django.http import FileResponse, Http404
from django.utils._os import safe_join
from django.views.decorators.http import require_safe

from accounts.models import Roles
from fees.models import Payment
from students.models import Student, StudentGuardianLink

_LOGO_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
_PRIVATE_CACHE = "private, no-store"
_PUBLIC_CACHE = "public, max-age=300"


def _not_found():
    raise Http404


def _serve_file(file_path, *, cache_control):
    content_type, _ = mimetypes.guess_type(file_path)
    response = FileResponse(
        open(file_path, "rb"),
        content_type=content_type or "application/octet-stream",
    )
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = cache_control
    return response


def _safe_media_path(raw_path):
    """Normalise and validate a media path, returning (normalised, file_path)."""
    if not raw_path or "\x00" in raw_path or "\\" in raw_path:
        _not_found()

    normalized = posixpath.normpath(raw_path)
    if (
        normalized in ("", ".")
        or normalized.startswith("/")
        or normalized.startswith("../")
        or normalized == ".."
    ):
        _not_found()

    try:
        file_path = safe_join(settings.MEDIA_ROOT, normalized)
    except SuspiciousFileOperation:
        _not_found()

    if not os.path.isfile(file_path):
        _not_found()

    return normalized, file_path


def _current_school(request):
    """Return the authenticated user's school, or None when not tenant-bound."""
    user = request.user
    if not user.is_authenticated or user.school_id is None:
        return None
    school = getattr(request, "school", None)
    if school is None or school.pk != user.school_id:
        return None
    return school


def _can_view_proof(request, school, normalized):
    user = request.user
    payments = list(
        Payment.objects.filter(proof_image=normalized, school=school).select_related(
            "invoice", "lesson_enrollment"
        )
    )
    if not payments:
        return False
    if user.role == Roles.ADMIN:
        return True
    if user.role not in (Roles.PARENT, Roles.STUDENT):
        return False

    student_ids = set()
    for payment in payments:
        if payment.student_id:
            student_ids.add(payment.student_id)
        if payment.invoice_id and payment.invoice and payment.invoice.student_id:
            student_ids.add(payment.invoice.student_id)
        if (
            payment.lesson_enrollment_id
            and payment.lesson_enrollment
            and payment.lesson_enrollment.student_id
        ):
            student_ids.add(payment.lesson_enrollment.student_id)
    if not student_ids:
        return False

    if user.role == Roles.STUDENT:
        return Student.objects.filter(
            school=school, pk__in=student_ids, user=user
        ).exists()

    return StudentGuardianLink.objects.filter(
        school=school, guardian=user, student_id__in=student_ids
    ).exists()


def _can_view_passport(request, school, normalized):
    user = request.user
    User = get_user_model()
    students = list(Student.objects.filter(passport=normalized))
    users = list(User.objects.filter(passport=normalized))
    if not students and not users:
        return False

    owner_school_ids = {s.school_id for s in students} | {u.school_id for u in users}
    if owner_school_ids != {school.pk}:
        return False

    if user.role in (Roles.ADMIN, Roles.TEACHER):
        return True

    student_user_ids = {s.user_id for s in students if s.user_id}
    owner_user_ids = {u.pk for u in users}

    if user.role == Roles.STUDENT:
        return user.pk in owner_user_ids or user.pk in student_user_ids
    if user.role == Roles.PARENT:
        if user.pk in owner_user_ids:
            return True
        linked_students = StudentGuardianLink.objects.filter(
            school=school, guardian=user
        ).values_list("student_id", "student__user_id")
        linked_student_ids = {sid for sid, _ in linked_students}
        linked_user_ids = {uid for _, uid in linked_students if uid}
        if any(s.pk in linked_student_ids for s in students):
            return True
        return bool(owner_user_ids & linked_user_ids)
    return False


@require_safe
def serve_media(request, path):
    """Serve uploaded media with prefix-based, fail-closed authorisation."""
    normalized, file_path = _safe_media_path(path)

    if normalized.startswith("school_logos/"):
        ext = os.path.splitext(normalized)[1].lower()
        if ext not in _LOGO_EXTENSIONS:
            _not_found()
        return _serve_file(file_path, cache_control=_PUBLIC_CACHE)

    if normalized.startswith("fees/proofs/"):
        school = _current_school(request)
        if school is None or not _can_view_proof(request, school, normalized):
            _not_found()
        return _serve_file(file_path, cache_control=_PRIVATE_CACHE)

    if normalized.startswith("passports/"):
        school = _current_school(request)
        if school is None or not _can_view_passport(request, school, normalized):
            _not_found()
        return _serve_file(file_path, cache_control=_PRIVATE_CACHE)

    _not_found()
