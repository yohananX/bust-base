"""Academic management views for school admin portal."""

from django.shortcuts import render, redirect, get_object_or_404
from django.views.generic.base import View
from django.db import transaction
from django.db.models import Q
from django.contrib import messages
from django.db.models.deletion import ProtectedError
from django.urls import reverse
from django.utils.cache import patch_cache_control, patch_vary_headers

from accounts.mixins import RoleRequiredMixin
from accounts.models import Roles, User
from academics.models import ClassSubject, Subject, TeacherAssignment, Score
from core.toasts import attach_toast
from school_admin.assignment_board import (
    assignment_board_url,
    build_assignment_board,
)
from school_admin.assignment_forms import (
    AssignmentAddForm,
    AssignmentClearForm,
    AssignmentContextForm,
)
from students.models import ClassOffering, SchoolClass


class SubjectListView(RoleRequiredMixin, View):
    """List all subjects with search, filter, and inline CRUD actions."""

    allowed_roles = [Roles.ADMIN]

    def get(self, request):
        school = request.school
        subjects = (
            Subject.objects.filter(school=school)
            .prefetch_related(
                "class_offerings__school_class",
                "class_offerings__academic_session",
            )
            .order_by("name")
        )

        q = request.GET.get("q", "")
        offering_id = request.GET.get("offering_id", "")
        if q:
            subjects = subjects.filter(Q(name__icontains=q) | Q(code__icontains=q))
        if offering_id:
            subjects = subjects.filter(class_offerings__id=offering_id)

        offerings = (
            ClassOffering.objects.filter(school=school)
            .select_related("school_class", "academic_session")
            .order_by("-academic_session__start_date", "school_class__name")
        )

        context = {
            "subjects": subjects,
            "q": q,
            "offerings": offerings,
            "filter_offering": offering_id,
        }
        return render(request, "school_admin/subject_list.html", context)


class SubjectCreateView(RoleRequiredMixin, View):
    """Create a new subject."""

    allowed_roles = [Roles.ADMIN]

    def get(self, request):
        context = {"is_edit": False}
        return render(request, "school_admin/subject_form.html", context)

    def post(self, request):
        school = request.school
        name = request.POST.get("name", "").strip()
        code = request.POST.get("code", "").strip()
        pass_mark = request.POST.get("pass_mark", "").strip()

        if not name or not code:
            messages.error(request, "Name and code are required.")
            return redirect("school_admin:subject_create")

        if Subject.objects.filter(school=school, code__iexact=code).exists():
            messages.error(request, f'A subject with code "{code}" already exists.')
            return redirect("school_admin:subject_create")

        try:
            pass_mark = int(pass_mark) if pass_mark else None
        except (ValueError, TypeError):
            messages.error(request, "Default pass mark must be a whole number.")
            return redirect("school_admin:subject_create")
        if pass_mark is not None and not 0 <= pass_mark <= 32767:
            messages.error(request, "Default pass mark must be between 0 and 32767.")
            return redirect("school_admin:subject_create")

        Subject.objects.create(
            school=school,
            name=name,
            code=code,
            pass_mark=pass_mark,
        )

        messages.success(
            request,
            f'Subject "{name}" created. Configure it from a specific class offering.',
        )
        return redirect("school_admin:subject_list")


class SubjectEditView(RoleRequiredMixin, View):
    """Edit an existing subject."""

    allowed_roles = [Roles.ADMIN]

    def get(self, request, pk):
        school = request.school
        subject_obj = get_object_or_404(Subject, pk=pk, school=school)

        context = {
            "is_edit": True,
            "subject": subject_obj,
        }
        return render(request, "school_admin/subject_form.html", context)

    def post(self, request, pk):
        school = request.school
        subject_obj = get_object_or_404(Subject, pk=pk, school=school)

        name = request.POST.get("name", "").strip()
        code = request.POST.get("code", "").strip()
        pass_mark = request.POST.get("pass_mark", "").strip()

        if not name or not code:
            messages.error(request, "Name and code are required.")
            return redirect("school_admin:subject_edit", pk=pk)

        if (
            Subject.objects.filter(school=school, code__iexact=code)
            .exclude(pk=pk)
            .exists()
        ):
            messages.error(request, f'A subject with code "{code}" already exists.')
            return redirect("school_admin:subject_edit", pk=pk)

        try:
            pass_mark = int(pass_mark) if pass_mark else None
        except (ValueError, TypeError):
            messages.error(request, "Default pass mark must be a whole number.")
            return redirect("school_admin:subject_edit", pk=pk)
        if pass_mark is not None and not 0 <= pass_mark <= 32767:
            messages.error(request, "Default pass mark must be between 0 and 32767.")
            return redirect("school_admin:subject_edit", pk=pk)

        subject_obj.name = name
        subject_obj.code = code
        subject_obj.pass_mark = pass_mark
        subject_obj.save(update_fields=["name", "code", "pass_mark"])

        messages.success(
            request,
            f'Subject "{name}" updated. Existing offering configurations were unchanged.',
        )
        return redirect("school_admin:subject_list")


