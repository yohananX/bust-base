"""
Paystack integration module.

This module handles Paystack payment gateway operations including:
- Webhook signature verification (security-critical)
- Webhook handling for payment confirmation and failure recording
- Payment initiation via Paystack API
- Transaction verification via the Paystack verify endpoint
- Fee receipt issuance for confirmed payments
"""

import hashlib
import hmac
import json
import logging
import uuid
from datetime import datetime
from decimal import Decimal

import requests as http_requests
from django.conf import settings
from django.db import transaction
from django.http import JsonResponse
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .models import Invoice, Payment

logger = logging.getLogger(__name__)

DEFAULT_API_BASE_URL = 'https://api.paystack.co'

_PLACEHOLDER_KEY_MARKERS = (
    'change-me',
    'changeme',
    'replace-with',
    'not-a-runtime-secret',
    'placeholder',
    'your-secret',
    'example-secret',
)
_PLACEHOLDER_KEY_EXACT = ('sk_live_', 'sk_test_', 'pk_live_', 'pk_test_')


def _usable_paystack_secret_key():
    """Return a usable Paystack secret key, or '' when missing/placeholder."""
    key = (getattr(settings, 'PAYSTACK_SECRET_KEY', '') or '').strip()
    if not key:
        return ''
    lowered = key.lower()
    if lowered in _PLACEHOLDER_KEY_EXACT:
        return ''
    if any(marker in lowered for marker in _PLACEHOLDER_KEY_MARKERS):
        return ''
    return key


def _flag_payment_for_review(payment, payload):
    """Keep a PENDING payment open for administrator review, with an audit trail."""
    payment.requires_review = True
    payment.webhook_processed = True
    payment.webhook_payload = payload
    payment.save(
        update_fields=['requires_review', 'webhook_processed', 'webhook_payload']
    )


def _exceeds_invoice_balance(payment, amount=None):
    """True when an invoice-linked payment would overpay its invoice."""
    if not payment.invoice_id:
        return False
    value = payment.amount if amount is None else amount
    return value > payment.invoice.balance


def _paystack_base_url():
    """Return the configured Paystack API base URL (falls back to the default)."""
    return getattr(settings, 'PAYSTACK_BASE_URL', '') or DEFAULT_API_BASE_URL


def _default_currency():
    """Return the configured default currency, falling back to NGN."""
    return getattr(settings, 'DEFAULT_CURRENCY', 'NGN')


def verify_webhook_signature(payload: bytes, signature: str) -> bool:
    """
    Verify Paystack webhook HMAC-SHA256 signature.

    Paystack sends an 'x-paystack-signature' header which is the HMAC-SHA256
    hash of the raw request body, using the secret key as the HMAC key.

    Args:
        payload: Raw request body as bytes
        signature: The signature from the 'x-paystack-signature' header

    Returns:
        True if the signature is valid, False otherwise
    """
    secret_key = _usable_paystack_secret_key()
    if not secret_key:
        logger.error('Paystack webhook rejected: PAYSTACK_SECRET_KEY is missing or a placeholder')
        return False
    expected = hmac.new(
        key=secret_key.encode('utf-8'),
        msg=payload,
        digestmod=hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, signature)


def _parse_paid_at(paid_at):
    """Parse a Paystack paid_at timestamp, falling back to now on failure."""
    try:
        return (
            timezone.make_aware(datetime.strptime(paid_at, '%Y-%m-%dT%H:%M:%S.%fZ'))
            if paid_at
            else timezone.now()
        )
    except (ValueError, TypeError):
        return timezone.now()


