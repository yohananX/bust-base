"""Academic-integrity regression tests (ACA-01, ACA-02, ACA-03).

ACA-01: parents must not see a current-term average or position before the
        school publishes the term.
ACA-02: teachers must not be able to edit scores once the term is published.
ACA-03: a moderation-status change caused by a teacher edit must recompute the
        term aggregate instead of leaving a stale TermResult behind.
"""

from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from academics.models import ClassSubject, Score, Subject, TeacherAssignment, TermResult
from academics.ranking import compute_positions, compute_term_summary
from accounts.models import Roles, User
from core.models import AcademicSession, School, Term
from students.models import (
    ClassEnrollment,
    ClassOffering,
    SchoolClass,
    Student,
    StudentGuardianLink,
)


class AcademicIntegrityTestCase(TestCase):
    """Shared fixture: one school, one current term, one class and one teacher."""

    def setUp(self):
        self.school = School.objects.create(
            name="Integrity Academy",
            short_code="integrity",
        )
        self.session = AcademicSession.objects.create(
            school=self.school,
            name="2025/2026",
            start_date=date(2025, 9, 1),
            end_date=date(2026, 7, 31),
            is_current=True,
        )
        self.term = Term.objects.create(
            school=self.school,
            session=self.session,
            name="First Term",
            start_date=date(2025, 9, 1),
            end_date=date(2025, 12, 19),
            is_current=True,
            results_published=False,
        )
        self.school_class = SchoolClass.objects.create(
            school=self.school,
            name="JSS1A",
        )
        self.offering = ClassOffering.objects.create(
            school=self.school,
            school_class=self.school_class,
            academic_session=self.session,
        )
        self.subject = Subject.objects.create(
            school=self.school,
            name="Mathematics",
            code="MTH",
            pass_mark=40,
        )
        self.class_subject = ClassSubject.objects.create(
            school=self.school,
            subject=self.subject,
            class_offering=self.offering,
        )
        self.teacher = User.objects.create_user(
            username="integrity_teacher",
            email="teacher@integrity.edu",
            password="testpass123",
            school=self.school,
            role=Roles.TEACHER,
        )
        self.assignment = TeacherAssignment.objects.create(
            school=self.school,
            teacher=self.teacher,
            class_subject=self.class_subject,
        )
        self.student_user = User.objects.create_user(
            username="integrity_student",
            email="student@integrity.edu",
            password="testpass123",
            school=self.school,
            role=Roles.STUDENT,
        )
        self.student = Student.objects.create(
            school=self.school,
            user=self.student_user,
            admission_number="INT-001",
            date_of_birth=date(2010, 1, 1),
            gender=Student.MALE,
            admission_date=date(2025, 9, 1),
        )
        self.enrollment = ClassEnrollment.objects.create(
            school=self.school,
            student=self.student,
            school_class=self.school_class,
            session=self.session,
            class_offering=self.offering,
            is_current=True,
        )

    def _make_score(self, status=Score.MODERATION_APPROVED, **overrides):
        values = {
            "test_1": 8,
            "test_2": 9,
            "test_3": 7,
            "exam_score": 50,
        }
        values.update(overrides)
        return Score.objects.create(
            school=self.school,
            student=self.student,
            class_subject=self.class_subject,
            term=self.term,
            entered_by=self.teacher,
            moderation_status=status,
            **values,
        )


