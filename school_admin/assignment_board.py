"""Read model and URL helpers for the teacher assignment board.

The board is intentionally session-scoped. An assignment belongs to a
session-specific ``ClassSubject``, so mixing sessions in one screen makes
counts, search results, and bulk actions ambiguous. All queries here are
tenant-scoped before they are shaped for the template.
"""

from __future__ import annotations

from collections import OrderedDict
from urllib.parse import urlencode

from django.db.models import Count, Q
from django.urls import reverse

from accounts.models import Roles, User
from academics.models import ClassSubject, TeacherAssignment
from core.models import AcademicSession
from students.models import ClassOffering

VIEW_TEACHER = "teacher"
VIEW_CLASS = "class"
VIEW_CHOICES = (VIEW_TEACHER, VIEW_CLASS)
TEACHER_PAGE_SIZE = 12
CLASS_PAGE_SIZE = 20


def _positive_int(value):
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def assignment_board_url(
    *,
    session=None,
    view=VIEW_TEACHER,
    q="",
    page=None,
    teacher=None,
    offering=None,
    assign=False,
    anchor=None,
):
    """Build a canonical board URL so filters, paging, and composer survive."""
    params = {}
    if session is not None:
        params["session_id"] = session.pk
    if view in VIEW_CHOICES and view != VIEW_TEACHER:
        params["view"] = view
    if q:
        params["q"] = q
    if page and page > 1:
        params["page"] = page
    if teacher is not None:
        params["teacher_id"] = teacher.pk
    if offering is not None:
        params["offering_id"] = offering.pk
    if assign:
        params["assign"] = "1"

    url = reverse("school_admin:assignment_list")
    if params:
        url = f"{url}?{urlencode(params)}"
    if anchor:
        url = f"{url}#{anchor}"
    return url


def _tokens(q):
    return [token for token in q.casefold().split() if token]


def _matches_all(text, tokens):
    haystack = (text or "").casefold()
    return all(token in haystack for token in tokens)


def _teacher_name(teacher):
    return " ".join(
        filter(
            None,
            (
                teacher.first_name,
                teacher.last_name,
                teacher.username,
                teacher.email,
            ),
        )
    )


def _assignment_haystack(assignment):
    subject = assignment.class_subject.subject
    school_class = assignment.class_subject.class_offering.school_class
    return " ".join(filter(None, (subject.name, subject.code, school_class.name)))


def _default_session(school):
    sessions = AcademicSession.objects.filter(school=school)
    return (
        sessions.filter(is_current=True).first()
        or sessions.order_by("-start_date").first()
    )


def _resolve_teacher(school, raw_value):
    teacher_id = _positive_int(raw_value)
    if not teacher_id:
        return None
    return (
        User.objects.filter(
            school=school,
            role=Roles.TEACHER,
            is_active=True,
            pk=teacher_id,
        )
        .only("pk", "first_name", "last_name", "username", "email")
        .first()
    )


def _resolve_offering(school, raw_value):
    offering_id = _positive_int(raw_value)
    if not offering_id:
        return None
    return (
        ClassOffering.objects.filter(school=school, pk=offering_id)
        .select_related("school_class", "academic_session")
        .first()
    )


def _empty_context(*, sessions, view, q):
    return {
        "session": None,
        "sessions": sessions,
        "view": view,
        "q": q,
        "teacher_q": q,
        "page_obj": None,
        "summary": {
            "assignments": 0,
            "teachers": 0,
            "classes_covered": 0,
            "classes_total": 0,
            "subjects_total": 0,
            "subjects_unassigned": 0,
        },
        "teacher_groups": [],
        "class_groups": [],
        "composer": {
            "open": False,
            "teacher": None,
            "offering": None,
            "teachers": [],
            "offerings": [],
            "subjects": [],
            "assigned_count": 0,
            "available_count": 0,
            "teacher_assignment_count": 0,
        },
        "teachers": [],
        "assignments": [],
        "assigned_count": 0,
        "available_count": 0,
        "view_teacher_url": assignment_board_url(view=VIEW_TEACHER),
        "view_class_url": assignment_board_url(view=VIEW_CLASS),
        "clear_search_url": assignment_board_url(view=view),
        "assign_url": assignment_board_url(view=view, assign=True),
        "previous_page_url": "",
        "next_page_url": "",
    }