def _resolve_event_school(event):
    """Resolve the tenant school for a webhook event from its payload."""
    data = event.get('data') or {}
    metadata = data.get('metadata') or {}
    school_id = metadata.get('school_id')
    if school_id:
        from core.models import School
        school = School.objects.filter(pk=school_id).first()
        if school:
            return school
    reference = data.get('reference')
    if reference:
        matches = list(Payment.objects.filter(reference=reference)[:2])
        if len(matches) == 1:
            return matches[0].school
        if len(matches) > 1:
            # The same reference exists in more than one tenant.  Without an
            # explicit tenant identifier we cannot safely pick one.
            logger.warning(
                'Ambiguous webhook reference %s across multiple schools', reference
            )
            return None
    invoice_id = metadata.get('invoice_id')
    if invoice_id:
        invoice = Invoice.objects.filter(pk=invoice_id).first()
        if invoice:
            return invoice.school
    student_id = metadata.get('student_id')
    if student_id:
        from students.models import Student
        student = Student.objects.filter(pk=student_id).first()
        if student:
            return student.school
    return None


def _create_webhook_log(event_name, event, ip_address):
    """
    Persist a WebhookLog row for a received event.

    Returns the log row, or None when no tenant school could be resolved.
    """
    from .models import WebhookLog
    school = _resolve_event_school(event)
    if school is None:
        logger.warning('Could not resolve school for webhook event, skipping WebhookLog')
        return None
    return WebhookLog.objects.create(
        school=school,
        event=(event_name or '')[:50],
        payload=event,
        ip_address=ip_address,
        processed=False,
    )


def _mark_webhook_log_processed(webhook_log):
    """Mark a WebhookLog row as processed (no-op when the row is None)."""
    if webhook_log is not None and not webhook_log.processed:
        webhook_log.processed = True
        webhook_log.save(update_fields=['processed'])


def _payment_recipients(payment):
    """The paying student's user account plus every linked guardian.

    Parents only ever hear about payments that concern their own children —
    other families' payments never create rows for them.
    """
    from accounts.models import Roles, User

    recipients = []
    student = payment.student
    if student is not None:
        student_user = User.objects.filter(pk=student.user_id).first()
        if student_user is not None:
            recipients.append(student_user)
        for link in student.guardian_links.select_related('guardian').all():
            if link.guardian_id:
                recipients.append(link.guardian)
    return recipients


def _payment_url(payment, recipient):
    """Deep link for a payment event, appropriate to the recipient's role."""
    from accounts.models import Roles

    if getattr(recipient, 'role', None) == Roles.STUDENT:
        return reverse('student-overview')
    if payment.invoice_id:
        return reverse('parent-invoice-detail', kwargs={'pk': payment.invoice_id})
    return reverse('parent-children')


def _notify_payment(payment, *, subject, message, reference, url='',
                    action_label=''):
    """Notify everyone a payment concerns (student + all its guardians).

    One row per recipient, deduplicated by reference + recipient so retried
    webhooks or double-fired paths never create duplicates.
    """
    from notifications.models import NotificationLog
    from notifications.utils import notify

    existing = set(
        NotificationLog.objects.filter(
            reference=reference,
            recipient_id__in=[r.pk for r in _payment_recipients(payment)],
        ).values_list('recipient_id', flat=True)
    )
    sent = 0
    for recipient in _payment_recipients(payment):
        if recipient.pk in existing:
            continue
        log = notify(
            recipient=recipient,
            channel=NotificationLog.Channel.IN_APP,
            subject=subject,
            message=message,
            reference=reference,
            url=url or _payment_url(payment, recipient),
            action_label=action_label,
        )
        if log is not None:
            sent += 1
    return sent


def issue_receipt(payment):
    """
    Issue a fee receipt for a confirmed payment. Idempotent.

    Returns the FeeReceipt instance (existing one if already issued).
    """
    from django.db import IntegrityError

    from .models import FeeReceipt
    try:
        with transaction.atomic():
            receipt, created = FeeReceipt.objects.get_or_create(
                payment=payment,
                defaults={
                    'school': payment.school,
                    'receipt_number': f'RCP-{timezone.now().year}-{payment.pk:06d}',
                },
            )
    except IntegrityError:
        # A concurrent request issued the OneToOne receipt first.
        receipt = FeeReceipt.objects.get(payment=payment)
    _notify_payment(
        payment,
        subject=f'Receipt issued: ₦{payment.amount:,.2f}',
        message=(
            f'Receipt {receipt.receipt_number} has been issued for your payment.'
        ),
        reference=f'receipt:{payment.id}',
        url=reverse('fees:payment-receipt', kwargs={'payment_id': payment.pk}),
    )
    return receipt


