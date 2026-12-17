from datetime import date

from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.test import TestCase
from django.urls import reverse

from accounts.models import Roles, User
from academics.models import ClassSubject, Score, Subject, TeacherAssignment
from academics.ranking import compute_positions, compute_term_summary
from core.models import AcademicSession, School, Term
from students.models import (
    ClassEnrollment,
    ClassOffering,
    SchoolClass,
    Student as StudentProfile,
)


class BaseTest(TestCase):
    """Shared setup for most test cases."""

    def setUp(self):
        self.school = School.objects.create(name="Test School", short_code="test")
        self.session = AcademicSession.objects.create(
            school=self.school,
            name="2025/2026",
            start_date="2025-09-01",
            end_date="2026-07-31",
            is_current=True,
        )
        self.term = Term.objects.create(
            school=self.school,
            session=self.session,
            name="First Term",
            start_date="2025-09-01",
            end_date="2025-12-20",
            is_current=True,
        )
        self.teacher_user = User.objects.create_user(
            username="teacher",
            email="t@t.com",
            password="pass",
            school=self.school,
            role=Roles.TEACHER,
        )
        self.student_user = User.objects.create_user(
            username="student",
            email="s@s.com",
            password="pass",
            school=self.school,
            role=Roles.STUDENT,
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
        )
        self.class_subject = ClassSubject.objects.create(
            school=self.school,
            subject=self.subject,
            class_offering=self.offering,
            pass_mark=40,
        )
        self.student_profile = StudentProfile.objects.create(
            school=self.school,
            user=self.student_user,
            admission_number="001",
            date_of_birth="2010-01-01",
            gender=StudentProfile.MALE,
            admission_date="2025-09-01",
        )
        self.enrollment = ClassEnrollment.objects.create(
            school=self.school,
            student=self.student_profile,
            school_class=self.school_class,
            session=self.session,
            class_offering=self.offering,
            is_current=True,
        )
        self.assignment = TeacherAssignment.objects.create(
            school=self.school,
            teacher=self.teacher_user,
            class_subject=self.class_subject,
        )


# ---------------------------------------------------------------------------
# Subject model tests
# ---------------------------------------------------------------------------


class SubjectModelTests(TestCase):
    """Tests for the Subject model."""

    def setUp(self):
        self.school = School.objects.create(
            name="Grace House School",
            short_code="grace-house",
        )
        self.school_class = SchoolClass.objects.create(
            school=self.school,
            name="JSS1A",
        )
        self.session = AcademicSession.objects.create(
            school=self.school,
            name="2025/2026",
            start_date=date(2025, 9, 1),
            end_date=date(2026, 7, 31),
        )
        self.offering = ClassOffering.objects.create(
            school=self.school,
            school_class=self.school_class,
            academic_session=self.session,
        )

    def test_subject_creation(self):
        """Subject should be created with name and code."""
        subject = Subject.objects.create(
            school=self.school,
            name="Mathematics",
            code="MTH",
        )
        ClassSubject.objects.create(
            school=self.school,
            subject=subject,
            class_offering=self.offering,
        )
        self.assertEqual(subject.name, "Mathematics")
        self.assertEqual(subject.code, "MTH")

    def test_subject_unique_code_per_school(self):
        """Same school cannot have two subjects with the same code.

        Two different schools CAN have the same code.
        """
        subject = Subject.objects.create(
            school=self.school,
            name="Mathematics",
            code="MTH",
        )
        ClassSubject.objects.create(
            school=self.school,
            subject=subject,
            class_offering=self.offering,
        )
        # Same school, same code → IntegrityError
        with self.assertRaises(IntegrityError):
            Subject.objects.create(
                school=self.school,
                name="Maths",
                code="MTH",
            )

    def test_same_code_different_schools(self):
        """Two different schools can have subjects with the same code."""
        school2 = School.objects.create(name="Other School", short_code="other")
        class2 = SchoolClass.objects.create(school=school2, name="JSS1A")
        session2 = AcademicSession.objects.create(
            school=school2,
            name="2025/2026",
            start_date=date(2025, 9, 1),
            end_date=date(2026, 7, 31),
        )
        offering2 = ClassOffering.objects.create(
            school=school2,
            school_class=class2,
            academic_session=session2,
        )

        subject1 = Subject.objects.create(
            school=self.school,
            name="Mathematics",
            code="MTH",
        )
        ClassSubject.objects.create(
            school=self.school,
            subject=subject1,
            class_offering=self.offering,
        )
        subject2 = Subject.objects.create(
            school=school2,
            name="Mathematics",
            code="MTH",
        )
        ClassSubject.objects.create(
            school=school2,
            subject=subject2,
            class_offering=offering2,
        )

        self.assertEqual(Subject.objects.for_school(self.school).count(), 1)
        self.assertEqual(Subject.objects.for_school(school2).count(), 1)

    def test_cross_school_isolation(self):
        """Subjects from different schools should not interfere with each other."""
        school2 = School.objects.create(name="Other School", short_code="other")
        class2 = SchoolClass.objects.create(school=school2, name="JSS1A")
        session2 = AcademicSession.objects.create(
            school=school2,
            name="2025/2026",
            start_date=date(2025, 9, 1),
            end_date=date(2026, 7, 31),
        )
        offering2 = ClassOffering.objects.create(
            school=school2,
            school_class=class2,
            academic_session=session2,
        )

        subject1 = Subject.objects.create(
            school=self.school,
            name="Mathematics",
            code="MTH",
        )
        ClassSubject.objects.create(
            school=self.school,
            subject=subject1,
            class_offering=self.offering,
        )
        subject2 = Subject.objects.create(
            school=school2,
            name="Mathematics",
            code="MTH",
        )
        ClassSubject.objects.create(
            school=school2,
            subject=subject2,
            class_offering=offering2,
        )

        self.assertEqual(Subject.objects.for_school(self.school).count(), 1)
        self.assertEqual(Subject.objects.for_school(school2).count(), 1)


