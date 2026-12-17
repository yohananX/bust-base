from django.db import transaction
from django.http import HttpResponse, HttpResponseForbidden
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.generic.base import View
from django.contrib import messages
from django.utils.cache import patch_cache_control, patch_vary_headers

from accounts.mixins import RoleRequiredMixin
from accounts.models import Roles
from academics.assignment_dashboard import build_teacher_workspace
from academics.models import Score, TeacherAssignment
from core.models import Term
from students.models import ClassEnrollment


VALID_SCORE_FIELDS = {"exam_score"}


def _score_owned_by_teacher(score, user, assignment_pk=None):
    """Return True for the exact teacher/configuration assignment."""
    return TeacherAssignment.objects.filter(
        pk=assignment_pk,
        school=score.school,
        teacher=user,
        class_subject=score.class_subject,
        class_subject__class_offering__academic_session=score.term.session,
    ).exists()


def _valid_score_fields(school):
    """Return the set of valid score field names for a school."""
    fields = set(VALID_SCORE_FIELDS)
    for key in school.score_component_maxima() or {}:
        if key != "exam_score":
            fields.add(key)
    return fields


ALL_COMPLETE_TOAST = (
    "All assignments fully graded — every student in your classes has "
    "complete marks for the current term."
)


def _current_term(school):
    return (
        Term.objects.filter(school=school, is_current=True)
        .select_related("session")
        .first()
    )


def _recent_scores(request, term, assignments):
    """The five most recently touched scores, scoped to this teacher's work."""
    if not term or not assignments:
        return []
    return (
        Score.objects.filter(
            school=request.school,
            entered_by=request.user,
            term=term,
            class_subject_id__in=[
                assignment.class_subject_id for assignment in assignments
            ],
        )
        .select_related(
            "student__user",
            "class_subject__subject",
            "class_subject__class_offering__school_class",
        )
        .order_by("-updated_at", "-pk")[:5]
    )


def _queue_rows(class_summaries, limit=5):
    """Classes with unfinished scoring, most outstanding work first."""
    pending = [row for row in class_summaries if row["pending_count"]]
    pending.sort(key=lambda row: row["pending_count"], reverse=True)
    return pending[:limit]


class TeacherAssignmentsView(RoleRequiredMixin, View):
    """The full, searchable workspace for finding and scoring assignments."""

    allowed_roles = [Roles.TEACHER]

    def get(self, request):
        term = _current_term(request.school)
        context = build_teacher_workspace(
            request.school, request.user, term, request.GET
        )
        context["browser_url"] = request.path
        is_htmx = request.headers.get(
            "HX-Request"
        ) == "true" and not request.headers.get("HX-History-Restore-Request")
        template = (
            "academics/teacher/_assignment_browser.html"
            if is_htmx
            else "academics/teacher/assignments.html"
        )
        status = 200 if context["filters_valid"] else 400
        response = render(request, template, context, status=status)
        patch_vary_headers(response, ["HX-Request"])
        patch_cache_control(response, private=True, no_store=True)
        return response


class TeacherAssignmentListView(RoleRequiredMixin, View):
    """Landing overview: term status, what needs scoring, and recent activity.

    The full directory lives on My Assignments; this page answers only
    "what should I do next".
    """

    allowed_roles = [Roles.TEACHER]

    def get(self, request):
        term = _current_term(request.school)
        context = build_teacher_workspace(request.school, request.user, term, {})
        context["browser_url"] = reverse("teacher_assignments")
        context["queue"] = _queue_rows(context["class_summaries"])
        context["recent_scores"] = _recent_scores(request, term, context["assignments"])
        if context["all_complete"] and not request.session.get(
            "_teacher_all_complete_toast"
        ):
            request.session["_teacher_all_complete_toast"] = True
            messages.success(request, ALL_COMPLETE_TOAST)
        response = render(request, "academics/teacher/assignment_list.html", context)
        patch_vary_headers(response, ["HX-Request"])
        patch_cache_control(response, private=True, no_store=True)
        return response


