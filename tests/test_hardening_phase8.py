"""Regression tests for Phase 8 hardening findings.

Covers: SEC-03, SEC-08, OPS-11, AUTH-06, AUTH-07, AUTH-08, AUTH-09,
WF-06, WF-07, WF-08, WF-09, TEN-04, ACA-06, ACA-09.
"""

from datetime import date
from decimal import Decimal
import io
import os
import tempfile
from unittest.mock import patch

from django.contrib.admin.sites import site
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import Roles, User
from academics.models import (
    ClassSubject,
    GradeScale,
    Score,
    Subject,
    TeacherAssignment,
)
from academics.services import publish_results
from core.models import AcademicSession, AuditLog, School, Term
from data_import.importers import StudentImporter
from fees.models import Invoice
from inventory.models import InventoryItem
from notifications.models import NotificationLog
from notifications.utils import send_sms
from students.models import (
    ClassEnrollment,
    ClassOffering,
    SchoolClass,
    Student,
    StudentGuardianLink,
)
from students.utils import generate_admission_number


class Phase8Base(TestCase):
    def setUp(self):
        self.school = School.objects.create(
            name="Phase Eight Academy",
            short_code="p8a",
        )
        self.session = AcademicSession.objects.create(
            school=self.school,
            name="2025/2026",
            start_date=date(2025, 9, 1),
            end_date=date(2026, 8, 31),
            is_current=True,
        )
        self.term = Term.objects.create(
            school=self.school,
            session=self.session,
            name="First Term",
            start_date=date(2025, 9, 1),
            end_date=date(2025, 12, 15),
            is_current=True,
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
        self.admin = User.objects.create_user(
            username="p8_admin",
            email="p8admin@example.edu",
            password="StrongPass-2026",
            first_name="Phase",
            last_name="Admin",
            school=self.school,
            role=Roles.ADMIN,
        )
        self.teacher = User.objects.create_user(
            username="p8_teacher",
            email="p8teacher@example.edu",
            password="StrongPass-2026",
            first_name="Phase",
            last_name="Teacher",
            school=self.school,
            role=Roles.TEACHER,
        )
        self.assignment = TeacherAssignment.objects.create(
            school=self.school,
            teacher=self.teacher,
            class_subject=self.class_subject,
        )
        self.student_user = User.objects.create_user(
            username="p8_student",
            email="p8student@example.edu",
            password="StrongPass-2026",
            first_name="Phase",
            last_name="Student",
            school=self.school,
            role=Roles.STUDENT,
        )
        self.student = Student.objects.create(
            school=self.school,
            user=self.student_user,
            admission_number="P8-001",
            date_of_birth=date(2012, 1, 1),
            gender=Student.MALE,
            admission_date=date(2025, 9, 1),
        )
        ClassEnrollment.objects.create(
            school=self.school,
            student=self.student,
            school_class=self.school_class,
            session=self.session,
            class_offering=self.offering,
            is_current=True,
        )


class Sec03SmsLoggingTests(Phase8Base):
    def test_sms_log_omits_phone_and_message_body(self):
        self.student_user.phone_number = "08031234567"
        self.student_user.save(update_fields=["phone_number"])
        secret_message = "Chidi owes NGN 50,000 for first term"
        with self.assertLogs("notifications.utils", level="INFO") as captured:
            send_sms(self.student_user, secret_message, reference="pay-ref-9")
        output = "\n".join(captured.output)
        self.assertNotIn("08031234567", output)
        self.assertNotIn(secret_message, output)
        self.assertIn(f"user_id={self.student_user.pk}", output)
        self.assertIn("pay-ref-9", output)


class Sec08PassportUploadTests(Phase8Base):
    def test_spoofed_passport_is_rejected_before_student_creation(self):
        self.client.force_login(self.admin)
        bad = SimpleUploadedFile(
            "passport.png",
            b"not really a png",
            content_type="image/png",
        )
        response = self.client.post(
            reverse("school_admin:student_create"),
            {
                "first_name": "New",
                "last_name": "Student",
                "date_of_birth": "2012-02-02",
                "gender": "MALE",
                "admission_date": "2025-09-01",
                "passport": bad,
            },
            HTTP_HOST="localhost",
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(
            Student.objects.filter(school=self.school, user__first_name="New").exists()
        )

    def test_valid_passport_is_accepted(self):
        from PIL import Image

        buffer = io.BytesIO()
        Image.new("RGB", (10, 10), color="white").save(buffer, format="PNG")
        good = SimpleUploadedFile(
            "passport.png",
            buffer.getvalue(),
            content_type="image/png",
        )
        self.client.force_login(self.admin)
        response = self.client.post(
            reverse("school_admin:student_create"),
            {
                "first_name": "New",
                "last_name": "Student",
                "date_of_birth": "2012-02-02",
                "gender": "MALE",
                "admission_date": "2025-09-01",
                "passport": good,
            },
            HTTP_HOST="localhost",
        )
        self.assertEqual(response.status_code, 302)
        created = Student.objects.get(school=self.school, user__first_name="New")
        self.assertTrue(created.passport)


class Ops11ClearStudentDataTests(Phase8Base):
    def test_requires_confirmation_phrase(self):
        with self.assertRaises(CommandError):
            call_command(
                "clear_student_data",
                school=self.school.short_code,
                confirm="wrong",
                verbosity=0,
            )
        self.assertTrue(Student.objects.filter(pk=self.student.pk).exists())

    def test_confirmed_run_takes_backup_before_deleting(self):
        with patch(
            "core.management.commands.clear_student_data.call_command"
        ) as mock_call:
            call_command(
                "clear_student_data",
                school=self.school.short_code,
                confirm=self.school.short_code,
                verbosity=0,
            )
        mock_call.assert_called_once_with("backup_database")
        self.assertFalse(Student.objects.filter(pk=self.student.pk).exists())


@override_settings(STAFF_SESSION_COOKIE_AGE=1800)
class Auth06SessionAgeTests(Phase8Base):
    def test_staff_login_uses_shorter_session_age(self):
        response = self.client.post(
            reverse("login"),
            {"username": self.admin.username, "password": "StrongPass-2026"},
            HTTP_HOST="localhost",
        )
        self.assertEqual(response.status_code, 302)
        self.assertLessEqual(self.client.session.get_expiry_age(), 1800)

    def test_student_login_keeps_default_session_age(self):
        response = self.client.post(
            reverse("login"),
            {"username": self.student_user.username, "password": "StrongPass-2026"},
            HTTP_HOST="localhost",
        )
        self.assertEqual(response.status_code, 302)
        self.assertGreater(self.client.session.get_expiry_age(), 1800)


class Auth07RoleMixinTests(Phase8Base):
    def test_inactive_user_is_denied(self):
        self.teacher.is_active = False
        self.teacher.save(update_fields=["is_active"])
        self.client.force_login(self.teacher)
        response = self.client.get(
            reverse("teacher_assignments"),
            HTTP_HOST="localhost",
        )
        self.assertIn(response.status_code, (302, 403))

    def test_user_without_school_is_denied(self):
        orphan = User.objects.create_user(
            username="p8_orphan",
            email="orphan@example.edu",
            password="StrongPass-2026",
            school=None,
            role=Roles.TEACHER,
        )
        self.client.force_login(orphan)
        response = self.client.get(
            reverse("teacher_assignments"),
            HTTP_HOST="localhost",
        )
        self.assertEqual(response.status_code, 403)


class Auth08MutationMethodTests(Phase8Base):
    def test_bell_dropdown_get_does_not_mark_read_but_post_does(self):
        log = NotificationLog.objects.create(
            school=self.school,
            recipient=self.student_user,
            channel=NotificationLog.Channel.IN_APP,
            subject="Unread",
            message="Read me",
            status=NotificationLog.Status.QUEUED,
        )
        self.client.force_login(self.student_user)
        self.client.get(reverse("notifications:bell_dropdown"), HTTP_HOST="localhost")
        log.refresh_from_db()
        self.assertEqual(log.status, NotificationLog.Status.QUEUED)

        self.client.post(reverse("notifications:bell_dropdown"), HTTP_HOST="localhost")
        log.refresh_from_db()
        self.assertEqual(log.status, NotificationLog.Status.SENT)

    def test_score_grid_get_is_read_only_and_post_creates_placeholders(self):
        self.client.force_login(self.teacher)
        url = reverse("score_grid", args=[self.assignment.pk])
        get_response = self.client.get(url, HTTP_HOST="localhost")
        self.assertEqual(get_response.status_code, 200)
        self.assertEqual(
            Score.objects.filter(
                student=self.student,
                class_subject=self.class_subject,
                term=self.term,
            ).count(),
            0,
        )

        post_response = self.client.post(url, HTTP_HOST="localhost")
        self.assertEqual(post_response.status_code, 200)
        self.assertEqual(
            Score.objects.filter(
                student=self.student,
                class_subject=self.class_subject,
                term=self.term,
            ).count(),
            1,
        )
        self.client.post(url, HTTP_HOST="localhost")
        self.assertEqual(
            Score.objects.filter(
                student=self.student,
                class_subject=self.class_subject,
                term=self.term,
            ).count(),
            1,
        )


class Auth09MakePaymentTests(Phase8Base):
    def setUp(self):
        super().setUp()
        self.invoice = Invoice.objects.create(
            school=self.school,
            student=self.student,
            term=self.term,
            total_amount=Decimal("50000.00"),
        )

    def test_malformed_json_returns_400(self):
        self.client.force_login(self.admin)
        response = self.client.post(
            reverse("fees:make-payment", args=[self.invoice.pk]),
            data="not-json",
            content_type="application/json",
            HTTP_HOST="localhost",
        )
        self.assertEqual(response.status_code, 400)

    def test_callback_url_is_pinned_to_return_view(self):
        self.client.force_login(self.admin)
        with patch(
            "fees.views.paystack_initiate", return_value={"status": True}
        ) as mocked:
            response = self.client.post(
                reverse("fees:make-payment", args=[self.invoice.pk]),
                data={
                    "email": "payer@example.edu",
                    "callback_url": "https://evil.example/steal",
                },
                content_type="application/json",
                HTTP_HOST="localhost",
            )
        self.assertEqual(response.status_code, 200)
        callback_url = mocked.call_args.args[2]
        self.assertTrue(
            callback_url.endswith(reverse("fees:payment-return")),
            callback_url,
        )
        self.assertNotIn("evil.example", callback_url)


class Wf06GuardianImportTests(Phase8Base):
    def _write_csv(self, content):
        handle = tempfile.NamedTemporaryFile(
            mode="w",
            suffix=".csv",
            delete=False,
            encoding="utf-8-sig",
        )
        handle.write(content)
        handle.close()
        self.addCleanup(os.unlink, handle.name)
        return handle.name

    def test_invalid_relationship_is_rejected(self):
        path = self._write_csv(
            "first_name,last_name,gender,guardian_1_name,guardian_1_relationship\n"
            "Ada,Lovelace,F,Augusta Lovelace,COUSIN\n"
        )
        result = StudentImporter(self.school).import_csv(path)
        self.assertEqual(result["created"], 0)
        self.assertTrue(result["errors"])
        self.assertIn("Invalid guardian relationship", result["errors"][0]["message"])
        self.assertFalse(
            Student.objects.filter(school=self.school, user__first_name="Ada").exists()
        )

    def test_duplicate_guardian_entries_create_one_link(self):
        path = self._write_csv(
            "first_name,last_name,gender,guardian_1_name,guardian_1_email,"
            "guardian_1_phone,guardian_1_relationship,guardian_2_name,"
            "guardian_2_email,guardian_2_phone,guardian_2_relationship\n"
            "Ada,Lovelace,F,Augusta Lovelace,augusta@example.edu,08030000001,MOTHER,"
            "Augusta Lovelace,augusta@example.edu,08030000001,MOTHER\n"
        )
        result = StudentImporter(self.school).import_csv(path)
        self.assertEqual(result["created"], 1, result["errors"])
        student = Student.objects.get(school=self.school, user__first_name="Ada")
        self.assertEqual(StudentGuardianLink.objects.filter(student=student).count(), 1)


class Wf07Wf08PublishingTests(Phase8Base):
    def setUp(self):
        super().setUp()
        self.guardian = User.objects.create_user(
            username="p8_parent",
            email="p8parent@example.edu",
            password="StrongPass-2026",
            first_name="Phase",
            last_name="Parent",
            school=self.school,
            role=Roles.PARENT,
        )
        StudentGuardianLink.objects.create(
            school=self.school,
            student=self.student,
            guardian=self.guardian,
            relationship=StudentGuardianLink.MOTHER,
            is_primary_contact=True,
        )
        Score.objects.create(
            school=self.school,
            student=self.student,
            class_subject=self.class_subject,
            term=self.term,
            test_1=8,
            test_2=7,
            test_3=9,
            exam_score=60,
            entered_by=self.teacher,
            moderation_status=Score.MODERATION_APPROVED,
        )

    def test_publish_notifies_student_and_parent_with_role_urls(self):
        updated, _ = publish_results(
            self.term,
            school=self.school,
            request_user=self.admin,
        )
        self.assertTrue(updated)
        self.term.refresh_from_db()
        self.assertTrue(self.term.results_published)

        student_log = NotificationLog.objects.get(
            recipient=self.student_user,
            channel="IN_APP",
        )
        parent_log = NotificationLog.objects.get(
            recipient=self.guardian,
            channel="IN_APP",
        )
        self.assertEqual(
            student_log.url,
            reverse(
                "student-result-booklet",
                kwargs={"term_id": self.term.pk},
            ),
        )
        self.assertEqual(
            parent_log.url,
            reverse(
                "parent-child-result-booklet",
                kwargs={"child_pk": self.student.pk, "term_id": self.term.pk},
            ),
        )

    def test_publish_is_idempotent(self):
        publish_results(self.term, school=self.school, request_user=self.admin)
        count = NotificationLog.objects.count()
        publish_results(self.term, school=self.school, request_user=self.admin)
        self.assertEqual(NotificationLog.objects.count(), count)

    def test_term_admin_action_uses_shared_service(self):
        term_admin = site._registry[Term]
        request = RequestFactory().post("/")
        request.user = self.admin
        term_admin.message_user = lambda *args, **kwargs: None
        term_admin.publish_results(request, Term.objects.filter(pk=self.term.pk))
        self.term.refresh_from_db()
        self.assertTrue(self.term.results_published)
        self.assertEqual(NotificationLog.objects.count(), 2)


class Wf09AdmissionLockTests(Phase8Base):
    def test_select_for_update_queryset_is_evaluated(self):
        with patch("students.utils.Student.objects.select_for_update") as mock_lock:
            locked_qs = mock_lock.return_value.filter.return_value
            locked_qs.values_list.return_value = [1, 2]
            with patch("students.utils._next_admission_sequence", return_value=7):
                number = generate_admission_number(self.school, None, year=2026)
        mock_lock.assert_called_once()
        locked_qs.values_list.assert_called_once_with("pk", flat=True)
        self.assertTrue(number.endswith("007"))


class Ten04InventoryClassScopingTests(Phase8Base):
    def test_cross_school_class_is_rejected(self):
        other_school = School.objects.create(
            name="Other School",
            short_code="oth",
        )
        other_class = SchoolClass.objects.create(
            school=other_school,
            name="Other Class",
        )
        self.client.force_login(self.admin)
        response = self.client.post(
            reverse("school_admin:inventory_item_create"),
            {"name": "Textbook", "school_class": other_class.pk},
            HTTP_HOST="localhost",
        )
        self.assertIn(response.status_code, (302, 404))
        self.assertFalse(InventoryItem.objects.filter(school=self.school).exists())


class Aca06GradeScaleTests(Phase8Base):
    def test_inverted_band_is_rejected(self):
        band = GradeScale(
            school=self.school,
            min_score=80,
            max_score=70,
            label="X",
            remark="Broken",
        )
        with self.assertRaises(ValidationError):
            band.full_clean()

    def test_overlapping_band_is_rejected(self):
        GradeScale.objects.create(
            school=self.school,
            min_score=70,
            max_score=100,
            label="A",
            remark="Excellent",
        )
        band = GradeScale(
            school=self.school,
            min_score=60,
            max_score=75,
            label="B",
            remark="Good",
        )
        with self.assertRaises(ValidationError):
            band.full_clean()

    def test_full_coverage_validation_detects_gaps(self):
        GradeScale.objects.create(
            school=self.school,
            min_score=40,
            max_score=100,
            label="A",
            remark="Excellent",
        )
        with self.assertRaises(ValidationError):
            GradeScale.validate_full_coverage(self.school, max_score=100)


class Aca09ModerationAuditTests(Phase8Base):
    def test_bulk_approval_audits_each_score(self):
        Score.objects.create(
            school=self.school,
            student=self.student,
            class_subject=self.class_subject,
            term=self.term,
            test_1=8,
            test_2=7,
            test_3=9,
            exam_score=60,
            entered_by=self.teacher,
        )
        self.client.force_login(self.admin)
        AuditLog.objects.all().delete()
        response = self.client.post(
            reverse("school_admin:review_results"),
            {
                "action": "approve_all",
                "term_id": self.term.pk,
                "class_id": self.school_class.pk,
            },
            HTTP_HOST="localhost",
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            AuditLog.objects.filter(
                model_name="Score",
                action=AuditLog.Action.UPDATE,
            ).exists()
        )