# ---------------------------------------------------------------------------
# TeacherAssignment model tests
# ---------------------------------------------------------------------------


class TeacherAssignmentModelTests(TestCase):
    """Tests for the TeacherAssignment model."""

    def setUp(self):
        self.school = School.objects.create(
            name="Grace House School",
            short_code="grace-house",
        )
        self.teacher_user = User.objects.create_user(
            username="mr_smith",
            email="smith@grace.edu",
            password="testpass123",
            school=self.school,
            role=Roles.TEACHER,
            first_name="John",
            last_name="Smith",
        )
        self.admin_user = User.objects.create_user(
            username="admin",
            email="admin@grace.edu",
            password="testpass123",
            school=self.school,
            role=Roles.ADMIN,
        )
        self.school_class = SchoolClass.objects.create(
            school=self.school,
            name="JSS1A",
        )
        self.subject = Subject.objects.create(
            school=self.school,
            name="Mathematics",
            code="MTH",
        )
        self.session = AcademicSession.objects.create(
            school=self.school,
            name="2025/2026",
            start_date=date(2025, 9, 1),
            end_date=date(2026, 7, 31),
        )
        self.offering = ClassOffering.objects.create(
            school=self.school,
            school_class=self.school_class,
            academic_session=self.session,
        )
        self.class_subject = ClassSubject.objects.create(
            school=self.school,
            subject=self.subject,
            class_offering=self.offering,
        )

    def test_teacher_assignment_creation(self):
        """A valid TeacherAssignment should be created successfully."""
        assignment = TeacherAssignment.objects.create(
            school=self.school,
            teacher=self.teacher_user,
            class_subject=self.class_subject,
        )
        self.assertIsNotNone(assignment.pk)
        self.assertEqual(
            str(assignment),
            f"{self.teacher_user} - {self.subject} ({self.offering})",
        )

    def test_teacher_assignment_role_validation(self):
        """Creating a TeacherAssignment with a non-TEACHER user should raise ValidationError."""
        with self.assertRaises(ValidationError):
            assignment = TeacherAssignment(
                school=self.school,
                teacher=self.admin_user,
                class_subject=self.class_subject,
            )
            assignment.full_clean()


# ---------------------------------------------------------------------------
# Score model tests
# ---------------------------------------------------------------------------


