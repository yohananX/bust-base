import json
import re
import uuid
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from django.shortcuts import get_object_or_404, render, redirect
from django.http import JsonResponse, HttpResponse, Http404
from django.views.decorators.http import require_POST, require_GET
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.urls import reverse
from django.utils import timezone
from django.core.exceptions import ValidationError
from django.db import transaction
from django.views.generic.base import View

from .checkout import reconcile_checkout, current_term
from .models import Invoice, Payment, PaymentLineItem, InvoiceLineItem, FeePrice
from .pricing import resolve_prices, resolve_price_for_student
from .paystack import initiate_payment as paystack_initiate
from .utils import generate_transfer_reference
from .visibility import (
    is_default_checked,
    is_onboarding_total,
    is_onboarding_total_by_name,
)
from accounts.mixins import RoleRequiredMixin
from accounts.models import Roles
from students.models import Student, StudentGuardianLink, ClassEnrollment
from core.models import Term

# process-local guard so the htmx poll hits Paystack's verify endpoint at most
# once per payment instead of every 2 seconds.
# _verify_attempted_ids = set()  # Removed: now using Payment.verify_attempted field (F-13)


def _check_student_access(user, student, *, default_redirect="parent-pay"):
    """Return a redirect name when access is denied, or None when allowed.

    ADMIN is always allowed. PARENT must have an active guardian link.
    STUDENT must be the student themselves. Any other role is denied.
    """
    if user.role == Roles.ADMIN:
        return None
    if student is None:
        return default_redirect
    if user.role == Roles.STUDENT:
        return None if student.user_id == user.pk else "student-pay"
    if user.role == Roles.PARENT:
        if student.guardian_links.filter(
            school=student.school,
            guardian=user,
        ).exists():
            return None
        return "parent-pay"
    return default_redirect


@login_required
@require_GET
def invoice_detail(request, invoice_id):
    """Return invoice details as JSON. Students see own invoices, parents see linked children's."""
    invoice = get_object_or_404(Invoice, pk=invoice_id, school=request.school)

    # Permission check
    user = request.user
    redirect_name = _check_student_access(user, invoice.student)
    if redirect_name:
        return JsonResponse({"error": "Forbidden"}, status=403)

    line_items = invoice.line_items.all().values("category__name", "amount")
    payments = invoice.payments.all().values(
        "amount", "method", "status", "paid_on", "reference"
    )

    return JsonResponse(
        {
            "id": invoice.id,
            "student": str(invoice.student),
            "term": str(invoice.term),
            "total_amount": str(invoice.total_amount),
            "amount_paid": str(invoice.amount_paid),
            "balance": str(invoice.balance),
            "status": invoice.status,
            "generated_on": invoice.generated_on.isoformat(),
            "line_items": list(line_items),
            "payments": list(payments),
        }
    )


@login_required
@require_POST
def make_payment(request, invoice_id):
    """Initiate a Paystack payment for an invoice."""
    invoice = get_object_or_404(Invoice, pk=invoice_id, school=request.school)

    user = request.user
    redirect_name = _check_student_access(user, invoice.student)
    if redirect_name:
        return JsonResponse({"error": "Forbidden"}, status=403)

    if invoice.balance <= 0:
        return JsonResponse({"error": "Invoice already paid"}, status=400)

    try:
        data = json.loads(request.body or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"error": "Invalid JSON body"}, status=400)
    if not isinstance(data, dict):
        return JsonResponse({"error": "Invalid JSON body"}, status=400)
    parent_email = data.get("email") or user.email
    # Never trust a client-supplied callback URL: pin it to our own return view.
    callback_url = request.build_absolute_uri(
        reverse("fees:payment-return")
    )

    result = paystack_initiate(invoice, parent_email, callback_url)
    return JsonResponse(result)


@login_required
@require_GET
def invoice_status_partial(request, invoice_id):
    """Return an HTML snippet with the current invoice status for htmx polling.

    Used by the parent portal to show live invoice status updates.
    """
    from django.http import HttpResponseForbidden
    from django.shortcuts import render, get_object_or_404
    from .models import Invoice

    invoice = get_object_or_404(Invoice, pk=invoice_id, school=request.school)
    user = request.user

    # Permission check
    redirect_name = _check_student_access(user, invoice.student)
    if redirect_name:
        return HttpResponseForbidden()

    return render(
        request,
        "fees/partials/invoice_status.html",
        {
            "invoice": invoice,
        },
    )


