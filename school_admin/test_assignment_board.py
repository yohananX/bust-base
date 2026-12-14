"""Behavior tests for the session-scoped teacher assignment board."""

from django.test import TestCase
from django.urls import reverse

from accounts.models import Roles, User
from academics.models import ClassSubject, Score, Subject, TeacherAssignment
from core.models import AcademicSession, School, Term
from students.models import ClassEnrollment, ClassOffering, SchoolClass, Student


class AssignmentBoardTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.school = School.objects.create(name="Board School", short_code="board")
        cls.other_school = School.objects.create(
            name="Other School", short_code="other"
        )
        cls.admin = User.objects.create_user(
            username="board-admin", school=cls.school, role=Roles.ADMIN
        )
        cls.teacher = User.objects.create_user(
            username="ada",
            first_name="Ada",
            last_name="Okon",
            email="ada@board.invalid",
            school=cls.school,
            role=Roles.TEACHER,
        )
        cls.peer = User.objects.create_user(
            username="grace",
            first_name="Grace",
            last_name="Edet",
            email="grace@board.invalid",
            school=cls.school,
            role=Roles.TEACHER,
        )
        cls.foreign_teacher = User.objects.create_user(
            username="foreign",
            first_name="Foreign",
            last_name="Teacher",
            school=cls.other_school,
            role=Roles.TEACHER,
        )
        cls.current_session = AcademicSession.objects.create(
            school=cls.school,
            name="2026/2027",
            start_date="2026-09-01",
            end_date="2027-07-31",
            is_current=True,
        )
        cls.previous_session = AcademicSession.objects.create(
            school=cls.school,
            name="2025/2026",
            start_date="2025-09-01",
            end_date="2026-07-31",
        )
        cls.term = Term.objects.create(
            school=cls.school,
            session=cls.current_session,
            name="First Term",
            start_date="2026-09-01",
            end_date="2026-12-20",
            is_current=True,
        )
        cls.basic_one = SchoolClass.objects.create(school=cls.school, name="Basic 1")
        cls.basic_two = SchoolClass.objects.create(school=cls.school, name="Basic 2")
        cls.current_offering = ClassOffering.objects.create(
            school=cls.school,
            school_class=cls.basic_one,
            academic_session=cls.current_session,
        )
        cls.second_offering = ClassOffering.objects.create(
            school=cls.school,
            school_class=cls.basic_two,
            academic_session=cls.current_session,
        )
        cls.previous_offering = ClassOffering.objects.create(
            school=cls.school,
            school_class=cls.basic_one,
            academic_session=cls.previous_session,
        )
        cls.math = Subject.objects.create(
            school=cls.school, name="Mathematics", code="MTH"
        )
        cls.english = Subject.objects.create(
            school=cls.school, name="English Studies", code="ENG"
        )
        cls.science = Subject.objects.create(
            school=cls.school, name="Basic Science", code="BS"
        )
        cls.math_current = ClassSubject.objects.create(
            school=cls.school, class_offering=cls.current_offering, subject=cls.math
        )
        cls.english_current = ClassSubject.objects.create(
            school=cls.school, class_offering=cls.current_offering, subject=cls.english
        )
        cls.science_current = ClassSubject.objects.create(
            school=cls.school, class_offering=cls.current_offering, subject=cls.science
        )
        cls.math_second = ClassSubject.objects.create(
            school=cls.school, class_offering=cls.second_offering, subject=cls.math
        )
        cls.math_previous = ClassSubject.objects.create(
            school=cls.school, class_offering=cls.previous_offering, subject=cls.math
        )
        cls.ada_math = TeacherAssignment.objects.create(
            school=cls.school, teacher=cls.teacher, class_subject=cls.math_current
        )
        cls.grace_english = TeacherAssignment.objects.create(
            school=cls.school, teacher=cls.peer, class_subject=cls.english_current
        )
        cls.ada_previous = TeacherAssignment.objects.create(
            school=cls.school, teacher=cls.teacher, class_subject=cls.math_previous
        )

    def setUp(self):
        self.client.force_login(self.admin)

    def board(self, **params):
        return self.client.get(reverse("school_admin:assignment_list"), params)

    def test_board_defaults_to_current_session_and_excludes_history(self):
        response = self.board()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["session"], self.current_session)
        self.assertEqual(response.context["view"], "teacher")

        groups = {
            group["teacher"].pk: group for group in response.context["teacher_groups"]
        }
        self.assertEqual(groups[self.teacher.pk]["assignment_count"], 1)
        self.assertEqual(
            groups[self.teacher.pk]["classes"][0]["offering"], self.current_offering
        )
        self.assertEqual(response.context["summary"]["assignments"], 2)
        self.assertEqual(response.context["summary"]["teachers"], 2)
        self.assertEqual(response.context["summary"]["classes_covered"], 1)
        self.assertEqual(response.context["summary"]["classes_total"], 2)
        self.assertEqual(response.context["summary"]["subjects_unassigned"], 2)

    def test_teacher_search_matches_subject_and_keeps_only_matching_classes(self):
        response = self.board(q="Mathematics")
        groups = response.context["teacher_groups"]
        self.assertEqual([group["teacher"].pk for group in groups], [self.teacher.pk])
        self.assertEqual(len(groups[0]["classes"]), 1)
        self.assertEqual(groups[0]["classes"][0]["offering"], self.current_offering)
        self.assertTrue(groups[0]["open"])

    def test_teacher_search_matches_class_name(self):
        response = self.board(q="Basic 2")
        self.assertEqual(response.context["teacher_groups"], [])
        self.assertEqual(response.context["summary"]["assignments"], 2)

    def test_class_view_lists_unassigned_subjects_and_assigned_teachers(self):
        response = self.board(view="class")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["view"], "class")

        groups = {
            group["offering"].pk: group for group in response.context["class_groups"]
        }
        basic_one = groups[self.current_offering.pk]
        self.assertEqual(basic_one["configured_count"], 3)
        self.assertEqual(basic_one["assigned_count"], 2)
        self.assertEqual(basic_one["unassigned_count"], 1)
        self.assertEqual(basic_one["teacher_count"], 2)

        subjects = {row["subject"].pk: row for row in basic_one["subjects"]}
        self.assertTrue(subjects[self.math.pk]["is_assigned"])
        self.assertTrue(subjects[self.english.pk]["is_assigned"])
        self.assertFalse(subjects[self.science.pk]["is_assigned"])

    def test_class_view_search_by_teacher_keeps_matching_subject_rows(self):
        response = self.board(view="class", q="Ada")
        groups = response.context["class_groups"]
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]["offering"], self.current_offering)
        self.assertEqual(
            [row["subject"].pk for row in groups[0]["subjects"]],
            [self.math.pk],
        )
        self.assertTrue(groups[0]["open"])

    def test_session_switch_scopes_everything_to_that_session(self):
        response = self.board(session_id=self.previous_session.pk)
        self.assertEqual(response.context["session"], self.previous_session)
        groups = {
            group["teacher"].pk: group for group in response.context["teacher_groups"]
        }
        self.assertEqual(groups[self.teacher.pk]["assignment_count"], 1)
        self.assertEqual(
            groups[self.teacher.pk]["classes"][0]["offering"], self.previous_offering
        )
        self.assertEqual(response.context["summary"]["assignments"], 1)
        self.assertEqual(response.context["summary"]["classes_total"], 1)

    def test_composer_preselects_teacher_and_class_and_marks_assigned_subjects(self):
        response = self.board(
            teacher_id=self.teacher.pk, offering_id=self.current_offering.pk
        )
        composer = response.context["composer"]
        self.assertTrue(composer["open"])
        self.assertEqual(composer["teacher"], self.teacher)
        self.assertEqual(composer["offering"], self.current_offering)
        self.assertEqual(composer["assigned_count"], 1)
        self.assertEqual(composer["available_count"], 2)
        assigned = {
            subject["pk"]: subject["assigned"] for subject in composer["subjects"]
        }
        self.assertTrue(assigned[self.math_current.pk])
        self.assertFalse(assigned[self.english_current.pk])
        self.assertFalse(assigned[self.science_current.pk])

    def test_foreign_and_stale_identifiers_are_ignored(self):
        response = self.board(
            session_id=self.previous_session.pk,
            teacher_id=self.foreign_teacher.pk,
            offering_id=self.current_offering.pk,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.context["composer"]["teacher"])
        self.assertIsNone(response.context["composer"]["offering"])

    def test_board_is_admin_only(self):
        self.client.force_login(self.teacher)
        response = self.board()
        self.assertEqual(response.status_code, 403)

    def test_single_removal_returns_to_the_same_view_and_session(self):
        response = self.client.post(
            reverse("school_admin:assignment_delete", args=[self.ada_math.pk]),
            {"view": "class", "q": "Basic 1"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn(f"session_id={self.current_session.pk}", response.url)
        self.assertIn("view=class", response.url)
        self.assertIn("q=Basic+1", response.url)
        self.assertFalse(TeacherAssignment.objects.filter(pk=self.ada_math.pk).exists())
        self.assertTrue(
            TeacherAssignment.objects.filter(pk=self.grace_english.pk).exists()
        )

    def test_board_uses_plain_language_instead_of_internal_jargon(self):
        response = self.board()
        self.assertNotContains(response, "class offering")
        self.assertContains(response, "By teacher")
        self.assertContains(response, "By class")
        self.assertContains(response, "Unassigned subjects")

    def test_board_renders_without_javascript(self):
        response = self.board(view="class")
        self.assertContains(response, 'name="q"')
        self.assertContains(response, 'name="session_id"')
        self.assertContains(response, "Show subjects")
