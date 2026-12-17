from django import forms
from django.contrib import admin, messages
from django.contrib.auth import get_user_model
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.utils.translation import gettext_lazy as _

from .models import (
    ClassSubject,
    GradeScale,
    Score,
    Subject,
    TeacherAssignment,
    TermResult,
)


# ---------------------------------------------------------------------------
# Subject Admin
# ---------------------------------------------------------------------------


@admin.register(ClassSubject)
class ClassSubjectAdmin(admin.ModelAdmin):
    list_display = ["subject", "class_offering", "pass_mark", "school"]
    list_filter = [
        "school",
        "class_offering__academic_session",
        "class_offering__school_class",
        "subject",
    ]
    search_fields = [
        "subject__name",
        "subject__code",
        "class_offering__school_class__name",
        "class_offering__academic_session__name",
    ]
    autocomplete_fields = ["class_offering", "subject"]
    list_select_related = [
        "school",
        "subject",
        "class_offering__school_class",
        "class_offering__academic_session",
    ]
    list_editable = ["pass_mark"]


@admin.register(Subject)
class SubjectAdmin(admin.ModelAdmin):
    list_display = ["name", "code", "school"]
    list_filter = ["school"]
    search_fields = ["name", "code"]
    raw_id_fields = ["class_offerings"]


# ---------------------------------------------------------------------------
# TeacherAssignment Admin
# ---------------------------------------------------------------------------


@admin.register(TeacherAssignment)
class TeacherAssignmentAdmin(admin.ModelAdmin):
    list_display = ["teacher", "subject", "school_class", "session", "school"]
    list_filter = [
        "class_subject__class_offering__academic_session",
        "class_subject__subject",
        "class_subject__class_offering__school_class",
        "school",
    ]
    search_fields = [
        "teacher__username",
        "teacher__first_name",
        "teacher__last_name",
        "class_subject__subject__name",
    ]
    autocomplete_fields = ["teacher", "class_subject"]
    list_select_related = [
        "school",
        "teacher",
        "class_subject__subject",
        "class_subject__class_offering__school_class",
        "class_subject__class_offering__academic_session",
    ]


# ---------------------------------------------------------------------------
# Score Admin
# ---------------------------------------------------------------------------


@admin.register(Score)
class ScoreAdmin(admin.ModelAdmin):
    list_display = [
        "student",
        "subject",
        "term",
        "test_1",
        "test_2",
        "test_3",
        "exam_score",
        "total_score",
        "passed",
        "position",
        "school",
    ]
    list_filter = [
        "term",
        "class_subject__subject",
        "class_subject__class_offering__school_class",
        "school",
    ]
    search_fields = [
        "student__user__username",
        "student__user__first_name",
        "student__user__last_name",
        "student__admission_number",
    ]
    readonly_fields = ["position", "entered_by", "updated_at"]
    actions = ["compute_positions", "publish_results"]

    # ------------------------------------------------------------------
    # Display helpers
    # ------------------------------------------------------------------

    @admin.display(description=_("total score"))
    def total_score(self, obj):
        """Return the computed total (tests + exam)."""
        return obj.total_score

    @admin.display(description=_("passed"))
    def passed(self, obj):
        """Colored pass/fail indicator."""
        if obj.passed is None:
            return "\u2014"
        return "\u2705" if obj.passed else "\u274c"

    # ------------------------------------------------------------------
    # Compute positions action
    # ------------------------------------------------------------------

    def compute_positions(self, request, queryset):
        """Compute Olympic/dense ranking for selected scores."""
        from .ranking import compute_positions

        updated = 0
        processed = set()
        for score in queryset.select_related(
            "student",
            "class_subject__subject",
            "class_subject__class_offering",
            "term",
        ):
            key = (score.class_subject_id, score.term_id)
            if key in processed:
                continue
            processed.add(key)
            updated += compute_positions(score.class_subject, score.term)

        self.message_user(
            request,
            _("Positions computed for %(count)d score(s).") % {"count": updated},
        )

    compute_positions.short_description = _(
        "Compute ranking positions for selected scores"
    )

    # ------------------------------------------------------------------
    # Publish results action (intermediate page)
    # ------------------------------------------------------------------

    @admin.action(description=_("Publish results for selected scores"))
    def publish_results(self, request, queryset):
        """Publish results for terms linked to selected scores.

        Shows an intermediate page listing the unique terms the selected
        scores belong to. On confirmation, sets results_published=True
        on the chosen term.
        """
        from django.contrib.admin import helpers
        from core.models import Term
        from academics.services import publish_results

        if "apply" in request.POST:
            term_id = request.POST.get("term")
            if not term_id:
                self.message_user(
                    request,
                    _("Please select a term."),
                    level=messages.ERROR,
                )
                return HttpResponseRedirect(request.get_full_path())

            try:
                term = Term.objects.get(pk=term_id)
            except Term.DoesNotExist:
                self.message_user(
                    request,
                    _("Selected term not found."),
                    level=messages.ERROR,
                )
                return HttpResponseRedirect(request.get_full_path())

            # Use shared publishing service
            updated, msg = publish_results(
                term, school=term.session.school, request_user=request.user
            )
            if updated:
                self.message_user(
                    request,
                    _('Results published for term "%(term)s".') % {"term": term},
                    level=messages.SUCCESS,
                )
            else:
                self.message_user(request, msg, level=messages.INFO)
            return HttpResponseRedirect(request.get_full_path())

        # Intermediate page: show terms that the selected scores belong to
        term_ids = queryset.values_list("term", flat=True).distinct()
        terms = Term.objects.filter(pk__in=term_ids)

        if not terms:
            self.message_user(
                request,
                _("No terms found for the selected scores."),
                level=messages.WARNING,
            )
            return HttpResponseRedirect(request.get_full_path())

        context = {
            "title": _("Publish results for term"),
            "queryset": queryset,
            "terms": terms,
            "action_checkbox_name": helpers.ACTION_CHECKBOX_NAME,
            "opts": self.model._meta,
            "media": self.media,
        }
        return render(request, "admin/academics/publish_results.html", context)


