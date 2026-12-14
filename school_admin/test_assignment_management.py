"""Class-scoped bulk assignment management and its authorization boundaries."""

from django.test import Client, TestCase
from django.urls import reverse

from accounts.models import Roles, User
from academics.models import ClassSubject, Score, Subject, TeacherAssignment
from core.models import AcademicSession, School, Term
from students.models import ClassEnrollment, ClassOffering, SchoolClass, Student


class AssignmentManagementTests(TestCase):
    clear_url = "/school-admin/assignments/clear/"

    @classmethod
    def setUpTestData(cls):
        cls.school = School.objects.create(
            name="Assignment School", short_code="assign"
        )
        cls.other_school = School.objects.create(
            name="Other School", short_code="other"
        )
        cls.admin = User.objects.create_user(
            username="assignment-admin", school=cls.school, role=Roles.ADMIN
        )
        cls.teacher = User.objects.create_user(
            username="ada",
            first_name="Ada",
            last_name="Okon",
            school=cls.school,
            role=Roles.TEACHER,
        )
        cls.peer = User.objects.create_user(
            username="grace",
            first_name="Grace",
            last_name="Edet",
            school=cls.school,
            role=Roles.TEACHER,
        )
        cls.parent = User.objects.create_user(
            username="parent", school=cls.school, role=Roles.PARENT
        )
        cls.foreign_teacher = User.objects.create_user(
            username="foreign-teacher", school=cls.other_school, role=Roles.TEACHER
        )
        cls.session = AcademicSession.objects.create(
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
            session=cls.session,
            name="First Term",
            start_date="2026-09-01",
            end_date="2026-12-20",
            is_current=True,
        )
        cls.school_class = SchoolClass.objects.create(school=cls.school, name="Basic 1")
        cls.offering = ClassOffering.objects.create(
            school=cls.school,
            school_class=cls.school_class,
            academic_session=cls.session,
        )
        cls.previous_offering = ClassOffering.objects.create(
            school=cls.school,
            school_class=cls.school_class,
            academic_session=cls.previous_session,
        )
        cls.second_offering = ClassOffering.objects.create(
            school=cls.school,
            school_class=SchoolClass.objects.create(school=cls.school, name="Basic 2"),
            academic_session=cls.session,
        )
        cls.math = Subject.objects.create(
            school=cls.school, name="Mathematics", code="MTH"
        )
        cls.english = Subject.objects.create(
            school=cls.school, name="English Studies", code="ENG"
        )
        cls.diction = Subject.objects.create(
            school=cls.school, name="Diction", code="DICT"
        )
        cls.unconfigured = Subject.objects.create(
            school=cls.school, name="Biology", code="BIO"
        )
        cls.configurations = [
            ClassSubject.objects.create(
                school=cls.school, class_offering=cls.offering, subject=subject
            )
            for subject in (cls.math, cls.english, cls.diction)
        ]
        cls.previous_configuration = ClassSubject.objects.create(
            school=cls.school, class_offering=cls.previous_offering, subject=cls.math
        )
        cls.second_configuration = ClassSubject.objects.create(
            school=cls.school, class_offering=cls.second_offering, subject=cls.diction
        )
        cls.assignment = TeacherAssignment.objects.create(
            school=cls.school, teacher=cls.teacher, class_subject=cls.configurations[0]
        )
        cls.peer_assignment = TeacherAssignment.objects.create(
            school=cls.school, teacher=cls.peer, class_subject=cls.configurations[0]
        )
        cls.previous_assignment = TeacherAssignment.objects.create(
            school=cls.school,
            teacher=cls.teacher,
            class_subject=cls.previous_configuration,
        )

    def setUp(self):
        self.client.force_login(self.admin)

    def payload(self, **overrides):
        data = {"teacher_id": self.teacher.pk, "offering_id": self.offering.pk}
        data.update(overrides)
        return data

    def class_assignment_ids(self):
        return set(
            TeacherAssignment.objects.filter(
                school=self.school,
                teacher=self.teacher,
                class_subject__class_offering=self.offering,
            ).values_list("class_subject_id", flat=True)
        )

    def test_assign_all_uses_only_configured_subjects_in_selected_offering(self):
        response = self.client.post(
            reverse("school_admin:assignment_add"), self.payload(action="assign_all")
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            self.class_assignment_ids(), {cs.pk for cs in self.configurations}
        )
        self.assertFalse(
            TeacherAssignment.objects.filter(
                school=self.school,
                teacher=self.teacher,
                class_subject=self.second_configuration,
            ).exists()
        )
        self.assertFalse(
            TeacherAssignment.objects.filter(
                school=self.school,
                teacher=self.teacher,
                class_subject__subject=self.unconfigured,
            ).exists()
        )

    def test_assign_all_is_idempotent(self):
        url = reverse("school_admin:assignment_add")
        data = self.payload(action="assign_all")
        self.client.post(url, data)
        self.assertEqual(len(self.class_assignment_ids()), 3)
        original = set(
            TeacherAssignment.objects.filter(school=self.school).values_list(
                "pk", flat=True
            )
        )
        self.client.post(url, data)
        self.assertEqual(
            set(
                TeacherAssignment.objects.filter(school=self.school).values_list(
                    "pk", flat=True
                )
            ),
            original,
        )

    def test_selected_add_keeps_teacher_and_offering_in_redirect(self):
        response = self.client.post(
            reverse("school_admin:assignment_add"),
            self.payload(class_subject_ids=[self.configurations[1].pk]),
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn(f"teacher_id={self.teacher.pk}", response.url)
        self.assertIn(f"offering_id={self.offering.pk}", response.url)
        self.assertEqual(
            self.class_assignment_ids(),
            {self.configurations[0].pk, self.configurations[1].pk},
        )

    def test_mixed_offering_selection_never_partially_creates_assignments(self):
        response = self.client.post(
            reverse("school_admin:assignment_add"),
            self.payload(
                class_subject_ids=[
                    self.configurations[1].pk,
                    self.second_configuration.pk,
                ]
            ),
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.class_assignment_ids(), {self.configurations[0].pk})

    def test_duplicate_selected_ids_do_not_duplicate_assignments(self):
        response = self.client.post(
            reverse("school_admin:assignment_add"),
            self.payload(
                class_subject_ids=[self.configurations[1].pk, self.configurations[1].pk]
            ),
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(self.class_assignment_ids()), 2)

    def test_invalid_identifiers_fail_safely_without_writes(self):
        self.client.raise_request_exception = False
        cases = [
            {"teacher_id": "not-an-id", "action": "assign_all"},
            {"offering_id": "not-an-id", "action": "assign_all"},
            {"teacher_id": self.parent.pk, "action": "assign_all"},
            {"teacher_id": self.foreign_teacher.pk, "action": "assign_all"},
            {"class_subject_ids": [self.configurations[1].pk, "bad-id"]},
            {"class_subject_ids": []},
            {"action": "unknown"},
        ]
        for overrides in cases:
            with self.subTest(overrides=overrides):
                response = self.client.post(
                    reverse("school_admin:assignment_add"), self.payload(**overrides)
                )
                self.assertEqual(response.status_code, 400)
                self.assertEqual(
                    self.class_assignment_ids(), {self.configurations[0].pk}
                )

    def test_assign_all_rejects_foreign_offering(self):
        foreign_session = AcademicSession.objects.create(
            school=self.other_school,
            name="2026/2027",
            start_date="2026-09-01",
            end_date="2027-07-31",
        )
        foreign_offering = ClassOffering.objects.create(
            school=self.other_school,
            school_class=SchoolClass.objects.create(
                school=self.other_school, name="Foreign Class"
            ),
            academic_session=foreign_session,
        )
        response = self.client.post(
            reverse("school_admin:assignment_add"),
            self.payload(action="assign_all", offering_id=foreign_offering.pk),
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(len(self.class_assignment_ids()), 1)

    def test_htmx_assign_all_refreshes_workspace_and_teacher_count(self):
        response = self.client.post(
            reverse("school_admin:assignment_add"),
            self.payload(action="assign_all"),
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="teacher-workspace"')
        self.assertContains(response, f'id="teacher-count-{self.teacher.pk}"')
        self.assertEqual(response.context["assigned_count"], 3)
        self.assertEqual(response.context["available_count"], 0)
        self.assertIn("app-toast", response.headers.get("HX-Trigger", ""))
        self.assertNotContains(response, "<!DOCTYPE html>")

    def test_clear_requires_explicit_confirmation(self):
        response = self.client.post(self.clear_url, self.payload())
        self.assertEqual(response.status_code, 400)
        self.assertEqual(len(self.class_assignment_ids()), 1)

    def test_clear_removes_only_selected_teacher_and_offering(self):
        response = self.client.post(self.clear_url, self.payload(confirm="yes"))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.class_assignment_ids(), set())
        self.assertTrue(
            TeacherAssignment.objects.filter(
                school=self.school, pk=self.peer_assignment.pk
            ).exists()
        )
        self.assertTrue(
            TeacherAssignment.objects.filter(
                school=self.school, pk=self.previous_assignment.pk
            ).exists()
        )
        self.assertIn(f"teacher_id={self.teacher.pk}", response.url)
        self.assertIn(f"offering_id={self.offering.pk}", response.url)

    def test_clear_preserves_subject_configuration_and_scores(self):
        user = User.objects.create_user(
            username="pupil", school=self.school, role=Roles.STUDENT
        )
        student = Student.objects.create(
            school=self.school,
            user=user,
            admission_number="A001",
            date_of_birth="2018-01-01",
            gender=Student.MALE,
            admission_date="2026-09-01",
        )
        ClassEnrollment.objects.create(
            school=self.school,
            student=student,
            school_class=self.school_class,
            session=self.session,
            class_offering=self.offering,
        )
        score = Score.objects.create(
            school=self.school,
            student=student,
            class_subject=self.configurations[0],
            term=self.term,
            test_1=7,
            entered_by=self.teacher,
        )
        response = self.client.post(self.clear_url, self.payload(confirm="yes"))
        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            Subject.objects.filter(school=self.school, pk=self.math.pk).exists()
        )
        self.assertTrue(
            ClassSubject.objects.filter(
                school=self.school, pk=self.configurations[0].pk
            ).exists()
        )
        score.refresh_from_db()
        self.assertEqual(score.test_1, 7)
        self.assertEqual(score.entered_by_id, self.teacher.pk)

    def test_clear_is_harmless_when_repeated(self):
        self.client.post(self.clear_url, self.payload(confirm="yes"))
        response = self.client.post(
            self.clear_url, self.payload(confirm="yes"), HTTP_HX_REQUEST="true"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.class_assignment_ids(), set())
        self.assertEqual(response.context["assigned_count"], 0)
        self.assertEqual(response.context["available_count"], 3)

    def test_bulk_actions_are_admin_only_and_clear_is_post_only(self):
        self.assertEqual(self.client.get(self.clear_url).status_code, 405)
        self.client.force_login(self.teacher)
        self.assertEqual(
            self.client.post(self.clear_url, self.payload(confirm="yes")).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                reverse("school_admin:assignment_add"),
                self.payload(action="assign_all"),
            ).status_code,
            403,
        )
        self.assertEqual(len(self.class_assignment_ids()), 1)

    def test_clear_rejects_cross_school_teacher(self):
        response = self.client.post(
            self.clear_url,
            self.payload(teacher_id=self.foreign_teacher.pk, confirm="yes"),
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(len(self.class_assignment_ids()), 1)

    def test_bulk_actions_require_csrf(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.admin)
        self.assertEqual(
            client.post(self.clear_url, self.payload(confirm="yes")).status_code, 403
        )
        self.assertEqual(
            client.post(
                reverse("school_admin:assignment_add"),
                self.payload(action="assign_all"),
            ).status_code,
            403,
        )

    def test_assignment_page_can_search_teachers_without_javascript(self):
        response = self.client.get(
            reverse("school_admin:assignment_list"), {"teacher_q": "ada"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [teacher.pk for teacher in response.context["teachers"]], [self.teacher.pk]
        )

    def test_open_class_shows_only_that_offerings_assignments(self):
        response = self.client.get(
            reverse("school_admin:assignment_list"), self.payload()
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [assignment.pk for assignment in response.context["assignments"]],
            [self.assignment.pk],
        )
        self.assertEqual(response.context["assigned_count"], 1)
        self.assertEqual(response.context["available_count"], 2)

    def test_individual_removal_preserves_open_class(self):
        response = self.client.post(
            reverse("school_admin:assignment_delete", args=[self.assignment.pk])
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn(f"teacher_id={self.teacher.pk}", response.url)
        self.assertIn(f"offering_id={self.offering.pk}", response.url)

    def test_assign_all_empty_class_does_not_create_catalogue_subject_assignments(self):
        ClassSubject.objects.filter(
            school=self.school, pk=self.second_configuration.pk
        ).delete()
        response = self.client.post(
            reverse("school_admin:assignment_add"),
            self.payload(action="assign_all", offering_id=self.second_offering.pk),
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(
            TeacherAssignment.objects.filter(
                school=self.school,
                teacher=self.teacher,
                class_subject__class_offering=self.second_offering,
            ).exists()
        )