def confirm_payment_from_verify(payment, data):
    """
    Confirm a PENDING payment from a successful Paystack verify response.

    Tamper-reconciles the paid amount (kobo) against the recorded amount
    before confirming. Idempotent for the caller: already-confirmed rows are
    left untouched. Issues a receipt on success.

    Runs inside a transaction and locks the Payment row so a concurrent
    webhook cannot confirm the same payment or race receipt issuance.
    """
    with transaction.atomic():
        locked = (
            Payment.objects.select_for_update()
            .filter(pk=payment.pk, school_id=payment.school_id)
            .first()
        )
        if locked is None:
            return payment
        return _confirm_locked_payment_from_verify(locked, data)


def _confirm_locked_payment_from_verify(payment, data):
    if payment.status == Payment.Status.CONFIRMED:
        return payment

    expected_kobo = int(payment.amount * 100)
    if expected_kobo != data.get('amount'):
        # Amount mismatch: keep the row open for review, never credit or fail
        # it terminally (an actual charge may still exist at Paystack).
        logger.warning(
            f'Verify amount mismatch for payment {payment.reference}: '
            f'expected {expected_kobo} kobo but verify reports {data.get("amount")}'
        )
        _flag_payment_for_review(
            payment, {'verified': data, 'review_reason': 'amount_mismatch'}
        )
        return payment

    if _exceeds_invoice_balance(payment):
        logger.warning(
            f'Verify overpayment for payment {payment.reference}: '
            f'amount {payment.amount} exceeds invoice balance {payment.invoice.balance}'
        )
        _flag_payment_for_review(
            payment, {'verified': data, 'review_reason': 'exceeds_invoice_balance'}
        )
        return payment

    payment.status = Payment.Status.CONFIRMED
    payment.requires_review = False
    payment.verified_at = timezone.now()
    payment.confirmed_at = timezone.now()
    payment.webhook_processed = True
    payment.webhook_payload = {'verified': data}
    # Single source for the Paystack field map — _payment_kwargs_from_webhook
    # owns the authorization/customer derivation. The verify path keeps the
    # existing row's student/invoice/amount/description and only fills in
    # gateway-owned fields, preserving any value already stored.
    gateway = _payment_kwargs_from_webhook(
        data, payment.school, payment.invoice, payment.student, payment.reference,
    )
    payment.currency = gateway['currency']
    payment.fees_charged = gateway['fees_charged']
    if not payment.paid_on:
        payment.paid_on = gateway['paid_on']

    payment.channel = gateway['channel'] or payment.channel
    payment.card_last4 = gateway['card_last4'] or payment.card_last4
    payment.card_brand = gateway['card_brand'] or payment.card_brand
    payment.bank_name = gateway['bank_name'] or payment.bank_name

    payment.paid_by_email = gateway['paid_by_email'] or payment.paid_by_email
    payment.paid_by_name = gateway['paid_by_name'] or payment.paid_by_name
    payment.paid_by_phone = gateway['paid_by_phone'] or payment.paid_by_phone

    payment.save(update_fields=[
        'status', 'requires_review', 'verified_at', 'confirmed_at',
        'webhook_processed', 'webhook_payload', 'currency', 'fees_charged',
        'paid_on', 'channel', 'card_last4', 'card_brand', 'bank_name',
        'paid_by_email', 'paid_by_name', 'paid_by_phone',
    ])
    issue_receipt(payment)
    _notify_payment(
        payment,
        subject=f'Payment confirmed: ₦{payment.amount:,.2f}',
        message=(
            f'Payment of ₦{payment.amount:,.2f} for {payment.student} '
            f'has been confirmed.'
        ),
        reference=f'payment-confirm:{payment.id}',
    )
    logger.info(f'Payment {payment.reference} confirmed via verify fallback')
    return payment