class ScoreModelTests(BaseTest):
    """Tests for the Score model fields, computed properties, and constraints."""

    def test_score_creation_and_validation(self):
        """Score with partial fields should compute total_score correctly.

        Verify test_1=15 raises ValidationError and exam_score=75 raises
        ValidationError via full_clean.
        """
        score = Score.objects.create(
            school=self.school,
            student=self.student_profile,
            class_subject=self.class_subject,
            term=self.term,
            test_1=8,
            exam_score=65,
            entered_by=self.teacher_user,
        )
        self.assertEqual(score.total_score, 73)

        # test_1 above 10 → ValidationError
        invalid_score = Score(
            school=self.school,
            student=self.student_profile,
            class_subject=self.class_subject,
            term=self.term,
            test_1=15,
            entered_by=self.teacher_user,
        )
        with self.assertRaises(ValidationError):
            invalid_score.full_clean()

        # exam_score above 70 → ValidationError
        invalid_exam = Score(
            school=self.school,
            student=self.student_profile,
            class_subject=self.class_subject,
            term=self.term,
            exam_score=75,
            entered_by=self.teacher_user,
        )
        with self.assertRaises(ValidationError):
            invalid_exam.full_clean()

    def test_score_clean_uses_school_configured_maxima(self):
        """School-level score scheme (item 26) governs validation.

        Defaults are 10 per test / 70 exam. A school that configures
        test_max_scores={'test_1': 20, 'test_2': 20, 'test_3': 20} accepts
        15 for a test but still rejects 25.
        """
        # Defaults: 15 for test_1 > 10 → rejected
        over_default = Score(
            school=self.school,
            student=self.student_profile,
            class_subject=self.class_subject,
            term=self.term,
            test_1=15,
            entered_by=self.teacher_user,
        )
        with self.assertRaises(ValidationError):
            over_default.full_clean()

        # Custom scheme: 20 per test, 100 exam
        self.school.test_max_scores = {"test_1": 20, "test_2": 20, "test_3": 20}
        self.school.exam_max_score = 100
        self.school.save()

        ok = Score(
            school=self.school,
            student=self.student_profile,
            class_subject=self.class_subject,
            term=self.term,
            test_1=15,
            exam_score=95,
            entered_by=self.teacher_user,
        )
        ok.full_clean()  # should not raise

        over_custom = Score(
            school=self.school,
            student=self.student_profile,
            class_subject=self.class_subject,
            term=self.term,
            test_1=21,
            exam_score=101,
            entered_by=self.teacher_user,
        )
        with self.assertRaises(ValidationError):
            over_custom.full_clean()

    def test_score_component_maxima_helper(self):
        """score_component_maxima maps the school's scheme per component."""
        self.school.test_max_scores = {"test_1": 15, "test_2": 15, "test_3": 15}
        self.school.exam_max_score = 60
        self.school.save()

        self.assertEqual(
            self.school.score_component_maxima(),
            {
                "test_1": 15,
                "test_2": 15,
                "test_3": 15,
                "exam_score": 60,
            },
        )
        self.assertEqual(self.school.total_score_max(), 105)

    def test_score_computed_properties_complete_and_passing(self):
        """A fully filled Score above pass_mark should have is_complete=True, passed=True."""
        score = Score.objects.create(
            school=self.school,
            student=self.student_profile,
            class_subject=self.class_subject,
            term=self.term,
            test_1=8,
            test_2=7,
            test_3=9,
            exam_score=60,
            entered_by=self.teacher_user,
        )
        self.assertEqual(score.total_score, 84)
        self.assertTrue(score.is_complete)
        self.assertTrue(score.passed)

    def test_score_computed_properties_complete_and_failing(self):
        """A fully filled Score below pass_mark should have is_complete=True, passed=False."""
        score = Score.objects.create(
            school=self.school,
            student=self.student_profile,
            class_subject=self.class_subject,
            term=self.term,
            test_1=2,
            test_2=3,
            test_3=1,
            exam_score=10,
            entered_by=self.teacher_user,
        )
        self.assertEqual(score.total_score, 16)
        self.assertTrue(score.is_complete)
        self.assertFalse(score.passed)

    def test_score_computed_properties_incomplete(self):
        """An incomplete Score should have is_complete=False, passed=None.

        total_score should still sum the non-None values.
        """
        score = Score.objects.create(
            school=self.school,
            student=self.student_profile,
            class_subject=self.class_subject,
            term=self.term,
            test_1=5,
            entered_by=self.teacher_user,
        )
        self.assertEqual(score.total_score, 5)
        self.assertFalse(score.is_complete)
        self.assertIsNone(score.passed)

    def test_score_computed_properties_partial_sum(self):
        """Partial scores sum non-None values correctly."""
        score = Score.objects.create(
            school=self.school,
            student=self.student_profile,
            class_subject=self.class_subject,
            term=self.term,
            test_1=8,
            test_2=7,
            exam_score=50,
            entered_by=self.teacher_user,
        )
        # test_3 is None → treated as 0
        self.assertEqual(score.total_score, 65)
        self.assertFalse(score.is_complete)
        self.assertIsNone(score.passed)

    def test_score_unique_constraint(self):
        """Creating a duplicate (student, subject, term) should raise IntegrityError."""
        Score.objects.create(
            school=self.school,
            student=self.student_profile,
            class_subject=self.class_subject,
            term=self.term,
            entered_by=self.teacher_user,
        )
        with self.assertRaises(IntegrityError):
            Score.objects.create(
                school=self.school,
                student=self.student_profile,
                class_subject=self.class_subject,
                term=self.term,
                entered_by=self.teacher_user,
            )

    def test_cross_school_isolation(self):
        """Scores from different schools should not interfere with each other."""
        # School B with identical setup
        school2 = School.objects.create(name="Other School", short_code="other")
        session2 = AcademicSession.objects.create(
            school=school2,
            name="2025/2026",
            start_date="2025-09-01",
            end_date="2026-07-31",
            is_current=True,
        )
        term2 = Term.objects.create(
            school=school2,
            session=session2,
            name="First Term",
            start_date="2025-09-01",
            end_date="2025-12-20",
            is_current=True,
        )
        school_class2 = SchoolClass.objects.create(
            school=school2,
            name="JSS1A",
        )
        offering2 = ClassOffering.objects.create(
            school=school2,
            school_class=school_class2,
            academic_session=session2,
        )
        student_user2 = User.objects.create_user(
            username="student2",
            email="s2@s2.com",
            password="pass",
            school=school2,
            role=Roles.STUDENT,
        )
        student_profile2 = StudentProfile.objects.create(
            school=school2,
            user=student_user2,
            admission_number="002",
            date_of_birth="2010-01-01",
            gender=StudentProfile.MALE,
            admission_date="2025-09-01",
        )

        teacher2 = User.objects.create_user(
            username="teacher2",
            email="t2@t2.com",
            password="pass",
            school=school2,
            role=Roles.TEACHER,
        )

        subject2 = Subject.objects.create(
            school=school2,
            name="Mathematics",
            code="MTH",
        )
        class_subject2 = ClassSubject.objects.create(
            school=school2,
            subject=subject2,
            class_offering=offering2,
        )
        ClassEnrollment.objects.create(
            school=school2,
            student=student_profile2,
            school_class=school_class2,
            session=session2,
            class_offering=offering2,
            is_current=True,
        )

        # Create score in School A
        Score.objects.create(
            school=self.school,
            student=self.student_profile,
            class_subject=self.class_subject,
            term=self.term,
            test_1=8,
            test_2=7,
            test_3=9,
            exam_score=60,
            entered_by=self.teacher_user,
        )

        # Create score in School B
        Score.objects.create(
            school=school2,
            student=student_profile2,
            class_subject=class_subject2,
            term=term2,
            test_1=5,
            test_2=5,
            test_3=5,
            exam_score=30,
            entered_by=teacher2,
        )

        # School A should have 1 score, School B should have 1 score
        self.assertEqual(Score.objects.for_school(self.school).count(), 1)
        self.assertEqual(Score.objects.for_school(school2).count(), 1)

        # The School A score should NOT appear in School B's queryset
        score_a = Score.objects.for_school(self.school).first()
        score_b = Score.objects.for_school(school2).first()
        self.assertNotEqual(score_a.pk, score_b.pk)
        self.assertNotEqual(score_a.total_score, score_b.total_score)

    def test_score_passed_uses_class_specific_pass_mark(self):
        """Score.passed should use ClassSubject override when set."""
        self.subject.pass_mark = 40
        self.subject.save()
        ClassSubject.objects.filter(
            subject=self.subject,
            class_offering=self.offering,
        ).update(pass_mark=50)

        score = Score.objects.create(
            school=self.school,
            student=self.student_profile,
            class_subject=self.class_subject,
            term=self.term,
            test_1=8,
            test_2=7,
            test_3=9,
            exam_score=60,
            entered_by=self.teacher_user,
        )
        self.assertEqual(score.total_score, 84)
        self.assertTrue(score.passed)

    def test_score_passed_uses_snapshotted_configuration_not_mutable_default(self):
        """Changing a catalogue default must not reinterpret an existing score."""
        self.subject.pass_mark = 60
        self.subject.save()

        score = Score.objects.create(
            school=self.school,
            student=self.student_profile,
            class_subject=self.class_subject,
            term=self.term,
            test_1=8,
            test_2=7,
            test_3=9,
            exam_score=20,
            entered_by=self.teacher_user,
        )
        self.assertEqual(score.total_score, 44)
        self.assertEqual(score.class_subject.pass_mark, 40)
        self.assertTrue(score.passed)


