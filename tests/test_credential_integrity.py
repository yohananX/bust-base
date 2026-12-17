"""Credential-lifecycle regression tests (AUTH-01, AUTH-02, AUTH-03).

AUTH-01: password changes must run Django's configured password validators and
        must preserve the current session via ``update_session_auth_hash``.
AUTH-02: generated one-time passwords must never be written to the database
        session store; slips are rendered once in the response.
AUTH-03: staff accounts created or reset by an administrator must be forced to
        change the administrator-known password on first login.
"""

import re
from datetime import date

from django.contrib.sessions.models import Session
from django.test import Client, TestCase
from django.urls import reverse

from accounts.models import Roles, User
from core.models import AcademicSession, School, Term
from students.models import SchoolClass, Student

PASSWORD_RE = re.compile(r'data-password="([A-Za-z0-9]{6,})"')


class CredentialIntegrityBase(TestCase):
    def setUp(self):
        self.school = School.objects.create(
            name="Credential Academy",
            short_code="credential",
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
        )
        self.school_class = SchoolClass.objects.create(
            school=self.school,
            name="JSS1A",
        )
        self.admin = User.objects.create_user(
            username="cred_admin",
            email="admin@credential.edu",
            password="AdminPass-2026",
            school=self.school,
            role=Roles.ADMIN,
        )

    @staticmethod
    def _extract_password(html):
        match = PASSWORD_RE.search(html)
        if not match:
            raise AssertionError("Generated password not found in credential slip HTML")
        return match.group(1)

    def _assert_no_plaintext_in_sessions(self, password):
        for session in Session.objects.all():
            self.assertNotIn(
                password,
                session.session_data,
                "Plaintext credential persisted in django_session",
            )
            decoded = session.get_decoded()
            self.assertFalse(
                any(str(key).startswith("credential_slip_") for key in decoded),
                "Credential slip key persisted in session",
            )


class PasswordValidatorTests(CredentialIntegrityBase):
    """AUTH-01: forced password change applies validators and keeps the session."""

    def setUp(self):
        super().setUp()
        self.user = User.objects.create_user(
            username="student_pw",
            email="student_pw@credential.edu",
            password="TempPass-2026",
            school=self.school,
            role=Roles.STUDENT,
            must_change_password=True,
        )
        self.client.login(username="student_pw", password="TempPass-2026")

    def _post_change(self, new_password, confirm=None):
        return self.client.post(
            reverse("forced_password_change"),
            {
                "current_password": "TempPass-2026",
                "new_password": new_password,
                "confirm_password": new_password if confirm is None else confirm,
            },
            follow=True,
        )

    def test_common_password_is_rejected_with_validator_message(self):
        response = self._post_change("password")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "too common")
        self.user.refresh_from_db()
        self.assertTrue(self.user.must_change_password)
        self.assertTrue(self.user.check_password("TempPass-2026"))

    def test_numeric_password_is_rejected(self):
        response = self._post_change("928374651")

        self.assertContains(response, "entirely numeric")
        self.user.refresh_from_db()
        self.assertTrue(self.user.must_change_password)
        self.assertTrue(self.user.check_password("TempPass-2026"))

    def test_valid_change_keeps_current_session_authenticated(self):
        response = self._post_change("Purple-Mountain-2026")
        self.assertEqual(response.status_code, 200)

        self.user.refresh_from_db()
        self.assertFalse(self.user.must_change_password)
        self.assertTrue(self.user.check_password("Purple-Mountain-2026"))

        # The current session must survive the password change.
        redirect_resp = self.client.get(reverse("post_login_redirect"))
        self.assertEqual(redirect_resp.status_code, 302)
        self.assertEqual(redirect_resp.url, "/student/")

    def test_valid_change_invalidates_other_sessions(self):
        other_client = Client()
        other_client.login(username="student_pw", password="TempPass-2026")
        before = other_client.get(reverse("forced_password_change"))
        self.assertEqual(before.status_code, 200)

        self._post_change("Purple-Mountain-2026")

        other_response = other_client.get(reverse("forced_password_change"))
        self.assertEqual(other_response.status_code, 302)
        self.assertIn("/accounts/login/", other_response.url)


