import csv
import io

from django import forms
from django.core.validators import FileExtensionValidator

from core.models import AcademicSession
from data_import.models import ImportLog


class CSVImportForm(forms.Form):
    """Validate the upload and its tenant-scoped subject-import default."""

    REQUIRED_COLUMNS = {
        "classes": {"name"},
        "subjects": {"class_name", "subject_name"},
        "students": {"first_name", "last_name"},
        "staff": {"first_name", "last_name"},
    }

    import_type = forms.ChoiceField(choices=ImportLog.IMPORT_TYPES)
    csv_file = forms.FileField(
        validators=[FileExtensionValidator(["csv"])],
        error_messages={
            "required": "Choose a CSV file to preview.",
            "invalid_extension": "Upload a .csv file exported from your spreadsheet.",
        },
    )
    academic_session_id = forms.ModelChoiceField(
        queryset=AcademicSession.objects.none(),
        required=False,
        error_messages={
            "invalid_choice": "Select a valid academic session for this school.",
        },
    )
    enrol_students = forms.BooleanField(required=False, initial=True)
    generate_invoices = forms.BooleanField(required=False, initial=False)

    def __init__(self, *args, school, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["academic_session_id"].queryset = AcademicSession.objects.filter(
            school=school,
        )
        # Options only apply to their import type, even if stale browser fields
        # are submitted after changing the import type.
        if self.is_bound:
            self.data = self.data.copy()
            if self.data.get("import_type") != "subjects":
                self.data["academic_session_id"] = ""
            if self.data.get("import_type") != "students":
                self.data["enrol_students"] = ""
                self.data["generate_invoices"] = ""

    def clean(self):
        cleaned = super().clean()
        uploaded = cleaned.get("csv_file")
        import_type = cleaned.get("import_type")
        if import_type == "students" and cleaned.get("generate_invoices") and not cleaned.get("enrol_students"):
            raise forms.ValidationError(
                "Select student enrolment before generating invoices."
            )
        if uploaded is None or not import_type:
            return cleaned

        try:
            decoded = uploaded.read().decode("utf-8-sig")
            reader = csv.DictReader(io.StringIO(decoded), restval="", strict=True)
            headers = [header.strip() for header in (reader.fieldnames or [])]
            if not headers or any(not header for header in headers):
                raise forms.ValidationError(
                    "The CSV needs a header row with a name for every column. "
                    "Start with one of the downloadable templates."
                )
            if len(set(headers)) != len(headers):
                raise forms.ValidationError(
                    "Duplicate column headers are not supported. "
                    "Give every column a unique name and upload the file again."
                )
            missing = self.REQUIRED_COLUMNS[import_type] - set(headers)
            if missing:
                raise forms.ValidationError(
                    "Missing required columns: %(columns)s. "
                    "Use the template for this import type.",
                    params={"columns": ", ".join(sorted(missing))},
                )
            reader.fieldnames = headers
            rows = []
            for number, row in enumerate(reader, start=1):
                if None in row:
                    raise forms.ValidationError(
                        "Data row %(row)s has more values than column headers. "
                        "Check commas and quoted values, then upload it again.",
                        params={"row": number},
                    )
                rows.append(row)
            if not rows:
                raise forms.ValidationError(
                    "The CSV has no data rows. Add your records below the headers."
                )
        except UnicodeDecodeError:
            self.add_error(
                "csv_file",
                "The file could not be read as UTF-8. "
                "Export it as CSV UTF-8 and upload it again.",
            )
        except csv.Error:
            self.add_error(
                "csv_file",
                "The CSV could not be read. Check commas and quoted values, "
                "then upload it again.",
            )
        except forms.ValidationError as error:
            self.add_error("csv_file", error)
        else:
            cleaned["headers"] = headers
            cleaned["rows"] = rows
        return cleaned
