"""Regression tests for Phase 3 payment integrity findings (PAY-01..04)."""

import hashlib
import hmac
import json
from decimal import Decimal
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import RequestFactory, override_settings
from django.urls import reverse
from django.utils import timezone

from core.models import AuditLog
from fees.models import FeeReceipt, Invoice, Payment
from fees.paystack import (
    confirm_payment_from_verify,
    handle_webhook,
    initiate_payment,
    verify_webhook_signature,
)
from fees.tests import BaseFeesTest
from core.models import AcademicSession, School, Term
from students.models import SchoolClass, Student, ClassEnrollment
from accounts.models import Roles, User
from django.db import IntegrityError
from unittest.mock import MagicMock


class FakePaystackResponse:
    def __init__(self, reference):
        self._reference = reference

    def raise_for_status(self):
        return None

    def json(self):
        return {
            "status": True,
            "data": {
                "authorization_url": "https://paystack.test/start",
                "access_code": "ACC-PHASE3",
                "reference": self._reference,
            },
        }


class Phase3PaymentTestBase(BaseFeesTest):
    def setUp(self):
        super().setUp()
        self.invoice = Invoice.objects.create(
            school=self.school,
            student=self.student,
            term=self.term,
            total_amount=Decimal("60000.00"),
        )

    def _pending_paystack(self, reference="P3-REF", amount=Decimal("60000.00")):
        return Payment.objects.create(
            school=self.school,
            invoice=self.invoice,
            student=self.student,
            amount=amount,
            method=Payment.Method.PAYSTACK,
            reference=reference,
            status=Payment.Status.PENDING,
            paid_on=timezone.now(),
        )

    def _confirmed_payment(self, reference, amount, method=Payment.Method.CASH):
        return Payment.objects.create(
            school=self.school,
            invoice=self.invoice,
            student=self.student,
            amount=amount,
            method=method,
            reference=reference,
            status=Payment.Status.CONFIRMED,
            paid_on=timezone.now(),
        )

    def _post_webhook(
        self,
        reference="P3-REF",
        amount_kobo=6000000,
        *,
        event="charge.success",
        invoice_id=None,
        with_payment_metadata=True,
        signed_for_key=None,
    ):
        data = {
            "reference": reference,
            "amount": amount_kobo,
            "paid_at": "2026-01-15T10:30:00.000Z",
            "metadata": {
                "school_id": self.school.id,
                "invoice_id": self.invoice.id if invoice_id is None else invoice_id,
                "student_id": self.student.id,
            }
            if with_payment_metadata
            else {},
        }
        payload = json.dumps({"event": event, "data": data}).encode("utf-8")
        factory = RequestFactory()
        headers = {}
        if signed_for_key is not None:
            headers["HTTP_X_PAYSTACK_SIGNATURE"] = hmac.new(
                key=signed_for_key.encode("utf-8"),
                msg=payload,
                digestmod=hashlib.sha256,
            ).hexdigest()
        else:
            headers["HTTP_X_PAYSTACK_SIGNATURE"] = "test_signature"
        request = factory.post(
            "/fees/api/paystack-webhook/",
            data=payload,
            content_type="application/json",
            **headers,
        )
        if signed_for_key is not None:
            return handle_webhook(request)
        with patch("fees.paystack.verify_webhook_signature", return_value=True):
            return handle_webhook(request)


class WebhookSignatureKeyTests(Phase3PaymentTestBase):
    """PAY-01: empty or placeholder keys fail closed."""

    def test_empty_key_returns_false(self):
        payload = b'{"event":"charge.success"}'
        signature = hmac.new(b"", payload, hashlib.sha256).hexdigest()
        with override_settings(PAYSTACK_SECRET_KEY=""):
            self.assertFalse(verify_webhook_signature(payload, signature))

    def test_placeholder_keys_return_false(self):
        payload = b"{}"
        for placeholder in (
            "   ",
            "sk_live_",
            "sk_test_",
            "replace-with-paystack-secret-key",
        ):
            with self.subTest(key=placeholder):
                signature = hmac.new(
                    placeholder.encode("utf-8"), payload, hashlib.sha256
                ).hexdigest()
                with override_settings(PAYSTACK_SECRET_KEY=placeholder):
                    self.assertFalse(verify_webhook_signature(payload, signature))

    def test_valid_key_signature_still_verifies(self):
        payload = b'{"event":"charge.success"}'
        key = "sk_test_valid-paystack-key"
        signature = hmac.new(key.encode("utf-8"), payload, hashlib.sha256).hexdigest()
        with override_settings(PAYSTACK_SECRET_KEY=key):
            self.assertTrue(verify_webhook_signature(payload, signature))
            self.assertFalse(verify_webhook_signature(payload, "0" * 64))

    def test_empty_key_forged_webhook_is_rejected_without_side_effects(self):
        with override_settings(PAYSTACK_SECRET_KEY=""):
            response = self._post_webhook(
                reference="P3-FORGED",
                amount_kobo=6000000,
                signed_for_key="",
            )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(Payment.objects.count(), 0)
        self.assertEqual(FeeReceipt.objects.count(), 0)