class StudentSelfPasswordChangeTests(CredentialIntegrityBase):
    """AUTH-01: student self-service change also validates and keeps session."""

    def setUp(self):
        super().setUp()
        self.user = User.objects.create_user(
            username="self_student",
            email="self_student@credential.edu",
            password="TempPass-2026",
            school=self.school,
            role=Roles.STUDENT,
        )
        self.client.login(username="self_student", password="TempPass-2026")

    def test_common_password_rejected(self):
        response = self.client.post(
            "/student/password/",
            {
                "current_password": "TempPass-2026",
                "new_password": "123456",
                "confirm_password": "123456",
            },
            follow=True,
        )
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("TempPass-2026"))
        self.assertContains(response, "too common")

    def test_valid_change_keeps_session(self):
        response = self.client.post(
            "/student/password/",
            {
                "current_password": "TempPass-2026",
                "new_password": "Purple-Mountain-2026",
                "confirm_password": "Purple-Mountain-2026",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("Purple-Mountain-2026"))
        # Session must still be authenticated after update_session_auth_hash.
        self.assertEqual(self.client.get("/student/password/").status_code, 200)


class CredentialSlipStorageTests(CredentialIntegrityBase):
    """AUTH-02: no plaintext one-time password is written to the session store."""

    def setUp(self):
        super().setUp()
        self.student_user = User.objects.create_user(
            username="slip_student",
            email="slip_student@credential.edu",
            password="OldPass-2026",
            school=self.school,
            role=Roles.STUDENT,
        )
        self.client.login(username="cred_admin", password="AdminPass-2026")

    def test_batch_reset_renders_slip_without_persisting_password(self):
        response = self.client.post(
            reverse("school_admin:credential_batch"),
            {"group": "students"},
        )

        self.assertEqual(response.status_code, 200)
        raw_password = self._extract_password(response.content.decode())
        self.assertContains(response, self.student_user.username)
        self._assert_no_plaintext_in_sessions(raw_password)

        self.student_user.refresh_from_db()
        self.assertTrue(self.student_user.check_password(raw_password))
        self.assertTrue(self.student_user.must_change_password)

        # A later GET of the print page no longer exposes the slip.
        later = self.client.get(reverse("school_admin:credential_batch_print"))
        self.assertEqual(later.status_code, 200)
        self.assertNotContains(later, raw_password)

    def test_single_reset_renders_slip_without_persisting_password(self):
        response = self.client.post(
            reverse(
                "school_admin:credential_single_reset",
                args=[self.student_user.pk],
            )
        )

        self.assertEqual(response.status_code, 200)
        raw_password = self._extract_password(response.content.decode())
        self._assert_no_plaintext_in_sessions(raw_password)

        self.student_user.refresh_from_db()
        self.assertTrue(self.student_user.check_password(raw_password))

        later = self.client.get(
            reverse("school_admin:credential_slip", args=[self.student_user.pk])
        )
        self.assertEqual(later.status_code, 200)
        self.assertNotContains(later, raw_password)


class StaffCredentialTests(CredentialIntegrityBase):
    """AUTH-03: administrator-created or reset staff must change password."""

    def setUp(self):
        super().setUp()
        self.client.login(username="cred_admin", password="AdminPass-2026")

    def test_staff_create_forces_password_change_and_shows_slip(self):
        response = self.client.post(
            reverse("school_admin:staff_create"),
            {
                "first_name": "Tee",
                "last_name": "Cher",
                "phone_number": "08012345678",
                "email": "tee.cher@credential.edu",
                "role": Roles.TEACHER,
            },
        )

        self.assertEqual(response.status_code, 200)
        raw_password = self._extract_password(response.content.decode())
        created = User.objects.get(email="tee.cher@credential.edu")
        self.assertTrue(created.must_change_password)
        self.assertTrue(created.check_password(raw_password))
        self._assert_no_plaintext_in_sessions(raw_password)

        # Password is not leaked into the flash messages.
        messages = [str(m) for m in response.context["messages"]]
        self.assertFalse(any(raw_password in m for m in messages))

        # First login funnels the new staff member to the forced change page.
        staff_client = Client()
        login_resp = staff_client.post(
            reverse("login"),
            {"username": created.username, "password": raw_password},
        )
        self.assertEqual(login_resp.status_code, 302)
        portal_resp = staff_client.get("/teacher/")
        self.assertRedirects(portal_resp, reverse("forced_password_change"))

    def test_admin_edit_password_sets_forced_change_flag(self):
        staff = User.objects.create_user(
            username="edit.staff",
            email="edit.staff@credential.edu",
            password="OldStaffPass-2026",
            school=self.school,
            role=Roles.TEACHER,
        )

        response = self.client.post(
            reverse("school_admin:staff_edit", args=[staff.pk]),
            {
                "first_name": "Edit",
                "last_name": "Staff",
                "phone_number": "08011112222",
                "email": "edit.staff@credential.edu",
                "role": Roles.TEACHER,
                "password": "NewStaffPass-2026",
            },
        )

        self.assertEqual(response.status_code, 302)
        staff.refresh_from_db()
        self.assertTrue(staff.must_change_password)
        self.assertTrue(staff.check_password("NewStaffPass-2026"))