class ParentResultPublicationGateTests(AcademicIntegrityTestCase):
    """ACA-01: the child-detail summary honours results_published."""

    def setUp(self):
        super().setUp()
        self.parent_user = User.objects.create_user(
            username="integrity_parent",
            email="parent@integrity.edu",
            password="testpass123",
            school=self.school,
            role=Roles.PARENT,
        )
        StudentGuardianLink.objects.create(
            school=self.school,
            student=self.student,
            guardian=self.parent_user,
            is_primary_contact=True,
        )
        TermResult.objects.create(
            school=self.school,
            student=self.student,
            term=self.term,
            grand_total=525,
            average=Decimal("87.50"),
            overall_position=7,
            total_subjects=6,
        )
        self.client.force_login(self.parent_user)

    def _get_child_detail(self):
        return self.client.get(
            reverse("parent-child-detail", kwargs={"pk": self.student.pk})
        )

    def test_unpublished_summary_is_not_rendered(self):
        response = self._get_child_detail()

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.context["current_term_result"])
        self.assertNotContains(response, "87.5")
        self.assertNotContains(response, "7<span")

    def test_published_summary_is_rendered(self):
        self.term.results_published = True
        self.term.save(update_fields=["results_published"])

        response = self._get_child_detail()

        self.assertEqual(response.status_code, 200)
        self.assertIsNotNone(response.context["current_term_result"])
        self.assertContains(response, "87.5")
        self.assertContains(response, ">7<span")


class TeacherPublishedTermEditTests(AcademicIntegrityTestCase):
    """ACA-02: published terms are immutable through the teacher score route."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.teacher)

    def _post(self, score, value="10"):
        return self.client.post(
            reverse("score_update", args=[self.assignment.pk, score.pk]),
            {"exam_score": value},
        )

    def test_published_term_score_edit_is_refused(self):
        score = self._make_score(exam_score=50)
        self.term.results_published = True
        self.term.save(update_fields=["results_published"])

        response = self._post(score)

        self.assertEqual(response.status_code, 403)
        score.refresh_from_db()
        self.assertEqual(score.exam_score, 50)
        self.assertEqual(score.moderation_status, Score.MODERATION_APPROVED)

    def test_unpublished_term_score_edit_is_allowed(self):
        score = self._make_score(exam_score=50)

        response = self._post(score)

        self.assertEqual(response.status_code, 200)
        score.refresh_from_db()
        self.assertEqual(score.exam_score, 10)


class TeacherEditRecomputesAggregateTests(AcademicIntegrityTestCase):
    """ACA-03: resetting moderation after an edit refreshes TermResult."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.teacher)

    def test_teacher_edit_drops_stale_aggregate(self):
        score = self._make_score()
        compute_positions(self.class_subject, self.term)
        compute_term_summary(self.offering, self.term)
        self.assertTrue(
            TermResult.objects.filter(student=self.student, term=self.term).exists()
        )

        response = self.client.post(
            reverse("score_update", args=[self.assignment.pk, score.pk]),
            {"exam_score": "40"},
        )

        self.assertEqual(response.status_code, 200)
        score.refresh_from_db()
        self.assertEqual(score.moderation_status, Score.MODERATION_PENDING)
        tr = TermResult.objects.get(student=self.student, term=self.term)
        self.assertEqual(tr.grand_total, 0)
        self.assertEqual(tr.average, 0)
        self.assertIsNone(tr.overall_position)
        self.assertEqual(tr.total_subjects, 0)