def build_assignment_board(request, params=None):
    """Return the complete template context for the assignment board.

    ``params`` defaults to the query string. Mutation views pass ``request.POST``
    so an HTMX refresh keeps the same session, search, and lens as the form.
    """
    school = request.school
    params = params if params is not None else request.GET

    sessions = list(
        AcademicSession.objects.filter(school=school).order_by("-start_date", "name")
    )

    offering = _resolve_offering(school, params.get("offering_id"))
    session = None
    requested_session_id = _positive_int(params.get("session_id"))
    if requested_session_id:
        session = next(
            (
                candidate
                for candidate in sessions
                if candidate.pk == requested_session_id
            ),
            None,
        )
    if session is None and offering is not None:
        session = next(
            (
                candidate
                for candidate in sessions
                if candidate.pk == offering.academic_session_id
            ),
            None,
        )
    if session is None:
        session = _default_session(school)

    view = params.get("view")
    if view not in VIEW_CHOICES:
        view = VIEW_TEACHER
    q = (params.get("q") or params.get("teacher_q") or "").strip()[:120]
    page_number = _positive_int(params.get("page")) or 1
    tokens = _tokens(q)

    if session is None:
        return _empty_context(sessions=sessions, view=view, q=q)

    teacher = _resolve_teacher(school, params.get("teacher_id"))
    if offering is not None and offering.academic_session_id != session.pk:
        offering = None
    assign_requested = params.get("assign") == "1"

    assignments = (
        TeacherAssignment.objects.filter(
            school=school,
            teacher__school=school,
            class_subject__school=school,
            class_subject__class_offering__school=school,
            class_subject__class_offering__academic_session=session,
        )
        .select_related(
            "teacher",
            "class_subject__subject",
            "class_subject__class_offering__school_class",
            "class_subject__class_offering__school_class__academic_stage",
            "class_subject__class_offering__academic_session",
        )
        .order_by(
            "teacher__first_name",
            "teacher__last_name",
            "teacher__username",
            "class_subject__class_offering__school_class__academic_stage__display_order",
            "class_subject__class_offering__school_class__name",
            "class_subject__subject__name",
        )
    )
    configurations = ClassSubject.objects.filter(
        school=school,
        subject__school=school,
        class_offering__school=school,
        class_offering__academic_session=session,
    ).select_related(
        "subject",
        "class_offering__school_class",
        "class_offering__school_class__academic_stage",
    )
    offerings = (
        ClassOffering.objects.filter(
            school=school,
            academic_session=session,
            school_class__school=school,
        )
        .select_related(
            "school_class",
            "school_class__academic_stage",
            "academic_session",
        )
        .order_by(
            "school_class__academic_stage__display_order",
            "school_class__name",
        )
    )

    summary = {
        "assignments": assignments.count(),
        "teachers": assignments.values("teacher_id").distinct().count(),
        "classes_covered": assignments.values("class_subject__class_offering_id")
        .distinct()
        .count(),
        "classes_total": offerings.count(),
        "subjects_total": configurations.count(),
        "subjects_unassigned": max(
            configurations.count()
            - assignments.values("class_subject_id").distinct().count(),
            0,
        ),
    }

    if view == VIEW_TEACHER:
        page_obj, teacher_groups = _teacher_directory(
            school=school,
            session=session,
            q=q,
            tokens=tokens,
            page_number=page_number,
            assignments=assignments,
        )
        class_groups = []
    else:
        page_obj, class_groups = _class_directory(
            school=school,
            session=session,
            q=q,
            tokens=tokens,
            page_number=page_number,
            offerings=offerings,
            configurations=configurations,
            assignments=assignments,
        )
        teacher_groups = []

    composer = _composer(
        school=school,
        session=session,
        teacher=teacher,
        offering=offering,
        assign_requested=assign_requested,
        configurations=configurations,
        assignments=assignments,
    )

    previous_page_url = (
        assignment_board_url(
            session=session,
            view=view,
            q=q,
            page=page_obj.previous_page_number(),
        )
        if page_obj and page_obj.has_previous()
        else ""
    )
    next_page_url = (
        assignment_board_url(
            session=session,
            view=view,
            q=q,
            page=page_obj.next_page_number(),
        )
        if page_obj and page_obj.has_next()
        else ""
    )

    return {
        "session": session,
        "sessions": sessions,
        "view": view,
        "q": q,
        "teacher_q": q,
        "page_obj": page_obj,
        "summary": summary,
        "teacher_groups": teacher_groups,
        "class_groups": class_groups,
        "composer": composer,
        # Compatibility keys used by existing callers/tests.
        "teachers": [group["teacher"] for group in teacher_groups],
        "assignments": composer["assignments"],
        "assigned_count": composer["assigned_count"],
        "available_count": composer["available_count"],
        "view_teacher_url": assignment_board_url(
            session=session, view=VIEW_TEACHER, q=q
        ),
        "view_class_url": assignment_board_url(session=session, view=VIEW_CLASS, q=q),
        "clear_search_url": assignment_board_url(session=session, view=view),
        "assign_url": assignment_board_url(
            session=session, view=view, q=q, assign=True, anchor="assign-subjects"
        ),
        "previous_page_url": previous_page_url,
        "next_page_url": next_page_url,
    }