def _payment_kwargs_from_webhook(data, school, invoice, student, reference):
    """Build Payment kwargs from a Paystack charge.success payload.

    Returns a dict suitable for ``Payment.objects.create(...)`` or for
    updating an existing payment row.
    """
    paid_at = data.get('paid_at')
    authorization = data.get('authorization') or {}
    customer = data.get('customer') or {}
    metadata = data.get('metadata') or {}

    return {
        'school': school,
        'invoice': invoice,
        'student': student,
        'description': metadata.get('description') or '',
        'amount': Decimal(data.get('amount', 0)) / Decimal('100'),
        'method': Payment.Method.PAYSTACK,
        'reference': reference,
        'status': Payment.Status.CONFIRMED,
        'paid_on': _parse_paid_at(paid_at),
        'webhook_processed': True,
        'webhook_payload': data,
        'verified_at': timezone.now(),
        'confirmed_at': timezone.now(),
        'currency': data.get('currency') or _default_currency(),
        'fees_charged': Decimal(str(data.get('fees') or 0)) / Decimal('100'),
        'channel': authorization.get('channel', ''),
        'card_last4': str(authorization.get('last4') or ''),
        'card_brand': authorization.get('card_type', ''),
        'bank_name': authorization.get('bank', ''),
        'paid_by_email': customer.get('email', ''),
        'paid_by_name': (
            (customer.get('first_name') or '') + ' ' + (customer.get('last_name') or '')
        ).strip(),
        'paid_by_phone': str(customer.get('phone') or ''),
    }


def _apply_paystack_success(payment, data, webhook_log):
    """Apply a successful Paystack charge to an existing Payment row.

    Enriches the payment with Paystack metadata, confirms it, issues a
    receipt, notifies the payer, and marks the webhook log as processed.
    """
    reference = data.get('reference')
    metadata = data.get('metadata') or {}

    if _exceeds_invoice_balance(payment):
        logger.warning(
            f'Webhook overpayment for payment {reference}: '
            f'amount {payment.amount} exceeds invoice balance {payment.invoice.balance}'
        )
        _flag_payment_for_review(
            payment, {'webhook': data, 'review_reason': 'exceeds_invoice_balance'}
        )
        _mark_webhook_log_processed(webhook_log)
        return JsonResponse({'status': 'overpayment review'})

    if not payment.student_id and metadata.get('student_id'):
        from students.models import Student
        student = Student.objects.filter(pk=metadata['student_id']).first()
        if student:
            payment.student = student
    if not payment.description and metadata.get('description'):
        payment.description = metadata['description']

    kwargs = _payment_kwargs_from_webhook(
        data, payment.school, payment.invoice, payment.student, reference,
    )
    for field, value in kwargs.items():
        setattr(payment, field, value)
    payment.requires_review = False

    payment.save(
        update_fields=list(kwargs.keys()) + ['description', 'requires_review']
    )
    issue_receipt(payment)
    _notify_payment(
        payment,
        subject=f'Payment confirmed: ₦{payment.amount:,.2f}',
        message=(
            f'Payment of ₦{payment.amount:,.2f} for {payment.student} '
            f'has been confirmed.'
        ),
        reference=f'payment-confirm:{payment.id}',
    )
    _mark_webhook_log_processed(webhook_log)
    logger.info(f'Payment {reference} confirmed (updated)')
    return JsonResponse({'status': 'confirmed'})


def _handle_duplicate_webhook_payment(payment, data, webhook_log):
    """Handle a callback whose Payment row appeared while we were processing."""
    if payment.status == Payment.Status.CONFIRMED and payment.webhook_processed:
        logger.info(f'Payment {payment.reference} already confirmed, skipping')
        _mark_webhook_log_processed(webhook_log)
        return JsonResponse({'status': 'already confirmed'})
    return _apply_paystack_success(payment, data, webhook_log)