class SubjectDeleteView(RoleRequiredMixin, View):
    """Delete a subject with warnings if related records exist."""

    allowed_roles = [Roles.ADMIN]

    def get(self, request, pk):
        school = request.school
        subject_obj = get_object_or_404(Subject, pk=pk, school=school)

        has_assignments = TeacherAssignment.objects.filter(
            class_subject__subject=subject_obj
        ).exists()
        has_scores = Score.objects.filter(class_subject__subject=subject_obj).exists()
        has_configurations = ClassSubject.objects.filter(subject=subject_obj).exists()

        context = {
            "subject": subject_obj,
            "has_assignments": has_assignments,
            "has_scores": has_scores,
            "has_configurations": has_configurations,
        }
        return render(request, "school_admin/subject_confirm_delete.html", context)

    def post(self, request, pk):
        school = request.school
        subject_obj = get_object_or_404(Subject, pk=pk, school=school)
        name = subject_obj.name

        if ClassSubject.objects.filter(subject=subject_obj).exists():
            messages.error(
                request,
                "This subject has class-offering configurations. Remove only "
                "unused configurations; historical configurations are protected.",
            )
            return redirect("school_admin:subject_list")
        try:
            subject_obj.delete()
        except ProtectedError:
            messages.error(request, "This subject is protected by academic history.")
        else:
            messages.success(request, f'Subject "{name}" deleted successfully.')
        return redirect("school_admin:subject_list")


def _private_assignment_response(response):
    patch_vary_headers(response, ["HX-Request"])
    patch_cache_control(response, private=True, no_store=True)
    return response


def _assignment_board_response(
    request, params=None, status=200, form=None, message=None
):
    """Render the board as a full page or an HTMX fragment."""
    context = build_assignment_board(request, params)
    if form is not None:
        context["assignment_form"] = form
        context["composer"]["open"] = True
    template = (
        "school_admin/_assignment_board.html"
        if request.headers.get("HX-Request") == "true"
        else "school_admin/assignment_list.html"
    )
    response = render(request, template, context, status=status)
    if message:
        response = attach_toast(response, message)
    return _private_assignment_response(response)


def _assignment_redirect_url(request, form):
    """Return to the same session, lens, search, teacher, and class."""
    offering = form.cleaned_data.get("offering_id")
    return assignment_board_url(
        session=offering.academic_session if offering else None,
        view=request.POST.get("view"),
        q=(request.POST.get("q") or request.POST.get("teacher_q") or "").strip(),
        teacher=form.cleaned_data.get("teacher_id"),
        offering=offering,
    )


def _assignment_invalid_response(request, form):
    return _assignment_board_response(
        request,
        params=request.POST if request.method == "POST" else request.GET,
        status=400,
        form=form,
    )


def _assignment_changed_response(request, form, message):
    if request.headers.get("HX-Request") == "true":
        # Do not leave a Django message queued after delivering its HTMX toast.
        context = build_assignment_board(request, request.POST)
        context["update_teacher_count"] = True
        return _private_assignment_response(
            attach_toast(
                render(request, "school_admin/_assignment_board.html", context),
                message,
            )
        )
    messages.success(request, message)
    return redirect(_assignment_redirect_url(request, form))


class TeacherAssignmentListView(RoleRequiredMixin, View):
    """One session-scoped board for finding, adding, and removing assignments."""

    allowed_roles = [Roles.ADMIN]

    def get(self, request):
        return _assignment_board_response(request)


class AssignmentDeleteView(RoleRequiredMixin, View):
    allowed_roles = [Roles.ADMIN]

    def post(self, request, pk):
        assignment = get_object_or_404(
            TeacherAssignment.objects.select_related(
                "teacher", "class_subject__class_offering"
            ),
            school=request.school,
            pk=pk,
        )
        form = AssignmentContextForm(
            {
                "teacher_id": assignment.teacher_id,
                "offering_id": assignment.class_offering_id,
                "teacher_q": request.POST.get("teacher_q", ""),
            },
            school=request.school,
        )
        if not form.is_valid():
            return _assignment_invalid_response(request, form)
        with transaction.atomic():
            User.objects.select_for_update().get(
                school=request.school, pk=assignment.teacher_id
            )
            assignment.delete()
        return _assignment_changed_response(
            request, form, "Assignment removed. Student scores were kept."
        )