def _teacher_directory(*, school, session, q, tokens, page_number, assignments):
    from django.core.paginator import Paginator

    teachers = User.objects.filter(
        school=school,
        role=Roles.TEACHER,
        is_active=True,
    )
    if tokens:
        name_filter = Q()
        for token in tokens:
            name_filter &= (
                Q(first_name__icontains=token)
                | Q(last_name__icontains=token)
                | Q(username__icontains=token)
                | Q(email__icontains=token)
            )
        matching_teacher_ids = assignments.filter(
            Q(class_subject__subject__name__icontains=q)
            | Q(class_subject__subject__code__icontains=q)
            | Q(class_subject__class_offering__school_class__name__icontains=q)
        ).values_list("teacher_id", flat=True)
        teachers = teachers.filter(
            name_filter | Q(pk__in=matching_teacher_ids)
        ).distinct()

    teachers = teachers.annotate(
        board_assignment_count=Count(
            "teacher_assignments",
            filter=Q(
                teacher_assignments__school=school,
                teacher_assignments__class_subject__class_offering__academic_session=session,
            ),
        )
    ).order_by("first_name", "last_name", "username", "pk")
    page_obj = Paginator(teachers, TEACHER_PAGE_SIZE).get_page(page_number)
    page_teachers = list(page_obj.object_list)
    page_ids = [teacher.pk for teacher in page_teachers]

    grouped = OrderedDict()
    if page_ids:
        for assignment in assignments.filter(teacher_id__in=page_ids):
            grouped.setdefault(assignment.teacher_id, []).append(assignment)

    groups = []
    for teacher in page_teachers:
        all_rows = grouped.get(teacher.pk, [])
        name_matches = not tokens or _matches_all(_teacher_name(teacher), tokens)
        visible_rows = (
            all_rows
            if name_matches
            else [
                assignment
                for assignment in all_rows
                if _matches_all(_assignment_haystack(assignment), tokens)
            ]
        )

        class_map = OrderedDict()
        for assignment in visible_rows:
            class_offering = assignment.class_subject.class_offering
            class_map.setdefault(
                class_offering.pk,
                {"offering": class_offering, "assignments": []},
            )["assignments"].append(assignment)

        class_rows = list(class_map.values())
        for class_row in class_rows:
            class_row["assignment_count"] = len(class_row["assignments"])
            class_row["assign_url"] = assignment_board_url(
                session=session,
                view=VIEW_TEACHER,
                q=q,
                teacher=teacher,
                offering=class_row["offering"],
                assign=True,
                anchor="assign-subjects",
            )

        groups.append(
            {
                "teacher": teacher,
                "assignment_count": len(all_rows),
                "class_count": len(
                    {
                        assignment.class_subject.class_offering_id
                        for assignment in all_rows
                    }
                ),
                "match_count": len(visible_rows),
                "filtered": bool(tokens) and not name_matches,
                "classes": class_rows,
                "open": bool(tokens),
                "assign_url": assignment_board_url(
                    session=session,
                    view=VIEW_TEACHER,
                    q=q,
                    teacher=teacher,
                    assign=True,
                    anchor="assign-subjects",
                ),
            }
        )
    return page_obj, groups


