import hashlib

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.views import LoginView
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.shortcuts import redirect, render
from django.views.generic.base import RedirectView, View


def _login_failure_keys(request, username):
    """Cache keys tracking failed logins per account/IP and per client IP.

    Tracking the account with the client IP avoids a global per-username
    lockout that could be abused to deny service to a known user, while the
    per-IP counter still throttles password spraying across many usernames.
    """
    username_digest = hashlib.sha256(
        username.strip().lower().encode('utf-8')
    ).hexdigest()[:32]
    ip = request.META.get('REMOTE_ADDR', 'unknown')
    ip_digest = hashlib.sha256(ip.encode('utf-8')).hexdigest()[:16]
    return (
        f'login-fail:user-ip:{username_digest}:{ip_digest}',
        f'login-fail:ip:{ip_digest}',
    )


def _is_login_locked(keys):
    account_limit = getattr(settings, 'LOGIN_FAILURE_LIMIT', 5)
    ip_limit = getattr(settings, 'LOGIN_IP_FAILURE_LIMIT', 20)
    return (
        (cache.get(keys[0]) or 0) >= account_limit
        or (cache.get(keys[1]) or 0) >= ip_limit
    )


def _record_login_failure(keys):
    timeout = getattr(settings, 'LOGIN_LOCKOUT_SECONDS', 300)
    for key in keys:
        cache.add(key, 0, timeout)
        try:
            cache.incr(key)
        except ValueError:
            cache.set(key, 1, timeout)


def _clear_login_failures(keys):
    # Clear only the account/IP counter; the per-IP counter decays on its own
    # so a successful login cannot be used to reset a spray counter.
    cache.delete(keys[0])


class ThrottledLoginView(LoginView):
    """Login view that locks out a username/client after repeated failures."""

    def post(self, request, *args, **kwargs):
        username = request.POST.get('username', '')
        keys = _login_failure_keys(request, username)
        if _is_login_locked(keys):
            # Use an unbound form so a locked request never runs auth.
            form = self.get_form_class()()
            return self.render_to_response(
                self.get_context_data(form=form, rate_limited=True),
                status=429,
            )
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        username = self.request.POST.get('username', '')
        _clear_login_failures(_login_failure_keys(self.request, username))
        response = super().form_valid(form)
        user = self.request.user
        if (
            user.is_authenticated
            and getattr(user, 'role', None) in ('ADMIN', 'TEACHER')
        ):
            self.request.session.set_expiry(
                getattr(settings, 'STAFF_SESSION_COOKIE_AGE', 12 * 60 * 60)
            )
        return response

    def form_invalid(self, form):
        username = self.request.POST.get('username', '')
        _record_login_failure(_login_failure_keys(self.request, username))
        return super().form_invalid(form)


class PostLoginRedirectView(LoginRequiredMixin, RedirectView):
    """Redirect authenticated users to their role-specific dashboard."""
    
    def get_redirect_url(self, *args, **kwargs):
        role = self.request.user.role
        mapping = {
            'ADMIN': '/admin/',
            'TEACHER': '/teacher/',
            'STUDENT': '/student/',
            'PARENT': '/parent/',
        }
        return mapping.get(role, '/admin/')


class ForcedPasswordChangeView(LoginRequiredMixin, View):
    """First-login password change for accounts with generated passwords.

    Middleware funnels users with ``must_change_password`` here regardless
    of role. Successful change clears the flag; the user then lands on their
    role dashboard via the post-login redirect.
    """

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and not request.user.must_change_password:
            return redirect('post_login_redirect')
        return super().dispatch(request, *args, **kwargs)

    def get(self, request):
        return render(request, 'accounts/forced_password_change.html')

    def post(self, request):
        current_password = request.POST.get('current_password', '').strip()
        new_password = request.POST.get('new_password', '').strip()
        confirm_password = request.POST.get('confirm_password', '').strip()

        if not current_password:
            messages.error(request, 'Enter your current (temporary) password.')
            return redirect('forced_password_change')

        if not request.user.check_password(current_password):
            messages.error(request, 'Current password is incorrect.')
            return redirect('forced_password_change')

        if not new_password:
            messages.error(request, 'Enter a new password.')
            return redirect('forced_password_change')

        if new_password != confirm_password:
            messages.error(request, 'New passwords do not match.')
            return redirect('forced_password_change')

        if new_password == current_password:
            messages.error(request, 'New password must be different from the current one.')
            return redirect('forced_password_change')

        try:
            validate_password(new_password, request.user)
        except ValidationError as exc:
            for message in exc.messages:
                messages.error(request, message)
            return redirect('forced_password_change')

        request.user.set_password(new_password)
        request.user.must_change_password = False
        request.user.save(update_fields=['password', 'must_change_password'])
        update_session_auth_hash(request, request.user)
        messages.success(request, 'Password updated. Welcome aboard!')
        return redirect('post_login_redirect')