# ---------------------------------------------------------------------------
# Ranking tests
# ---------------------------------------------------------------------------


class RankingTests(TestCase):
    """Tests for compute_positions with Olympic/dense ranking."""

    def setUp(self):
        self.school = School.objects.create(
            name="Grace House School",
            short_code="grace-house",
        )
        self.teacher_user = User.objects.create_user(
            username="mr_smith",
            email="smith@grace.edu",
            password="testpass123",
            school=self.school,
            role=Roles.TEACHER,
        )
        self.session = AcademicSession.objects.create(
            school=self.school,
            name="2025/2026",
            start_date=date(2025, 9, 1),
            end_date=date(2026, 7, 31),
        )
        self.term = Term.objects.create(
            school=self.school,
            session=self.session,
            name="First Term",
            start_date=date(2025, 9, 1),
            end_date=date(2025, 12, 20),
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

    # -- helpers -----------------------------------------------------------

    def _create_student(self, username, admission_number):
        """Create a student user + profile."""
        user = User.objects.create_user(
            username=username,
            email=f"{username}@grace.edu",
            password="testpass123",
            school=self.school,
            role=Roles.STUDENT,
        )
        return StudentProfile.objects.create(
            school=self.school,
            user=user,
            admission_number=admission_number,
            date_of_birth=date(2010, 1, 1),
            gender=StudentProfile.MALE,
            admission_date=date(2025, 9, 1),
        )

    def _enroll(self, student):
        """Enroll a student in the test class."""
        return ClassEnrollment.objects.create(
            school=self.school,
            student=student,
            school_class=self.school_class,
            session=self.session,
            class_offering=self.offering,
            is_current=True,
        )

    def _score(self, student, test_1, test_2, test_3, exam_score):
        """Create an approved Score record (ranked state)."""
        return Score.objects.create(
            school=self.school,
            student=student,
            class_subject=self.class_subject,
            term=self.term,
            test_1=test_1,
            test_2=test_2,
            test_3=test_3,
            exam_score=exam_score,
            entered_by=self.teacher_user,
            moderation_status=Score.MODERATION_APPROVED,
        )

    # -- tests -------------------------------------------------------------

    def test_tied_ranking(self):
        """Olympic/dense ranking: tied scores share same position, next skips.

        Scores:   90  85  85  70  → total_score
        Expected:  1   2   2   4  → position
        """
        # Student A: total=90
        stu_a = self._create_student("stu_a", "A001")
        self._enroll(stu_a)
        self._score(stu_a, test_1=10, test_2=10, test_3=10, exam_score=60)

        # Student B: total=85
        stu_b = self._create_student("stu_b", "A002")
        self._enroll(stu_b)
        self._score(stu_b, test_1=8, test_2=9, test_3=8, exam_score=60)

        # Student C: total=85 (tied with B)
        stu_c = self._create_student("stu_c", "A003")
        self._enroll(stu_c)
        self._score(stu_c, test_1=9, test_2=8, test_3=8, exam_score=60)

        # Student D: total=70
        stu_d = self._create_student("stu_d", "A004")
        self._enroll(stu_d)
        self._score(stu_d, test_1=5, test_2=5, test_3=10, exam_score=50)

        compute_positions(self.class_subject, self.term)

        positions = {
            s.student.user.username: s.position
            for s in Score.objects.filter(
                class_subject=self.class_subject, term=self.term
            )
        }

        self.assertEqual(positions["stu_a"], 1)
        self.assertEqual(positions["stu_b"], 2)
        self.assertEqual(positions["stu_c"], 2)
        self.assertEqual(positions["stu_d"], 4)

    def test_incomplete_excluded_from_ranking(self):
        """Scores with any component missing should have position=None and not affect ranking.

        Student A: complete (total 84) → position 1
        Student B: complete (total 68) → position 2
        Student C: incomplete (test_1 only) → position None
        """
        stu_a = self._create_student("stu_a", "B001")
        self._enroll(stu_a)
        self._score(stu_a, test_1=8, test_2=7, test_3=9, exam_score=60)

        stu_b = self._create_student("stu_b", "B002")
        self._enroll(stu_b)
        self._score(stu_b, test_1=5, test_2=6, test_3=7, exam_score=50)

        # Incomplete: test_2, test_3, and exam_score are None
        stu_c = self._create_student("stu_c", "B003")
        self._enroll(stu_c)
        Score.objects.create(
            school=self.school,
            student=stu_c,
            class_subject=self.class_subject,
            term=self.term,
            test_1=5,
            entered_by=self.teacher_user,
        )

        compute_positions(self.class_subject, self.term)

        scores = Score.objects.filter(class_subject=self.class_subject, term=self.term)
        positions = {s.student.user.username: s.position for s in scores}

        self.assertEqual(positions["stu_a"], 1)
        self.assertEqual(positions["stu_b"], 2)
        self.assertIsNone(positions["stu_c"])

    def test_ranking_all_tied(self):
        """All students with the same total_score should get position 1."""
        for username, adm_no in [
            ("stu_a", "C001"),
            ("stu_b", "C002"),
            ("stu_c", "C003"),
        ]:
            student = self._create_student(username, adm_no)
            self._enroll(student)
            self._score(student, test_1=8, test_2=7, test_3=9, exam_score=60)

        compute_positions(self.class_subject, self.term)

        positions = {
            s.student.user.username: s.position
            for s in Score.objects.filter(
                class_subject=self.class_subject, term=self.term
            )
        }

        self.assertEqual(positions["stu_a"], 1)
        self.assertEqual(positions["stu_b"], 1)
        self.assertEqual(positions["stu_c"], 1)

    def test_ranking_single_student(self):
        """A single student should get position 1."""
        student = self._create_student("only_stu", "D001")
        self._enroll(student)
        self._score(student, test_1=8, test_2=7, test_3=9, exam_score=60)

        result = compute_positions(self.class_subject, self.term)

        self.assertEqual(result, 1)
        score = Score.objects.get(student=student)
        self.assertEqual(score.position, 1)

    def test_ranking_no_complete_scores(self):
        """When no scores are complete, compute_positions should return 0."""
        student = self._create_student("incomplete", "E001")
        self._enroll(student)
        Score.objects.create(
            school=self.school,
            student=student,
            class_subject=self.class_subject,
            term=self.term,
            test_1=5,
            entered_by=self.teacher_user,
        )

        result = compute_positions(self.class_subject, self.term)

        self.assertEqual(result, 0)
        score = Score.objects.get(student=student)
        self.assertIsNone(score.position)

    def test_rejected_score_excluded_from_ranking(self):
        """Rejected scores get position=None and never skew the ranking.

        Student A: approved, complete (total 90) → position 1
        Student B: approved, complete (total 70) → position 2
        Student C: rejected, complete (total 95) → position None, and does
                  not take position 1 away from A
        Student D: pending, complete (total 85) → position None
        """
        stu_a = self._create_student("stu_a", "F001")
        self._enroll(stu_a)
        self._score(stu_a, test_1=10, test_2=10, test_3=10, exam_score=60)

        stu_b = self._create_student("stu_b", "F002")
        self._enroll(stu_b)
        self._score(stu_b, test_1=6, test_2=6, test_3=8, exam_score=50)

        # Rejected but would otherwise rank first
        stu_c = self._create_student("stu_c", "F003")
        self._enroll(stu_c)
        Score.objects.create(
            school=self.school,
            student=stu_c,
            class_subject=self.class_subject,
            term=self.term,
            test_1=10,
            test_2=10,
            test_3=10,
            exam_score=65,
            entered_by=self.teacher_user,
            moderation_status=Score.MODERATION_REJECTED,
        )

        # Pending (awaiting moderation)
        stu_d = self._create_student("stu_d", "F004")
        self._enroll(stu_d)
        Score.objects.create(
            school=self.school,
            student=stu_d,
            class_subject=self.class_subject,
            term=self.term,
            test_1=8,
            test_2=8,
            test_3=9,
            exam_score=60,
            entered_by=self.teacher_user,
        )

        compute_positions(self.class_subject, self.term)

        positions = {
            s.student.user.username: s.position
            for s in Score.objects.filter(
                class_subject=self.class_subject, term=self.term
            )
        }

        self.assertEqual(positions["stu_a"], 1)
        self.assertEqual(positions["stu_b"], 2)
        self.assertIsNone(positions["stu_c"])
        self.assertIsNone(positions["stu_d"])

    def test_ranking_only_ranks_approved(self):
        """Pending scores are not ranked; approving them re-ranks."""
        stu_a = self._create_student("stu_a", "G001")
        self._enroll(stu_a)
        stu_b = self._create_student("stu_b", "G002")
        self._enroll(stu_b)

        Score.objects.create(
            school=self.school,
            student=stu_a,
            class_subject=self.class_subject,
            term=self.term,
            test_1=9,
            test_2=9,
            test_3=9,
            exam_score=60,
            entered_by=self.teacher_user,
        )
        Score.objects.create(
            school=self.school,
            student=stu_b,
            class_subject=self.class_subject,
            term=self.term,
            test_1=10,
            test_2=10,
            test_3=10,
            exam_score=65,
            entered_by=self.teacher_user,
            moderation_status=Score.MODERATION_APPROVED,
        )

        compute_positions(self.class_subject, self.term)

        self.assertIsNone(Score.objects.get(student=stu_a).position)
        self.assertEqual(Score.objects.get(student=stu_b).position, 1)

        # Admin approves A → recompute → both ranked, B drops to 2
        Score.objects.filter(student=stu_a).update(
            moderation_status=Score.MODERATION_APPROVED,
        )
        compute_positions(self.class_subject, self.term)

        self.assertEqual(Score.objects.get(student=stu_a).position, 2)
        self.assertEqual(Score.objects.get(student=stu_b).position, 1)


class TermSummaryModerationTests(TestCase):
    """TermResult aggregates must only reflect moderated (approved) scores."""

    def setUp(self):
        self.school = School.objects.create(
            name="Grace House School",
            short_code="grace-house",
        )
        self.teacher_user = User.objects.create_user(
            username="mr_smith",
            email="smith@grace.edu",
            password="testpass123",
            school=self.school,
            role=Roles.TEACHER,
        )
        self.session = AcademicSession.objects.create(
            school=self.school,
            name="2025/2026",
            start_date=date(2025, 9, 1),
            end_date=date(2026, 7, 31),
        )
        self.term = Term.objects.create(
            school=self.school,
            session=self.session,
            name="First Term",
            start_date=date(2025, 9, 1),
            end_date=date(2025, 12, 20),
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

    def _make_student(self, username, admission_number):
        user = User.objects.create_user(
            username=username,
            email=f"{username}@grace.edu",
            password="testpass123",
            school=self.school,
            role=Roles.STUDENT,
        )
        return StudentProfile.objects.create(
            school=self.school,
            user=user,
            admission_number=admission_number,
            date_of_birth=date(2010, 1, 1),
            gender=StudentProfile.MALE,
            admission_date=date(2025, 9, 1),
        )

    def _enroll(self, student):
        return ClassEnrollment.objects.create(
            school=self.school,
            student=student,
            school_class=self.school_class,
            session=self.session,
            class_offering=self.offering,
            is_current=True,
        )

    def test_term_summary_excludes_rejected_and_pending(self):
        """TermResult aggregates count only approved complete scores."""
        from academics.models import TermResult

        approved = self._make_student("approved", "A001")
        self._enroll(approved)
        rejected = self._make_student("rejected", "A002")
        self._enroll(rejected)
        pending = self._make_student("pending", "A003")
        self._enroll(pending)

        # Approved: total 84
        Score.objects.create(
            school=self.school,
            student=approved,
            class_subject=self.class_subject,
            term=self.term,
            test_1=8,
            test_2=7,
            test_3=9,
            exam_score=60,
            entered_by=self.teacher_user,
            moderation_status=Score.MODERATION_APPROVED,
        )
        # Rejected: higher total (95) — must not appear anywhere
        Score.objects.create(
            school=self.school,
            student=rejected,
            class_subject=self.class_subject,
            term=self.term,
            test_1=10,
            test_2=10,
            test_3=10,
            exam_score=65,
            entered_by=self.teacher_user,
            moderation_status=Score.MODERATION_REJECTED,
        )
        # Pending: awaiting review
        Score.objects.create(
            school=self.school,
            student=pending,
            class_subject=self.class_subject,
            term=self.term,
            test_1=9,
            test_2=9,
            test_3=9,
            exam_score=60,
            entered_by=self.teacher_user,
        )

        count = compute_term_summary(self.offering, self.term)

        self.assertEqual(count, 1)
        tr = TermResult.objects.get(student=approved)
        self.assertEqual(tr.grand_total, 84)
        self.assertEqual(tr.total_subjects, 1)
        self.assertEqual(tr.overall_position, 1)
        self.assertFalse(TermResult.objects.filter(student=rejected).exists())
        self.assertFalse(TermResult.objects.filter(student=pending).exists())

    def test_term_summary_nulls_stale_row_preserving_manual_fields(self):
        """A rejected score clears computed aggregates but keeps manual fields."""
        from academics.models import TermResult

        student = self._make_student("stu_a", "H001")
        self._enroll(student)

        score = Score.objects.create(
            school=self.school,
            student=student,
            class_subject=self.class_subject,
            term=self.term,
            test_1=8,
            test_2=7,
            test_3=9,
            exam_score=60,
            entered_by=self.teacher_user,
            moderation_status=Score.MODERATION_APPROVED,
        )

        self.assertEqual(compute_term_summary(self.offering, self.term), 1)
        TermResult.objects.filter(student=student, term=self.term).update(
            days_present=42, class_teacher_remark="Great effort"
        )

        # Admin rejects the score, then a recompute clears the stale aggregates
        score.moderation_status = Score.MODERATION_REJECTED
        score.save(update_fields=["moderation_status"])
        compute_term_summary(self.offering, self.term)

        tr = TermResult.objects.get(student=student, term=self.term)
        self.assertEqual(tr.grand_total, 0)
        self.assertEqual(tr.average, 0)
        self.assertIsNone(tr.overall_position)
        self.assertEqual(tr.total_subjects, 0)
        self.assertEqual(tr.days_present, 42)
        self.assertEqual(tr.class_teacher_remark, "Great effort")


# ---------------------------------------------------------------------------
# Teacher dashboard smoke tests
# ---------------------------------------------------------------------------


class TeacherDashboardSmokeTests(BaseTest):
    """The teacher dashboard answers 'what needs action' with scoring progress."""

    def test_dashboard_flags_incomplete_assignment(self):
        """An assignment with incomplete scores shows a needs-action state."""
        self.client.force_login(self.teacher_user)
        resp = self.client.get("/teacher/")

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Needs scoring")
        self.assertContains(resp, "0 of 1 scored")
        self.assertContains(resp, "Open class")
        self.assertNotContains(resp, "All assignments fully graded")

    def test_dashboard_shows_term_aware_kpis(self):
        """Dashboard is task-first: term status + earned numbers, no nav trivia."""
        self.client.force_login(self.teacher_user)
        resp = self.client.get("/teacher/")

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "First Term")
        self.assertContains(resp, "Results not published")
        self.assertContains(resp, "0 of 1 scored")
        self.assertNotContains(resp, "My Subjects")
        self.assertNotContains(resp, "My Classes")
        self.assertNotContains(resp, "Scores Entered")

    def test_dashboard_shows_all_complete_state(self):
        """An assignment fully graded clears the queue and toasts once."""
        Score.objects.create(
            school=self.school,
            student=self.student_profile,
            class_subject=self.class_subject,
            term=self.term,
            test_1=8,
            test_2=7,
            test_3=9,
            exam_score=60,
            entered_by=self.teacher_user,
        )
        self.client.force_login(self.teacher_user)
        resp = self.client.get("/teacher/")

        self.assertEqual(resp.status_code, 200)
        # No pending-work rows when everything is complete
        self.assertNotContains(resp, "Needs scoring")
        self.assertContains(resp, "Nothing is waiting on you")
        # The green confirmation is a one-time toast, not a static banner.
        self.assertContains(resp, "All assignments fully graded")

    def test_dashboard_all_complete_toast_is_one_time(self):
        """The 'fully graded' toast appears only once per session."""
        Score.objects.create(
            school=self.school,
            student=self.student_profile,
            class_subject=self.class_subject,
            term=self.term,
            test_1=8,
            test_2=7,
            test_3=9,
            exam_score=60,
            entered_by=self.teacher_user,
        )
        self.client.force_login(self.teacher_user)
        first = self.client.get("/teacher/")
        self.assertContains(first, "All assignments fully graded")

        second = self.client.get("/teacher/")
        self.assertNotContains(second, "All assignments fully graded")

    def test_dashboard_shows_progress_fraction(self):
        """The scoring queue reports scored/total students for each assignment."""
        self.client.force_login(self.teacher_user)
        resp = self.client.get("/teacher/")

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "0 of 1 scored")


