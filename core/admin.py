from django.contrib import admin, messages
from django.utils.translation import gettext_lazy as _

from .models import School, AcademicSession, Term


# Restrict Django admin to superusers only.
# School admins are already redirected to /school-admin/ by SchoolMiddleware.
# This blocks any other non-superuser staff (e.g. teachers accidentally granted is_staff).
def _superuser_only_has_permission(request):
    return (
        request.user.is_authenticated
        and request.user.is_active
        and request.user.is_superuser
    )


admin.site.has_permission = _superuser_only_has_permission


@admin.register(School)
class SchoolAdmin(admin.ModelAdmin):
    list_display = ["name", "short_code", "exam_max_score", "is_active", "created_at"]
    list_filter = ["is_active"]
    search_fields = ["name", "short_code"]
    prepopulated_fields = {"short_code": ("name",)}
    fieldsets = (
        (
            None,
            {
                "fields": (
                    "name",
                    "short_code",
                    "address",
                    "phone",
                    "email",
                    "logo",
                    "principal_name",
                    "is_active",
                ),
            },
        ),
        (
            _("Score scheme"),
            {
                "fields": ("test_max_scores", "exam_max_score"),
                "description": _(
                    "Per-component maximum marks used by teachers, "
                    "validation, and moderation. Defaults: 10 per test, 70 exam."
                ),
            },
        ),
        (
            _("Bank details"),
            {
                "fields": ("bank_name", "account_name", "account_number"),
            },
        ),
    )


@admin.register(AcademicSession)
class AcademicSessionAdmin(admin.ModelAdmin):
    list_display = ["name", "school", "start_date", "end_date", "is_current"]
    list_filter = ["is_current", "school"]
    search_fields = ["name", "school__name"]


@admin.register(Term)
class TermAdmin(admin.ModelAdmin):
    list_display = [
        "name",
        "session",
        "school",
        "start_date",
        "end_date",
        "is_current",
        "results_published",
    ]
    list_filter = ["is_current", "results_published", "school"]
    search_fields = ["name", "session__name"]
    actions = ["publish_results", "unpublish_results"]

    @admin.action(description=_("Publish results for selected terms"))
    def publish_results(self, request, queryset):
        """Set results_published=True for selected terms."""
        from academics.services import publish_results

        count = 0
        for term in queryset:
            updated, message = publish_results(
                term, school=term.session.school, request_user=request.user
            )
            if updated:
                count += 1
        self.message_user(
            request,
            _("Results published for %(count)d term(s).") % {"count": count},
            level=messages.SUCCESS,
        )

    @admin.action(description=_("Unpublish results for selected terms"))
    def unpublish_results(self, request, queryset):
        """Unpublish selected terms through the shared service."""
        from academics.services import unpublish_results

        count = 0
        for term in queryset:
            updated, message = unpublish_results(
                term, school=term.session.school, request_user=request.user
            )
            if updated:
                count += 1
        self.message_user(
            request,
            _("Results unpublished for %(count)d term(s).") % {"count": count},
            level=messages.SUCCESS,
        )
