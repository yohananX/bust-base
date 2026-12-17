"""Results publication and review views for school admin portal."""

from django.shortcuts import render, get_object_or_404, redirect, reverse
from urllib.parse import urlencode
from django.views.generic.base import View
from django.contrib import messages
from django.db.models import Count, Q
from django.utils import timezone

from accounts.mixins import RoleRequiredMixin
from accounts.models import Roles
from core.models import Term
from academics.models import Score, Subject, TeacherAssignment
from students.models import ClassOffering, SchoolClass


class PublishResultsView(RoleRequiredMixin, View):
    """List terms and toggle results publication."""

    allowed_roles = [Roles.ADMIN]

    def get(self, request):
        school = request.school
        terms = Term.for_current_session(school)

        # Annotate terms with moderation stats
        terms_with_stats = []
        for term in terms:
            score_counts = Score.objects.filter(school=school, term=term).aggregate(
                total=Count("id"),
                pending=Count(
                    "id", filter=Q(moderation_status=Score.MODERATION_PENDING)
                ),
                approved=Count(
                    "id", filter=Q(moderation_status=Score.MODERATION_APPROVED)
                ),
                rejected=Count(
                    "id", filter=Q(moderation_status=Score.MODERATION_REJECTED)
                ),
            )
            terms_with_stats.append(
                {
                    "term": term,
                    "total_scores": score_counts["total"],
                    "pending_count": score_counts["pending"],
                    "approved_count": score_counts["approved"],
                    "rejected_count": score_counts["rejected"],
                }
            )

        return render(
            request,
            "school_admin/publish_results.html",
            {
                "terms": terms_with_stats,
            },
        )

    def post(self, request):
        school = request.school
        term_id = request.POST.get("term_id")
        action = request.POST.get("action", "")  # 'publish' or 'unpublish'

        if not term_id or action not in ("publish", "unpublish"):
            messages.error(request, "Invalid request.")
            return redirect("school_admin:publish_results")

        term = get_object_or_404(Term, school=school, pk=term_id)

        if action == "publish":
            from academics.services import publish_results

            updated, msg = publish_results(
                term, school=school, request_user=request.user
            )
            if updated:
                messages.success(request, msg)
            else:
                messages.info(request, msg)

        elif action == "unpublish":
            from academics.services import unpublish_results

            updated, msg = unpublish_results(
                term, school=school, request_user=request.user
            )
            if updated:
                messages.success(request, msg)
            else:
                messages.info(request, msg)

        return redirect("school_admin:publish_results")