def _handle_charge_success(event, data, webhook_log):
    """Process a charge.success webhook event (idempotent, tamper-checked)."""
    reference = data.get('reference')
    amount_kobo = data.get('amount')  # Amount in kobo (currency * 100)

    if not reference:
        logger.error('Webhook charge.success without reference')
        return JsonResponse({'status': 'missing reference'}, status=400)

    school = _resolve_event_school(event)
    if school is None:
        logger.error(f'Could not resolve school for webhook event {reference}')
        return JsonResponse({'status': 'school not found'}, status=400)

    payment = (
        Payment.objects.select_for_update()
        .filter(reference=reference, school=school)
        .first()
    )

    if payment:
        if payment.status == Payment.Status.CONFIRMED and payment.webhook_processed:
            # Already confirmed — idempotent, do nothing
            logger.info(f'Payment {reference} already confirmed, skipping')
            _mark_webhook_log_processed(webhook_log)
            return JsonResponse({'status': 'already confirmed'})

        # TAMPER CHECK: amount in the webhook must match what we sent to Paystack.
        # A mismatch is not failed terminally: the money may actually have been
        # collected, so the row stays PENDING with a review flag.
        if payment.amount is not None and int(payment.amount * 100) != amount_kobo:
            _flag_payment_for_review(payment, event)
            logger.warning(
                f'Amount mismatch for payment {reference}: '
                f'expected {payment.amount} but webhook reports {amount_kobo} kobo'
            )
            _mark_webhook_log_processed(webhook_log)
            return JsonResponse({'status': 'amount mismatch'})

        if _exceeds_invoice_balance(payment):
            _flag_payment_for_review(payment, event)
            logger.warning(
                f'Overpayment for payment {reference}: '
                f'amount {payment.amount} exceeds invoice balance {payment.invoice.balance}'
            )
            _mark_webhook_log_processed(webhook_log)
            return JsonResponse({'status': 'overpayment review'})

        # Amount matches, confirm the existing payment row
        return _apply_paystack_success(payment, data, webhook_log)

    # No existing payment row — webhook-first fallback
    metadata = data.get('metadata', {})
    invoice_id = metadata.get('invoice_id')
    student_id = metadata.get('student_id')

    if not invoice_id and not student_id:
        logger.error(
            f'Webhook charge.success for {reference} without invoice_id or student_id in metadata'
        )
        return JsonResponse({'status': 'missing invoice_id or student_id'}, status=400)

    if not amount_kobo or amount_kobo <= 0:
        logger.error(f'Webhook charge.success for {reference} with invalid amount')
        return JsonResponse({'status': 'invalid amount'}, status=400)

    # Invoice and student lookups are tenant-scoped and must agree with the
    # school resolved above.
    invoice = None
    if invoice_id:
        invoice = Invoice.objects.filter(pk=invoice_id, school=school).first()
        if invoice is None:
            logger.error(f'Invoice {invoice_id} not found for reference {reference}')
            return JsonResponse({'status': 'invoice not found'}, status=404)

    student = None
    if student_id:
        from students.models import Student
        student = Student.objects.filter(pk=student_id, school=school).first()
        if student is None:
            logger.error(f'Student {student_id} not found for reference {reference}')
            return JsonResponse({'status': 'student not found'}, status=404)
    elif invoice is not None:
        student = invoice.student

    if invoice is None and student is None:
        logger.error(
            f'Webhook charge.success for {reference} without student for non-invoice payment'
        )
        return JsonResponse({'status': 'missing student_id'}, status=400)

    kwargs = _payment_kwargs_from_webhook(data, school, invoice, student, reference)
    webhook_amount = Decimal(amount_kobo) / Decimal('100')
    if invoice is not None and webhook_amount > invoice.balance:
        # Money was charged but exceeds the outstanding balance: record it for
        # administrator reconciliation instead of confirming an overpayment.
        kwargs['status'] = Payment.Status.PENDING
        kwargs['requires_review'] = True
        kwargs.pop('confirmed_at', None)
        payment, created = Payment.objects.get_or_create(
            school=school, reference=reference, defaults=kwargs
        )
        if not created:
            return _handle_duplicate_webhook_payment(payment, data, webhook_log)
        _mark_webhook_log_processed(webhook_log)
        logger.warning(
            f'Webhook-first overpayment for reference {reference}: '
            f'amount {webhook_amount} exceeds invoice balance {invoice.balance}'
        )
        return JsonResponse({'status': 'overpayment review'})

    # Create the payment as CONFIRMED (it's already been charged by Paystack).
    # get_or_create keeps simultaneous duplicate callbacks idempotent.
    payment, created = Payment.objects.get_or_create(
        school=school, reference=reference, defaults=kwargs
    )
    if not created:
        return _handle_duplicate_webhook_payment(payment, data, webhook_log)
    issue_receipt(payment)
    _notify_payment(
        payment,
        subject=f'Payment confirmed: ₦{payment.amount:,.2f}',
        message=(
            f'Payment of ₦{payment.amount:,.2f} for {payment.student} '
            f'has been confirmed.'
        ),
        reference=f'payment-confirm:{payment.id}',
    )
    _mark_webhook_log_processed(webhook_log)
    logger.info(f'Payment {reference} created and confirmed via webhook')
    return JsonResponse({'status': 'created'})