class TeacherScoreGridView(RoleRequiredMixin, View):
    """Displays a grid of scores for students in a given assignment.

    GET returns existing scores only. Use POST to ensure score rows exist
    for all enrolled students (idempotent).
    """

    allowed_roles = [Roles.TEACHER]

    def get(self, request, pk):
        assignment = get_object_or_404(
            TeacherAssignment.objects.select_related(
                "class_subject__subject",
                "class_subject__class_offering__school_class",
                "class_subject__class_offering__academic_session",
            ),
            pk=pk,
        )
        if (
            assignment.school_id != request.school.pk
            or assignment.teacher_id != request.user.pk
        ):
            return HttpResponseForbidden("Not your assignment")

        current_term = get_object_or_404(
            Term,
            school=request.school,
            is_current=True,
            session=assignment.session,
        )

        enrollments = ClassEnrollment.objects.filter(
            school=request.school,
            class_offering=assignment.class_offering,
        ).select_related("student", "student__user")

        # Load existing scores only; do NOT create placeholders on GET.
        # TeacherScoreEnsureView (POST) creates missing rows.
        scores = Score.objects.filter(
            school=request.school,
            class_subject=assignment.class_subject,
            term=current_term,
            student__in=[e.student_id for e in enrollments],
        ).select_related("student", "student__user")

        # Build a list in enrollment order for template
        score_by_student = {s.student_id: s for s in scores}
        scores = [score_by_student[e.student_id] for e in enrollments if e.student_id in score_by_student]

        scores.sort(
            key=lambda score: (
                score.moderation_status != Score.MODERATION_REJECTED,
                score.is_complete,
                score.student.admission_number,
            )
        )

        score_limits = request.school.score_component_maxima()
        test_columns = [k for k in score_limits if k != "exam_score"]

        return render(
            request,
            "academics/teacher/score_grid.html",
            {
                "assignment": assignment,
                "scores": scores,
                "term": current_term,
                "score_limits": score_limits,
                "total_max": request.school.total_score_max(),
                "test_columns_count": len(test_columns),
                "rejected_count": sum(
                    1
                    for s in scores
                    if s.moderation_status == Score.MODERATION_REJECTED
                ),
            },
        )

    def post(self, request, pk):
        """Ensure score rows exist for all enrolled students (idempotent).

        Returns the same grid with all scores present.
        """
        assignment = get_object_or_404(
            TeacherAssignment.objects.select_related(
                "class_subject__subject",
                "class_subject__class_offering__school_class",
                "class_subject__class_offering__academic_session",
            ),
            pk=pk,
        )
        if (
            assignment.school_id != request.school.pk
            or assignment.teacher_id != request.user.pk
        ):
            return HttpResponseForbidden("Not your assignment")

        current_term = get_object_or_404(
            Term,
            school=request.school,
            is_current=True,
            session=assignment.session,
        )

        enrollments = ClassEnrollment.objects.filter(
            school=request.school,
            class_offering=assignment.class_offering,
        ).select_related("student", "student__user")

        with transaction.atomic():
            for enrollment in enrollments:
                Score.objects.get_or_create(
                    student=enrollment.student,
                    class_subject=assignment.class_subject,
                    term=current_term,
                    defaults={
                        "school": request.school,
                        "entered_by": request.user,
                    },
                )

        # Reuse GET logic to render the grid with all scores now present
        return self.get(request, pk)