class InitiatePaymentView(RoleRequiredMixin, View):
    """Parent/student clicks 'Pay' — creates PENDING payment and redirects to Paystack.

    Supports flexible payment initiation:
    - By invoice:  GET /fees/pay/<invoice_id>/ (legacy links, no amount = full balance)
                   or POST/GET with invoice_id in the query string / form body.
    - Free-form:   invoice_id absent → student_id required, amount required (> 0).
    Params (query string or form body): invoice_id, student_id, amount, description.
    """

    allowed_roles = [Roles.PARENT, Roles.STUDENT]

    def _params(self, request):
        """Params come from the form body on POST, the query string on GET."""
        return request.POST if request.method == "POST" else request.GET

    def _back_url(self, request):
        """Page to return to on error — the pay page for the caller's portal."""
        return "parent-pay" if request.user.role == Roles.PARENT else "student-pay"

    def get(self, request, invoice_id=None):
        return self._initiate(request, invoice_id)

    def post(self, request, invoice_id=None):
        return self._initiate(request, invoice_id)

    def _initiate(self, request, invoice_id):
        role = request.user.role
        back_url = self._back_url(request)
        params = self._params(request)

        # invoice_id may arrive via the path kwarg, query string or form body
        if invoice_id is None:
            raw_invoice_id = params.get("invoice_id")
            try:
                invoice_id = int(raw_invoice_id) if raw_invoice_id else None
            except (TypeError, ValueError):
                invoice_id = None

        invoice = None
        student = None

        if invoice_id is not None:
            invoice = get_object_or_404(Invoice, pk=invoice_id, school=request.school)

            redirect_name = _check_student_access(
                request.user, invoice.student, default_redirect=back_url
            )
            if redirect_name:
                messages.error(request, "You are not authorized to pay this invoice.")
                return redirect(redirect_name)

            if invoice.balance <= 0:
                messages.info(request, "This invoice is already fully paid.")
                return redirect(back_url)

            student = invoice.student
            amount = invoice.balance  # default: full balance
            if params.get("amount"):
                try:
                    amount = Decimal(str(params["amount"]))
                except (InvalidOperation, TypeError, ValueError):
                    messages.error(request, "Enter a valid payment amount.")
                    return redirect(back_url)
                if amount <= 0:
                    messages.error(
                        request,
                        "Amount must be greater than 0.",
                    )
                    return redirect(back_url)
                if amount > invoice.balance:
                    messages.error(
                        request,
                        f"Amount must be at most \u20a6{invoice.balance:,.2f} (the outstanding balance).",
                    )
                    return redirect(back_url)
        else:
            # Free-form payment — student_id required, amount required (> 0)
            raw_student_id = params.get("student_id")
            if not raw_student_id:
                messages.error(request, "Select a student or an invoice to pay for.")
                return redirect(back_url)
            try:
                student_id = int(raw_student_id)
            except (TypeError, ValueError):
                messages.error(request, "Invalid student selected.")
                return redirect(back_url)

            student = get_object_or_404(Student, pk=student_id, school=request.school)

            redirect_name = _check_student_access(
                request.user, student, default_redirect=back_url
            )
            if redirect_name:
                messages.error(
                    request, "You are not authorized to pay for this student."
                )
                return redirect(redirect_name)

            try:
                amount = Decimal(str(params.get("amount") or "0"))
            except (InvalidOperation, TypeError, ValueError):
                amount = Decimal("0")
            if amount <= 0:
                messages.error(request, "Enter an amount greater than 0.")
                return redirect(back_url)

        description = (params.get("description") or "").strip()

        # Deduplication: reuse a recent PENDING Paystack payment for the same
        # invoice (or same student when invoice-less) from the last 30 minutes
        # — but only when the amount matches.
        cutoff = timezone.now() - timedelta(minutes=30)
        existing_qs = Payment.objects.filter(
            method=Payment.Method.PAYSTACK,
            status=Payment.Status.PENDING,
            paid_on__gte=cutoff,
        )
        if invoice_id is not None:
            existing_qs = existing_qs.filter(invoice=invoice)
        else:
            existing_qs = existing_qs.filter(invoice__isnull=True, student=student)
        existing = existing_qs.first()
        if existing is not None and existing.amount != amount:
            existing = None

        # Paystack appends ?reference=XXX to this URL. The return view resolves
        # the payment and redirects to the shared payment-status page.
        callback_url = request.build_absolute_uri(reverse("fees:payment-return"))
        result = paystack_initiate(
            invoice if invoice_id is not None else None,
            request.user.email,
            callback_url,
            existing_reference=existing.reference if existing else None,
            amount=amount,
            description=description,
            student=None if invoice_id is not None else student,
        )

        if "error" in result:
            messages.error(request, result["error"])
            return redirect(back_url)

        return redirect(result["authorization_url"])


