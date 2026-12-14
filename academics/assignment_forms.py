"""Filters limited to the current teacher's own class choices."""

from django import forms


class TeacherAssignmentFilterForm(forms.Form):
    q = forms.CharField(label="Search assignments", max_length=120, required=False)
    class_id = forms.TypedChoiceField(
        label="Class",
        coerce=int,
        empty_value=None,
        required=False,
        error_messages={
            "invalid_choice": "Select one of your assigned classes, or clear the filters."
        },
    )
    status = forms.ChoiceField(
        label="Scoring status",
        required=False,
        choices=[
            ("", "All statuses"),
            ("pending", "Incomplete"),
            ("complete", "Fully scored"),
            ("no_students", "No students"),
        ],
    )

    def __init__(self, *args, classes, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["class_id"].choices = [("", "All classes")] + [
            (school_class.pk, school_class.name) for school_class in classes
        ]
