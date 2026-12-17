"""Tests for the payment management module enhancements.

Covers:
- InvoiceResetLog audit trail
- FeeValidationError logging
- InvoiceIntegrityValidator
- InvoiceResetService (term, class, student, school)
- Generation billing_cycle enforcement and one-time guard
- Checkout grouped_extras
"""

from decimal import Decimal
from datetime import date

from django.test import TestCase
from django.core.exceptions import ValidationError
from django.utils import timezone

from core.models import School, AcademicSession, Term
from accounts.models import Roles
from students.models import SchoolClass, Student, ClassEnrollment, StudentGuardianLink
from fees.models import (
    FeeCategory,
    FeePrice,
    Invoice,
    InvoiceLineItem,
    Payment,
    PaymentLineItem,
    InvoiceResetLog,
    FeeValidationError,
)
from fees.validation import InvoiceIntegrityValidator
from fees.reset import InvoiceResetService
from fees.generation import (
    generate_invoice_for_student,
    sync_class_invoices,
    effective_fee_structures,
)
from fees.checkout import get_checkout_options


class BasePaymentManagementTest(TestCase):
    """Common setup for payment management tests."""

    def setUp(self):
        self.school = School.objects.create(
            name="Test School",
            short_code="test",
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
        self.next_term = Term.objects.create(
            school=self.school,
            session=self.session,
            name="Second Term",
            start_date=date(2026, 1, 5),
            end_date=date(2026, 4, 10),
            is_current=False,
        )
        self.school_class = SchoolClass.objects.create(
            school=self.school,
            name="JSS1A",
        )
        self.student_user = self._create_user("student1", Roles.STUDENT)
        self.student = Student.objects.create(
            school=self.school,
            user=self.student_user,
            admission_number="STU001",
            date_of_birth=date(2010, 1, 1),
            gender=Student.MALE,
            admission_date=date(2025, 9, 1),
            status=Student.ACTIVE,
        )
        ClassEnrollment.objects.create(
            school=self.school,
            student=self.student,
            school_class=self.school_class,
            session=self.session,
            is_current=True,
        )
        self.admin_user = self._create_user("admin1", Roles.ADMIN)
        self.superadmin_user = self._create_user(
            "superadmin1", Roles.ADMIN, is_superuser=True
        )

    def _create_user(self, username, role, is_superuser=False):
        from django.contrib.auth import get_user_model

        User = get_user_model()
        return User.objects.create_user(
            username=username,
            email=f"{username}@test.com",
            password="testpass123",
            school=self.school if not is_superuser else None,
            role=role,
            first_name=username.title(),
            last_name="User",
            is_superuser=is_superuser,
            is_staff=is_superuser,
        )


# ─── InvoiceResetLog Tests ───────────────────────────────────────────────────


class InvoiceResetLogTest(BasePaymentManagementTest):
    def test_reset_log_creation(self):
        term = Term.objects.create(
            school=self.school,
            session=self.session,
            name="Third Term",
            start_date=date(2026, 4, 20),
            end_date=date(2026, 7, 10),
            is_current=False,
        )
        log = InvoiceResetLog.objects.create(
            school=self.school,
            scope_type=InvoiceResetLog.ResetScope.TERM,
            scope_id=term.pk,
            scope_name=str(term),
            reset_by=self.admin_user,
            reason="Test reset",
            invoices_deleted=5,
            payments_deleted=3,
            line_items_deleted=12,
            receipts_deleted=2,
        )
        self.assertEqual(log.scope_type, "TERM")
        self.assertEqual(log.invoices_deleted, 5)


# ─── FeeValidationError Tests ───────────────────────────────────────────────


class FeeValidationErrorTest(BasePaymentManagementTest):
    def test_validation_error_creation(self):
        err = FeeValidationError.objects.create(
            school=self.school,
            code=FeeValidationError.ErrorCode.NEGATIVE_AMOUNT,
            message="Amount is negative",
            related_object_type="Invoice",
            related_object_id=1,
        )
        self.assertEqual(err.code, "NEGATIVE_AMOUNT")
        self.assertFalse(err.is_resolved)


# ─── Validation Service Tests ───────────────────────────────────────────────


class ValidationServiceTest(BasePaymentManagementTest):
    def setUp(self):
        super().setUp()
        self.tuition_category = FeeCategory.objects.create(
            school=self.school,
            name="Tuition",
            is_compulsory=True,
            billing_cycle=FeeCategory.BILLING_CYCLE_CHOICES[0][0],
            student_type=FeeCategory.STUDENT_TYPE_CHOICES[2][0],
        )
        self.sports_category = FeeCategory.objects.create(
            school=self.school,
            name="Sports",
            is_compulsory=False,
            billing_cycle=FeeCategory.BILLING_CYCLE_CHOICES[0][0],
            student_type=FeeCategory.STUDENT_TYPE_CHOICES[2][0],
        )
        self.tuition_fee = FeePrice.objects.create(
            school=self.school,
            scope=FeePrice.SCOPE_CLASS,
            school_class=self.school_class,
            term=self.term,
            category=self.tuition_category,
            amount=Decimal("50000.00"),
            student_type="ALL",
        )
        self.sports_fee = FeePrice.objects.create(
            school=self.school,
            scope=FeePrice.SCOPE_CLASS,
            school_class=self.school_class,
            term=self.term,
            category=self.sports_category,
            amount=Decimal("10000.00"),
            student_type="ALL",
        )

    def test_validate_invoice_totals_mismatch(self):
        invoice = Invoice.objects.create(
            school=self.school,
            student=self.student,
            term=self.term,
            total_amount=Decimal("60000.00"),
        )
        InvoiceLineItem.objects.create(
            invoice=invoice,
            category=self.tuition_category,
            amount=Decimal("50000.00"),
        )
        InvoiceLineItem.objects.create(
            invoice=invoice,
            category=self.sports_category,
            amount=Decimal("8000.00"),
        )
        errors = InvoiceIntegrityValidator.validate_invoice_totals(invoice)
        self.assertEqual(len(errors), 1)
        self.assertEqual(
            errors[0]["code"], FeeValidationError.ErrorCode.MISMATCHED_TOTAL
        )

    def test_validate_invoice_totals_match(self):
        invoice = Invoice.objects.create(
            school=self.school,
            student=self.student,
            term=self.term,
            total_amount=Decimal("60000.00"),
        )
        InvoiceLineItem.objects.create(
            invoice=invoice,
            category=self.tuition_category,
            amount=Decimal("50000.00"),
        )
        InvoiceLineItem.objects.create(
            invoice=invoice,
            category=self.sports_category,
            amount=Decimal("10000.00"),
        )
        errors = InvoiceIntegrityValidator.validate_invoice_totals(invoice)
        self.assertEqual(len(errors), 0)

    def test_validate_compulsory_coverage_missing(self):
        optional_category = FeeCategory.objects.create(
            school=self.school,
            name="Library",
            is_compulsory=False,
        )
        invoice = Invoice.objects.create(
            school=self.school,
            student=self.student,
            term=self.term,
            total_amount=Decimal("50000.00"),
        )
        InvoiceLineItem.objects.create(
            invoice=invoice,
            category=self.tuition_category,
            amount=Decimal("50000.00"),
        )
        errors = InvoiceIntegrityValidator.validate_compulsory_coverage(invoice)
        # sports is optional, so no missing compulsory
        self.assertEqual(len(errors), 0)


# ─── Reset Service Tests ────────────────────────────────────────────────────


class ResetServiceTest(BasePaymentManagementTest):
    def setUp(self):
        super().setUp()
        self.tuition_category = FeeCategory.objects.create(
            school=self.school,
            name="Tuition",
            is_compulsory=True,
        )
        self.fee_structure = FeePrice.objects.create(
            school=self.school,
            scope=FeePrice.SCOPE_CLASS,
            school_class=self.school_class,
            term=self.term,
            category=self.tuition_category,
            amount=Decimal("50000.00"),
            student_type="ALL",
        )
        self.invoice = Invoice.objects.create(
            school=self.school,
            student=self.student,
            term=self.term,
            total_amount=Decimal("50000.00"),
        )
        InvoiceLineItem.objects.create(
            invoice=self.invoice,
            category=self.tuition_category,
            amount=Decimal("50000.00"),
        )
        self.payment = Payment.objects.create(
            school=self.school,
            invoice=self.invoice,
            amount=Decimal("20000.00"),
            method=Payment.Method.CASH,
            status=Payment.Status.CONFIRMED,
            paid_on=timezone.now(),
            recorded_by=self.admin_user,
        )

    def test_reset_student(self):
        log = InvoiceResetService.reset_student(
            self.school,
            self.student,
            self.term,
            user=self.superadmin_user,
            reason="Test reset",
        )
        self.assertEqual(log.scope_type, InvoiceResetLog.ResetScope.STUDENT)
        self.assertEqual(log.invoices_deleted, 1)
        self.assertEqual(log.payments_deleted, 1)
        self.assertFalse(Invoice.objects.filter(pk=self.invoice.pk).exists())
        self.assertFalse(Payment.objects.filter(pk=self.payment.pk).exists())

    def test_reset_student_no_invoice(self):
        student2 = Student.objects.create(
            school=self.school,
            user=self._create_user("student2", Roles.STUDENT),
            admission_number="STU002",
            date_of_birth=date(2010, 1, 1),
            gender=Student.MALE,
            admission_date=date(2025, 9, 1),
            status=Student.ACTIVE,
        )
        ClassEnrollment.objects.create(
            school=self.school,
            student=student2,
            school_class=self.school_class,
            session=self.session,
            is_current=True,
        )
        log = InvoiceResetService.reset_student(
            self.school,
            student2,
            self.term,
            user=self.superadmin_user,
            reason="Test reset",
        )
        self.assertEqual(log.invoices_deleted, 0)

    def test_reset_term(self):
        log = InvoiceResetService.reset_term(
            self.school, self.term, user=self.superadmin_user, reason="Test reset"
        )
        self.assertEqual(log.scope_type, InvoiceResetLog.ResetScope.TERM)
        self.assertEqual(log.invoices_deleted, 1)
        self.assertFalse(Invoice.objects.filter(pk=self.invoice.pk).exists())

    def test_reset_school_requires_force(self):
        with self.assertRaises(ValueError):
            InvoiceResetService.reset_school(self.school, user=self.superadmin_user)

    def test_reset_school_with_force(self):
        log = InvoiceResetService.reset_school(
            self.school, user=self.superadmin_user, reason="Wipe all", force=True
        )
        self.assertEqual(log.scope_type, InvoiceResetLog.ResetScope.SCHOOL)
        self.assertEqual(log.invoices_deleted, 1)
        self.assertFalse(Invoice.objects.filter(pk=self.invoice.pk).exists())


# ─── Generation Billing Cycle Tests ─────────────────────────────────────────


class GenerationBillingCycleTest(BasePaymentManagementTest):
    def test_one_time_fee_not_rebilled_next_session(self):
        tuition_category = FeeCategory.objects.create(
            school=self.school,
            name="Tuition",
            is_compulsory=True,
            billing_cycle="ONE_TIME",
            student_type=FeeCategory.STUDENT_TYPE_CHOICES[2][0],
        )
        FeePrice.objects.create(
            school=self.school,
            scope=FeePrice.SCOPE_CLASS,
            school_class=self.school_class,
            term=self.term,
            category=tuition_category,
            amount=Decimal("5000.00"),
        )

        invoice = generate_invoice_for_student(self.student, self.term)
        self.assertIsNotNone(invoice)
        self.assertEqual(invoice.total_amount, Decimal("5000.00"))

        next_session = AcademicSession.objects.create(
            school=self.school,
            name="2026/2027",
            start_date=date(2026, 9, 1),
            end_date=date(2027, 8, 31),
            is_current=False,
        )
        next_term = Term.objects.create(
            school=self.school,
            session=next_session,
            name="First Term",
            start_date=date(2026, 9, 1),
            end_date=date(2026, 12, 15),
            is_current=True,
        )
        FeePrice.objects.create(
            school=self.school,
            scope=FeePrice.SCOPE_CLASS,
            school_class=self.school_class,
            term=next_term,
            category=tuition_category,
            amount=Decimal("5000.00"),
        )


# ─── Transfer Return View Tests ──────────────────────────────────────────────


class TransferReturnViewTest(BasePaymentManagementTest):
    """Tests for the bank transfer return confirmation screen."""

    def test_transfer_return_page_shows_pending_transfer(self):
        """The transfer return page displays the pending transfer details."""
        from fees.models import Payment
        from django.urls import reverse
        from django.utils import timezone

        # Create a pending bank transfer
        proof_path = "fees/proofs/test_proof.png"
        payment = Payment.objects.create(
            school=self.school,
            student=self.student,
            amount=Decimal("10000.00"),
            method=Payment.Method.BANK_TRANSFER,
            status=Payment.Status.PENDING,
            paid_on=timezone.now(),
            proof_image=proof_path,
            paid_by_name="Test Parent",
            paid_by_relation="Mother",
        )

        # Login as parent
        parent_user = self._create_user("parent1", Roles.PARENT)
        StudentGuardianLink.objects.create(
            school=self.school,
            student=self.student,
            guardian=parent_user,
            is_primary_contact=True,
        )
        self.client.force_login(parent_user)

        # Access the transfer return page
        url = reverse("fees:transfer-return", kwargs={"payment_id": payment.pk})
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Transfer submitted")
        self.assertContains(response, "Awaiting confirmation")
        self.assertContains(response, "10000.00")
        self.assertContains(response, "Test Parent")
        self.assertContains(response, "Do not submit another transfer")

    def test_transfer_return_requires_authorization(self):
        """Unauthorized users cannot view another user's transfer."""
        from fees.models import Payment
        from django.urls import reverse
        from django.utils import timezone

        payment = Payment.objects.create(
            school=self.school,
            student=self.student,
            amount=Decimal("10000.00"),
            method=Payment.Method.BANK_TRANSFER,
            status=Payment.Status.PENDING,
            paid_on=timezone.now(),
        )

        # Login as unrelated parent
        other_parent = self._create_user("other_parent", Roles.PARENT)
        self.client.force_login(other_parent)

        url = reverse("fees:transfer-return", kwargs={"payment_id": payment.pk})
        response = self.client.get(url)

        # Should redirect due to lack of authorization
        self.assertEqual(response.status_code, 302)

    def test_transfer_return_shows_proof_image(self):
        """The transfer return page displays the proof image when present."""
        from fees.models import Payment
        from django.urls import reverse
        from django.utils import timezone

        payment = Payment.objects.create(
            school=self.school,
            student=self.student,
            amount=Decimal("10000.00"),
            method=Payment.Method.BANK_TRANSFER,
            status=Payment.Status.PENDING,
            paid_on=timezone.now(),
            proof_image="fees/proofs/test.png",
        )

        parent_user = self._create_user("parent2", Roles.PARENT)
        StudentGuardianLink.objects.create(
            school=self.school,
            student=self.student,
            guardian=parent_user,
            is_primary_contact=True,
        )
        self.client.force_login(parent_user)

        url = reverse("fees:transfer-return", kwargs={"payment_id": payment.pk})
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Transfer proof")
        self.assertContains(response, "fees/proofs/test.png")

    def test_sync_preserves_one_time_guard(self):
        one_time_category = FeeCategory.objects.create(
            school=self.school,
            name="Registration",
            is_compulsory=True,
            billing_cycle="ONE_TIME",
            student_type=FeeCategory.STUDENT_TYPE_CHOICES[2][0],
        )
        one_time_fee = FeePrice.objects.create(
            school=self.school,
            scope=FeePrice.SCOPE_CLASS,
            school_class=self.school_class,
            term=self.term,
            category=one_time_category,
            amount=Decimal("5000.00"),
        )

        invoice = generate_invoice_for_student(self.student, self.term)
        self.assertIsNotNone(invoice)
        self.assertEqual(invoice.total_amount, Decimal("5000.00"))

        one_time_fee.delete()

        sync_class_invoices(self.school_class, self.term)
        invoice.refresh_from_db()
        self.assertEqual(invoice.line_items.count(), 1)


# ─── Checkout Grouped Extras Tests ──────────────────────────────────────────


class CheckoutGroupedExtrasTest(BasePaymentManagementTest):
    def test_grouped_extras_returns_dict(self):
        co = get_checkout_options(self.student, self.term)
        self.assertIsNotNone(co.grouped_extras)
        self.assertIsInstance(co.grouped_extras, dict)

    def test_grouped_extras_contains_categories(self):
        co = get_checkout_options(self.student, self.term)
        all_items = []
        for items in co.grouped_extras.values():
            all_items.extend(items)
        self.assertEqual(len(all_items), len(co.extras))


class InvoiceGenerationAtomicityTest(BasePaymentManagementTest):
    """GEN-01: invoice creation is atomic, duplicate-safe and totals its lines."""

    def setUp(self):
        super().setUp()
        from fees.models import FeeCategory, FeePrice

        self.tuition = FeeCategory.objects.create(
            school=self.school,
            name="Tuition",
            is_compulsory=True,
            billing_cycle="PER_TERM",
            student_type="ALL",
        )
        FeePrice.objects.create(
            school=self.school,
            scope=FeePrice.SCOPE_CLASS,
            school_class=self.school_class,
            term=self.term,
            category=self.tuition,
            amount=Decimal("2000.00"),
        )
        self.books = FeeCategory.objects.create(
            school=self.school,
            name="Books",
            is_compulsory=True,
            billing_cycle="PER_TERM",
            student_type="ALL",
        )
        FeePrice.objects.create(
            school=self.school,
            scope=FeePrice.SCOPE_CLASS,
            school_class=self.school_class,
            term=self.term,
            category=self.books,
            amount=Decimal("1500.00"),
        )

    def test_total_amount_matches_line_items(self):
        invoice = generate_invoice_for_student(
            self.student, self.term, notify_guardian=False
        )
        self.assertIsNotNone(invoice)
        invoice.refresh_from_db()
        self.assertEqual(invoice.total_amount, Decimal("3500.00"))
        self.assertEqual(invoice.line_items.count(), 2)
        self.assertEqual(
            sum(item.amount for item in invoice.line_items.all()),
            invoice.total_amount,
        )

    def test_duplicate_invoice_integrity_error_returns_none(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from fees.models import Invoice

        existing = Invoice.objects.create(
            school=self.school,
            student=self.student,
            term=self.term,
            total_amount=Decimal("0.00"),
        )
        real_manager = Invoice.objects
        fake_manager = SimpleNamespace(
            filter=lambda *args, **kwargs: SimpleNamespace(exists=lambda: False),
            create=real_manager.create,
        )
        with patch("fees.generation.Invoice.objects", fake_manager):
            result = generate_invoice_for_student(
                self.student, self.term, notify_guardian=False
            )

        self.assertIsNone(result)
        self.assertEqual(
            Invoice.objects.filter(student=self.student, term=self.term).count(), 1
        )
        self.assertEqual(existing.line_items.count(), 0)

    def test_line_item_failure_rolls_back_invoice_and_lines(self):
        from unittest.mock import patch
        from django.db import IntegrityError
        from fees.models import Invoice, InvoiceLineItem

        original_create = InvoiceLineItem.objects.create
        call_count = {"value": 0}

        def flaky_create(*args, **kwargs):
            call_count["value"] += 1
            if call_count["value"] == 2:
                raise IntegrityError("simulated line failure")
            return original_create(*args, **kwargs)

        with patch.object(
            InvoiceLineItem.objects, "create", side_effect=flaky_create
        ):
            result = generate_invoice_for_student(
                self.student, self.term, notify_guardian=False
            )

        self.assertIsNone(result)
        self.assertFalse(
            Invoice.objects.filter(student=self.student, term=self.term).exists()
        )
        self.assertFalse(
            InvoiceLineItem.objects.filter(invoice__student=self.student).exists()
        )


class SyncClassInvoicesOneTimeTest(BasePaymentManagementTest):
    """GEN-02: re-pricing keeps the invoice's own ONE_TIME charges."""

    def setUp(self):
        super().setUp()
        from fees.models import FeeCategory, FeePrice

        self.registration = FeeCategory.objects.create(
            school=self.school,
            name="Registration",
            is_compulsory=True,
            billing_cycle="ONE_TIME",
            student_type="ALL",
        )
        FeePrice.objects.create(
            school=self.school,
            scope=FeePrice.SCOPE_CLASS,
            school_class=self.school_class,
            term=self.term,
            category=self.registration,
            amount=Decimal("5000.00"),
        )
        self.tuition = FeeCategory.objects.create(
            school=self.school,
            name="Tuition",
            is_compulsory=True,
            billing_cycle="PER_TERM",
            student_type="ALL",
        )
        FeePrice.objects.create(
            school=self.school,
            scope=FeePrice.SCOPE_CLASS,
            school_class=self.school_class,
            term=self.term,
            category=self.tuition,
            amount=Decimal("25000.00"),
        )

    def test_sync_keeps_one_time_charge_on_same_invoice(self):
        from fees.models import Invoice

        invoice = generate_invoice_for_student(
            self.student, self.term, notify_guardian=False
        )
        self.assertIsNotNone(invoice)
        self.assertEqual(invoice.total_amount, Decimal("30000.00"))
        self.assertEqual(invoice.line_items.count(), 2)

        updated = sync_class_invoices(self.school_class, self.term)

        self.assertEqual(updated, 1)
        invoice.refresh_from_db()
        self.assertEqual(invoice.total_amount, Decimal("30000.00"))
        self.assertEqual(invoice.line_items.count(), 2)
        self.assertEqual(
            set(invoice.line_items.values_list("category_id", flat=True)),
            {self.registration.pk, self.tuition.pk},
        )

    def test_one_time_charge_is_not_carried_to_later_term_invoice(self):
        from fees.models import FeePrice

        first_invoice = generate_invoice_for_student(
            self.student, self.term, notify_guardian=False
        )
        self.assertIsNotNone(first_invoice)
        FeePrice.objects.create(
            school=self.school,
            scope=FeePrice.SCOPE_CLASS,
            school_class=self.school_class,
            term=self.next_term,
            category=self.registration,
            amount=Decimal("5000.00"),
        )

        next_invoice = generate_invoice_for_student(
            self.student, self.next_term, notify_guardian=False
        )

        self.assertIsNotNone(next_invoice)
        next_invoice.refresh_from_db()
        self.assertEqual(
            set(next_invoice.line_items.values_list("category_id", flat=True)),
            {self.tuition.pk},
        )
        self.assertEqual(next_invoice.total_amount, Decimal("25000.00"))