class CheckoutSubmitView(RoleRequiredMixin, View):
    """Handle payment submissions from the parent and student portals.

    The current amount-first form targets one existing invoice. The legacy
    item-list contract remains supported for older callers and split checkouts.
    Bank transfers are recorded as PENDING; Paystack payments are sent to the
    gateway and return through the shared status flow.
    """

    allowed_roles = [Roles.PARENT, Roles.STUDENT]

    def post(self, request):
        back_url = "parent-pay" if request.user.role == Roles.PARENT else "student-pay"

        raw_student_id = request.POST.get("student_id")
        if not raw_student_id:
            messages.error(request, "Select a student or an invoice to pay for.")
            return redirect(back_url)
        try:
            student_id = int(raw_student_id)
        except (TypeError, ValueError):
            messages.error(request, "Invalid student selected.")
            return redirect(back_url)

        student = get_object_or_404(Student, pk=student_id, school=request.school)

        redirect_name = _check_student_access(
            request.user, student, default_redirect=back_url
        )
        if redirect_name:
            messages.error(request, "You are not authorized to pay for this student.")
            return redirect(redirect_name)

        raw_invoice_id = (request.POST.get("invoice_id") or "").strip()
        target_invoice = None
        if raw_invoice_id:
            try:
                invoice_id = int(raw_invoice_id)
            except (TypeError, ValueError):
                messages.error(request, "The selected invoice is invalid.")
                return redirect(back_url)
            target_invoice = get_object_or_404(
                Invoice,
                pk=invoice_id,
                school=request.school,
                student=student,
            )
            term = target_invoice.term
            if target_invoice.balance <= 0:
                messages.info(request, "This invoice has no outstanding balance.")
                return redirect(back_url)
        else:
            term = current_term(request.school)
        if term is None:
            messages.error(request, "No active term yet.")
            return redirect(back_url)

        raw_amount = (request.POST.get("amount") or "").strip()
        if not re.fullmatch(r"\d+(?:\.\d{1,2})?", raw_amount):
            messages.error(
                request,
                "Enter the amount using numbers only, without commas.",
            )
            return redirect(back_url)
        amount = Decimal(raw_amount)
        if amount <= 0:
            messages.error(request, "Enter an amount greater than 0.")
            return redirect(back_url)

        # Keep the older item-list path as a compatibility fallback for callers
        # that still submit configurable or split checkout selections.
        selected_keys = (
            ["outstanding"]
            if target_invoice is not None
            else request.POST.getlist("item")
        )

        try:
            result = reconcile_checkout(student, term, selected_keys, amount)
        except ValidationError as e:
            messages.error(request, str(e))
            return redirect(back_url)

        method = request.POST.get("method", "paystack")
        if method == "bank_transfer":
            proof = request.FILES.get("proof_image")
            if proof is None:
                messages.error(
                    request,
                    "Upload a screenshot of your transfer before submitting.",
                )
                return redirect(back_url)

            from fees.validators import validate_proof_file

            try:
                validate_proof_file(proof)
            except ValidationError as e:
                messages.error(request, str(e))
                return redirect(back_url)

            paid_by_name = request.POST.get("paid_by_name", "").strip()
            paid_by_relation = request.POST.get("paid_by_relation", "").strip()
            idempotency_key_raw = request.POST.get("idempotency_key", "").strip()
            resubmission_of_id = request.POST.get("resubmission_of", "").strip()

            idempotency_key = None
            if idempotency_key_raw:
                from uuid import UUID

                try:
                    idempotency_key = UUID(idempotency_key_raw)
                except (ValueError, TypeError):
                    idempotency_key = None

            resubmission_of = None
            if resubmission_of_id:
                try:
                    resubmission_of = Payment.objects.filter(
                        pk=int(resubmission_of_id), school=student.school
                    ).first()
                except (ValueError, TypeError):
                    resubmission_of = None

            # Idempotency: when the same form is submitted twice (double
            # click, retry after a network glitch) the client sends the same
            # idempotency_key. Reuse the existing PENDING row(s) for matching
            # invoices instead of creating duplicates; rows for other
            # invoices in a split batch are created fresh.
            idempotent_reused = False
            existing_by_invoice = {}
            if idempotency_key:
                existing_rows = Payment.objects.filter(
                    school=student.school,
                    student=student,
                    idempotency_key=idempotency_key,
                    status=Payment.Status.PENDING,
                    method=Payment.Method.BANK_TRANSFER,
                ).select_related("invoice")
                existing_by_invoice = {p.invoice_id: p for p in existing_rows}

            # Phase 4: soft duplicate warning — if any allocation targets an
            # invoice that already has a PENDING bank transfer (regardless of
            # idempotency_key), surface the existing reference and skip
            # creating a duplicate.
            duplicate_warning_payment = None
            if not idempotency_key:
                for alloc in result.allocations:
                    dup = Payment.objects.filter(
                        school=student.school,
                        student=student,
                        invoice=alloc.invoice,
                        status=Payment.Status.PENDING,
                        method=Payment.Method.BANK_TRANSFER,
                    ).first()
                    if dup is not None:
                        duplicate_warning_payment = dup
                        break
            if duplicate_warning_payment is not None:
                messages.warning(
                    request,
                    f"A bank transfer ({duplicate_warning_payment.reference}) of "
                    f"₦{duplicate_warning_payment.amount:,.2f} is already awaiting "
                    f"confirmation for {student}. No new payment was created — "
                    f"submit a new transfer only after it is confirmed or rejected.",
                )
                return redirect(
                    reverse(
                        "fees:transfer-return",
                        kwargs={"payment_id": duplicate_warning_payment.pk},
                    )
                )

            with transaction.atomic():
                payments = []
                for alloc in result.allocations:
                    existing = existing_by_invoice.get(alloc.invoice.pk)
                    if existing is not None:
                        # Same logical payment re-submitted — refresh amount
                        # and proof so the row reflects the latest submit.
                        if (
                            existing.amount != alloc.amount
                            or existing.proof_image != proof
                        ):
                            existing.amount = alloc.amount
                            existing.proof_image = proof
                            existing.paid_by_name = paid_by_name
                            existing.paid_by_relation = paid_by_relation
                            existing.save(
                                update_fields=[
                                    "amount",
                                    "proof_image",
                                    "paid_by_name",
                                    "paid_by_relation",
                                ]
                            )
                        idempotent_reused = True
                        payments.append(existing)
                        continue
                    payment = Payment.objects.create(
                        school=student.school,
                        invoice=alloc.invoice,
                        student=student,
                        amount=alloc.amount,
                        method=Payment.Method.BANK_TRANSFER,
                        reference=generate_transfer_reference(),
                        status=Payment.Status.PENDING,
                        paid_on=timezone.now(),
                        recorded_by=None,
                        description="Fee checkout",
                        proof_image=proof,
                        paid_by_name=paid_by_name,
                        paid_by_relation=paid_by_relation,
                        idempotency_key=idempotency_key,
                        resubmission_of=resubmission_of,
                    )
                    payments.append(payment)
                selected_items = result.selected_items
                self._create_payment_line_items(payments, selected_items)
            from notifications.utils import notify_admins

            notify_admins(
                school=student.school,
                subject=f"Bank transfer of ₦{amount:,.2f} awaiting approval",
                message=(
                    f"{student} submitted a bank transfer of ₦{amount:,.2f} "
                    f"({'split across ' + str(len(result.allocations)) + ' invoices' if result.is_split else 'pending your confirmation'})."
                ),
                reference=f"transfer-pending:{student.pk}:{timezone.now():%Y%m%d%H%M%S}",
                url=reverse("school_admin:pending_transfers"),
                action_label="Review",
            )
            from fees.views import TransferReturnView

            transfer_return_url = reverse(
                "fees:transfer-return", kwargs={"payment_id": payments[0].pk}
            )

            if idempotent_reused:
                messages.warning(
                    request,
                    f"Your previous transfer ({payments[0].reference}) is still pending. "
                    "We've re-submitted the same request to avoid duplicates.",
                )
            elif result.is_split:
                messages.success(
                    request,
                    "2 payments will be recorded — one for this term, "
                    "one for next term. One is awaiting approval.",
                )
            else:
                messages.success(
                    request,
                    f"Transfer {payments[0].reference} submitted — awaiting school confirmation.",
                )
            return redirect(transfer_return_url)

        # Paystack appends ?reference= automatically. Route every Paystack
        # payment through the same status surface used by bank transfers.
        callback_url = request.build_absolute_uri(reverse("fees:payment-return"))

        if result.is_split:
            first_alloc, second_alloc = result.allocations
            with transaction.atomic():
                first_payment = Payment.objects.create(
                    school=student.school,
                    invoice=first_alloc.invoice,
                    student=student,
                    amount=first_alloc.amount,
                    method=Payment.Method.PAYSTACK,
                    reference=f"GH-{first_alloc.invoice.id}-{uuid.uuid4().hex[:8].upper()}",
                    status=Payment.Status.PENDING,
                    paid_on=timezone.now(),
                    recorded_by=None,
                    description="Fee checkout",
                )
                second_payment = Payment.objects.create(
                    school=student.school,
                    invoice=second_alloc.invoice,
                    student=student,
                    amount=second_alloc.amount,
                    method=Payment.Method.PAYSTACK,
                    reference=f"GH-{second_alloc.invoice.id}-{uuid.uuid4().hex[:8].upper()}",
                    status=Payment.Status.PENDING,
                    paid_on=timezone.now(),
                    recorded_by=None,
                    description="Fee checkout",
                )
                selected_items = result.selected_items
                self._create_payment_line_items(
                    [first_payment, second_payment],
                    selected_items,
                )

            # Reuse the first row's reference so Paystack refreshes it with an
            # authorization URL; the second row stays PENDING without one for
            # the sibling-continue flow on the return page.
            result_first = paystack_initiate(
                first_alloc.invoice,
                request.user.email,
                callback_url,
                existing_reference=first_payment.reference,
                amount=first_alloc.amount,
                student=student,
                description="Fee checkout",
            )
            if "error" in result_first:
                messages.error(request, result_first["error"])
                return redirect(back_url)
            return redirect(result_first["authorization_url"])

        # Single invoice — same dedup flow as InitiatePaymentView.
        alloc = result.allocations[0]
        cutoff = timezone.now() - timedelta(minutes=30)
        existing = Payment.objects.filter(
            method=Payment.Method.PAYSTACK,
            status=Payment.Status.PENDING,
            paid_on__gte=cutoff,
            invoice=alloc.invoice,
        ).first()
        if existing is not None and existing.amount != alloc.amount:
            existing = None

        result_init = paystack_initiate(
            alloc.invoice,
            request.user.email,
            callback_url,
            existing_reference=existing.reference if existing else None,
            amount=alloc.amount,
            description="Fee checkout",
            student=None,
        )
        if "error" in result_init:
            messages.error(request, result_init["error"])
            return redirect(back_url)
        payment = Payment.objects.filter(
            reference=result_init["reference"],
            school=student.school,
        ).first()
        if payment is not None:
            selected_items = result.selected_items
            self._create_payment_line_items([payment], selected_items)
        return redirect(result_init["authorization_url"])

    def _create_payment_line_items(self, payments, selected_items):
        """Create PaymentLineItems for the given payments from selected checkout items."""
        by_invoice = {p.invoice_id: p for p in payments if p.invoice_id}
        for item in selected_items:
            invoice = item.get("invoice")
            payment = by_invoice.get(invoice.pk if invoice else None)
            if payment is None:
                continue
            PaymentLineItem.objects.get_or_create(
                payment=payment,
                source_key=item["source_key"],
                defaults={
                    "kind": item["kind"],
                    "label": item["label"],
                    "amount": item["amount"],
                    "category": item.get("category"),
                    "term": item.get("term"),
                    "session": item.get("session"),
                    "invoice": invoice,
                },
            )


