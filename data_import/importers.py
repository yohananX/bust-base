import csv
import logging
import re
from datetime import date

from django.db import transaction
from django.utils import timezone

from accounts.models import User, Roles
from accounts.utils import generate_username
from academics.models import Subject, ClassSubject
from core.models import AcademicSession
from students.models import (
    AcademicStage,
    ClassOffering,
    SchoolClass,
    Student,
    StudentGuardianLink,
)
from students.services import confirm_enrolment
from students.utils import generate_admission_number, find_or_create_parent


def _generate_code(name):
    """Generate a subject code from a name.

    'English Studies' -> 'ENG', 'Basic Science' -> 'BSCI', 'Mathematics' -> 'MATH'
    """
    words = name.strip().split()
    if len(words) == 1:
        code = words[0][:4].upper()
    else:
        code = "".join(w[0] for w in words)[:6].upper()
    return code


def _map_gender(raw):
    """Map short gender codes to model values."""
    if not raw:
        return "MALE"
    raw = raw.strip().upper()
    if raw in ("M", "MALE"):
        return "MALE"
    if raw in ("F", "FEMALE"):
        return "FEMALE"
    return "MALE"


class BaseImporter:
    """Base class for CSV importers."""

    def __init__(self, school, dry_run=False, verbose=False):
        self.school = school
        self.dry_run = dry_run
        self.verbose = verbose
        self._counter = 0
        self._logger = logging.getLogger(__name__)

    def import_csv(self, file_path):
        """Override in subclasses."""
        raise NotImplementedError

    def _read_csv(self, file_path):
        """Read CSV and return list of dicts."""
        rows = []
        with open(file_path, newline="", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            for row in reader:
                rows.append({k.strip(): v.strip() if v else "" for k, v in row.items()})
        return rows

    def _log(self, msg):
        self._logger.info(msg)


class ClassImporter(BaseImporter):
    """Import classes from CSV.

    CSV columns: name, section. ``section`` is the academic stage: an
    existing stage of the same normalized name is linked; anything else
    (missing section or no matching stage) receives the tenant's explicit
    ``Unclassified`` fallback and is reported for review. Imports never create
    a stage from the submitted section and never infer one from the class name.
    """

    def import_csv(self, file_path):
        rows = self._read_csv(file_path)
        total = len(rows)
        created = 0
        skipped = 0
        errors = []
        stage_map = None

        def _build_stage_map():
            """Key existing stages by normalized name for identity reuse."""
            mapping = {}
            for s in AcademicStage.objects.filter(school=self.school).only("name"):
                mapping.setdefault(" ".join(s.name.split()).lower(), s)
            return mapping

        for i, row in enumerate(rows, start=1):
            name = row.get("name", "").strip()
            section = row.get("section", "").strip()

            if not name:
                errors.append({"row": i, "message": "Missing class name"})
                continue

            if SchoolClass.objects.filter(school=self.school, name=name).exists():
                skipped += 1
                if self.verbose:
                    self._log(f"Row {i}: SKIP — class '{name}' already exists")
                continue

            # Link an existing stage by exact (case-insensitive,
            # whitespace-collapsed) name identity. Imported sections are never
            # reinterpreted into broader stages, and no stage is created here;
            # unmatched imports use the model's explicit Unclassified fallback
            # for review; the submitted section is never turned into a stage
            # (AS-22).
            if stage_map is None:
                stage_map = _build_stage_map()

            stage = (
                stage_map.get(" ".join(section.split()).lower()) if section else None
            )

            if not self.dry_run:
                SchoolClass.objects.create(
                    school=self.school,
                    name=name,
                    academic_stage=stage,
                )
            created += 1
            if self.verbose:
                self._log(f"Row {i}: CREATED — {name}")

        return {
            "total": total,
            "created": created,
            "skipped": skipped,
            "errors": errors,
        }


class SubjectImporter(BaseImporter):
    """Import subjects from CSV.

    CSV columns: class_name, session_name, subject_name, pass_mark (optional).
    The session must be explicit in each row or supplied to the importer.
    Existing ClassOfferings are required; this importer never guesses the
    current session or creates offerings implicitly.
    """

    def __init__(self, *args, academic_session=None, **kwargs):
        super().__init__(*args, **kwargs)
        if (
            academic_session is not None
            and academic_session.school_id != self.school.pk
        ):
            raise ValueError("Academic session must belong to the import school.")
        self.academic_session = academic_session

    def import_csv(self, file_path):
        rows = self._read_csv(file_path)
        total = len(rows)
        created = 0
        skipped = 0
        errors = []

        for i, row in enumerate(rows, start=1):
            class_name = row.get("class_name", "").strip()
            session_name = row.get("session_name", "").strip()
            subject_name = row.get("subject_name", "").strip()
            pass_mark_raw = row.get("pass_mark", "").strip()

            if not class_name:
                errors.append({"row": i, "message": "Missing class_name"})
                continue
            if not subject_name:
                errors.append({"row": i, "message": "Missing subject_name"})
                continue

            session = self.academic_session
            if session_name:
                session = AcademicSession.objects.filter(
                    school=self.school,
                    name__iexact=session_name,
                ).first()
                if session is None:
                    errors.append(
                        {
                            "row": i,
                            "message": f"Academic session '{session_name}' not found",
                        }
                    )
                    continue
            if session is None:
                errors.append(
                    {
                        "row": i,
                        "message": "Missing session_name; subject configuration requires an explicit session",
                    }
                )
                continue

            school_class = SchoolClass.objects.filter(
                school=self.school,
                name__iexact=class_name,
            ).first()

            if not school_class:
                errors.append({"row": i, "message": f"Class '{class_name}' not found"})
                continue

            offering = ClassOffering.objects.filter(
                school=self.school,
                school_class=school_class,
                academic_session=session,
            ).first()
            if offering is None:
                errors.append(
                    {
                        "row": i,
                        "message": (
                            f"Class offering for '{class_name}' in '{session.name}' not found"
                        ),
                    }
                )
                continue

            try:
                pass_mark = int(pass_mark_raw) if pass_mark_raw else None
            except (TypeError, ValueError):
                errors.append({"row": i, "message": "pass_mark must be a whole number"})
                continue
            if pass_mark is not None and not 0 <= pass_mark <= 32767:
                errors.append(
                    {"row": i, "message": "pass_mark must be between 0 and 32767"}
                )
                continue

            code = _generate_code(subject_name)

            subject = Subject.objects.filter(school=self.school, code=code).first()
            if not subject:
                subject = Subject.objects.filter(
                    school=self.school, name__iexact=subject_name
                ).first()

            if subject:
                link_exists = ClassSubject.objects.filter(
                    school=self.school,
                    subject=subject,
                    class_offering=offering,
                ).exists()
                if not link_exists:
                    if not self.dry_run:
                        ClassSubject.objects.create(
                            school=self.school,
                            subject=subject,
                            class_offering=offering,
                            pass_mark=pass_mark,
                        )
                    created += 1
                    if self.verbose:
                        self._log(
                            f"Row {i}: LINKED — '{subject_name}' to "
                            f"'{class_name}' ({session.name})"
                        )
                else:
                    skipped += 1
                    if self.verbose:
                        self._log(
                            f"Row {i}: SKIP — '{subject_name}' already configured "
                            f"for '{class_name}' ({session.name})"
                        )
            else:
                base_code = code
                suffix = 1
                while Subject.objects.filter(school=self.school, code=code).exists():
                    code = f"{base_code}{suffix}"
                    suffix += 1

                if not self.dry_run:
                    subject = Subject.objects.create(
                        school=self.school,
                        name=subject_name,
                        code=code,
                    )
                    ClassSubject.objects.create(
                        school=self.school,
                        subject=subject,
                        class_offering=offering,
                        pass_mark=pass_mark,
                    )
                created += 1
                if self.verbose:
                    self._log(
                        f"Row {i}: CREATED — '{subject_name}' (code: {code}) "
                        f"configured for '{class_name}' ({session.name})"
                    )

        return {
            "total": total,
            "created": created,
            "skipped": skipped,
            "errors": errors,
        }


class StudentImporter(BaseImporter):
    """Import students from CSV.

    CSV columns: first_name, last_name, username, date_of_birth, gender,
                 parent_name, parent_email, parent_phone, class_name,
                 guardian_1_name, guardian_1_email, guardian_1_phone,
                 guardian_1_relationship, guardian_2_*, guardian_3_*, ...
                 guardians  (delimited: "Name|email|phone|REL;Name|...")

    ``username`` is auto-generated from the name when blank. Guardian rows
    support two shapes: repeated ``guardian_N_*`` columns, or a single
    semicolon-delimited ``guardians`` column. The legacy ``parent_*`` columns
    are accepted as a one-guardian fallback. The first guardian in each row is
    marked the primary contact.
    """

    def import_csv(self, file_path):
        rows = self._read_csv(file_path)
        total = len(rows)
        created = 0
        skipped = 0
        errors = []

        # Get current academic session for enrollment
        current_session = AcademicSession.objects.filter(
            school=self.school,
            is_current=True,
        ).first()

        today = timezone.now().date()

        for i, row in enumerate(rows, start=1):
            first_name = row.get("first_name", "").strip()
            last_name = row.get("last_name", "").strip()
            username = row.get("username", "").strip()
            dob_raw = row.get("date_of_birth", "").strip()
            gender_raw = row.get("gender", "").strip()
            parent_name = row.get("parent_name", "").strip()
            parent_email = row.get("parent_email", "").strip()
            parent_phone = row.get("parent_phone", "").strip()
            class_name = row.get("class_name", "").strip()

            # Validate required fields
            if not first_name:
                errors.append({"row": i, "message": "Missing first_name"})
                continue
            if not last_name:
                errors.append({"row": i, "message": "Missing last_name"})
                continue

            # Auto-generate username if missing
            if not username:
                username = generate_username(first_name, last_name)

            # Skip if username already exists
            if User.objects.filter(username=username).exists():
                skipped += 1
                if self.verbose:
                    self._log(f"Row {i}: SKIP — username '{username}' already exists")
                continue

            # Parse date of birth — optional, defaults to 2010-01-01
            dob = None
            if dob_raw:
                try:
                    dob = date.fromisoformat(dob_raw)
                except ValueError:
                    errors.append(
                        {"row": i, "message": f"Invalid date_of_birth: '{dob_raw}'"}
                    )
                    continue
            else:
                dob = date(2010, 1, 1)

            # Look up class
            school_class = None
            if class_name:
                school_class = SchoolClass.objects.filter(
                    school=self.school,
                    name__iexact=class_name,
                ).first()
                if not school_class:
                    errors.append(
                        {"row": i, "message": f"Class '{class_name}' not found"}
                    )
                    continue

            # Generate admission number
            admission_number = generate_admission_number(self.school, school_class)

            if not self.dry_run:
                with transaction.atomic():
                    # Create user
                    user = User.objects.create_user(
                        username=username,
                        first_name=first_name,
                        last_name=last_name,
                        school=self.school,
                        role=Roles.STUDENT,
                    )

                    # Create student profile
                    student = Student.objects.create(
                        school=self.school,
                        user=user,
                        admission_number=admission_number,
                        date_of_birth=dob,
                        gender=_map_gender(gender_raw),
                        admission_date=today,
                    )

                    # Enroll in class if class found and session exists
                    if school_class and current_session:
                        ClassOffering.objects.get_or_create(
                            school=self.school,
                            school_class=school_class,
                            academic_session=current_session,
                        )
                        confirm_enrolment(
                            student=student,
                            school_class=school_class,
                            session=current_session,
                        )
                        from fees.generation import generate_invoice_for_current_term

                        generate_invoice_for_current_term(student)

                    # Create parent/guardian(s). Supports two formats:
                    # 1. Repeated columns: guardian_1_name, guardian_1_email, ...
                    # 2. Single delimited column: guardians="Jane Doe|jane@test.com|08011111111|MOTHER;John Doe|..."
                    guardian_entries = []

                    # Collect from repeated columns first
                    idx = 1
                    while True:
                        g_name = row.get(f"guardian_{idx}_name", "").strip()
                        g_email = row.get(f"guardian_{idx}_email", "").strip()
                        g_phone = row.get(f"guardian_{idx}_phone", "").strip()
                        g_rel = (
                            row.get(f"guardian_{idx}_relationship", "GUARDIAN")
                            .strip()
                            .upper()
                        )
                        if not g_name and not g_email and not g_phone:
                            break
                        guardian_entries.append(
                            {
                                "name": g_name,
                                "email": g_email,
                                "phone": g_phone,
                                "relationship": g_rel or "GUARDIAN",
                            }
                        )
                        idx += 1

                    # Fallback: parse delimited guardians column
                    if not guardian_entries:
                        raw = row.get("guardians", "").strip()
                        if raw:
                            for chunk in raw.split(";"):
                                chunk = chunk.strip()
                                if not chunk:
                                    continue
                                parts = [p.strip() for p in chunk.split("|")]
                                guardian_entries.append(
                                    {
                                        "name": parts[0] if len(parts) > 0 else "",
                                        "email": parts[1] if len(parts) > 1 else "",
                                        "phone": parts[2] if len(parts) > 2 else "",
                                        "relationship": parts[3].upper()
                                        if len(parts) > 3
                                        else "GUARDIAN",
                                    }
                                )

                    # Legacy single-column fallback
                    if not guardian_entries and (
                        parent_name or parent_email or parent_phone
                    ):
                        guardian_entries.append(
                            {
                                "name": parent_name,
                                "email": parent_email,
                                "phone": parent_phone,
                                "relationship": "OTHER",
                            }
                        )

                    for g_idx, entry in enumerate(guardian_entries):
                        name = entry["name"]
                        email = entry["email"]
                        phone = entry["phone"]
                        relationship = entry["relationship"]

                        if not name and not email and not phone:
                            continue

                        parent_user, _ = find_or_create_parent(
                            self.school,
                            name,
                            email=email,
                            phone=phone,
                            relationship=relationship,
                        )

                        StudentGuardianLink.objects.create(
                            school=self.school,
                            student=student,
                            guardian=parent_user,
                            relationship=relationship,
                            is_primary_contact=(g_idx == 0),
                        )

            created += 1
            if self.verbose:
                self._log(f"Row {i}: CREATED — {first_name} {last_name} ({username})")

        return {
            "total": total,
            "created": created,
            "skipped": skipped,
            "errors": errors,
        }


class StaffImporter(BaseImporter):
    """Import staff from CSV.

    CSV columns: first_name, last_name, username, email, phone_number, role
    """

    def import_csv(self, file_path):
        rows = self._read_csv(file_path)
        total = len(rows)
        created = 0
        skipped = 0
        errors = []

        for i, row in enumerate(rows, start=1):
            first_name = row.get("first_name", "").strip()
            last_name = row.get("last_name", "").strip()
            username = row.get("username", "").strip()
            email = row.get("email", "").strip()
            phone_number = row.get("phone_number", "").strip()
            role = row.get("role", "").strip().upper()

            if not first_name:
                errors.append({"row": i, "message": "Missing first_name"})
                continue
            if not last_name:
                errors.append({"row": i, "message": "Missing last_name"})
                continue

            # Auto-generate username if missing
            if not username:
                username = generate_username(first_name, last_name)

            # Skip if username already exists
            if User.objects.filter(username=username).exists():
                skipped += 1
                if self.verbose:
                    self._log(f"Row {i}: SKIP — username '{username}' already exists")
                continue

            # Default role to TEACHER
            if role not in dict(Roles.CHOICES):
                role = Roles.TEACHER

            if not self.dry_run:
                User.objects.create_user(
                    username=username,
                    first_name=first_name,
                    last_name=last_name,
                    email=email,
                    phone_number=phone_number,
                    school=self.school,
                    role=role,
                )

            created += 1
            if self.verbose:
                self._log(f"Row {i}: CREATED — {first_name} {last_name} ({username})")

        return {
            "total": total,
            "created": created,
            "skipped": skipped,
            "errors": errors,
        }


IMPORTERS = {
    "classes": ClassImporter,
    "subjects": SubjectImporter,
    "students": StudentImporter,
    "staff": StaffImporter,
}

TEMPLATES = {
    "classes": "name,section\nReception,\nPrimary 1,Primary\nPrimary 2,Primary\nJSS 1,Junior\nJSS 2,Junior\nSS 1,Senior",
    "subjects": "class_name,subject_name,pass_mark\nReception,Literacy,40\nReception,Numeracy,40\nPrimary 1,English Studies,40\nPrimary 1,Mathematics,40\nJSS 1,Basic Science,40",
    "students": "first_name,last_name,username,date_of_birth,gender,parent_name,parent_email,parent_phone,class_name,guardian_1_name,guardian_1_email,guardian_1_phone,guardian_1_relationship,guardian_2_name,guardian_2_email,guardian_2_phone,guardian_2_relationship,guardians\nJohn,Doe,johndoe,2010-01-15,M,Jane Doe,jane@example.com,08012345678,JSS 1,Jane Doe,jane@example.com,08012345678,MOTHER,John Doe Sr,john.sr@example.com,08022222222,FATHER,",
    "staff": "first_name,last_name,username,email,phone_number,role\nEmeka,Teacher,emekat,emeka@school.com,08011112222,TEACHER",
}
