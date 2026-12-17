from django.core.exceptions import PermissionDenied
from django.contrib.auth.mixins import LoginRequiredMixin


class RoleRequiredMixin(LoginRequiredMixin):
    """Mixin that restricts access to users with specific roles.

    Usage:
        class MyView(RoleRequiredMixin, View):
            allowed_roles = [Roles.ADMIN, Roles.TEACHER]
    """
    allowed_roles = []

    def dispatch(self, request, *args, **kwargs):
        user = request.user
        if not user.is_authenticated:
            return self.handle_no_permission()
        if not getattr(user, 'is_active', False):
            raise PermissionDenied("This account is inactive.")
        if not getattr(user, 'is_superuser', False) and not user.school_id:
            raise PermissionDenied("This account is not attached to a school.")
        if user.role not in self.allowed_roles:
            raise PermissionDenied("You do not have permission to access this page.")
        return super().dispatch(request, *args, **kwargs)