class CheckoutContinueView(RoleRequiredMixin, View):
    """Continues a split checkout's sibling payment on the return page.

    The first allocation is initiated at submit time; the second row is
    registered PENDING without an authorization URL and is initiated here when
    the user opts to continue (reusing its reference refreshes the row).
    """

    allowed_roles = [Roles.PARENT, Roles.STUDENT]

    def get(self, request):
        back_url = "parent-pay" if request.user.role == Roles.PARENT else "student-pay"
        raw_payment_id = request.GET.get("payment_id")
        if not raw_payment_id:
            return redirect(back_url)
        try:
            payment_id = int(raw_payment_id)
        except (TypeError, ValueError):
            return redirect(back_url)

        payment = get_object_or_404(Payment, pk=payment_id, school=request.school)

        student = payment.student
        if student is None and payment.invoice is not None:
            student = payment.invoice.student

        redirect_name = _check_student_access(
            request.user, student, default_redirect=back_url
        )
        if redirect_name:
            return redirect(redirect_name)

        if (
            payment.status != Payment.Status.PENDING
            or payment.method != Payment.Method.PAYSTACK
            or payment.authorization_url
        ):
            return redirect(back_url)

        callback_url = request.build_absolute_uri(reverse("fees:payment-return"))
        result = paystack_initiate(
            payment.invoice,
            request.user.email,
            callback_url,
            existing_reference=payment.reference,
            amount=payment.amount,
            student=payment.student,
            description=payment.description,
        )
        if "error" in result:
            messages.error(request, result["error"])
            return redirect(back_url)
        return redirect(result["authorization_url"])