def _class_directory(
    *,
    school,
    session,
    q,
    tokens,
    page_number,
    offerings,
    configurations,
    assignments,
):
    from django.core.paginator import Paginator

    offering_query = offerings
    if tokens:
        search = Q()
        for token in tokens:
            search &= (
                Q(school_class__name__icontains=token)
                | Q(school_class__academic_stage__name__icontains=token)
                | Q(class_subjects__subject__name__icontains=token)
                | Q(class_subjects__subject__code__icontains=token)
                | Q(
                    class_subjects__teacher_assignments__teacher__first_name__icontains=token
                )
                | Q(
                    class_subjects__teacher_assignments__teacher__last_name__icontains=token
                )
                | Q(
                    class_subjects__teacher_assignments__teacher__username__icontains=token
                )
            )
        offering_query = offering_query.filter(search).distinct()

    offering_query = offering_query.annotate(
        configured_count=Count(
            "class_subjects",
            filter=Q(class_subjects__school=school),
            distinct=True,
        ),
        assigned_count=Count(
            "class_subjects",
            filter=Q(class_subjects__teacher_assignments__isnull=False),
            distinct=True,
        ),
        teacher_count=Count(
            "class_subjects__teacher_assignments__teacher",
            distinct=True,
        ),
    )
    page_obj = Paginator(offering_query, CLASS_PAGE_SIZE).get_page(page_number)
    page_offerings = list(page_obj.object_list)
    page_ids = [offering.pk for offering in page_offerings]

    configurations_by_offering = {}
    if page_ids:
        for configuration in configurations.filter(
            class_offering_id__in=page_ids
        ).order_by("subject__name", "pk"):
            configurations_by_offering.setdefault(
                configuration.class_offering_id, []
            ).append(configuration)

    assignments_by_configuration = {}
    if page_ids:
        for assignment in assignments.filter(
            class_subject__class_offering_id__in=page_ids
        ):
            assignments_by_configuration.setdefault(
                assignment.class_subject_id, []
            ).append(assignment)

    groups = []
    for offering in page_offerings:
        class_matches = not tokens or _matches_all(
            " ".join(
                filter(
                    None,
                    (
                        offering.school_class.name,
                        getattr(offering.school_class.academic_stage, "name", ""),
                    ),
                )
            ),
            tokens,
        )
        subject_rows = []
        for configuration in configurations_by_offering.get(offering.pk, []):
            subject_assignments = assignments_by_configuration.get(configuration.pk, [])
            if not class_matches:
                haystack = " ".join(
                    filter(
                        None,
                        (
                            configuration.subject.name,
                            configuration.subject.code,
                            *(
                                _teacher_name(assignment.teacher)
                                for assignment in subject_assignments
                            ),
                        ),
                    )
                )
                if not _matches_all(haystack, tokens):
                    continue
            subject_rows.append(
                {
                    "subject": configuration.subject,
                    "configuration": configuration,
                    "assignments": subject_assignments,
                    "is_assigned": bool(subject_assignments),
                }
            )

        configured_count = offering.configured_count
        assigned_count = offering.assigned_count
        groups.append(
            {
                "offering": offering,
                "configured_count": configured_count,
                "assigned_count": assigned_count,
                "unassigned_count": max(configured_count - assigned_count, 0),
                "teacher_count": offering.teacher_count,
                "subjects": subject_rows,
                "match_count": len(subject_rows),
                "filtered": bool(tokens) and not class_matches,
                "open": bool(tokens),
                "assign_url": assignment_board_url(
                    session=session,
                    view=VIEW_CLASS,
                    q=q,
                    offering=offering,
                    assign=True,
                    anchor="assign-subjects",
                ),
            }
        )
    return page_obj, groups


def _composer(
    *,
    school,
    session,
    teacher,
    offering,
    assign_requested,
    configurations,
    assignments,
):
    teachers = list(
        User.objects.filter(
            school=school,
            role=Roles.TEACHER,
            is_active=True,
        ).order_by("first_name", "last_name", "username", "pk")
    )
    offerings = list(
        ClassOffering.objects.filter(
            school=school,
            academic_session=session,
            school_class__school=school,
        )
        .select_related(
            "school_class",
            "school_class__academic_stage",
            "academic_session",
        )
        .order_by(
            "school_class__academic_stage__display_order",
            "school_class__name",
        )
    )

    subjects = []
    composer_assignments = []
    assigned_ids = set()
    if teacher is not None and offering is not None:
        composer_assignments = list(
            assignments.filter(
                teacher=teacher,
                class_subject__class_offering=offering,
            )
        )
        assigned_ids = {
            assignment.class_subject_id for assignment in composer_assignments
        }
        for configuration in configurations.filter(class_offering=offering).order_by(
            "subject__name", "pk"
        ):
            subjects.append(
                {
                    "pk": configuration.pk,
                    "name": configuration.subject.name,
                    "code": configuration.subject.code,
                    "assigned": configuration.pk in assigned_ids,
                }
            )

    assigned_count = len(assigned_ids)
    available_count = sum(1 for subject in subjects if not subject["assigned"])
    teacher_assignment_count = (
        assignments.filter(teacher=teacher).count() if teacher is not None else 0
    )
    return {
        "open": bool(teacher or offering or assign_requested),
        "teacher": teacher,
        "offering": offering,
        "teachers": teachers,
        "offerings": offerings,
        "subjects": subjects,
        "assignments": composer_assignments,
        "assigned_count": assigned_count,
        "available_count": available_count,
        "teacher_assignment_count": teacher_assignment_count,
    }