class PaymentBalanceCapTests(Phase3PaymentTestBase):
    """PAY-02: no invoice-linked payment may exceed the outstanding balance."""

    def test_initiate_service_rejects_amount_above_balance(self):
        with patch("fees.paystack.http_requests.post") as mock_post:
            result = initiate_payment(
                self.invoice,
                "parent@test.com",
                "https://example.test/callback",
                amount=Decimal("70000.00"),
            )
        self.assertIn("error", result)
        self.assertEqual(Payment.objects.count(), 0)
        mock_post.assert_not_called()

    def test_initiate_view_rejects_amount_above_balance(self):
        self.client.force_login(self.parent_user)
        with patch("fees.paystack.http_requests.post") as mock_post:
            response = self.client.post(
                reverse("fees:initiate-payment"),
                {"invoice_id": self.invoice.id, "amount": "70000.00"},
            )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Payment.objects.count(), 0)
        mock_post.assert_not_called()

    def test_admin_cash_payment_above_balance_is_rejected(self):
        self.client.force_login(self.admin_user)
        response = self.client.post(
            reverse("school_admin:invoice_detail", kwargs={"pk": self.invoice.pk}),
            {"amount": "65000.00", "method": Payment.Method.CASH, "reference": ""},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.invoice.payments.count(), 0)
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.balance, Decimal("60000.00"))

    def test_student_record_payment_above_balance_is_rejected(self):
        self.client.force_login(self.admin_user)
        response = self.client.post(
            reverse(
                "school_admin:student_record_payment",
                kwargs={"pk": self.student.pk},
            ),
            {
                "amount": "65000.00",
                "method": Payment.Method.CASH,
                "invoice_id": self.invoice.id,
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.invoice.payments.count(), 0)

    def test_payment_edit_above_balance_is_rejected(self):
        payment = self._confirmed_payment("P3-EDIT", Decimal("20000.00"))
        self.client.force_login(self.admin_user)
        response = self.client.post(
            reverse("school_admin:payment_edit", kwargs={"pk": payment.pk}),
            {
                "amount": "70000.00",
                "method": Payment.Method.CASH,
                "reference": "P3-EDIT",
            },
        )
        self.assertEqual(response.status_code, 302)
        payment.refresh_from_db()
        self.assertEqual(payment.amount, Decimal("20000.00"))

    def test_pending_transfer_confirmation_above_remaining_balance_is_rejected(self):
        pending = Payment.objects.create(
            school=self.school,
            invoice=self.invoice,
            student=self.student,
            amount=Decimal("60000.00"),
            method=Payment.Method.BANK_TRANSFER,
            reference="P3-TRF",
            status=Payment.Status.PENDING,
            paid_on=timezone.now(),
        )
        self._confirmed_payment("P3-CASH", Decimal("30000.00"))
        self.client.force_login(self.admin_user)
        response = self.client.post(
            reverse(
                "school_admin:pending_transfer_confirm",
                kwargs={"pk": pending.pk},
            )
        )
        self.assertEqual(response.status_code, 302)
        pending.refresh_from_db()
        self.assertEqual(pending.status, Payment.Status.PENDING)
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.amount_paid, Decimal("30000.00"))

    def test_webhook_existing_payment_above_balance_is_not_confirmed(self):
        payment = self._pending_paystack("P3-WEB-OVER")
        self._confirmed_payment("P3-CASH-2", Decimal("20000.00"))
        response = self._post_webhook(reference="P3-WEB-OVER", amount_kobo=6000000)
        self.assertEqual(response.status_code, 200)
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.PENDING)
        self.assertTrue(payment.requires_review)
        self.assertEqual(FeeReceipt.objects.count(), 0)
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.amount_paid, Decimal("20000.00"))

    def test_webhook_first_payment_above_balance_is_not_confirmed(self):
        response = self._post_webhook(
            reference="P3-WEB-FIRST-OVER",
            amount_kobo=7000000,
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(
            Payment.objects.filter(
                reference="P3-WEB-FIRST-OVER",
                status=Payment.Status.CONFIRMED,
            ).exists()
        )
        payment = Payment.objects.get(reference="P3-WEB-FIRST-OVER")
        self.assertEqual(payment.status, Payment.Status.PENDING)
        self.assertTrue(payment.requires_review)
        self.assertEqual(FeeReceipt.objects.count(), 0)
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.amount_paid, Decimal("0.00"))

    def test_verify_payment_above_balance_is_not_confirmed(self):
        payment = self._pending_paystack("P3-VER-OVER")
        self._confirmed_payment("P3-CASH-3", Decimal("20000.00"))
        confirm_payment_from_verify(
            payment,
            {"status": "success", "amount": 6000000, "currency": "NGN"},
        )
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.PENDING)
        self.assertTrue(payment.requires_review)
        self.assertEqual(FeeReceipt.objects.count(), 0)
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.amount_paid, Decimal("20000.00"))