class TeacherScoreGridOrderingTests(BaseTest):
    """The score grid puts the teacher's next actions first."""

    def _add_student(self, username, admission_number):
        user = User.objects.create_user(
            username=username,
            email=f"{username}@test.com",
            password="pass",
            school=self.school,
            role=Roles.STUDENT,
        )
        student = StudentProfile.objects.create(
            school=self.school,
            user=user,
            admission_number=admission_number,
            date_of_birth=date(2010, 1, 1),
            gender=StudentProfile.MALE,
            admission_date=date(2025, 9, 1),
        )
        ClassEnrollment.objects.create(
            school=self.school,
            student=student,
            school_class=self.school_class,
            session=self.session,
            class_offering=self.offering,
            is_current=True,
        )
        return student

    def test_score_grid_prioritizes_rejected_then_incomplete_scores(self):
        complete = self._add_student("complete", "002")
        incomplete = self._add_student("incomplete", "003")
        rejected = self._add_student("rejected", "004")

        Score.objects.create(
            school=self.school,
            student=complete,
            class_subject=self.class_subject,
            term=self.term,
            test_1=8,
            test_2=7,
            test_3=9,
            exam_score=60,
            entered_by=self.teacher_user,
            moderation_status=Score.MODERATION_APPROVED,
        )
        Score.objects.create(
            school=self.school,
            student=incomplete,
            class_subject=self.class_subject,
            term=self.term,
            test_1=8,
            entered_by=self.teacher_user,
        )
        Score.objects.create(
            school=self.school,
            student=rejected,
            class_subject=self.class_subject,
            term=self.term,
            test_1=8,
            test_2=7,
            test_3=9,
            exam_score=60,
            entered_by=self.teacher_user,
            moderation_status=Score.MODERATION_REJECTED,
        )

        self.client.force_login(self.teacher_user)
        # POST first to ensure score rows exist for all enrolled students
        self.client.post(reverse("score_grid", args=[self.assignment.pk]))
        response = self.client.get(reverse("score_grid", args=[self.assignment.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [score.student.admission_number for score in response.context["scores"]],
            ["004", "001", "003", "002"],
        )