class ScoreModerationWritePathTests(AcademicIntegrityTestCase):
    """ACA-04: every score write resets moderation and recomputes results."""

    def test_model_save_resets_moderation_and_recomputes_aggregate(self):
        score = self._make_score(
            moderated_by=self.teacher,
            moderated_at=timezone.now(),
        )
        self.assertEqual(score.moderation_status, Score.MODERATION_APPROVED)
        self.assertTrue(
            TermResult.objects.filter(student=self.student, term=self.term).exists()
        )

        score.exam_score = 30
        score.save()

        score.refresh_from_db()
        self.assertEqual(score.moderation_status, Score.MODERATION_PENDING)
        self.assertIsNone(score.moderated_by)
        self.assertIsNone(score.moderated_at)
        tr = TermResult.objects.get(student=self.student, term=self.term)
        self.assertEqual(tr.grand_total, 0)
        self.assertIsNone(tr.overall_position)

    def test_position_only_save_does_not_reset_or_recompute(self):
        score = self._make_score()
        self.assertTrue(
            TermResult.objects.filter(student=self.student, term=self.term).exists()
        )

        score.position = 1
        score.save(update_fields=["position"])

        score.refresh_from_db()
        self.assertEqual(score.moderation_status, Score.MODERATION_APPROVED)
        self.assertEqual(score.position, 1)
        self.assertTrue(
            TermResult.objects.filter(student=self.student, term=self.term).exists()
        )

    def test_django_admin_score_edit_resets_and_recomputes(self):
        score = self._make_score(
            moderated_by=self.teacher,
            moderated_at=timezone.now(),
        )
        self.assertTrue(
            TermResult.objects.filter(student=self.student, term=self.term).exists()
        )
        admin_user = User.objects.create_superuser(
            username="integrity_admin",
            email="admin@integrity.edu",
            password="testpass123",
            school=None,
            role=Roles.ADMIN,
        )
        self.client.force_login(admin_user)
        url = reverse("admin:academics_score_change", args=[score.pk])
        data = {
            "school": self.school.pk,
            "student": self.student.pk,
            "class_subject": self.class_subject.pk,
            "term": self.term.pk,
            "test_1": "8",
            "test_2": "9",
            "test_3": "7",
            "exam_score": "45",
            "extra_tests": "{}",
            "moderation_status": Score.MODERATION_APPROVED,
            "moderated_by": str(self.teacher.pk),
            "moderated_at_0": "2025-12-01",
            "moderated_at_1": "10:00:00",
            "_save": "Save",
        }

        response = self.client.post(url, data, HTTP_HOST="localhost")

        self.assertEqual(response.status_code, 302)
        score.refresh_from_db()
        self.assertEqual(score.exam_score, 45)
        self.assertEqual(score.moderation_status, Score.MODERATION_PENDING)
        self.assertIsNone(score.moderated_by)
        self.assertIsNone(score.moderated_at)
        tr = TermResult.objects.get(student=self.student, term=self.term)
        self.assertEqual(tr.grand_total, 0)
        self.assertEqual(tr.average, 0)
        self.assertIsNone(tr.overall_position)


class ScoreBoundsValidationTests(AcademicIntegrityTestCase):
    """ACA-05: ORM writes and extra-test keys enforce score bounds."""

    def test_orm_save_rejects_negative_component(self):
        with self.assertRaises(ValidationError):
            self._make_score(test_1=-1)

    def test_orm_save_rejects_over_max_component(self):
        with self.assertRaises(ValidationError):
            self._make_score(test_1=11)
        self.student_user.refresh_from_db()
        with self.assertRaises(ValidationError):
            self._make_score(exam_score=71)

    def test_extra_tests_reject_unknown_or_base_keys(self):
        with self.assertRaises(ValidationError):
            self._make_score(extra_tests={"test_9": 5})
        with self.assertRaises(ValidationError):
            self._make_score(extra_tests={"test_1": 5})

    def test_extra_tests_validate_configured_key_and_bounds(self):
        self.school.test_max_scores = {
            "test_1": 10,
            "test_2": 10,
            "test_3": 10,
            "test_4": 10,
        }
        self.school.save()

        valid = self._make_score(extra_tests={"test_4": 10})
        self.assertEqual(valid.total_score, 84)

        for bad_value in (11, -1, "5"):
            with self.subTest(bad_value=bad_value):
                with self.assertRaises(ValidationError):
                    self._make_score(
                        test_1=1,
                        extra_tests={"test_4": bad_value},
                    )

    def test_extra_tests_reject_negative_values(self):
        self.school.test_max_scores = {
            "test_1": 10,
            "test_2": 10,
            "test_3": 10,
            "test_4": 10,
        }
        self.school.save()
        with self.assertRaises(ValidationError):
            self._make_score(test_1=1, extra_tests={"test_4": -2})

    def test_database_check_constraint_rejects_negative_update(self):
        score = self._make_score()
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Score.objects.filter(pk=score.pk).update(test_1=-1)
        score.refresh_from_db()
        self.assertEqual(score.test_1, 8)