class PaymentAmountComputationTests(Phase3PaymentTestBase):
    """PAY-03: the stored amount and the gateway payload come from one value."""

    def test_reused_pending_reference_sends_stored_amount_after_invoice_change(self):
        payment = self._pending_paystack("P3-AMOUNT-1", Decimal("60000.00"))
        self._confirmed_payment("P3-CASH-4", Decimal("20000.00"))
        captured = {}

        def fake_post(url, json=None, headers=None, timeout=None):
            captured["payload"] = json
            return FakePaystackResponse(json["reference"])

        with patch("fees.paystack.http_requests.post", side_effect=fake_post):
            result = initiate_payment(
                self.invoice,
                "parent@test.com",
                "https://example.test/callback",
                existing_reference=payment.reference,
            )

        self.assertNotIn("error", result)
        self.assertEqual(captured["payload"]["amount"], int(payment.amount * 100))


class PaymentReviewRecoveryTests(Phase3PaymentTestBase):
    """PAY-04: mismatches stay PENDING with a review flag and audit trail."""

    def test_webhook_amount_mismatch_stays_pending_flagged_and_audited(self):
        payment = self._pending_paystack("P3-MISMATCH-WEB")
        response = self._post_webhook(reference="P3-MISMATCH-WEB", amount_kobo=1234)
        self.assertEqual(response.status_code, 200)
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.PENDING)
        self.assertTrue(payment.requires_review)
        self.assertTrue(payment.webhook_processed)
        self.assertEqual(FeeReceipt.objects.count(), 0)
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.amount_paid, Decimal("0.00"))

        logs = AuditLog.objects.filter(model_name="Payment", object_id=str(payment.pk))
        self.assertTrue(
            any("requires_review" in (log.changes or {}) for log in logs),
            "review flag change must be recorded in the audit log",
        )

    def test_verify_amount_mismatch_stays_pending_flagged(self):
        payment = self._pending_paystack("P3-MISMATCH-VER")
        confirm_payment_from_verify(
            payment,
            {"status": "success", "amount": 1234, "currency": "NGN"},
        )
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.PENDING)
        self.assertTrue(payment.requires_review)
        self.assertEqual(FeeReceipt.objects.count(), 0)

    def test_admin_can_resolve_flagged_payment_through_supported_actions(self):
        payment = self._pending_paystack("P3-RESOLVE")
        self._post_webhook(reference="P3-RESOLVE", amount_kobo=5000000)
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.PENDING)
        self.assertTrue(payment.requires_review)

        self.client.force_login(self.admin_user)
        list_response = self.client.get(reverse("school_admin:pending_transfers"))
        self.assertEqual(list_response.status_code, 200)
        self.assertIn(payment, list(list_response.context["payments"]))

        edit_response = self.client.post(
            reverse("school_admin:payment_edit", kwargs={"pk": payment.pk}),
            {
                "amount": "50000.00",
                "method": Payment.Method.PAYSTACK,
                "reference": "P3-RESOLVE",
            },
        )
        self.assertEqual(edit_response.status_code, 302)
        confirm_response = self.client.post(
            reverse(
                "school_admin:pending_transfer_confirm",
                kwargs={"pk": payment.pk},
            )
        )
        self.assertEqual(confirm_response.status_code, 302)
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.CONFIRMED)
        self.assertEqual(payment.amount, Decimal("50000.00"))
        self.assertTrue(FeeReceipt.objects.filter(payment=payment).exists())

    def test_failed_to_confirmed_transition_still_rejected(self):
        payment = Payment.objects.create(
            school=self.school,
            invoice=self.invoice,
            student=self.student,
            amount=Decimal("10000.00"),
            method=Payment.Method.CASH,
            reference="P3-TRANSITION",
            status=Payment.Status.FAILED,
            paid_on=timezone.now(),
        )
        payment.status = Payment.Status.CONFIRMED
        with self.assertRaises(ValidationError):
            payment.save(update_fields=["status"])


