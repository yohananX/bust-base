"""Security tests for authenticated, tenant-scoped media serving (MEDIA-01)."""

import os
import shutil
import tempfile
from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import Roles
from core.models import School
from fees.models import Payment
from students.models import Student, StudentGuardianLink

User = get_user_model()

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


class MediaServingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.school_a = School.objects.create(
            name="Media School A",
            short_code="media-a",
            logo="school_logos/logo.png",
        )
        cls.school_b = School.objects.create(
            name="Media School B",
            short_code="media-b",
        )

        cls.admin_a = cls._user("m_admin_a", cls.school_a, Roles.ADMIN)
        cls.teacher_a = cls._user("m_teacher_a", cls.school_a, Roles.TEACHER)
        cls.parent_a1 = cls._user("m_parent_a1", cls.school_a, Roles.PARENT)
        cls.parent_a2 = cls._user("m_parent_a2", cls.school_a, Roles.PARENT)
        cls.student_a1_user = cls._user("m_student_a1", cls.school_a, Roles.STUDENT)
        cls.student_a2_user = cls._user("m_student_a2", cls.school_a, Roles.STUDENT)

        cls.admin_b = cls._user("m_admin_b", cls.school_b, Roles.ADMIN)
        cls.teacher_b = cls._user("m_teacher_b", cls.school_b, Roles.TEACHER)
        cls.parent_b = cls._user("m_parent_b", cls.school_b, Roles.PARENT)
        cls.student_b_user = cls._user("m_student_b", cls.school_b, Roles.STUDENT)

        cls.student_a1 = cls._student(
            cls.school_a, cls.student_a1_user, "MA-001", "passports/student_a1.png"
        )
        cls.student_a2 = cls._student(
            cls.school_a, cls.student_a2_user, "MA-002", "passports/student_a2.png"
        )
        cls.student_b = cls._student(
            cls.school_b, cls.student_b_user, "MB-001", "passports/student_b.png"
        )
        cls.student_a1_user.passport = "passports/student_a1_user.png"
        cls.student_a1_user.save(update_fields=["passport"])
        cls.parent_a1.passport = "passports/parent_a1.png"
        cls.parent_a1.save(update_fields=["passport"])

        StudentGuardianLink.objects.create(
            school=cls.school_a,
            student=cls.student_a1,
            guardian=cls.parent_a1,
            relationship="FATHER",
            is_primary_contact=True,
        )
        StudentGuardianLink.objects.create(
            school=cls.school_a,
            student=cls.student_a2,
            guardian=cls.parent_a2,
            relationship="MOTHER",
            is_primary_contact=True,
        )
        StudentGuardianLink.objects.create(
            school=cls.school_b,
            student=cls.student_b,
            guardian=cls.parent_b,
            relationship="FATHER",
            is_primary_contact=True,
        )

        cls.proof_a1 = "fees/proofs/2026/01/proof_a1.png"
        cls.proof_a2 = "fees/proofs/2026/01/proof_a2.png"
        cls.proof_b = "fees/proofs/2026/01/proof_b.png"
        cls.payment_a1 = cls._payment(cls.school_a, cls.student_a1, cls.proof_a1)
        cls.payment_a2 = cls._payment(cls.school_a, cls.student_a2, cls.proof_a2)
        cls.payment_b = cls._payment(cls.school_b, cls.student_b, cls.proof_b)

    @staticmethod
    def _user(username, school, role):
        return User.objects.create_user(
            username=username,
            email=f"{username}@test.edu",
            password="testpass123",
            school=school,
            role=role,
            first_name=username,
            last_name="User",
        )

    @staticmethod
    def _student(school, user, admission_number, passport):
        return Student.objects.create(
            school=school,
            user=user,
            admission_number=admission_number,
            date_of_birth=date(2012, 1, 1),
            gender=Student.MALE,
            admission_date=date(2025, 9, 1),
            status=Student.ACTIVE,
            passport=passport,
        )

    @staticmethod
    def _payment(school, student, proof_path):
        return Payment.objects.create(
            school=school,
            student=student,
            amount=Decimal("5000.00"),
            method=Payment.Method.BANK_TRANSFER,
            status=Payment.Status.PENDING,
            paid_on=timezone.now(),
            proof_image=proof_path,
        )

    def setUp(self):
        self.media_root = tempfile.mkdtemp(prefix="bust-base-media-")
        self.media_override = override_settings(MEDIA_ROOT=self.media_root)
        self.media_override.enable()
        self.addCleanup(self.media_override.disable)
        self.addCleanup(shutil.rmtree, self.media_root, True)

        self._write("school_logos/logo.png")
        self._write("school_logos/notimage.txt")
        self._write("passports/student_a1.png")
        self._write("passports/student_a1_user.png")
        self._write("passports/student_a2.png")
        self._write("passports/student_b.png")
        self._write("passports/parent_a1.png")
        self._write("passports/orphan.png")
        self._write(self.proof_a1)
        self._write(self.proof_a2)
        self._write(self.proof_b)
        self._write("fees/proofs/2026/01/orphan.png")
        self._write("other/secret.txt")

    def _write(self, relative_path, content=PNG_BYTES):
        full_path = os.path.join(self.media_root, *relative_path.split("/"))
        os.makedirs(os.path.dirname(full_path), exist_ok=True)
        with open(full_path, "wb") as handle:
            handle.write(content)

    def _get(self, path, user=None):
        if user is not None:
            self.client.force_login(user)
        else:
            self.client.logout()
        return self.client.get(f"/media/{path}")

    def _assert_404(self, path, user=None):
        resp = self._get(path, user)
        self.assertEqual(resp.status_code, 404, f"expected 404 for {path}")
        if getattr(resp, "streaming", False):
            b"".join(resp.streaming_content)

    def _assert_allowed(self, path, user=None, cache_control="private, no-store"):
        resp = self._get(path, user)
        self.assertEqual(resp.status_code, 200, f"expected 200 for {path}")
        self.assertEqual(resp["X-Content-Type-Options"], "nosniff")
        if cache_control is not None:
            self.assertEqual(resp["Cache-Control"], cache_control)
        return resp

    # ── 1. Anonymous access blocked on passports and proofs ──────────────

    def test_anonymous_passport_blocked(self):
        self._assert_404("passports/student_a1.png")

    def test_anonymous_proof_blocked(self):
        self._assert_404(self.proof_a1)

    def test_anonymous_orphan_blocked(self):
        self._assert_404("passports/orphan.png")

    # ── 2. Login logo remains public ─────────────────────────────────────

    def test_anonymous_school_logo_allowed(self):
        resp = self._assert_allowed(
            "school_logos/logo.png", cache_control="public, max-age=300"
        )
        self.assertEqual(b"".join(resp.streaming_content), PNG_BYTES)

    def test_login_page_renders_public_logo_url(self):
        resp = self.client.get(reverse("login"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "/media/school_logos/logo.png")

    def test_logo_prefix_rejects_non_image_files(self):
        self._assert_404("school_logos/notimage.txt")

    # ── 3. Same-school access allowed by role ────────────────────────────

    def test_same_school_admin_can_view_passport_and_proof(self):
        self._assert_allowed("passports/student_a1.png", self.admin_a)
        self._assert_allowed(self.proof_a1, self.admin_a)

    def test_same_school_teacher_can_view_passport(self):
        self._assert_allowed("passports/student_a1.png", self.teacher_a)

    def test_same_school_teacher_cannot_view_proof(self):
        self._assert_404(self.proof_a1, self.teacher_a)

    def test_parent_can_view_own_passport_and_linked_child(self):
        self._assert_allowed("passports/parent_a1.png", self.parent_a1)
        self._assert_allowed("passports/student_a1.png", self.parent_a1)
        self._assert_allowed(self.proof_a1, self.parent_a1)

    def test_student_can_view_own_passports_and_proof(self):
        self._assert_allowed("passports/student_a1.png", self.student_a1_user)
        self._assert_allowed("passports/student_a1_user.png", self.student_a1_user)
        self._assert_allowed(self.proof_a1, self.student_a1_user)

    # ── 4. Cross-school access returns 404 ───────────────────────────────

    def test_cross_school_admin_blocked_on_passport_and_proof(self):
        self._assert_404("passports/student_b.png", self.admin_a)
        self._assert_404(self.proof_b, self.admin_a)

    def test_cross_school_teacher_blocked_on_passport(self):
        self._assert_404("passports/student_a1.png", self.teacher_b)

    def test_cross_school_parent_and_student_blocked(self):
        self._assert_404("passports/student_a1.png", self.parent_b)
        self._assert_404(self.proof_a1, self.parent_b)
        self._assert_404("passports/student_a1.png", self.student_b_user)
        self._assert_404(self.proof_a1, self.student_b_user)

    # ── 5. Same-school other-family access returns 404 ───────────────────

    def test_parent_cannot_view_other_family_payment_proof(self):
        self._assert_404(self.proof_a2, self.parent_a1)
        self._assert_404(self.proof_a1, self.parent_a2)

    def test_parent_cannot_view_other_students_passport(self):
        self._assert_404("passports/student_a2.png", self.parent_a1)
        self._assert_404("passports/student_a1.png", self.parent_a2)

    def test_student_cannot_view_other_family_proof_or_passport(self):
        self._assert_404(self.proof_a2, self.student_a1_user)
        self._assert_404("passports/student_a2.png", self.student_a1_user)

    # ── Path safety, orphans and headers ─────────────────────────────────

    def test_unknown_prefix_returns_404(self):
        self._assert_404("other/secret.txt", self.admin_a)

    def test_orphan_files_return_404_even_for_admin(self):
        self._assert_404("passports/orphan.png", self.admin_a)
        self._assert_404("fees/proofs/2026/01/orphan.png", self.admin_a)

    def test_path_traversal_cannot_escape_prefix(self):
        # Normalises to school_logos/logo.png only when traversing from a
        # public-safe perspective; escaping from passports must stay denied.
        self._assert_404(
            "passports/../fees/proofs/2026/01/proof_a1.png", self.parent_a2
        )
        self._assert_404("passports/../../etc/passwd", self.admin_a)
        self._assert_404("school_logos/../passports/student_a1.png")

    def test_cache_headers_on_passport_and_proof(self):
        for path, user in (
            ("passports/student_a1.png", self.admin_a),
            (self.proof_a1, self.admin_a),
        ):
            resp = self._assert_allowed(path, user)
            self.assertEqual(resp["Cache-Control"], "private, no-store")
            b"".join(resp.streaming_content)

    def test_post_is_not_allowed(self):
        self.client.force_login(self.admin_a)
        resp = self.client.post("/media/school_logos/logo.png")
        self.assertEqual(resp.status_code, 405)