class PaymentReturnView(RoleRequiredMixin, View):
    """Resolve a Paystack callback to the shared payment-status page."""

    allowed_roles = [Roles.PARENT, Roles.STUDENT]

    def get(self, request):
        reference = (request.GET.get("reference") or "").strip()
        if not reference:
            raise Http404

        payment = get_object_or_404(
            Payment.objects.select_related("student", "invoice", "invoice__student"),
            reference=reference,
            school=request.school,
        )
        student = payment.student
        if student is None and payment.invoice is not None:
            student = payment.invoice.student
        redirect_name = _check_student_access(
            request.user,
            student,
            default_redirect=(
                "parent-pay" if request.user.role == Roles.PARENT else "student-pay"
            ),
        )
        if redirect_name:
            messages.error(request, "You are not authorized to view this payment.")
            return redirect(redirect_name)

        return redirect("fees:transfer-return", payment_id=payment.pk)


class PaymentStatusPartialView(RoleRequiredMixin, View):
    """Secure, school-scoped status check for htmx polling."""

    allowed_roles = [Roles.PARENT, Roles.STUDENT]

    def get(self, request):
        reference = request.GET.get("reference")

        if not reference:
            return HttpResponse('<span class="text-gray-500">Invalid request.</span>')

        payment = (
            Payment.objects.filter(
                reference=reference,
                school=request.school,
            )
            .select_related("student", "invoice", "invoice__student")
            .first()
        )

        if not payment:
            return HttpResponse('<span class="text-gray-500">Payment not found.</span>')

        student = payment.student
        if student is None and payment.invoice is not None:
            student = payment.invoice.student
        redirect_name = _check_student_access(
            request.user,
            student,
            default_redirect=(
                "parent-pay" if request.user.role == Roles.PARENT else "student-pay"
            ),
        )
        if redirect_name:
            return redirect(redirect_name)

        invoice = payment.invoice

        # Fallback confirmation: if the webhook hasn't arrived (not yet
        # configured / delayed) verify against Paystack once and confirm when
        # the charge succeeded. Only fires for mature PENDING payments.
        if (
            payment.method == Payment.Method.PAYSTACK
            and payment.status == Payment.Status.PENDING
            and payment.initiated_at is not None
            and timezone.now() - payment.initiated_at >= timedelta(seconds=5)
            and not payment.verify_attempted
        ):
            Payment.objects.filter(
                pk=payment.pk,
                school=payment.school,
            ).update(verify_attempted=True)
            from fees.paystack import verify_transaction, confirm_payment_from_verify

            result = verify_transaction(reference)
            if "error" not in result:
                data = result.get("data") or {}
                if data.get("status") == "success" and data.get("amount"):
                    confirm_payment_from_verify(payment, data)
                    payment.refresh_from_db()

        # Split checkout support: surface the latest sibling PENDING Paystack
        # row so the return page can offer to continue paying it.
        sibling_student = payment.student
        if sibling_student is None and payment.invoice is not None:
            sibling_student = payment.invoice.student
        sibling_pending = None
        if sibling_student is not None:
            sibling_pending = (
                Payment.objects.filter(
                    school=payment.school,
                    student=sibling_student,
                    method=Payment.Method.PAYSTACK,
                    status=Payment.Status.PENDING,
                    authorization_url="",
                )
                .exclude(pk=payment.pk)
                .select_related(
                    "invoice",
                    "invoice__student",
                )
                .first()
            )

        return render(
            request,
            "fees/partials/payment_status.html",
            {
                "payment": payment,
                "invoice": invoice,
                "reference": reference,
                "sibling_pending": sibling_pending,
            },
        )