class Phase8PaymentTenantScopingTests(Phase3PaymentTestBase):
    """PAY-05: webhook payment lookup is scoped to the resolved school."""

    def setUp(self):
        super().setUp()
        self.other_school = School.objects.create(
            name="Other School", short_code="other"
        )
        self.other_session = AcademicSession.objects.create(
            school=self.other_school,
            name="2025/2026",
            start_date=timezone.now().date(),
            end_date=timezone.now().date(),
            is_current=True,
        )
        self.other_term = Term.objects.create(
            school=self.other_school,
            session=self.other_session,
            name="First Term",
            start_date=timezone.now().date(),
            end_date=timezone.now().date(),
            is_current=True,
        )
        self.other_class = SchoolClass.objects.create(
            school=self.other_school, name="JSS1"
        )
        other_user = User.objects.create_user(
            username="other_student",
            school=self.other_school,
            role=Roles.STUDENT,
        )
        self.other_student = Student.objects.create(
            school=self.other_school,
            user=other_user,
            admission_number="OTH001",
            date_of_birth=timezone.now().date(),
            gender=Student.MALE,
            admission_date=timezone.now().date(),
            status=Student.ACTIVE,
        )
        ClassEnrollment.objects.create(
            school=self.other_school,
            student=self.other_student,
            school_class=self.other_class,
            session=self.other_session,
            is_current=True,
        )
        self.other_invoice = Invoice.objects.create(
            school=self.other_school,
            student=self.other_student,
            term=self.other_term,
            total_amount=Decimal("60000.00"),
        )

    def _post_for_other_school(self, event, reference, amount_kobo, metadata):
        data = {
            "reference": reference,
            "amount": amount_kobo,
            "paid_at": "2026-01-15T10:30:00.000Z",
            "metadata": metadata,
        }
        payload = json.dumps({"event": event, "data": data}).encode("utf-8")
        request = RequestFactory().post(
            "/fees/api/paystack-webhook/",
            data=payload,
            content_type="application/json",
            HTTP_X_PAYSTACK_SIGNATURE="test_signature",
        )
        with patch("fees.paystack.verify_webhook_signature", return_value=True):
            return handle_webhook(request)

    def test_charge_success_confirms_matching_tenant_not_first_reference(self):
        shared_ref = "SHARED-REF-1"
        payment_a = self._pending_paystack(shared_ref)
        payment_b = Payment.objects.create(
            school=self.other_school,
            invoice=self.other_invoice,
            student=self.other_student,
            amount=Decimal("60000.00"),
            method=Payment.Method.PAYSTACK,
            reference=shared_ref,
            status=Payment.Status.PENDING,
            paid_on=timezone.now(),
        )
        response = self._post_for_other_school(
            "charge.success",
            shared_ref,
            6000000,
            {
                "school_id": self.other_school.id,
                "invoice_id": self.other_invoice.id,
                "student_id": self.other_student.id,
            },
        )
        self.assertEqual(response.status_code, 200)
        payment_a.refresh_from_db()
        payment_b.refresh_from_db()
        self.assertEqual(payment_a.status, Payment.Status.PENDING)
        self.assertEqual(payment_b.status, Payment.Status.CONFIRMED)

    def test_charge_failed_only_fails_matching_tenant(self):
        shared_ref = "SHARED-REF-2"
        payment_a = self._pending_paystack(shared_ref)
        payment_b = Payment.objects.create(
            school=self.other_school,
            invoice=self.other_invoice,
            student=self.other_student,
            amount=Decimal("60000.00"),
            method=Payment.Method.PAYSTACK,
            reference=shared_ref,
            status=Payment.Status.PENDING,
            paid_on=timezone.now(),
        )
        response = self._post_for_other_school(
            "charge.failed",
            shared_ref,
            6000000,
            {
                "school_id": self.other_school.id,
                "invoice_id": self.other_invoice.id,
                "student_id": self.other_student.id,
            },
        )
        self.assertEqual(response.status_code, 200)
        payment_a.refresh_from_db()
        payment_b.refresh_from_db()
        self.assertEqual(payment_a.status, Payment.Status.PENDING)
        self.assertEqual(payment_b.status, Payment.Status.FAILED)

    def test_ambiguous_reference_without_metadata_is_rejected(self):
        shared_ref = "SHARED-REF-3"
        payment_a = self._pending_paystack(shared_ref)
        payment_b = Payment.objects.create(
            school=self.other_school,
            invoice=self.other_invoice,
            student=self.other_student,
            amount=Decimal("60000.00"),
            method=Payment.Method.PAYSTACK,
            reference=shared_ref,
            status=Payment.Status.PENDING,
            paid_on=timezone.now(),
        )
        response = self._post_for_other_school(
            "charge.failed", shared_ref, 6000000, {}
        )
        self.assertEqual(response.status_code, 400)
        payment_a.refresh_from_db()
        payment_b.refresh_from_db()
        self.assertEqual(payment_a.status, Payment.Status.PENDING)
        self.assertEqual(payment_b.status, Payment.Status.PENDING)


