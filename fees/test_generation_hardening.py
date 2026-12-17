"""Regression tests for Phase 8 invoice generation findings (GEN-03, GEN-04)."""

from decimal import Decimal

from fees.generation import generate_invoice_for_student, sync_class_invoices
from fees.models import FeeCategory, FeePrice
from fees.tests import BaseFeesTest


class InvoiceLineItemSchoolTests(BaseFeesTest):
    """GEN-03: generated line items carry the school."""

    def test_generate_invoice_sets_school_on_line_items(self):
        invoice = generate_invoice_for_student(self.student, self.term)
        self.assertIsNotNone(invoice)
        line_items = list(invoice.line_items.all())
        self.assertTrue(line_items)
        for item in line_items:
            self.assertEqual(item.school_id, self.school.id)

    def test_sync_class_invoices_sets_school_on_rebuilt_line_items(self):
        invoice = generate_invoice_for_student(self.student, self.term)
        self.assertIsNotNone(invoice)
        price = FeePrice.objects.get(
            school=self.school,
            category=self.tuition_category,
            term=self.term,
            school_class=self.school_class,
        )
        price.amount = Decimal("55000.00")
        price.save(update_fields=["amount"])
        updated = sync_class_invoices(self.school_class, self.term)
        self.assertEqual(updated, 1)
        invoice.refresh_from_db()
        line_items = list(invoice.line_items.all())
        self.assertTrue(line_items)
        for item in line_items:
            self.assertEqual(item.school_id, self.school.id)


class RegistrationCategorySlugTests(BaseFeesTest):
    """GEN-04: registration guard follows a stable slug, not the display name."""

    def setUp(self):
        super().setUp()
        self.registration = FeeCategory.objects.create(
            school=self.school,
            name="Registration Form",
            billing_cycle="ONE_TIME",
            student_type="ALL",
            is_compulsory=True,
        )
        self.registration_price = FeePrice.objects.create(
            school=self.school,
            scope=FeePrice.SCOPE_SCHOOL_WIDE,
            category=self.registration,
            amount=Decimal("2000.00"),
            student_type="ALL",
        )

    def test_renaming_registration_category_does_not_rebill_paid_student(self):
        self.assertEqual(self.registration.slug, FeeCategory.REGISTRATION_SLUG)
        self.registration.name = "Admissions Processing Fee"
        self.registration.save(update_fields=["name"])
        self.assertEqual(self.registration.slug, FeeCategory.REGISTRATION_SLUG)

        self.student.registration_paid_term = self.term
        self.student.save(update_fields=["registration_paid_term"])

        invoice = generate_invoice_for_student(self.student, self.term)
        self.assertIsNotNone(invoice)
        self.assertFalse(
            invoice.line_items.filter(category=self.registration).exists(),
            "registration fee must stay suppressed after the category is renamed",
        )

    def test_unpaid_new_student_is_still_billed_after_rename(self):
        self.registration.name = "Admissions Processing Fee"
        self.registration.save(update_fields=["name"])
        invoice = generate_invoice_for_student(self.student, self.term)
        self.assertIsNotNone(invoice)
        self.assertTrue(
            invoice.line_items.filter(category=self.registration).exists()
        )