def _handle_charge_failure(event_name, event, data, webhook_log):
    """Process a charge failure webhook event (charge.failed, charge.error, ...)."""
    reference = data.get('reference')
    if not reference:
        logger.error(f'Webhook {event_name} without reference')
        return JsonResponse({'status': 'missing reference'}, status=400)

    school = _resolve_event_school(event)
    if school is None:
        logger.error(f'Could not resolve school for webhook event {reference}')
        return JsonResponse({'status': 'school not found'}, status=400)

    payment = (
        Payment.objects.select_for_update()
        .filter(reference=reference, school=school)
        .first()
    )
    if payment and payment.status == Payment.Status.PENDING:
        payment.status = Payment.Status.FAILED
        payment.webhook_processed = True
        payment.webhook_payload = event
        payment.save(update_fields=['status', 'webhook_processed', 'webhook_payload'])
        _notify_payment(
            payment,
            subject=f'Payment failed: ₦{payment.amount:,.2f}',
            message=(
                f'Payment of ₦{payment.amount:,.2f} could not be processed. '
                f'Please try again.'
            ),
            reference=f'payment-fail:{payment.id}',
        )
        if payment:
            # Failure is an exception worth the admin's attention.
            from notifications.utils import notify_admins
            notify_admins(
                school=payment.school,
                subject=f'Payment failed: ₦{payment.amount:,.2f}',
                message=f'{payment.student or "A student"}\'s payment of ₦{payment.amount:,.2f} failed.',
                reference=f'payment-fail:{payment.id}',
                url=reverse('school_admin:student_detail', kwargs={'pk': payment.student_id})
                if payment.student_id else '',
                action_label='View student',
            )
        _mark_webhook_log_processed(webhook_log)
        logger.info(f'Payment {reference} recorded as failed via {event_name}')
        return JsonResponse({'status': 'recorded'})

    return JsonResponse({'status': 'ignored'})