class Phase8VerifyAndReceiptTests(Phase3PaymentTestBase):
    """PAY-06: verify locks the payment; receipt tolerates a race."""

    def test_verify_locks_payment_row(self):
        payment = self._pending_paystack("P8-VERIFY-LOCK")
        calls = []
        original = Payment.objects.select_for_update

        def spy(*args, **kwargs):
            calls.append(True)
            return original(*args, **kwargs)

        with patch.object(Payment.objects, "select_for_update", side_effect=spy):
            confirm_payment_from_verify(
                payment,
                {"status": "success", "amount": 6000000, "currency": "NGN"},
            )
        self.assertTrue(calls)
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.CONFIRMED)

    def test_issue_receipt_recovers_from_concurrent_integrity_error(self):
        from fees.paystack import issue_receipt

        payment = self._pending_paystack("P8-RECEIPT-RACE")
        payment.status = Payment.Status.CONFIRMED
        payment.save(update_fields=["status"])
        existing = FeeReceipt.objects.create(
            school=self.school,
            payment=payment,
            receipt_number="RCP-RACE-001",
        )
        with patch.object(
            FeeReceipt.objects,
            "get_or_create",
            side_effect=IntegrityError("duplicate"),
        ):
            receipt = issue_receipt(payment)
        self.assertEqual(receipt.pk, existing.pk)
        self.assertEqual(FeeReceipt.objects.filter(payment=payment).count(), 1)


class Phase8WebhookFirstIdempotencyTests(Phase3PaymentTestBase):
    """PAY-07: webhook-first creation is idempotent under duplicate callbacks."""

    def test_duplicate_confirmed_callback_does_not_create_second_row(self):
        reference = "P8-DUP-CONFIRMED"
        existing = Payment.objects.create(
            school=self.school,
            invoice=self.invoice,
            student=self.student,
            amount=Decimal("60000.00"),
            method=Payment.Method.PAYSTACK,
            reference=reference,
            status=Payment.Status.CONFIRMED,
            webhook_processed=True,
            paid_on=timezone.now(),
        )
        fake_manager = MagicMock()
        fake_manager.filter.return_value.first.return_value = None
        with patch.object(
            Payment.objects, "select_for_update", return_value=fake_manager
        ):
            response = self._post_webhook(
                reference=reference, amount_kobo=6000000
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(json.loads(response.content)["status"], "already confirmed")
        self.assertEqual(
            Payment.objects.filter(school=self.school, reference=reference).count(),
            1,
        )
        self.assertEqual(Payment.objects.get(pk=existing.pk).status, Payment.Status.CONFIRMED)

    def test_duplicate_overpayment_callback_does_not_raise(self):
        reference = "P8-DUP-OVER"
        existing = Payment.objects.create(
            school=self.school,
            invoice=self.invoice,
            student=self.student,
            amount=Decimal("70000.00"),
            method=Payment.Method.PAYSTACK,
            reference=reference,
            status=Payment.Status.PENDING,
            paid_on=timezone.now(),
        )
        fake_manager = MagicMock()
        fake_manager.filter.return_value.first.return_value = None
        with patch.object(
            Payment.objects, "select_for_update", return_value=fake_manager
        ):
            response = self._post_webhook(
                reference=reference, amount_kobo=7000000
            )
        self.assertEqual(response.status_code, 200)
        existing.refresh_from_db()
        self.assertEqual(existing.status, Payment.Status.PENDING)
        self.assertTrue(existing.requires_review)
        self.assertEqual(
            Payment.objects.filter(school=self.school, reference=reference).count(),
            1,
        )
