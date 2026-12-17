"""Settings validation tests.

The production guard runs at import time and depends on process environment
variables, so these tests import `school.settings` in a subprocess instead of
mutating the already-loaded settings module.
"""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

from django.test import SimpleTestCase

BASE_DIR = Path(__file__).resolve().parent.parent

# Any of these could leak from the developer's shell or CI and change the
# outcome. Every subprocess starts from a clean slate.
_MANAGED_KEYS = (
    "DEBUG",
    "SECRET_KEY",
    "ALLOWED_HOSTS",
    "CSRF_TRUSTED_ORIGINS",
    "DATABASE_URL",
    "SECURE_SSL_REDIRECT",
    "SECURE_HSTS_SECONDS",
    "SECURE_HSTS_INCLUDE_SUBDOMAINS",
    "SECURE_HSTS_PRELOAD",
    "SESSION_COOKIE_SECURE",
    "CSRF_COOKIE_SECURE",
    "SECURE_PROXY_SSL_HEADER",
    "SECURE_REDIRECT_EXEMPT",
    "SECURE_BROWSER_XSS_FILTER",
    "REDIS_URL",
    "USE_S3",
    "USE_X_FORWARDED_PROTO",
    "SENTRY_DSN",
    "TIME_ZONE",
    "PAYSTACK_SECRET_KEY",
    "PAYSTACK_PUBLIC_KEY",
)

_VALID_PRODUCTION = {
    "DEBUG": "False",
    "SECRET_KEY": "k9Qv2n7Lx4Tz8Rw3Ym6Bp1Hd5Fc0Gs9Ja2Ne7Ui4Ol8Pq3Vr6Wx1Zb5Cd0Ef2Gh7Ij",
    "ALLOWED_HOSTS": "app.example-school.test",
    "CSRF_TRUSTED_ORIGINS": "https://app.example-school.test",
    "DATABASE_URL": "postgres://user:pass@db:5432/school?sslmode=require",
    "SECURE_SSL_REDIRECT": "True",
    "SECURE_HSTS_SECONDS": "31536000",
    "SESSION_COOKIE_SECURE": "True",
    "CSRF_COOKIE_SECURE": "True",
    "PAYSTACK_SECRET_KEY": "sk_test_phase3-valid-paystack-key",
}


def _clean_env():
    env = os.environ.copy()
    for key in _MANAGED_KEYS:
        env.pop(key, None)
    env["PYTHONPATH"] = str(BASE_DIR)
    # Point at an absent file so a developer's local .env (or CI's) cannot
    # re-supply values these tests deliberately remove.
    env["DJANGO_ENV_FILE"] = os.path.join(
        tempfile.gettempdir(), "bust-base-guard-test-absent.env"
    )
    return env


def _import_settings(overrides, code="import school.settings"):
    env = _clean_env()
    env.update(overrides)
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(BASE_DIR),
        env=env,
        capture_output=True,
        text=True,
    )