@csrf_exempt
@require_POST
def handle_webhook(request):
    """
    Handle Paystack webhook events.

    Verifies the webhook signature, logs every event, then processes it.
    Handles 'charge.success' (confirmation with tamper check), charge
    failures, and ignores unknown events.

    This endpoint is idempotent: processing the same event twice
    will not create duplicate payments or double-count amounts.
    """
    # Verify signature
    signature = request.META.get('HTTP_X_PAYSTACK_SIGNATURE', '')
    if not signature or not verify_webhook_signature(request.body, signature):
        logger.warning('Invalid webhook signature received')
        return JsonResponse({'status': 'invalid signature'}, status=400)

    try:
        event = json.loads(request.body)
    except json.JSONDecodeError:
        logger.error('Invalid JSON in webhook payload')
        return JsonResponse({'status': 'invalid JSON'}, status=400)

    event_name = event.get('event')
    data = event.get('data') or {}

    with transaction.atomic():
        # Tenant gate: a charge event must resolve to a school before any
        # side effects. Without a tenant we cannot safely act on the event.
        if event_name == 'charge.success' or (
            event_name is not None and event_name.startswith('charge.')
        ):
            if _resolve_event_school(event) is None:
                logger.error(
                    f'Webhook rejected: tenant school could not be resolved '
                    f'for {event_name} reference {data.get("reference")}'
                )
                return JsonResponse({'status': 'school not resolved'}, status=400)

        # Log every event before dispatch (unhandled events are logged too)
        webhook_log = _create_webhook_log(
            event_name, event, request.META.get('REMOTE_ADDR')
        )

        if event_name == 'charge.success':
            return _handle_charge_success(event, data, webhook_log)

        if event_name is not None and event_name.startswith('charge.'):
            return _handle_charge_failure(event_name, event, data, webhook_log)

        logger.info(f'Ignoring unhandled webhook event: {event_name}')
        return JsonResponse({'status': 'ignored'})


