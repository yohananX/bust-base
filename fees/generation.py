"""Reusable invoice-generation logic shared by bulk actions and enrollment flows."""
from decimal import Decimal

from django.db import IntegrityError, transaction

from core.models import Term
from students.models import ClassEnrollment, SchoolClass
from .models import FeeCategory, FeePrice, Invoice, InvoiceLineItem
from .utils import resolve_student_type


def _is_one_time_already_billed(student, category, session, exclude_invoice_id=None):
    """Return True if a ONE_TIME category was already billed to this student.

    Checks:
    1. Prior sessions (original guard)
    2. Current session - any terms already billed for this category
    3. For Registration Form specifically: check student.registration_paid_term
       as the canonical flag (set when registration fee is paid)

    ``exclude_invoice_id`` lets re-pricing ignore the line items on the invoice
    being rebuilt, so its own ONE_TIME charges are not mistaken for a prior bill.
    """
    if category.billing_cycle != 'ONE_TIME':
        return False

    prior_lines = InvoiceLineItem.objects.filter(
        invoice__student=student,
        category=category,
        billing_cycle='ONE_TIME',
        invoice__term__session__start_date__lt=session.start_date,
    )
    session_lines = InvoiceLineItem.objects.filter(
        invoice__student=student,
        category=category,
        billing_cycle='ONE_TIME',
        invoice__term__session=session,
    )
    if exclude_invoice_id is not None:
        prior_lines = prior_lines.exclude(invoice_id=exclude_invoice_id)
        session_lines = session_lines.exclude(invoice_id=exclude_invoice_id)

    # 1. Check prior sessions (original guard)
    if prior_lines.exists():
        return True

    # 2. Check current session - any terms already billed for this category
    # Get terms in the current session that start before or at the same time as the
    # current term being billed. We need the current term to compare against.
    # The session terms are ordered by start_date.
    current_session_terms = Term.objects.filter(
        school=student.school,
        session=session,
    ).order_by('start_date', 'id')

    if current_session_terms.exists():
        # Check if any term in this session has already been billed for this category
        if session_lines.exists():
            return True

    # 3. For Registration Form specifically, use registration_paid_term as canonical flag
    # This field is set when the Registration Form fee is paid and serves as
    # the authoritative record that the student has paid this onboarding fee.
    if category.is_registration:
        if student.registration_paid_term_id is not None:
            return True

    return False


def effective_fee_structures(
    school,
    school_class,
    term,
    student_type='ALL',
    student=None,
    session=None,
    exclude_invoice_id=None,
):
    """Resolve compulsory pricing for a class + term, with inheritance.

    Backward-compat shim that delegates to pricing.resolve_prices.
    Kept for callers that still import this name. The actual resolution
    logic lives in fees.pricing and supports FeePrice + FeePriceOverride
    with school-wide, academic-stage, and class scopes.
    """
    from .pricing import resolve_prices
    return resolve_prices(
        school=school,
        school_class=school_class,
        term=term,
        student_type=student_type,
        student=student,
        session=session,
        exclude_invoice_id=exclude_invoice_id,
    )


def generate_invoice_for_student(student, term, *, notify_guardian=True):
    """Create a term invoice for one student from their current compulsory fees.

    Returns the created ``Invoice``, or ``None`` when skipped:
    - student has no current enrollment in the term's session,
    - the class/term has no compulsory fee structures,
    - an invoice for the student + term already exists (unique constraint).
    """
    school = student.school

    if Invoice.objects.filter(school=school, student=student, term=term).exists():
        return None

    enrollment = ClassEnrollment.objects.filter(
        student=student, session=term.session, is_current=True
    ).first()
    if not enrollment:
        return None

    student_type = resolve_student_type(student, term.session)
    fee_structures = effective_fee_structures(
        school, enrollment.school_class, term, student_type=student_type, student=student, session=term.session
    )
    if not fee_structures:
        return None

    line_items = []
    fee_items = {}
    for fs in fee_structures:
        line_items.append((fs.category, fs.amount, fs.category.billing_cycle))
        fee_items.setdefault(fs.category, fs.display_name)

    total = Decimal('0.00')
    try:
        with transaction.atomic():
            invoice = Invoice.objects.create(
                school=school,
                student=student,
                term=term,
                total_amount=Decimal('0.00'),
            )
            for category, amount, billing_cycle in line_items:
                InvoiceLineItem.objects.create(
                    school=school,
                    invoice=invoice,
                    category=category,
                    item_name=fee_items.get(category, ''),
                    amount=amount,
                    term=term,
                    session=term.session,
                    billing_cycle=billing_cycle,
                )
                total += amount
            invoice.total_amount = total
            invoice.save(update_fields=['total_amount'])
    except IntegrityError:
        # A concurrent request created the same student+term invoice first.
        return None

    if notify_guardian:
        _notify_primary_guardian(student, term, invoice)
    return invoice