class VerifyPaymentView(RoleRequiredMixin, View):
    """Server-side verification of a payment against the Paystack API.

    Tamper-reconciles the paid amount (kobo) with the recorded amount before
    confirming, then issues a receipt. Idempotent: already-confirmed payments
    short-circuit to the status partial without double crediting.
    """

    allowed_roles = [Roles.PARENT, Roles.STUDENT]

    def get(self, request):
        reference = request.GET.get("reference")

        if not reference:
            return HttpResponse('<span class="text-gray-500">Invalid request.</span>')

        payment = (
            Payment.objects.filter(
                reference=reference,
                school=request.school,
            )
            .select_related("student", "invoice", "invoice__student")
            .first()
        )
        if not payment:
            return HttpResponse('<span class="text-gray-500">Payment not found.</span>')

        invoice = payment.invoice
        student = payment.student
        if student is None and invoice is not None:
            student = invoice.student

        redirect_name = _check_student_access(
            request.user,
            student,
            default_redirect=(
                "parent-pay" if request.user.role == Roles.PARENT else "student-pay"
            ),
        )
        if redirect_name:
            return redirect(redirect_name)

        # Split checkout support: surface the latest sibling PENDING Paystack
        # row so the return page can offer to continue paying it.
        sibling_pending = None
        if student is not None:
            sibling_pending = (
                Payment.objects.filter(
                    school=payment.school,
                    student=student,
                    method=Payment.Method.PAYSTACK,
                    status=Payment.Status.PENDING,
                    authorization_url="",
                )
                .exclude(pk=payment.pk)
                .select_related(
                    "invoice",
                    "invoice__student",
                )
                .first()
            )

        # Already confirmed (e.g. via webhook) — no double-credit, show current state.
        if payment.status == Payment.Status.CONFIRMED:
            return render(
                request,
                "fees/partials/payment_status.html",
                {
                    "payment": payment,
                    "invoice": invoice,
                    "reference": reference,
                    "receipt": getattr(payment, "receipt", None),
                    "sibling_pending": sibling_pending,
                },
            )

        # PENDING/FAILED — verify against Paystack. Imports deferred: the
        # paystack helpers are provided by a parallel agent.
        from fees.paystack import verify_transaction, confirm_payment_from_verify

        result = verify_transaction(reference)

        if "error" in result:
            # Gateway unreachable — leave status unchanged; user can retry later.
            return render(
                request,
                "fees/partials/payment_status.html",
                {
                    "payment": payment,
                    "invoice": invoice,
                    "reference": reference,
                    "receipt": getattr(payment, "receipt", None),
                    "sibling_pending": sibling_pending,
                },
            )

        data = result.get("data") or {}

        if data.get("status") == "success" and data.get("amount"):
            confirm_payment_from_verify(payment, data)

        # Re-render with fresh state (refreshed in case a webhook landed meanwhile).
        payment.refresh_from_db()
        return render(
            request,
            "fees/partials/payment_status.html",
            {
                "payment": payment,
                "invoice": invoice,
                "reference": reference,
                "receipt": getattr(payment, "receipt", None),
                "sibling_pending": sibling_pending,
            },
        )


def _resolve_receipt_payment(request, payment_id):
    """Resolve a payment for receipt views with role and tenant scoping.

    Null-safe for invoice-less payments: the student is derived from
    payment.student, falling back to payment.invoice.student.

    Returns a (payment, redirect_name) tuple — when redirect_name is not
    None the caller should redirect there instead of serving the receipt.
    """
    payment = get_object_or_404(Payment, pk=payment_id, school=request.school)

    student = payment.student
    if student is None and payment.invoice is not None:
        student = payment.invoice.student

    role = request.user.role
    redirect_name = _check_student_access(
        request.user, student, default_redirect="parent-pay"
    )
    if redirect_name:
        return None, redirect_name

    if payment.status != Payment.Status.CONFIRMED:
        if role == Roles.PARENT:
            return None, "parent-pay"
        if role == Roles.STUDENT:
            return None, "student-pay"
        return None, "school_admin:invoice_list"
        if role == Roles.PARENT:
            return None, "parent-pay"
        if role == Roles.STUDENT:
            return None, "student-pay"
        return None, "school_admin:invoice_list"

    return payment, None


class PaymentReceiptView(RoleRequiredMixin, View):
    """Renders the receipt page for a confirmed payment.

    The receipt is issued lazily and idempotently via fees.paystack.issue_receipt.
    Null-safe for invoice-less payments: invoice and term are None, student
    comes from the payment itself.
    """

    allowed_roles = [Roles.PARENT, Roles.STUDENT, Roles.ADMIN]

    def get(self, request, payment_id):
        payment, redirect_name = _resolve_receipt_payment(request, payment_id)
        if payment is None:
            return redirect(redirect_name)

        from fees.paystack import issue_receipt

        receipt = issue_receipt(payment)

        student = payment.student
        if student is None and payment.invoice is not None:
            student = payment.invoice.student
        term = payment.invoice.term if payment.invoice is not None else None

        lesson_enrollment = payment.lesson_enrollment
        if student is None and lesson_enrollment is not None:
            student = lesson_enrollment.student

        display_student_name = "—"
        display_class = "—"
        if student and student.user:
            display_student_name = student.user.get_full_name() or student.user.username
        if lesson_enrollment:
            if lesson_enrollment.external_name:
                display_student_name = lesson_enrollment.external_name
            if lesson_enrollment.current_class_text:
                display_class = lesson_enrollment.current_class_text
            elif lesson_enrollment.lesson_class:
                display_class = lesson_enrollment.lesson_class.name
        elif student:
            enrollment = (
                student.enrollments.filter(is_current=True)
                .select_related("school_class")
                .first()
            )
            if enrollment and enrollment.school_class:
                display_class = enrollment.school_class.name

        invoice = payment.invoice
        receipt_line_items = []
        if invoice is not None:
            receipt_line_items = invoice.line_items.all().select_related("category")

        return render(
            request,
            "fees/receipt_view.html",
            {
                "payment": payment,
                "invoice": invoice,
                "receipt": receipt,
                "student": student,
                "term": term,
                "school": request.school,
                "lesson_enrollment": lesson_enrollment,
                "display_student_name": display_student_name,
                "display_class": display_class,
                "receipt_line_items": receipt_line_items,
                "payment_line_items": payment.line_items.all(),
            },
        )