class AssignmentAddView(RoleRequiredMixin, View):
    allowed_roles = [Roles.ADMIN]

    def post(self, request):
        form = AssignmentAddForm(request.POST, school=request.school)
        if not form.is_valid():
            return _assignment_invalid_response(request, form)
        teacher = form.cleaned_data["teacher_id"]
        offering = form.cleaned_data["offering_id"]
        subjects = form.cleaned_data["class_subject_ids"]
        if form.cleaned_data["action"] == "assign_all":
            subjects = ClassSubject.objects.filter(
                school=request.school,
                class_offering=offering,
                subject__school=request.school,
            )
        created_count = 0
        with transaction.atomic():
            # Serialize this teacher's bulk changes; uniqueness also protects retries.
            User.objects.select_for_update().get(school=request.school, pk=teacher.pk)
            for class_subject in subjects:
                _, created = TeacherAssignment.objects.get_or_create(
                    school=request.school, teacher=teacher, class_subject=class_subject
                )
                created_count += int(created)
        if created_count:
            message = f"{created_count} subject{'s' if created_count != 1 else ''} assigned for {offering.school_class.name}. Existing assignments were kept."
        else:
            message = (
                "No new assignments. All selected subjects are already assigned."
                if subjects
                else "No subjects configured for this class and session. Configure subjects first."
            )
        return _assignment_changed_response(request, form, message)


class AssignmentClearView(RoleRequiredMixin, View):
    """Remove only one teacher's assignments in one offering, never marks."""

    allowed_roles = [Roles.ADMIN]

    def post(self, request):
        form = AssignmentClearForm(request.POST, school=request.school)
        if not form.is_valid():
            return _assignment_invalid_response(request, form)
        teacher = form.cleaned_data["teacher_id"]
        offering = form.cleaned_data["offering_id"]
        with transaction.atomic():
            User.objects.select_for_update().get(school=request.school, pk=teacher.pk)
            count, _ = TeacherAssignment.objects.filter(
                school=request.school,
                teacher=teacher,
                class_subject__class_offering=offering,
            ).delete()
        return _assignment_changed_response(
            request,
            form,
            f"{count} assignment{'s' if count != 1 else ''} removed from {offering.school_class.name}. Subjects and student scores were kept.",
        )


class AssignmentSubjectsPartialView(RoleRequiredMixin, View):
    """Compatibility partial for configured subject selection."""

    allowed_roles = [Roles.ADMIN]

    def get(self, request):
        context = build_assignment_board(request)
        return _private_assignment_response(
            render(request, "school_admin/_composer_subjects.html", context)
        )


class ScoreAdminView(RoleRequiredMixin, View):
    """Read-only grid of scores per class/subject/term."""

    allowed_roles = [Roles.ADMIN]

    def get(self, request):
        school = request.school
        from core.models import Term

        # Filters
        term_id = request.GET.get("term_id", "")
        class_id = request.GET.get("class_id", "")
        subject_id = request.GET.get("subject_id", "")

        scores = Score.objects.filter(school=school)

        if term_id:
            scores = scores.filter(term_id=term_id)
        if class_id and term_id:
            scores = scores.filter(
                class_subject__class_offering__school_class_id=class_id
            )
        elif class_id:
            # A stable class alone spans sessions; require the term to select
            # the exact offering rather than guessing a current session.
            scores = scores.none()
        if subject_id:
            scores = scores.filter(class_subject__subject_id=subject_id)

        scores = scores.select_related(
            "student",
            "student__user",
            "class_subject__subject",
            "class_subject__class_offering",
            "term",
        ).order_by("student__admission_number")

        terms = (
            Term.objects.filter(school=school)
            .select_related("session")
            .order_by("-session__start_date", "start_date")
        )
        classes = SchoolClass.objects.filter(school=school, is_active=True)
        subjects = Subject.objects.filter(school=school).order_by("name")

        context = {
            "scores": scores,
            "terms": terms,
            "classes": classes,
            "subjects": subjects,
            "filter_term": term_id,
            "filter_class": class_id,
            "filter_subject": subject_id,
        }
        return render(request, "school_admin/score_list.html", context)