def generate_invoice_for_current_term(student, *, notify_guardian=True):
    """Generate an invoice for the school's current term (if any)."""
    term = Term.objects.filter(school=student.school, is_current=True).first()
    if term is None:
        return None
    return generate_invoice_for_student(student, term, notify_guardian=notify_guardian)


def generate_invoices_for_class(school_class, term):
    """Backfill term invoices for students currently enrolled in a class
    who have no invoice for the term yet. Returns how many were created.

    Called when pricing is added/changed so students enrolled before the
    price existed still get their invoice.
    """
    from students.models import ClassEnrollment

    generated = 0
    enrollments = ClassEnrollment.objects.filter(
        session=term.session,
        school_class=school_class,
        is_current=True,
    ).select_related('student')
    for enrollment in enrollments:
        student = enrollment.student
        if student.school_id != school_class.school_id:
            continue
        if generate_invoice_for_student(student, term) is not None:
            generated += 1
    return generated


def generate_invoices_for_term(school, term):
    """Generate invoices for every active student enrolled in ``term``.

    Students who already have an invoice for the term, or who have no
    current enrollment in the term's session, are skipped. Returns a
    ``(generated, skipped)`` tuple.

    Canonical bulk entry point — used by the admin portal view and the
    Django admin action.
    """
    from students.models import Student

    students = Student.objects.filter(
        school=school,
        status=Student.ACTIVE,
        enrollments__session=term.session,
        enrollments__is_current=True,
    ).distinct()

    generated = 0
    skipped = 0
    for student in students:
        if generate_invoice_for_student(student, term) is None:
            skipped += 1
        else:
            generated += 1
    return generated, skipped


def sync_class_invoices(school_class, term):
    """Re-price invoices that have no payment history yet.

    Line items and totals are rebuilt from the current compulsory pricing
    for the class/term. Invoices with any payment are left untouched so
    recorded money is never mutated.
    """
    from django.db.models import Count

    from .models import InvoiceLineItem

    invoices = Invoice.objects.filter(
        school=school_class.school,
        term=term,
        student__enrollments__session=term.session,
        student__enrollments__school_class=school_class,
        student__enrollments__is_current=True,
    ).annotate(num_payments=Count('payments')).filter(num_payments=0)

    updated = 0
    for invoice in invoices.distinct():
        student = invoice.student
        student_type = resolve_student_type(student, term.session)
        structures = effective_fee_structures(
            school_class.school,
            school_class,
            term,
            student_type=student_type,
            student=student,
            session=term.session,
            exclude_invoice_id=invoice.pk,
        )
        if not structures:
            continue

        with transaction.atomic():
            invoice.line_items.all().delete()
            total = Decimal('0.00')
            for fs in structures:
                InvoiceLineItem.objects.create(
                    school=school_class.school,
                    invoice=invoice,
                    category=fs.category,
                    item_name=fs.display_name,
                    amount=fs.amount,
                    term=term,
                    session=term.session,
                    billing_cycle=fs.category.billing_cycle,
                )
                total += fs.amount
            invoice.total_amount = total
            invoice.save(update_fields=['total_amount'])
        updated += 1
    return updated


def notify_invoice_created(invoice):
    """Send the guardian email for an already-created invoice."""
    _notify_primary_guardian(invoice.student, invoice.term, invoice)


def _notify_primary_guardian(student, term, invoice):
    guardian_link = student.guardian_links.filter(
        is_primary_contact=True
    ).first()
    if not guardian_link:
        return
    from notifications.utils import notify
    notify(
        recipient=guardian_link.guardian,
        channel='EMAIL',
        subject=f"New invoice for {student.user.first_name} {student.user.last_name}",
        message=(
            f'A new invoice for {term.name} has been generated. '
            f'Amount: NGN{invoice.total_amount}'
        ),
        reference=f'invoice:{invoice.id}',
    )


def generate_invoices_for_stage(school, stage, term):
    """Generate invoices for all students in classes of one academic stage."""
    classes = SchoolClass.objects.filter(school=school, academic_stage=stage, is_active=True)
    total = 0
    for cls in classes:
        total += generate_invoices_for_class(cls, term)
    return total


def sync_stage_invoices(school, stage, term):
    """Re-price unpaid invoices for all students in classes of one academic stage."""
    classes = SchoolClass.objects.filter(school=school, academic_stage=stage, is_active=True)
    total = 0
    for cls in classes:
        total += sync_class_invoices(cls, term)
    return total


def generate_invoices_school_wide(school, term):
    """Generate invoices for all active students in the school."""
    classes = SchoolClass.objects.filter(school=school, is_active=True)
    total = 0
    for cls in classes:
        total += generate_invoices_for_class(cls, term)
    return total


def sync_school_wide_invoices(school, term):
    """Re-price unpaid invoices for all students in the school."""
    classes = SchoolClass.objects.filter(school=school, is_active=True)
    total = 0
    for cls in classes:
        total += sync_class_invoices(cls, term)
    return total