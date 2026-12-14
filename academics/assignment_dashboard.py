"""Read-only progress and bounded browsing for both teacher workspaces."""

from collections import defaultdict
from urllib.parse import urlencode

from django.core.paginator import Paginator

from academics.assignment_forms import TeacherAssignmentFilterForm
from academics.models import Score, TeacherAssignment
from students.models import ClassEnrollment


def _filter_query(q="", class_id=None, status="", **extra):
    params = {"q": q, "class_id": class_id, "status": status, **extra}
    return "?" + urlencode(
        {key: value for key, value in params.items() if value not in ("", None)}
    )


def build_teacher_workspace(school, teacher, term, params):
    """Fetch a workload once, then derive progress independently of filters.

    The number of queries is constant: assignments, enrolments, and scores.
    Only the selected six classes or eight subject rows reach the browser.
    """
    assignments = []
    if (
        term
        and term.school_id == getattr(school, "pk", None)
        and teacher.school_id == getattr(school, "pk", None)
    ):
        assignments = list(
            TeacherAssignment.objects.filter(
                school=school,
                teacher=teacher,
                class_subject__school=school,
                class_subject__subject__school=school,
                class_subject__class_offering__school=school,
                class_subject__class_offering__academic_session=term.session,
            )
            .select_related(
                "class_subject__subject",
                "class_subject__class_offering__school_class__academic_stage",
                "class_subject__class_offering__academic_session",
            )
            .order_by(
                "class_subject__class_offering__school_class__academic_stage__display_order",
                "class_subject__class_offering__school_class__name",
                "class_subject__subject__name",
                "pk",
            )
        )

    subjects_by_offering = defaultdict(set)
    assignment_by_subject = {}
    classes = {}
    for assignment in assignments:
        subjects_by_offering[assignment.class_offering_id].add(
            assignment.class_subject_id
        )
        assignment_by_subject[assignment.class_subject_id] = assignment
        classes.setdefault(assignment.school_class_id, assignment.school_class)

    students_by_offering = defaultdict(set)
    entered_by_subject = defaultdict(set)
    complete_by_subject = defaultdict(set)
    complete_by_student = defaultdict(set)
    if assignments:
        for student_id, offering_id in (
            ClassEnrollment.objects.filter(
                school=school,
                session=term.session,
                student__school=school,
                class_offering_id__in=subjects_by_offering,
            )
            .order_by()
            .values_list("student_id", "class_offering_id")
        ):
            students_by_offering[offering_id].add(student_id)
        for score in (
            Score.objects.filter(
                school=school,
                term=term,
                class_subject_id__in=assignment_by_subject,
            )
            .order_by()
            .only(
                "student_id",
                "class_subject_id",
                "test_1",
                "test_2",
                "test_3",
                "exam_score",
                "extra_tests",
            )
        ):
            assignment = assignment_by_subject[score.class_subject_id]
            if (
                score.student_id
                not in students_by_offering[assignment.class_offering_id]
            ):
                continue
            entered_by_subject[score.class_subject_id].add(score.student_id)
            if score.is_complete:
                complete_by_subject[score.class_subject_id].add(score.student_id)
                complete_by_student[score.student_id].add(score.class_subject_id)

    progress = []
    summaries = {}
    for assignment in assignments:
        total = len(students_by_offering[assignment.class_offering_id])
        complete = len(complete_by_subject[assignment.class_subject_id])
        status = (
            "no_students"
            if not total
            else "pending"
            if complete < total
            else "complete"
        )
        row = {
            "assignment": assignment,
            "total": total,
            "entered": len(entered_by_subject[assignment.class_subject_id]),
            "complete": complete,
            "pct": round(complete / total * 100) if total else 0,
            "needs_action": status == "pending",
            "status": status,
        }
        progress.append(row)
        summary = summaries.setdefault(
            assignment.school_class_id,
            {
                "school_class": assignment.school_class,
                "offering": assignment.class_offering,
                "total": total,
                "assignment_count": 0,
                "complete_count": 0,
                "pending_count": 0,
                "complete_scores": 0,
                "total_scores": 0,
            },
        )
        summary["assignment_count"] += 1
        summary["complete_count"] += int(status == "complete")
        summary["pending_count"] += int(status == "pending")
        summary["complete_scores"] += complete
        summary["total_scores"] += total

    # Incomplete work first within the subject browser; preserve class ordering.
    progress.sort(key=lambda row: not row["needs_action"])
    class_summaries = list(summaries.values())
    for summary in class_summaries:
        summary["pct"] = (
            round(summary["complete_scores"] / summary["total_scores"] * 100)
            if summary["total_scores"]
            else 0
        )
        summary["query"] = _filter_query(class_id=summary["school_class"].pk)

    expected_by_student = defaultdict(set)
    for offering_id, students in students_by_offering.items():
        for student_id in students:
            expected_by_student[student_id].update(subjects_by_offering[offering_id])
    students_total = len(expected_by_student)
    all_students_scored = sum(
        expected <= complete_by_student[student_id]
        for student_id, expected in expected_by_student.items()
    )
    incomplete_assignments = sum(row["needs_action"] for row in progress)
    all_complete = bool(progress) and all(
        row["status"] == "complete" for row in progress
    )

    form = TeacherAssignmentFilterForm(params, classes=list(classes.values()))
    valid = form.is_valid()
    q = form.cleaned_data.get("q", "")
    class_id = form.cleaned_data.get("class_id")
    status = form.cleaned_data.get("status", "")
    selected_class = classes.get(class_id)
    if valid and len(classes) == 1 and not q and not status and not class_id:
        selected_class = next(iter(classes.values()))
    browser_mode = (
        "assignments" if q or status or selected_class or not valid else "classes"
    )
    visible = []
    if valid:
        if browser_mode == "classes":
            visible = class_summaries
        else:
            tokens = q.casefold().split()
            for row in progress:
                assignment = row["assignment"]
                if selected_class and assignment.school_class_id != selected_class.pk:
                    continue
                if status and row["status"] != status:
                    continue
                # Compact each field so both JSS1 and JSS 1 find the same class.
                searchable = " ".join(
                    "".join(value.casefold().split())
                    for value in (
                        assignment.school_class.name,
                        assignment.subject.name,
                        assignment.subject.code,
                    )
                )
                if all(token in searchable for token in tokens):
                    visible.append(row)
    page = Paginator(visible, 6 if browser_mode == "classes" else 8).get_page(
        params.get("page")
    )
    filters = {"q": q, "class_id": class_id, "status": status}
    return {
        "assignments": assignments,
        "assignment_progress": progress,
        "subject_count": len({assignment.subject_id for assignment in assignments}),
        "class_count": len(classes),
        "assignment_count": len(assignments),
        "students_total": students_total,
        "all_students_scored": all_students_scored,
        "incomplete_assignments": incomplete_assignments,
        "all_complete": all_complete,
        "no_students_count": sum(row["status"] == "no_students" for row in progress),
        "current_term": term,
        "filter_form": form,
        "filters_valid": valid,
        "q": q,
        "filter_class": class_id,
        "filter_status": status,
        "selected_class": selected_class,
        "class_summaries": class_summaries,
        "class_choices": list(classes.values()),
        "browser_mode": browser_mode,
        "page_obj": page,
        "has_filters": bool(q or class_id or status),
        "previous_query": _filter_query(**filters, page=page.previous_page_number())
        if page.has_previous()
        else "",
        "next_query": _filter_query(**filters, page=page.next_page_number())
        if page.has_next()
        else "",
    }