class PaymentTimeoutHelpView(RoleRequiredMixin, View):
    """Shows a help message after payment processing takes too long."""

    allowed_roles = [Roles.PARENT, Roles.STUDENT]

    def get(self, request):
        return HttpResponse(
            '<p class="text-amber-600 text-sm mt-4">Still processing? '
            "If this persists, contact the school office.</p>"
        )


@login_required
@require_GET
def student_line_items_api(request, student_id):
    """Return payable fees for a student based on selected scope.

    Query params:
    - scope: 'total' | 'invoice:<id>' | 'none' | '' (defaults to class total)

    For HTMX requests (HX-Request header set), returns rendered HTML partial.
    For regular requests, returns JSON.

    Items include:
    - For 'invoice:<id>': line items on that specific invoice with balance
    - For 'total' or empty: all compulsory fees for the student's current class+term
      (from FeePrice resolution), plus any unpaid invoice line items
    - For 'none': empty list (free-form payment)

    Each item has: id, category_id, category_name, amount, term_id, term_name,
    billing_cycle, is_one_time, is_paid, source ('invoice' or 'price')
    """
    student = get_object_or_404(Student, pk=student_id, school=request.school)

    user = request.user
    if user.role == "STUDENT":
        if student.user != user:
            return JsonResponse({"error": "Forbidden"}, status=403)
    elif user.role == "PARENT":
        if not student.guardian_links.filter(guardian=user).exists():
            return JsonResponse({"error": "Forbidden"}, status=403)
    elif user.role != "ADMIN":
        return JsonResponse({"error": "Forbidden"}, status=403)

    scope = request.GET.get("scope", "")
    is_htmx = request.headers.get("HX-Request") == "true"

    enrollment = (
        ClassEnrollment.objects.filter(student=student, is_current=True)
        .select_related("school_class", "session")
        .first()
    )
    class_name = enrollment.school_class.name if enrollment else None
    current_term = Term.objects.filter(school=student.school, is_current=True).first()

    if scope == "none":
        payload = {
            "student_name": str(student),
            "class_name": class_name,
            "items": [],
            "selectable_total": "0.00",
            "scope": scope,
            "mode": "freeform",
        }
        if is_htmx:
            return render(
                request, "fees/partials/student_line_items_breakdown.html", payload
            )
        return JsonResponse(payload)

    if scope.startswith("invoice:"):
        try:
            invoice_id = int(scope.split(":", 1)[1])
        except (ValueError, TypeError):
            return JsonResponse({"error": "Invalid invoice id"}, status=400)

        invoice = get_object_or_404(
            Invoice, pk=invoice_id, school=student.school, student=student
        )
        line_items = (
            InvoiceLineItem.objects.filter(
                invoice=invoice,
            )
            .select_related("category", "invoice__term")
            .order_by("category__name")
        )

        paid_one_time_ids = set(
            InvoiceLineItem.objects.filter(
                invoice__student=student,
                billing_cycle="ONE_TIME",
            )
            .values_list("category_id", flat=True)
            .distinct()
        )

        items = []
        selectable_total = Decimal("0.00")
        for li in line_items:
            is_one_time = li.billing_cycle == "ONE_TIME"
            already_paid = li.category_id in paid_one_time_ids and is_one_time
            items.append(
                {
                    "id": f"invoice:{li.pk}",
                    "category_id": li.category_id,
                    "category_name": li.category.name,
                    "display_name": li.display_name,
                    "amount": str(li.amount),
                    "term_id": li.invoice.term_id,
                    "term_name": li.invoice.term.name,
                    "billing_cycle": li.billing_cycle,
                    "is_one_time": is_one_time,
                    "is_paid": already_paid,
                    "disabled": already_paid,
                    "disabled_reason": "Already paid (one-time fee)"
                    if already_paid
                    else None,
                    "source": "invoice",
                    "invoice_id": li.invoice_id,
                }
            )
            if not already_paid:
                selectable_total += li.amount

        payload = {
            "student_name": str(student),
            "class_name": class_name,
            "items": items,
            "selectable_total": str(selectable_total),
            "scope": scope,
            "mode": "invoice",
            "invoice_id": invoice_id,
            "invoice_term": invoice.term.name,
        }
        if is_htmx:
            return render(
                request, "fees/partials/student_line_items_breakdown.html", payload
            )
        return JsonResponse(payload)

    from students.models import SchoolClass

    if not enrollment or not current_term:
        payload = {
            "student_name": str(student),
            "class_name": class_name,
            "items": [],
            "selectable_total": "0.00",
            "scope": scope or "total",
            "mode": "class",
            "error": "Student has no current enrollment or no current term.",
        }
        if is_htmx:
            return render(
                request, "fees/partials/student_line_items_breakdown.html", payload
            )
        return JsonResponse(payload)

    school_class = enrollment.school_class
    term = current_term
    session = term.session

    from fees.utils import resolve_student_type

    computed_student_type = resolve_student_type(student, session, term)

    override_type = request.GET.get("student_type", "").upper()
    if override_type in ("NEW", "RETURNING"):
        student_type = override_type
    else:
        student_type = computed_student_type

    resolver_student_type = student_type

    prices = resolve_prices(
        school=student.school,
        school_class=school_class,
        term=term,
        student_type=resolver_student_type,
        student=student,
        session=session,
    )

    paid_one_time_ids = set(
        InvoiceLineItem.objects.filter(
            invoice__student=student,
            billing_cycle="ONE_TIME",
        )
        .values_list("category_id", flat=True)
        .distinct()
    )

    items = []
    selectable_total = Decimal("0.00")
    seen_category_ids = set()
    onboarding_item_ids = []

    for price in prices:
        cat = price.category
        is_one_time = cat.billing_cycle == "ONE_TIME"
        already_paid = cat.id in paid_one_time_ids and is_one_time

        try:
            amount = (
                resolve_price_for_student(
                    school=student.school,
                    student=student,
                    school_class=school_class,
                    category=cat,
                    term=term,
                    student_type=student_type,
                )
                or price.amount
            )
        except (InvoiceLineItem.DoesNotExist, ValueError, InvalidOperation):
            amount = price.amount

        default_checked = is_default_checked(cat, student_type, already_paid)

        item_id = f"price:{price.pk}"
        items.append(
            {
                "id": item_id,
                "category_id": cat.id,
                "category_name": cat.name,
                "display_name": price.display_name,
                "amount": str(amount),
                "term_id": term.id,
                "term_name": term.name,
                "billing_cycle": cat.billing_cycle,
                "is_one_time": is_one_time,
                "is_paid": already_paid,
                "disabled": already_paid,
                "disabled_reason": "Already paid (one-time fee)"
                if already_paid
                else None,
                "source": "price",
                "price_id": price.pk,
                "default_checked": default_checked,
            }
        )
        seen_category_ids.add(cat.id)
        if default_checked and not already_paid:
            selectable_total += amount
        if is_onboarding_total(cat) and not already_paid:
            onboarding_item_ids.append(item_id)

    unpaid_invoice_items = (
        InvoiceLineItem.objects.filter(
            invoice__school=student.school,
            invoice__student=student,
            invoice__term=term,
            billing_cycle="PER_TERM",
        )
        .exclude(category_id__in=seen_category_ids)
        .select_related("category", "invoice__term")
        .order_by("category__name")
    )

    for li in unpaid_invoice_items:
        items.append(
            {
                "id": f"invoice:{li.pk}",
                "category_id": li.category_id,
                "category_name": li.category.name,
                "display_name": li.display_name,
                "amount": str(li.amount),
                "term_id": li.invoice.term_id,
                "term_name": li.invoice.term.name,
                "billing_cycle": li.billing_cycle,
                "is_one_time": False,
                "is_paid": False,
                "disabled": False,
                "disabled_reason": None,
                "source": "invoice",
                "invoice_id": li.invoice_id,
                "default_checked": False,
            }
        )
        selectable_total += li.amount

    total_pseudo = None
    if student_type == "NEW" and onboarding_item_ids:
        onboarding_sum = Decimal("0.00")
        for it in items:
            if it["id"] in onboarding_item_ids:
                onboarding_sum += Decimal(str(it["amount"]))
        if onboarding_sum > 0:
            total_pseudo = {
                "id": "total:full_package",
                "label": f"Total — Full Package (NGN {onboarding_sum:,.2f})",
                "amount": str(onboarding_sum),
                "child_ids": [
                    it["id"]
                    for it in items
                    if is_onboarding_total_by_name(it["category_name"])
                    and not it.get("disabled")
                ],
            }

    payload = {
        "student_name": str(student),
        "class_name": class_name,
        "items": items,
        "selectable_total": str(selectable_total),
        "scope": scope or "total",
        "mode": "class",
        "term_id": term.id,
        "term_name": term.name,
        "school_class_id": school_class.id,
        "school_class_name": school_class.name,
        "student_type": student_type,
        "computed_student_type": computed_student_type,
        "total_pseudo": total_pseudo,
    }
    if is_htmx:
        return render(
            request, "fees/partials/student_line_items_breakdown.html", payload
        )
    return JsonResponse(payload)


