"""Authentication hardening regression tests (AUTH-04, AUTH-05).

AUTH-04: the login view must throttle repeated failed attempts and refuse
        authentication while locked out.
AUTH-05: the forced-password-change middleware must not exempt the Django
        admin, so flagged staff cannot use generated credentials there.
"""

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import Roles, User
from core.models import School


@override_settings(LOGIN_FAILURE_LIMIT=5, LOGIN_LOCKOUT_SECONDS=300)
class LoginRateLimitTests(TestCase):
    """AUTH-04: failed logins are throttled."""

    def setUp(self):
        cache.clear()
        self.school = School.objects.create(
            name="Throttle Academy",
            short_code="throttle",
        )
        self.user = User.objects.create_user(
            username="throttle_user",
            email="throttle@example.edu",
            password="Correct-Horse-2026",
            school=self.school,
            role=Roles.TEACHER,
        )

    def tearDown(self):
        cache.clear()

    def _post_login(self, password, username="throttle_user"):
        return self.client.post(
            reverse("login"),
            {"username": username, "password": password},
        )

    def test_failed_attempts_lock_out_even_correct_password(self):
        for _ in range(5):
            response = self._post_login("wrong-password")
            self.assertEqual(response.status_code, 200)

        locked = self._post_login("Correct-Horse-2026")
        self.assertEqual(locked.status_code, 429)
        self.assertContains(locked, "Too many", status_code=429)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_successful_login_resets_failure_count(self):
        for _ in range(4):
            self._post_login("wrong-password")

        ok = self._post_login("Correct-Horse-2026")
        self.assertEqual(ok.status_code, 302)
        self.client.logout()

        # Four fresh failures must not lock the account because the counter
        # was cleared by the successful login above.
        for _ in range(4):
            response = self._post_login("wrong-password")
            self.assertEqual(response.status_code, 200)
        still_allowed = self._post_login("Correct-Horse-2026")
        self.assertEqual(still_allowed.status_code, 302)

    def test_lockout_is_scoped_per_username(self):
        for _ in range(5):
            self._post_login("wrong-password")

        other = User.objects.create_user(
            username="other_user",
            email="other@example.edu",
            password="Other-Password-2026",
            school=self.school,
            role=Roles.TEACHER,
        )
        response = self._post_login("Other-Password-2026", username=other.username)
        self.assertEqual(response.status_code, 302)

    @override_settings(LOGIN_IP_FAILURE_LIMIT=4)
    def test_spraying_many_usernames_from_one_ip_is_locked(self):
        for index in range(4):
            self._post_login("wrong-password", username=f"spray_{index}")

        blocked = self._post_login("Correct-Horse-2026")
        self.assertEqual(blocked.status_code, 429)
        self.assertNotIn("_auth_user_id", self.client.session)


class ForcedPasswordChangeAdminExemptionTests(TestCase):
    """AUTH-05: flagged staff cannot bypass the funnel via Django admin."""

    def setUp(self):
        self.school = School.objects.create(
            name="Admin Funnel Academy",
            short_code="admin-funnel",
        )
        self.admin = User.objects.create_user(
            username="flagged_admin",
            email="flagged@example.edu",
            password="TempPass-2026",
            school=self.school,
            role=Roles.ADMIN,
            is_staff=True,
            must_change_password=True,
        )
        self.client.login(username="flagged_admin", password="TempPass-2026")

    def test_flagged_admin_role_ends_at_forced_change(self):
        response = self.client.get("/secure-control-panel/", follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.redirect_chain[-1][0],
            reverse("forced_password_change"),
        )

    def test_flagged_teacher_with_admin_access_redirected(self):
        teacher = User.objects.create_user(
            username="flagged_teacher",
            email="flagged-teacher@example.edu",
            password="TempPass-2026",
            school=self.school,
            role=Roles.TEACHER,
            is_staff=True,
            must_change_password=True,
        )
        client = self.client_class()
        client.login(username=teacher.username, password="TempPass-2026")
        response = client.get("/secure-control-panel/")
        self.assertRedirects(response, reverse("forced_password_change"))

    def test_flagged_staff_can_still_log_out(self):
        response = self.client.post(reverse("logout"))
        self.assertEqual(response.status_code, 302)
