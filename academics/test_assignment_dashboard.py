"""Searching and browsing large, current-term teaching workloads."""

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.models import Roles, User
from academics.models import ClassSubject, Score, Subject, TeacherAssignment
from core.models import AcademicSession, School, Term
from students.models import ClassEnrollment, ClassOffering, SchoolClass, Student


class AssignmentDashboardTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.school = School.objects.create(
            name="Dashboard School", short_code="dashboard"
        )
        cls.teacher = User.objects.create_user(
            username="dashboard-teacher",
            first_name="Ada",
            school=cls.school,
            role=Roles.TEACHER,
        )
        cls.peer = User.objects.create_user(
            username="peer", school=cls.school, role=Roles.TEACHER
        )
        cls.session = AcademicSession.objects.create(
            school=cls.school,
            name="2026/2027",
            start_date="2026-09-01",
            end_date="2027-07-31",
            is_current=True,
        )
        cls.term = Term.objects.create(
            school=cls.school,
            session=cls.session,
            name="First Term",
            start_date="2026-09-01",
            end_date="2026-12-20",
            is_current=True,
        )
        cls.classes = [
            SchoolClass.objects.create(school=cls.school, name=name)
            for name in ("JSS1", "JSS2", "JSS3")
        ]
        cls.offerings = [
            ClassOffering.objects.create(
                school=cls.school,
                school_class=school_class,
                academic_session=cls.session,
            )
            for school_class in cls.classes
        ]
        cls.math = Subject.objects.create(
            school=cls.school, name="Mathematics", code="MTH"
        )
        cls.english = Subject.objects.create(
            school=cls.school, name="English Language", code="ENG"
        )
        cls.diction = Subject.objects.create(
            school=cls.school, name="Diction", code="DICT"
        )
        cls.assignments = []
        cls.configurations = []
        for offering, subject in (
            (cls.offerings[0], cls.math),
            (cls.offerings[0], cls.english),
            (cls.offerings[1], cls.math),
            (cls.offerings[1], cls.diction),
            (cls.offerings[2], cls.math),
        ):
            configuration = ClassSubject.objects.create(
                school=cls.school,
                class_offering=offering,
                subject=subject,
                pass_mark=40,
            )
            cls.configurations.append(configuration)
            cls.assignments.append(
                TeacherAssignment.objects.create(
                    school=cls.school, teacher=cls.teacher, class_subject=configuration
                )
            )
        cls.students = []
        for index in range(2):
            user = User.objects.create_user(
                username=f"pupil-{index}", school=cls.school, role=Roles.STUDENT
            )
            student = Student.objects.create(
                school=cls.school,
                user=user,
                admission_number=f"D00{index}",
                date_of_birth="2013-01-01",
                gender=Student.MALE,
                admission_date="2026-09-01",
            )
            cls.students.append(student)
            ClassEnrollment.objects.create(
                school=cls.school,
                student=student,
                school_class=cls.classes[index],
                session=cls.session,
                class_offering=cls.offerings[index],
            )
        for student, configuration in (
            (cls.students[0], cls.configurations[0]),
            (cls.students[1], cls.configurations[3]),
        ):
            Score.objects.create(
                school=cls.school,
                student=student,
                class_subject=configuration,
                term=cls.term,
                entered_by=cls.teacher,
                test_1=8,
                test_2=7,
                test_3=9,
                exam_score=60,
            )

    def setUp(self):
        self.client.force_login(self.teacher)

    def visible_assignment_ids(self, response):
        self.assertIn("page_obj", response.context)
        self.assertEqual(response.context["browser_mode"], "assignments")
        return {row["assignment"].pk for row in response.context["page_obj"]}

    def add_assignment(self, offering, subject):
        configuration = ClassSubject.objects.create(
            school=self.school, class_offering=offering, subject=subject
        )
        return TeacherAssignment.objects.create(
            school=self.school, teacher=self.teacher, class_subject=configuration
        )

    def test_assignment_browser_searches_subject_class_code_and_combined_terms(self):
        cases = [
            ("Mathematics", {self.assignments[i].pk for i in (0, 2, 4)}),
            ("mth", {self.assignments[i].pk for i in (0, 2, 4)}),
            ("JSS2", {self.assignments[i].pk for i in (2, 3)}),
            ("  mathematics   jss1  ", {self.assignments[0].pk}),
            ("JSS 2 Diction", {self.assignments[3].pk}),
        ]
        for query, expected in cases:
            with self.subTest(query=query):
                response = self.client.get(reverse("teacher_assignments"), {"q": query})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(self.visible_assignment_ids(response), expected)

    def test_class_and_status_filters_combine_with_search(self):
        response = self.client.get(
            reverse("teacher_assignments"),
            {"q": "math", "class_id": self.classes[1].pk, "status": "pending"},
        )
        self.assertEqual(
            self.visible_assignment_ids(response), {self.assignments[2].pk}
        )

    def test_complete_filter_excludes_empty_classes(self):
        response = self.client.get(
            reverse("teacher_assignments"), {"status": "complete"}
        )
        self.assertEqual(
            self.visible_assignment_ids(response),
            {self.assignments[i].pk for i in (0, 3)},
        )

    def test_no_students_filter_is_distinct_from_complete(self):
        response = self.client.get(
            reverse("teacher_assignments"), {"status": "no_students"}
        )
        self.assertEqual(
            self.visible_assignment_ids(response), {self.assignments[4].pk}
        )
        self.assertContains(response, "No students")

    def test_default_browser_groups_work_by_class_instead_of_listing_every_assignment(
        self,
    ):
        response = self.client.get(reverse("teacher_assignments"))
        self.assertIn("browser_mode", response.context)
        self.assertEqual(response.context["browser_mode"], "classes")
        self.assertEqual(len(response.context["page_obj"]), 3)
        self.assertEqual(response.context["class_count"], 3)
        self.assertEqual(response.context["subject_count"], 3)

    def test_large_class_overview_is_paginated(self):
        for index in range(7):
            school_class = SchoolClass.objects.create(
                school=self.school, name=f"Basic {index + 1}"
            )
            offering = ClassOffering.objects.create(
                school=self.school,
                school_class=school_class,
                academic_session=self.session,
            )
            self.add_assignment(offering, self.math)
        first = self.client.get(reverse("teacher_assignments"))
        self.assertIn("page_obj", first.context)
        self.assertEqual(len(first.context["page_obj"]), 6)
        self.assertEqual(first.context["page_obj"].paginator.count, 10)
        second = self.client.get(reverse("teacher_assignments"), {"page": 2})
        self.assertEqual(len(second.context["page_obj"]), 4)

    def test_subject_results_are_bounded_and_paging_preserves_filters(self):
        for index in range(10):
            subject = Subject.objects.create(
                school=self.school,
                name=f"Practical Subject {index:02}",
                code=f"P{index:02}",
            )
            self.add_assignment(self.offerings[0], subject)
        params = {"class_id": self.classes[0].pk, "status": "pending", "q": "Practical"}
        first = self.client.get(reverse("teacher_assignments"), params)
        self.assertIn("page_obj", first.context)
        self.assertEqual(len(first.context["page_obj"]), 8)
        second = self.client.get(reverse("teacher_assignments"), {**params, "page": 2})
        self.assertEqual(len(second.context["page_obj"]), 2)
        self.assertFalse(
            self.visible_assignment_ids(first) & self.visible_assignment_ids(second)
        )
        self.assertContains(first, "q=Practical")
        self.assertContains(first, f"class_id={self.classes[0].pk}")
        self.assertContains(first, "status=pending")

    def test_filtering_does_not_change_whole_workload_completion_totals(self):
        response = self.client.get(
            reverse("teacher_assignments"), {"status": "complete"}
        )
        self.assertEqual(response.context["students_total"], 2)
        self.assertEqual(response.context["all_students_scored"], 0)
        self.assertEqual(response.context["incomplete_assignments"], 2)
        self.assertFalse(response.context["all_complete"])
        self.assertNotContains(response, "All assignments fully graded")

    def test_workload_with_no_enrolled_students_is_not_fully_graded(self):
        TeacherAssignment.objects.filter(
            school=self.school,
            teacher=self.teacher,
            class_subject__class_offering__in=self.offerings[:2],
        ).delete()
        response = self.client.get(reverse("assignment_list"))
        self.assertFalse(response.context["all_complete"])
        self.assertNotContains(response, "All assignments fully graded")

    def test_progress_uses_exact_offering_and_current_term(self):
        response = self.client.get(
            reverse("assignment_list"), {"class_id": self.classes[0].pk}
        )
        rows = {
            row["assignment"].pk: row for row in response.context["assignment_progress"]
        }
        self.assertEqual(
            (
                rows[self.assignments[0].pk]["complete"],
                rows[self.assignments[0].pk]["total"],
            ),
            (1, 1),
        )
        self.assertEqual(
            (
                rows[self.assignments[1].pk]["complete"],
                rows[self.assignments[1].pk]["total"],
            ),
            (0, 1),
        )
        self.assertEqual(rows[self.assignments[4].pk]["total"], 0)

    def test_historical_and_other_teacher_assignments_are_excluded(self):
        old_session = AcademicSession.objects.create(
            school=self.school,
            name="2025/2026",
            start_date="2025-09-01",
            end_date="2026-07-31",
        )
        old_offering = ClassOffering.objects.create(
            school=self.school,
            school_class=self.classes[0],
            academic_session=old_session,
        )
        historical = self.add_assignment(old_offering, self.math)
        extra_subject = Subject.objects.create(
            school=self.school, name="Peer-only Biology", code="PBIO"
        )
        extra_configuration = ClassSubject.objects.create(
            school=self.school, class_offering=self.offerings[0], subject=extra_subject
        )
        peer_assignment = TeacherAssignment.objects.create(
            school=self.school, teacher=self.peer, class_subject=extra_configuration
        )
        response = self.client.get(reverse("assignment_list"), {"q": "math"})
        owned = {assignment.pk for assignment in response.context["assignments"]}
        self.assertNotIn(historical.pk, owned)
        self.assertNotIn(peer_assignment.pk, owned)
        self.assertEqual(owned, {assignment.pk for assignment in self.assignments})

    def test_foreign_or_malformed_class_filters_fail_closed(self):
        foreign_school = School.objects.create(
            name="Foreign School", short_code="foreign"
        )
        foreign_class = SchoolClass.objects.create(
            school=foreign_school, name="Private Foreign Class"
        )
        self.client.raise_request_exception = False
        for class_id in (foreign_class.pk, "bad-id", "-1"):
            with self.subTest(class_id=class_id):
                response = self.client.get(
                    reverse("teacher_assignments"), {"class_id": class_id}
                )
                self.assertEqual(response.status_code, 400)
                self.assertIn("page_obj", response.context)
                self.assertEqual(len(response.context["page_obj"]), 0)
                self.assertNotContains(
                    response, "Private Foreign Class", status_code=400
                )

    def test_no_current_term_produces_an_actionable_empty_state(self):
        self.term.is_current = False
        self.term.save(update_fields=["is_current"])
        response = self.client.get(reverse("assignment_list"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "No active term")
        self.assertIn("page_obj", response.context)
        self.assertEqual(len(response.context["page_obj"]), 0)

    def test_htmx_filters_return_only_the_assignment_browser(self):
        response = self.client.get(
            reverse("teacher_assignments"), {"q": "Diction"}, HTTP_HX_REQUEST="true"
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="teacher-assignment-browser"')
        self.assertNotContains(response, "<!DOCTYPE html>")
        self.assertIn("HX-Request", response.headers.get("Vary", ""))
        self.assertEqual(
            self.visible_assignment_ids(response), {self.assignments[3].pk}
        )

    def test_query_count_does_not_grow_per_assignment(self):
        with CaptureQueriesContext(connection) as baseline:
            self.client.get(reverse("teacher_assignments"))
        for index in range(18):
            subject = Subject.objects.create(
                school=self.school, name=f"Extra Subject {index}", code=f"X{index}"
            )
            self.add_assignment(self.offerings[0], subject)
        with CaptureQueriesContext(connection) as larger:
            self.client.get(reverse("teacher_assignments"))
        self.assertLessEqual(len(larger), len(baseline) + 2)

    def test_search_never_creates_student_scores(self):
        original = Score.objects.filter(school=self.school).count()
        self.client.get(reverse("teacher_assignments"), {"q": "English JSS1"})
        self.assertEqual(Score.objects.filter(school=self.school).count(), original)

    def test_dashboard_is_an_overview_not_a_second_assignment_browser(self):
        response = self.client.get(reverse("assignment_list"))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'id="teacher-assignment-browser"')
        self.assertContains(response, "Needs scoring")
        self.assertIn("queue", response.context)
        self.assertEqual(
            [row["school_class"].pk for row in response.context["queue"]],
            [self.classes[0].pk, self.classes[1].pk],
        )

    def test_teacher_routes_reject_other_roles(self):
        self.client.force_login(self.students[0].user)
        for route in ("assignment_list", "teacher_assignments"):
            self.assertEqual(self.client.get(reverse(route)).status_code, 403)