class TeacherScoreUpdateView(RoleRequiredMixin, View):
    """Handles AJAX-style updates to individual score fields."""

    allowed_roles = [Roles.TEACHER]

    def post(self, request, pk, score_pk):
        from core.toasts import attach_toast

        score = get_object_or_404(
            Score.objects.select_related(
                "student",
                "term__session",
                "class_subject__class_offering",
            ),
            pk=score_pk,
            school=request.school,
        )

        if not _score_owned_by_teacher(score, request.user, assignment_pk=pk):
            resp = HttpResponseForbidden("Not your assignment")
            return attach_toast(resp, "Not your assignment", "error")

        # Published terms are an official record: teachers may no longer edit
        # their scores, even while their assignment still spans the session.
        if score.term.results_published:
            msg = "Results for this term have been published and cannot be edited."
            resp = HttpResponseForbidden(msg)
            return attach_toast(resp, msg, "error")

        # htmx sends the field name as the POST key (e.g. test_1=8)
        field_name = None
        raw_value = None
        valid_fields = _valid_score_fields(request.school)
        for key in request.POST:
            if key in valid_fields:
                field_name = key
                raw_value = request.POST.get(key, "").strip()
                break

        if field_name is None:
            resp = HttpResponse("Invalid field", status=400)
            return attach_toast(resp, "Invalid field", "error")

        if raw_value == "":
            value = None
        else:
            try:
                value = int(raw_value)
            except (ValueError, TypeError):
                resp = HttpResponse("Value must be a whole number", status=400)
                return attach_toast(resp, "Value must be a whole number", "error")

        max_value = request.school.score_component_maxima()[field_name]
        if value is not None and (value < 0 or value > max_value):
            msg = f"{field_name.replace('_', ' ').title()} must be between 0 and {max_value}"
            resp = HttpResponse(msg, status=400)
            return attach_toast(resp, msg, "error")

        base_fields = {"test_1", "test_2", "test_3", "exam_score"}
        if field_name in base_fields:
            setattr(score, field_name, value)
            score.save(update_fields=[field_name, "entered_by", "updated_at"])
        else:
            extra = dict(score.extra_tests or {})
            extra[field_name] = value
            score.extra_tests = extra
            score.save(update_fields=["extra_tests", "entered_by", "updated_at"])

        display_value = value if value is not None else ""

        # Build the primary response: return an <input> so the teacher can keep editing
        update_url = reverse("score_update", args=[pk, score.pk])
        input_classes = (
            "w-14 text-center border border-gray-300 rounded px-1 py-1 "
            "tabular-nums text-sm focus:border-[#B8863A] focus:ring-1 "
            "focus:ring-[#B8863A] outline-none"
        )
        primary = (
            f'<input type="number" min="0" max="{max_value}" value="{display_value}"'
            f' hx-post="{update_url}"'
            f' hx-trigger="blur" hx-target="closest td"'
            f' name="{field_name}"'
            f' class="{input_classes}">'
        )

        # Build OOB swap for Total cell
        total = score.total_score
        total_content = f"<span>{total}</span>"

        # Build OOB swap for Status cell (matches score_grid.html badges)
        def _status_badge(color, text):
            dot = f'<span class="w-1.5 h-1.5 rounded-full bg-{color} mr-1.5"></span>'
            return (
                f'<span class="inline-flex items-center px-2.5 py-0.5 rounded-full text-xs '
                f'font-medium bg-{color}-tint text-{color} border border-line">'
                f"{dot}{text}</span>"
            )

        if score.moderation_status == Score.MODERATION_REJECTED:
            status_html = _status_badge("danger", "Rejected by Admin")
        elif score.moderation_status == Score.MODERATION_APPROVED:
            status_html = _status_badge("success", "Approved")
        elif score.is_complete:
            status_html = _status_badge("warning", "Awaiting Review")
        elif score.passed is None:
            status_html = _status_badge("info", "Pending")
        elif score.passed:
            status_html = _status_badge("success", "Pass")
        else:
            status_html = _status_badge("danger", "Fail")

        # Combine: primary response + OOB swaps
        row_class = "border-t border-gray-100 hover:bg-gray-50/70 transition-colors"
        if score.moderation_status == Score.MODERATION_REJECTED:
            row_class += " row-rejected"
        response_html = (
            f"{primary}"
            f'<div id="total-{score.pk}" hx-swap-oob="innerHTML">{total_content}</div>'
            f'<div id="status-{score.pk}" hx-swap-oob="innerHTML">{status_html}</div>'
            f'<script id="row-script-{score.pk}" hx-swap-oob="outerHTML">'
            f'var el=document.getElementById("score-row-{score.pk}");'
            f'if(el)el.className="{row_class}";'
            f"</script>"
        )
        response = HttpResponse(response_html)
        return attach_toast(response, "Score saved.", "success")