def initiate_payment(invoice, parent_email, callback_url, existing_reference=None,
                     amount=None, description=None, student=None):
    """
    Initiate a Paystack transaction.

    If existing_reference is provided, reuses it (deduplication).
    Otherwise creates a new PENDING payment row and generates a new reference.

    Args:
        invoice: The Invoice to be paid (None for payments not tied to an invoice)
        parent_email: Email of the parent making payment
        callback_url: URL to redirect after payment
        existing_reference: Optional reference from a recent PENDING payment
        amount: Optional amount (Decimal) to charge. Defaults to invoice.balance
            (partial payments supported). Required when invoice is None.
        description: Optional free-text description (e.g. 'Books')
        student: Optional Student, required when invoice is None (other payments)

    Returns:
        dict with 'authorization_url' and 'reference', or 'error' key on failure.
    """
    if invoice is None and (amount is None or student is None):
        return {'error': 'Student and amount are required for payments without an invoice.'}

    school = invoice.school if invoice is not None else student.school
    payment = None
    if existing_reference:
        payment = Payment.objects.filter(
            reference=existing_reference, school=school
        ).first()

    # Resolve the payable amount ONCE and reuse it for both the Payment row and
    # the gateway payload. Explicit amounts must not exceed the invoice balance.
    if amount is not None:
        payable_amount = amount
        if payable_amount <= 0:
            return {'error': 'Amount must be greater than 0.'}
        if invoice is not None and payable_amount > invoice.balance:
            return {
                'error': (
                    f'Amount must be at most \u20a6{invoice.balance:,.2f} '
                    f'(the outstanding balance).'
                )
            }
    elif payment is not None:
        payable_amount = payment.amount
        if payable_amount is None or payable_amount <= 0:
            return {'error': 'Amount must be greater than 0.'}
    elif invoice is not None:
        payable_amount = invoice.balance
        if payable_amount <= 0:
            return {'error': 'This invoice has no outstanding balance.'}
    else:
        return {'error': 'Student and amount are required for payments without an invoice.'}

    def _create_pending(reference):
        """Create a new PENDING Paystack payment row for the given reference."""
        return Payment.objects.create(
            school=school,
            invoice=invoice,
            student=student,
            amount=payable_amount,  # computed once above; never re-read later
            method=Payment.Method.PAYSTACK,
            reference=reference,
            status=Payment.Status.PENDING,
            paid_on=timezone.now(),
            initiated_at=timezone.now(),
            recorded_by=None,
            description=description or '',
        )

    if existing_reference:
        reference = existing_reference
        if payment is not None:
            # Refresh amount/description/student on the reused row when provided
            updates = {}
            if amount is not None:
                updates['amount'] = payable_amount
            if description is not None:
                updates['description'] = description
            if student is not None:
                updates['student'] = student
            if updates:
                Payment.objects.filter(pk=payment.pk).update(**updates)

    else:
        reference = f'GH-{invoice.id if invoice is not None else student.pk}-{uuid.uuid4().hex[:8].upper()}'
        # Create PENDING payment row BEFORE calling Paystack
        payment = _create_pending(reference)

    # Paystack requires a valid email on initialize. Users may not have one
    # recorded, so fall back to a username-based address.
    email = (parent_email or '').strip()
    if not email:
        resolved_student = student if student is not None else (
            invoice.student if invoice is not None else None
        )
        user = resolved_student.user if resolved_student is not None else None
        email = f"{user.username if user is not None and user.username else 'parent'}@ghss.edu.ng"

    url = f'{_paystack_base_url()}/transaction/initialize'
    headers = {
        'Authorization': f'Bearer {_usable_paystack_secret_key()}',
        'Content-Type': 'application/json',
    }
    resolved_student = student if student is not None else (
        invoice.student if invoice is not None else None
    )
    metadata = {
        'school_id': str(
            invoice.school_id if invoice is not None else student.school_id
        ),
        'student_id': resolved_student.pk if resolved_student is not None else None,
        'description': description or '',
    }
    if invoice is not None:
        metadata['invoice_id'] = invoice.id
        metadata['custom_fields'] = [
            {
                'display_name': 'Invoice',
                'variable_name': 'invoice',
                'value': str(invoice.id),
            },
        ]

    def _initialize(reference):
        """POST initialize to Paystack using the single resolved payable amount."""
        payload = {
            'email': email,
            'amount': int(payable_amount * 100),  # kobo; same value stored on the row
            'reference': reference,
            'callback_url': callback_url,
            'metadata': metadata,
        }
        resp = http_requests.post(url, json=payload, headers=headers, timeout=15)
        resp.raise_for_status()
        return resp.json()

    def _try_init(reference, payment_row):
        """Initialize Paystack with a reference and persist the result."""
        data = _initialize(reference)
        if data.get('status'):
            if payment_row is not None:
                Payment.objects.filter(pk=payment_row.pk).update(
                    authorization_url=data['data'].get('authorization_url', ''),
                    access_code=data['data'].get('access_code', ''),
                    initiated_at=timezone.now(),
                )
            return {
                'authorization_url': data['data']['authorization_url'],
                'reference': reference,
            }
        return {'error': data.get('message', 'Paystack initialization failed')}

    try:
        return _try_init(reference, payment)
    except Exception as e:
        logger.error(f'Paystack API error: {e}')
        if existing_reference is not None:
            reference = f'GH-{invoice.id if invoice is not None else student.pk}-{uuid.uuid4().hex[:8].upper()}'
            payment = _create_pending(reference)
            try:
                return _try_init(reference, payment)
            except Exception as e2:
                logger.error(f'Paystack API error (new reference): {e2}')
        return {'error': 'Payment gateway error. Please try again.'}

def verify_transaction(reference):
    """
    Verify a Paystack transaction by its reference.

    Args:
        reference: The Paystack transaction reference

    Returns:
        The full Paystack response dict on success, or {'error': ...} on failure.
    """
    url = f'{_paystack_base_url()}/transaction/verify/{reference}'
    headers = {
        'Authorization': f'Bearer {_usable_paystack_secret_key()}',
        'Content-Type': 'application/json',
    }
    try:
        resp = http_requests.get(url, headers=headers, timeout=15)
        data = resp.json()
        if resp.status_code != 200 or not data.get('status'):
            return {'error': data.get('message', 'Verification failed')}
        return data
    except Exception as e:
        logger.error(f'Paystack verification error: {e}')
        return {'error': 'Payment gateway error. Please try again.'}
