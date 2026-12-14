"""Validate assignment selections before any class-scoped writes."""

from django import forms

from accounts.models import Roles, User
from academics.models import ClassSubject
from students.models import ClassOffering


class AssignmentContextForm(forms.Form):
    teacher_id = forms.ModelChoiceField(
        label="Teacher",
        queryset=User.objects.none(),
        required=False,
        error_messages={"invalid_choice": "Select a teacher from your school."},
    )
    offering_id = forms.ModelChoiceField(
        label="Class and session",
        queryset=ClassOffering.objects.none(),
        required=False,
        error_messages={
            "invalid_choice": "Select a class and session from your school."
        },
    )
    teacher_q = forms.CharField(label="Teacher search", max_length=120, required=False)

    def __init__(self, *args, school, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["teacher_id"].queryset = User.objects.filter(
            school=school, role=Roles.TEACHER
        )
        self.fields["offering_id"].queryset = ClassOffering.objects.filter(
            school=school, school_class__school=school, academic_session__school=school
        ).select_related("school_class", "academic_session")


class AssignmentAddForm(AssignmentContextForm):
    action = forms.ChoiceField(
        choices=[
            ("assign_selected", "Assign selected"),
            ("assign_all", "Assign all subjects"),
        ],
        required=False,
    )
    class_subject_ids = forms.ModelMultipleChoiceField(
        label="Subjects",
        queryset=ClassSubject.objects.none(),
        required=False,
        error_messages={
            "invalid_choice": "Select only subjects configured for this class and session.",
            "invalid_pk_value": "Select valid configured subjects.",
        },
    )

    def __init__(self, *args, school, **kwargs):
        super().__init__(*args, school=school, **kwargs)
        self.fields["teacher_id"].required = True
        self.fields["offering_id"].required = True
        self.fields["class_subject_ids"].queryset = ClassSubject.objects.filter(
            school=school, subject__school=school, class_offering__school=school
        ).select_related("subject")

    def clean_action(self):
        return self.cleaned_data["action"] or "assign_selected"

    def clean(self):
        data = super().clean()
        offering = data.get("offering_id")
        subjects = data.get("class_subject_ids")
        if subjects is not None:
            if offering and any(
                subject.class_offering_id != offering.pk for subject in subjects
            ):
                self.add_error(
                    "class_subject_ids",
                    "Select only subjects configured for this class and session.",
                )
            elif data.get("action") == "assign_selected" and not subjects:
                self.add_error(
                    "class_subject_ids",
                    "Select at least one subject, or use Assign all subjects.",
                )
        return data


class AssignmentClearForm(AssignmentContextForm):
    confirm = forms.ChoiceField(
        label="Confirmation",
        choices=[("yes", "Remove all assignments")],
        error_messages={
            "required": "Confirm Remove all before changing these assignments.",
            "invalid_choice": "Confirm Remove all before changing these assignments.",
        },
    )

    def __init__(self, *args, school, **kwargs):
        super().__init__(*args, school=school, **kwargs)
        self.fields["teacher_id"].required = True
        self.fields["offering_id"].required = True