class ProductionGuardTests(SimpleTestCase):
    def test_valid_production_configuration_imports(self):
        result = _import_settings(_VALID_PRODUCTION)
        self.assertEqual(result.returncode, 0, msg=result.stderr)

    def test_placeholder_secret_key_is_refused(self):
        for placeholder in (
            "change-me-to-a-real-secret-key",
            "replace-with-generated-secret-key",
            "build-only-not-a-runtime-secret",
            "django-insecure-abc123",
        ):
            with self.subTest(secret=placeholder):
                overrides = dict(_VALID_PRODUCTION, SECRET_KEY=placeholder)
                result = _import_settings(overrides)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("SECRET_KEY", result.stderr)

    def test_localhost_only_allowed_hosts_is_refused(self):
        overrides = dict(_VALID_PRODUCTION, ALLOWED_HOSTS="localhost,127.0.0.1")
        result = _import_settings(overrides)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ALLOWED_HOSTS", result.stderr)

    def test_wildcard_allowed_hosts_is_refused(self):
        overrides = dict(_VALID_PRODUCTION, ALLOWED_HOSTS="*")
        result = _import_settings(overrides)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ALLOWED_HOSTS", result.stderr)

    def test_missing_paystack_key_is_refused(self):
        overrides = dict(_VALID_PRODUCTION)
        overrides.pop("PAYSTACK_SECRET_KEY")
        result = _import_settings(overrides)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("PAYSTACK_SECRET_KEY", result.stderr)

    def test_placeholder_paystack_keys_are_refused(self):
        for placeholder in (
            "sk_live_",
            "sk_test_",
            "replace-with-paystack-secret-key",
            "placeholder",
        ):
            with self.subTest(key=placeholder):
                overrides = dict(_VALID_PRODUCTION, PAYSTACK_SECRET_KEY=placeholder)
                result = _import_settings(overrides)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("PAYSTACK_SECRET_KEY", result.stderr)

    def test_missing_database_url_is_refused(self):
        overrides = dict(_VALID_PRODUCTION)
        overrides.pop("DATABASE_URL")
        result = _import_settings(overrides)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("DATABASE_URL", result.stderr)

    def test_missing_https_settings_are_refused(self):
        overrides = dict(_VALID_PRODUCTION)
        overrides.pop("SECURE_SSL_REDIRECT")
        overrides.pop("SECURE_HSTS_SECONDS")
        result = _import_settings(overrides)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("SECURE_SSL_REDIRECT", result.stderr)
        self.assertIn("SECURE_HSTS_SECONDS", result.stderr)

    def test_short_secret_key_is_refused(self):
        overrides = dict(_VALID_PRODUCTION, SECRET_KEY="short-secret-key-123")
        result = _import_settings(overrides)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("SECRET_KEY", result.stderr)

    def test_sqlite_database_url_is_refused(self):
        overrides = dict(_VALID_PRODUCTION, DATABASE_URL="sqlite:///db.sqlite3")
        result = _import_settings(overrides)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("DATABASE_URL", result.stderr)

    def test_mysql_database_url_is_refused(self):
        overrides = dict(
            _VALID_PRODUCTION,
            DATABASE_URL="mysql://user:pass@db:3306/school?sslmode=require",
        )
        result = _import_settings(overrides)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("DATABASE_URL", result.stderr)

    def test_remote_database_without_tls_is_refused(self):
        for url in (
            "postgres://user:pass@db:5432/school",
            "postgres://user:pass@db:5432/school?sslmode=disable",
            "postgres://user:pass@db:5432/school?sslmode=prefer",
        ):
            with self.subTest(url=url):
                overrides = dict(_VALID_PRODUCTION, DATABASE_URL=url)
                result = _import_settings(overrides)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("DATABASE_URL", result.stderr)

    def test_loopback_database_without_tls_is_allowed(self):
        overrides = dict(
            _VALID_PRODUCTION,
            DATABASE_URL="postgres://user:pass@127.0.0.1:5432/school",
        )
        result = _import_settings(overrides)
        self.assertEqual(result.returncode, 0, msg=result.stderr)


class CiWorkflowTests(SimpleTestCase):
    def test_ci_local_postgres_url_disables_ssl(self):
        workflow = (BASE_DIR / ".github" / "workflows" / "test.yml").read_text(
            encoding="utf-8"
        )
        self.assertIn(
            "postgres://ghss_test:ghss_test@localhost:5432/ghss_test?sslmode=disable",
            workflow,
        )


class LanDeploymentTests(SimpleTestCase):
    """The Windows LAN path runs DEBUG=True over plain HTTP."""

    _LAN_ENV = {
        "DEBUG": "True",
        "SECRET_KEY": "lan-only-secret-value",
        "ALLOWED_HOSTS": "portal.ghis.sch,192.168.0.50",
        "CSRF_TRUSTED_ORIGINS": "http://portal.ghis.sch,http://192.168.0.50",
    }

    def test_lan_configuration_boots_without_https_settings(self):
        result = _import_settings(self._LAN_ENV)
        self.assertEqual(result.returncode, 0, msg=result.stderr)

    def test_lan_explicit_hosts_are_preserved(self):
        code = "import school.settings as s; print(','.join(s.ALLOWED_HOSTS))"
        result = _import_settings(self._LAN_ENV, code=code)
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        hosts = result.stdout.strip().split(",")
        self.assertIn("portal.ghis.sch", hosts)
        self.assertIn("192.168.0.50", hosts)

    def test_production_does_not_inject_host_ips(self):
        code = "import school.settings as s; print(','.join(s.ALLOWED_HOSTS))"
        result = _import_settings(_VALID_PRODUCTION, code=code)
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(result.stdout.strip(), "app.example-school.test")


class DevelopmentSettingsTests(SimpleTestCase):
    def test_debug_defaults_boot_without_production_variables(self):
        result = _import_settings({"DEBUG": "True"})
        self.assertEqual(result.returncode, 0, msg=result.stderr)

    def test_proxy_ssl_header_is_opt_in(self):
        result = _import_settings({"DEBUG": "True"})
        self.assertEqual(result.returncode, 0, msg=result.stderr)

        from django.conf import settings

        # The test process imported school.test_settings, which sets DEBUG=True
        # and does not set SECURE_PROXY_SSL_HEADER.
        self.assertIsNone(settings.SECURE_PROXY_SSL_HEADER)

    def test_health_endpoint_is_exempt_from_ssl_redirect(self):
        from django.conf import settings

        self.assertIn(r"^health/$", settings.SECURE_REDIRECT_EXEMPT)

    def test_obsolete_xss_filter_setting_is_not_defined(self):
        from django.conf import settings

        self.assertFalse(hasattr(settings, "SECURE_BROWSER_XSS_FILTER"))