class TransferReturnView(RoleRequiredMixin, View):
    """Post-transfer confirmation screen — shown after a bank transfer is submitted.

    Displays the pending transfer details, proof thumbnail, and a clear
    'do not pay again' message. Provides quick links to the invoice,
    paying another fee, or viewing all invoices.
    """

    allowed_roles = [Roles.PARENT, Roles.STUDENT]
    template_name = "fees/transfer_return.html"

    def get(self, request, payment_id):
        payment = get_object_or_404(
            Payment.objects.select_related("student", "invoice", "invoice__student"),
            pk=payment_id,
            school=request.school,
        )
        student = payment.student
        if student is None and payment.invoice is not None:
            student = payment.invoice.student
        redirect_name = _check_student_access(
            request.user, student, default_redirect="parent-pay"
        )
        if redirect_name:
            messages.error(request, "You are not authorized to view this payment.")
            return redirect(redirect_name)

        sibling_pending = None
        if student is not None:
            sibling_pending = (
                Payment.objects.filter(
                    school=request.school,
                    student=student,
                    method=Payment.Method.PAYSTACK,
                    status=Payment.Status.PENDING,
                    authorization_url="",
                )
                .exclude(pk=payment.pk)
                .select_related("invoice", "invoice__student")
                .first()
            )

        return render(
            request,
            self.template_name,
            {
                "payment": payment,
                "invoice": payment.invoice,
                "reference": payment.reference,
                "sibling_pending": sibling_pending,
            },
        )