# ---------------------------------------------------------------------------
# GradeScale Admin
# ---------------------------------------------------------------------------


class GradeScaleForm(forms.ModelForm):
    class Meta:
        model = GradeScale
        fields = "__all__"

    def clean(self):
        cleaned = super().clean()
        school = cleaned.get("school")
        if school is not None and not self.errors:
            bands = list(
                GradeScale.objects.filter(school=school).exclude(pk=self.instance.pk)
            )
            if (
                cleaned.get("min_score") is not None
                and cleaned.get("max_score") is not None
            ):
                bands.append(
                    GradeScale(
                        school=school,
                        min_score=cleaned["min_score"],
                        max_score=cleaned["max_score"],
                    )
                )
            bands.sort(key=lambda band: band.min_score)
            max_score = getattr(school, "total_score_max", lambda: 100)()
            expected_min = 0
            for band in bands:
                if band.min_score > expected_min:
                    raise forms.ValidationError(
                        "Grade bands have a gap: missing coverage from %d to %d."
                        % (expected_min, band.min_score - 1)
                    )
                expected_min = band.max_score + 1
            if expected_min <= max_score:
                raise forms.ValidationError(
                    "Grade bands do not cover the full range up to %d. Missing from %d."
                    % (max_score, expected_min)
                )
        return cleaned


@admin.register(GradeScale)
class GradeScaleAdmin(admin.ModelAdmin):
    form = GradeScaleForm
    list_display = ["label", "min_score", "max_score", "remark", "school"]
    list_filter = ["school"]


# ---------------------------------------------------------------------------
# TermResult Admin
# ---------------------------------------------------------------------------


@admin.register(TermResult)
class TermResultAdmin(admin.ModelAdmin):
    list_display = ["student", "term", "grand_total", "average", "overall_position"]
    list_filter = ["term"]
    readonly_fields = ["computed_at"]
    actions = ["compute_term_summaries"]

    @admin.display(description=_("average"))
    def average(self, obj):
        return f"{obj.average:.2f}"

    def compute_term_summaries(self, request, queryset):
        """Compute term summaries for selected term results."""
        from .ranking import compute_term_summary

        # Get unique (class offering, term) pairs.
        pairs = set()
        for tr in queryset.select_related("term"):
            for enrollment in tr.student.enrollments.filter(session=tr.term.session):
                if enrollment.class_offering_id:
                    pairs.add((enrollment.class_offering, tr.term))

        total = 0
        for class_offering, term in pairs:
            total += compute_term_summary(class_offering, term)

        self.message_user(
            request,
            _("Updated %(count)d term result(s).") % {"count": total},
        )

    compute_term_summaries.short_description = _(
        "Compute term summaries for selected results"
    )