class ResultReviewView(RoleRequiredMixin, View):
    """Review and moderate individual student scores per term/class."""

    allowed_roles = [Roles.ADMIN]

    def get(self, request):
        school = request.school
        term_id = request.GET.get("term_id")
        class_id = request.GET.get("class_id")
        subject_id = request.GET.get("subject_id") or ""
        status_filter = request.GET.get("status", "all")
        q = request.GET.get("q", "").strip()

        terms = Term.for_current_session(school)

        # Default to the current active term when none is explicitly selected,
        # so the review page always shows content on load.
        if not term_id:
            current = Term.objects.filter(school=school, is_current=True).first()
            if current:
                term_id = str(current.pk)

        # Get classes that have scores in selected term
        classes = SchoolClass.objects.none()
        selected_term = None
        selected_class = None
        class_summary = []
        matrix = []
        subjects = []
        subject_options = []
        subject_pending = {}
        class_teachers = []
        teacher_by_subject = {}

        if term_id:
            selected_term = get_object_or_404(Term, school=school, pk=term_id)

            # Find classes with scores in this term
            class_ids = (
                Score.objects.filter(school=school, term=selected_term)
                .values_list(
                    "class_subject__class_offering__school_class_id", flat=True
                )
                .distinct()
            )
            classes = SchoolClass.objects.filter(
                school=school, pk__in=list(class_ids)
            ).order_by("academic_stage__display_order", "name")

            if class_id:
                selected_class = get_object_or_404(
                    SchoolClass, school=school, pk=class_id
                )
                selected_offering = get_object_or_404(
                    ClassOffering.objects.select_related(
                        "school_class", "academic_session"
                    ),
                    school=school,
                    school_class=selected_class,
                    academic_session=selected_term.session,
                )

                # Teachers assigned to the exact offering and configuration.
                class_assignments = TeacherAssignment.objects.filter(
                    school=school,
                    class_subject__class_offering=selected_offering,
                ).select_related("teacher", "class_subject__subject")
                teacher_by_subject = {}
                for assignment in class_assignments:
                    teacher_by_subject.setdefault(assignment.subject_id, []).append(
                        assignment.teacher.get_full_name()
                        or assignment.teacher.username
                    )
                class_teachers = sorted(
                    {name for names in teacher_by_subject.values() for name in names}
                )

                # Subject filter options are scoped to the selected class
                subject_options = list(
                    Subject.objects.filter(
                        school=school,
                        class_subjects__class_offering=selected_offering,
                        class_subjects__scores__term=selected_term,
                    )
                    .distinct()
                    .order_by("name")
                )

                # Get all scores for this term + class
                scores = (
                    Score.objects.filter(
                        school=school,
                        term=selected_term,
                        class_subject__class_offering=selected_offering,
                    )
                    .select_related(
                        "student__user",
                        "class_subject__subject",
                        "entered_by",
                        "moderated_by",
                    )
                    .order_by(
                        "student__admission_number", "class_subject__subject__name"
                    )
                )

                if subject_id:
                    scores = scores.filter(class_subject__subject_id=subject_id)

                # Student search: split into tokens so "Adaeze Adewale" works
                if q:
                    tokens = [t for t in q.split() if t]
                    q_filter = Q()
                    for token in tokens:
                        q_filter &= (
                            Q(student__user__first_name__icontains=token)
                            | Q(student__user__last_name__icontains=token)
                            | Q(student__admission_number__icontains=token)
                        )
                    scores = scores.filter(q_filter)

                # Build the students × subjects matrix
                matrix = {}
                student_order = {}
                for score in scores:
                    matrix[(score.student_id, score.subject_id)] = score
                    student_order.setdefault(
                        score.student_id, score.student.admission_number
                    )

                student_ids = sorted(student_order, key=lambda sid: student_order[sid])
                subjects = list({score.subject for score in scores})
                subjects.sort(key=lambda s: s.name)

                subject_pending = {}
                for subject in subjects:
                    subject_pending[subject.id] = sum(
                        1
                        for score in scores
                        if score.subject_id == subject.id
                        and score.moderation_status == Score.MODERATION_PENDING
                    )
                subjects = [
                    {
                        "subject": s,
                        "pending_count": subject_pending[s.id],
                        "teacher": " / ".join(teacher_by_subject.get(s.id, [])) or None,
                    }
                    for s in subjects
                ]

                rows = []
                for student_id in student_ids:
                    student_scores = [s for s in scores if s.student_id == student_id]
                    student = student_scores[0].student
                    cells = []
                    pending_count = 0
                    for subject in [s["subject"] for s in subjects]:
                        score = matrix.get((student_id, subject.id))
                        if (
                            score
                            and score.moderation_status == Score.MODERATION_PENDING
                        ):
                            pending_count += 1
                        cells.append(score)
                    rows.append(
                        {
                            "student": student,
                            "cells": cells,
                            "pending_count": pending_count,
                        }
                    )
            else:
                # Show summary per class
                assignments = TeacherAssignment.objects.filter(
                    school=school,
                    class_subject__class_offering__school_class__in=classes,
                    class_subject__class_offering__academic_session=selected_term.session,
                ).select_related(
                    "teacher", "class_subject__class_offering__school_class"
                )
                teachers_by_class = {}
                for assignment in assignments:
                    teachers_by_class.setdefault(assignment.school_class_id, []).append(
                        assignment.teacher.get_full_name()
                        or assignment.teacher.username
                    )

                for cls in classes:
                    counts = Score.objects.filter(
                        school=school,
                        term=selected_term,
                        class_subject__class_offering__school_class=cls,
                        class_subject__class_offering__academic_session=selected_term.session,
                    ).aggregate(
                        total=Count("id"),
                        pending=Count(
                            "id", filter=Q(moderation_status=Score.MODERATION_PENDING)
                        ),
                        approved=Count(
                            "id", filter=Q(moderation_status=Score.MODERATION_APPROVED)
                        ),
                        rejected=Count(
                            "id", filter=Q(moderation_status=Score.MODERATION_REJECTED)
                        ),
                    )
                    class_summary.append(
                        {
                            "class": cls,
                            "total_scores": counts["total"],
                            "pending_count": counts["pending"],
                            "approved_count": counts["approved"],
                            "rejected_count": counts["rejected"],
                            "teachers": sorted(set(teachers_by_class.get(cls.pk, []))),
                        }
                    )

        template = (
            "school_admin/_review_results.html"
            if request.headers.get("HX-Request")
            else "school_admin/review_results.html"
        )
        return render(
            request,
            template,
            {
                "terms": terms,
                "classes": classes,
                "selected_term": selected_term,
                "selected_class": selected_class,
                "class_summary": class_summary,
                "matrix": rows if selected_class else [],
                "subjects": subjects,
                "subject_options": subject_options,
                "selected_subject_id": int(subject_id)
                if subject_id.isdigit()
                else None,
                "selected_subject_name": (
                    next(
                        (s.name for s in subject_options if str(s.pk) == subject_id),
                        None,
                    )
                    if subject_id.isdigit()
                    else None
                ),
                "class_teachers": class_teachers if selected_class else [],
                "subject_teacher": (
                    " / ".join(teacher_by_subject.get(int(subject_id), [])) or None
                    if subject_id.isdigit()
                    else None
                ),
                "status_filter": status_filter
                if status_filter in ("all", "pending", "approved", "rejected")
                else "all",
                "q": q,
            },
        )

    def post(self, request):
        school = request.school
        score_id = request.POST.get("score_id")
        action = request.POST.get("action")
        term_id = request.POST.get("term_id")
        class_id = request.POST.get("class_id")
        subject_id = request.POST.get("subject_id")
        student_id = request.POST.get("student_id")

        def _recompute(class_offering, term):
            """Rebuild positions + term summaries for a class/term.

            Called after any moderation mutation so rejected scores drop out
            of rankings and approved ones take their place immediately.
            """
            from academics.ranking import recompute_offering_results

            recompute_offering_results(class_offering, term)

        def _redirect():
            redirect_url = reverse("school_admin:review_results")
            params = {}
            if term_id:
                params["term_id"] = term_id
            if class_id:
                params["class_id"] = class_id
            if subject_id:
                params["subject_id"] = subject_id
            if request.POST.get("status"):
                params["status"] = request.POST["status"]
            if request.POST.get("q"):
                params["q"] = request.POST["q"]
            return redirect(
                f"{redirect_url}?{urlencode(params)}" if params else redirect_url
            )

        def _moderate_pending(queryset, status, term, offering):
            """Apply a terminal moderation status to PENDING scores via
            per-row saves so AuditLog signals record every change."""
            from django.db import transaction

            count = 0
            with transaction.atomic():
                for score in queryset.select_related("class_subject"):
                    score.moderation_status = status
                    score.moderated_by = request.user
                    score.moderated_at = timezone.now()
                    score.save(
                        update_fields=[
                            "moderation_status",
                            "moderated_by",
                            "moderated_at",
                        ]
                    )
                    count += 1
            if count:
                _recompute(offering, term)
            return count

        if action in ("approve", "reject") and score_id:
            score = get_object_or_404(
                Score.objects.select_related(
                    "class_subject__subject",
                    "class_subject__class_offering",
                ),
                school=school,
                pk=score_id,
            )

            if score.moderation_status != Score.MODERATION_PENDING:
                messages.error(
                    request,
                    "Only pending scores can be approved or rejected.",
                )
                return _redirect()

            new_status = (
                Score.MODERATION_APPROVED
                if action == "approve"
                else Score.MODERATION_REJECTED
            )
            score.moderation_status = new_status
            verb = "approved" if action == "approve" else "rejected"
            messages.success(
                request, f"Score {verb} for {score.student} - {score.subject}."
            )

            score.moderated_by = request.user
            score.moderated_at = timezone.now()
            score.save(
                update_fields=["moderation_status", "moderated_by", "moderated_at"]
            )

            _recompute(score.class_subject.class_offering, score.term)

        elif action == "approve_all":
            if term_id and class_id:
                school_class = get_object_or_404(
                    SchoolClass, school=school, pk=class_id
                )
                term = get_object_or_404(Term, school=school, pk=term_id)
                offering = get_object_or_404(
                    ClassOffering,
                    school=school,
                    school_class=school_class,
                    academic_session=term.session,
                )
                updated = _moderate_pending(
                    Score.objects.filter(
                        school=school,
                        term_id=term_id,
                        class_subject__class_offering=offering,
                        moderation_status=Score.MODERATION_PENDING,
                    ),
                    Score.MODERATION_APPROVED,
                    term,
                    offering,
                )
                messages.success(request, f"{updated} pending scores approved.")
            else:
                messages.error(request, "Missing term or class information.")

        elif action in ("approve_subject", "reject_subject"):
            if term_id and class_id and subject_id:
                school_class = get_object_or_404(
                    SchoolClass, school=school, pk=class_id
                )
                term = get_object_or_404(Term, school=school, pk=term_id)
                offering = get_object_or_404(
                    ClassOffering,
                    school=school,
                    school_class=school_class,
                    academic_session=term.session,
                )
                updated = _moderate_pending(
                    Score.objects.filter(
                        school=school,
                        term_id=term_id,
                        class_subject__subject_id=subject_id,
                        class_subject__class_offering=offering,
                        moderation_status=Score.MODERATION_PENDING,
                    ),
                    Score.MODERATION_APPROVED
                    if action == "approve_subject"
                    else Score.MODERATION_REJECTED,
                    term,
                    offering,
                )
                verb = "approved" if action == "approve_subject" else "rejected"
                messages.success(
                    request, f"{updated} pending scores {verb} for this subject."
                )
            else:
                messages.error(request, "Missing term, class or subject information.")

        elif action in ("approve_student", "reject_student"):
            if term_id and class_id and student_id:
                school_class = get_object_or_404(
                    SchoolClass, school=school, pk=class_id
                )
                term = get_object_or_404(Term, school=school, pk=term_id)
                offering = get_object_or_404(
                    ClassOffering,
                    school=school,
                    school_class=school_class,
                    academic_session=term.session,
                )
                updated = _moderate_pending(
                    Score.objects.filter(
                        school=school,
                        term_id=term_id,
                        student_id=student_id,
                        class_subject__class_offering=offering,
                        moderation_status=Score.MODERATION_PENDING,
                    ),
                    Score.MODERATION_APPROVED
                    if action == "approve_student"
                    else Score.MODERATION_REJECTED,
                    term,
                    offering,
                )
                verb = "approved" if action == "approve_student" else "rejected"
                messages.success(
                    request, f"{updated} pending scores {verb} for this student."
                )
            else:
                messages.error(request, "Missing term, class or student information.")

        else:
            messages.error(request, "Invalid request.")

        return _redirect()
