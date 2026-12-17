"""Credential slip views for school admin portal.

Printable onboarding cards (username + one-time password) for newly
created or batch-reset users. Raw passwords are rendered once in the
response to the action that generated them and are never persisted to
the session store, database, files, or logs.
"""
from django.contrib import messages
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.views.generic.base import View

from accounts.mixins import RoleRequiredMixin
from accounts.models import Roles, User
from accounts.utils import generate_password

SLIP_TEMPLATE = 'school_admin/credential_batch_print.html'


class CredentialSlipView(RoleRequiredMixin, View):
    """Show the printable credential slip for a single user.

    Slips are single-use and only ever rendered in the response that
    generated them, so a later GET has nothing left to display.
    """

    allowed_roles = [Roles.ADMIN]

    def get(self, request, pk):
        get_object_or_404(User, school=request.school, pk=pk)
        return render(request, SLIP_TEMPLATE, {'slips': []})


class CredentialBatchView(RoleRequiredMixin, View):
    """Choose a group (staff or students) and reset all their passwords."""

    allowed_roles = [Roles.ADMIN]

    def get(self, request):
        school = request.school
        context = {
            'staff_count': User.objects.filter(school=school, role=Roles.TEACHER).count(),
            'student_count': User.objects.filter(school=school, role=Roles.STUDENT).count(),
        }
        return render(request, 'school_admin/credential_batch.html', context)

    def post(self, request):
        school = request.school
        group = request.POST.get('group', '')
        if group == 'staff':
            users = list(User.objects.filter(school=school, role=Roles.TEACHER))
            label = 'staff'
        elif group == 'students':
            users = list(User.objects.filter(school=school, role=Roles.STUDENT))
            label = 'students'
        else:
            messages.error(request, 'Please choose a group (Staff or Students).')
            return redirect('school_admin:credential_batch')

        if not users:
            messages.warning(request, f'No {label} found in this school.')
            return redirect('school_admin:credential_batch')

        # Bulk password generation: hash with the cheap MD5 hasher and
        # write one UPDATE. PBKDF2 is deliberately slow (~0.3s per hash),
        # so hashing 400 students with it takes minutes. Django rehashes to
        # PBKDF2 automatically on the user's next successful login, so this
        # is safe for one-time onboarding slips.
        with transaction.atomic():
            pairs = []
            for user in users:
                raw_password = generate_password()
                user.set_password(raw_password)
                user.must_change_password = True
                pairs.append((user, raw_password))
            User.objects.bulk_update(users, ['password', 'must_change_password'])

        slips = [
            {'user': user, 'password': raw_password}
            for user, raw_password in pairs
        ]
        messages.success(request, f'Generated new passwords for {len(users)} {label}.')
        return render(request, SLIP_TEMPLATE, {'slips': slips})


class CredentialBatchPrintView(RoleRequiredMixin, View):
    """Print page: slips are rendered once and never left in the session."""

    allowed_roles = [Roles.ADMIN]

    def get(self, request):
        return render(request, SLIP_TEMPLATE, {'slips': []})


class CredentialSingleResetView(RoleRequiredMixin, View):
    """Reset one user's password and show their printable slip."""

    allowed_roles = [Roles.ADMIN]

    def post(self, request, pk):
        user = get_object_or_404(
            User,
            school=request.school,
            pk=pk,
            role__in=[Roles.TEACHER, Roles.STUDENT, Roles.PARENT],
        )
        raw_password = generate_password()
        user.set_password(raw_password)
        user.must_change_password = True
        user.save(update_fields=['password', 'must_change_password'])
        name = user.get_full_name() or user.username
        messages.success(request, f'Password has been changed for {name}.')
        slips = [{'user': user, 'password': raw_password}]
        return render(request, SLIP_TEMPLATE, {'slips': slips})


class CredentialMemberConfirmView(RoleRequiredMixin, View):
    """Confirm page reached from the member autocomplete before resetting."""

    allowed_roles = [Roles.ADMIN]

    def get(self, request, pk):
        user = get_object_or_404(
            User,
            school=request.school,
            pk=pk,
            role__in=[Roles.TEACHER, Roles.STUDENT, Roles.PARENT],
        )
        return render(request, 'school_admin/credential_member_confirm.html', {'member': user})
