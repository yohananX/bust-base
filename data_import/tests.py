import csv
import os
import tempfile
from decimal import Decimal

from django.test import TestCase
from django.core.management import call_command
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from core.models import School, AcademicSession
from accounts.models import User, Roles
from students.models import (
    ClassEnrollment,
    ClassOffering,
    SchoolClass,
    Student,
    StudentGuardianLink,
)
from academics.models import Subject, ClassSubject
from data_import.importers import (
    ClassImporter,
    SubjectImporter,
    StudentImporter,
    StaffImporter,
    _generate_code,
)
from accounts.utils import generate_username
from data_import.models import ImportLog


def _write_csv(headers, rows):
    """Write rows to a temp CSV file and return the path."""
    tmp = tempfile.NamedTemporaryFile(
        mode="w",
        newline="",
        suffix=".csv",
        delete=False,
        encoding="utf-8",
    )
    writer = csv.DictWriter(tmp, fieldnames=headers)
    writer.writeheader()
    for row in rows:
        writer.writerow(row)
    tmp.close()
    return tmp.name


class BaseImportTestCase(TestCase):
    """Shared setup for all import tests."""

    def setUp(self):
        self.school = School.objects.create(
            name="Test School", short_code="test-school"
        )
        self.session = AcademicSession.objects.create(
            school=self.school,
            name="2025/2026",
            start_date="2025-09-01",
            end_date="2026-07-31",
            is_current=True,
        )

    def create_offering(self, school_class):
        return ClassOffering.objects.create(
            school=self.school,
            school_class=school_class,
            academic_session=self.session,
        )


# ─── Helper unit tests ───────────────────────────────────────────────────


class GenerateCodeTest(TestCase):
    def test_single_word(self):
        self.assertEqual(_generate_code("Mathematics"), "MATH")

    def test_two_words(self):
        self.assertEqual(_generate_code("English Studies"), "ES")

    def test_three_words(self):
        self.assertEqual(_generate_code("Basic Science And Tech"), "BSAT")

    def test_empty(self):
        self.assertEqual(_generate_code(""), "")


class GenerateUsernameTest(TestCase):
    def test_basic(self):
        self.assertEqual(generate_username("John", "Doe"), "john.doe")

    def test_with_spaces(self):
        self.assertEqual(generate_username("Mary", "Jane Smith"), "mary.jane.smith")

    def test_special_chars(self):
        self.assertEqual(generate_username("O'Brien", "Mac"), "obrien.mac")


# ─── ClassImporter tests ─────────────────────────────────────────────────


class ClassImporterCreatesClassesTest(BaseImportTestCase):
    def test_creates_classes(self):
        csv_path = _write_csv(
            ["name", "section"],
            [
                {"name": "Primary 1", "section": "Primary"},
                {"name": "JSS 1", "section": "Junior"},
            ],
        )
        try:
            importer = ClassImporter(school=self.school)
            result = importer.import_csv(csv_path)

            self.assertEqual(result["total"], 2)
            self.assertEqual(result["created"], 2)
            self.assertEqual(result["skipped"], 0)
            self.assertEqual(result["errors"], [])

            self.assertTrue(
                SchoolClass.objects.filter(
                    school=self.school, name="Primary 1"
                ).exists()
            )
            self.assertTrue(
                SchoolClass.objects.filter(school=self.school, name="JSS 1").exists()
            )
        finally:
            os.unlink(csv_path)


class ClassImporterSkipsDuplicatesTest(BaseImportTestCase):
    def test_skips_duplicates(self):
        SchoolClass.objects.create(school=self.school, name="Primary 1")

        csv_path = _write_csv(
            ["name", "section"],
            [{"name": "Primary 1", "section": "Primary"}],
        )
        try:
            importer = ClassImporter(school=self.school)
            result = importer.import_csv(csv_path)

            self.assertEqual(result["total"], 1)
            self.assertEqual(result["created"], 0)
            self.assertEqual(result["skipped"], 1)
        finally:
            os.unlink(csv_path)


class ClassImporterWithSectionTest(BaseImportTestCase):
    def test_section_links_existing_stage(self):
        from students.models import AcademicStage

        stage = AcademicStage.objects.create(
            school=self.school,
            name="Junior",
            display_order=1,
        )
        csv_path = _write_csv(
            ["name", "section"],
            [{"name": "JSS 2", "section": "Junior"}],
        )
        try:
            importer = ClassImporter(school=self.school)
            result = importer.import_csv(csv_path)

            self.assertEqual(result["created"], 1)
            cls = SchoolClass.objects.get(school=self.school, name="JSS 2")
            self.assertEqual(cls.academic_stage, stage)
        finally:
            os.unlink(csv_path)

    def test_section_reuses_existing_stage_by_name_identity(self):
        """An existing stage with the same (case-insensitive,
        whitespace-collapsed) name is linked — no inference, no creation."""
        from students.models import AcademicStage

        stage = AcademicStage.objects.create(
            school=self.school,
            name="Junior",
            display_order=1,
        )
        csv_path = _write_csv(
            ["name", "section"],
            [{"name": "JSS 2", "section": " junior "}],
        )
        try:
            importer = ClassImporter(school=self.school)
            importer.import_csv(csv_path)

            cls = SchoolClass.objects.get(school=self.school, name="JSS 2")
            self.assertEqual(cls.academic_stage, stage)
        finally:
            os.unlink(csv_path)

    def test_section_without_matching_stage_leaves_class_unclassified(self):
        """Unknown sections are flagged for review, never guessed (AS-22)."""
        from students.models import AcademicStage

        csv_path = _write_csv(
            ["name", "section"],
            [{"name": "JSS 2", "section": "Mystery"}],
        )
        try:
            importer = ClassImporter(school=self.school)
            importer.import_csv(csv_path)

            cls = SchoolClass.objects.get(school=self.school, name="JSS 2")
            self.assertEqual(cls.academic_stage.name, "Unclassified")
            self.assertFalse(cls.academic_stage.is_active)
            self.assertFalse(
                AcademicStage.objects.filter(
                    school=self.school, name__iexact="Mystery"
                ).exists()
            )
        finally:
            os.unlink(csv_path)

    def test_stage_reuse_is_school_scoped(self):
        from students.models import AcademicStage

        other_school = School.objects.create(name="Other", short_code="other-2")
        AcademicStage.objects.create(
            school=other_school, name="Junior", display_order=1
        )

        csv_path = _write_csv(
            ["name", "section"],
            [{"name": "JSS 2", "section": "Junior"}],
        )
        try:
            importer = ClassImporter(school=self.school)
            importer.import_csv(csv_path)

            cls = SchoolClass.objects.get(school=self.school, name="JSS 2")
            self.assertEqual(cls.academic_stage.name, "Unclassified")
            self.assertEqual(cls.academic_stage.school, self.school)
        finally:
            os.unlink(csv_path)

    def test_empty_section_leaves_class_unclassified(self):
        """No section and no inference: the class imports unclassified."""
        csv_path = _write_csv(
            ["name", "section"],
            [{"name": "Reception", "section": ""}],
        )
        try:
            importer = ClassImporter(school=self.school)
            result = importer.import_csv(csv_path)

            self.assertEqual(result["created"], 1)
            cls = SchoolClass.objects.get(school=self.school, name="Reception")
            self.assertEqual(cls.academic_stage.name, "Unclassified")
            self.assertFalse(cls.academic_stage.is_active)
        finally:
            os.unlink(csv_path)


# ─── SubjectImporter tests ───────────────────────────────────────────────


class SubjectImporterCreatesSubjectsTest(BaseImportTestCase):
    def test_creates_subjects(self):
        school_class = SchoolClass.objects.create(school=self.school, name="Primary 1")
        self.create_offering(school_class)

        csv_path = _write_csv(
            ["class_name", "subject_name"],
            [
                {"class_name": "Primary 1", "subject_name": "English Studies"},
                {"class_name": "Primary 1", "subject_name": "Mathematics"},
            ],
        )
        try:
            importer = SubjectImporter(
                school=self.school, academic_session=self.session
            )
            result = importer.import_csv(csv_path)

            self.assertEqual(result["total"], 2)
            self.assertEqual(result["created"], 2)
            self.assertTrue(
                Subject.objects.filter(
                    school=self.school, name="English Studies"
                ).exists()
            )
            self.assertTrue(
                Subject.objects.filter(school=self.school, name="Mathematics").exists()
            )
        finally:
            os.unlink(csv_path)


class SubjectImporterRequiresExistingClassTest(BaseImportTestCase):
    def test_errors_on_missing_class(self):
        csv_path = _write_csv(
            ["class_name", "subject_name"],
            [{"class_name": "Nonexistent", "subject_name": "History"}],
        )
        try:
            importer = SubjectImporter(
                school=self.school, academic_session=self.session
            )
            result = importer.import_csv(csv_path)

            self.assertEqual(result["created"], 0)
            self.assertEqual(len(result["errors"]), 1)
            self.assertIn("not found", result["errors"][0]["message"])
        finally:
            os.unlink(csv_path)


class SubjectImporterSkipsDuplicatesTest(BaseImportTestCase):
    def test_skips_duplicate_class_subject_link(self):
        school_class = SchoolClass.objects.create(school=self.school, name="Primary 1")
        offering = self.create_offering(school_class)
        subject = Subject.objects.create(
            school=self.school, name="English Studies", code="ES"
        )
        ClassSubject.objects.create(
            school=self.school, subject=subject, class_offering=offering
        )

        csv_path = _write_csv(
            ["class_name", "subject_name"],
            [{"class_name": "Primary 1", "subject_name": "English Studies"}],
        )
        try:
            importer = SubjectImporter(
                school=self.school, academic_session=self.session
            )
            result = importer.import_csv(csv_path)

            self.assertEqual(result["skipped"], 1)
            self.assertEqual(result["created"], 0)
            self.assertEqual(ClassSubject.objects.filter(subject=subject).count(), 1)
        finally:
            os.unlink(csv_path)

    def test_links_existing_subject_to_new_class(self):
        """Importing an existing subject for a new class should create the link."""
        existing_class = SchoolClass.objects.create(
            school=self.school, name="Primary 1"
        )
        new_class = SchoolClass.objects.create(school=self.school, name="Primary 2")
        existing_offering = self.create_offering(existing_class)
        self.create_offering(new_class)
        subject = Subject.objects.create(
            school=self.school, name="English Studies", code="ES"
        )
        ClassSubject.objects.create(
            school=self.school,
            subject=subject,
            class_offering=existing_offering,
        )

        csv_path = _write_csv(
            ["class_name", "subject_name"],
            [{"class_name": "Primary 2", "subject_name": "English Studies"}],
        )
        try:
            importer = SubjectImporter(
                school=self.school, academic_session=self.session
            )
            result = importer.import_csv(csv_path)

            self.assertEqual(result["created"], 1)
            self.assertEqual(result["skipped"], 0)
            self.assertEqual(ClassSubject.objects.filter(subject=subject).count(), 2)
        finally:
            os.unlink(csv_path)


# ─── StudentImporter tests ───────────────────────────────────────────────


class StudentImporterCreatesStudentTest(BaseImportTestCase):
    def test_creates_student(self):
        SchoolClass.objects.create(school=self.school, name="JSS 1")

        csv_path = _write_csv(
            [
                "first_name",
                "last_name",
                "username",
                "date_of_birth",
                "gender",
                "parent_name",
                "parent_email",
                "parent_phone",
                "class_name",
            ],
            [
                {
                    "first_name": "John",
                    "last_name": "Doe",
                    "username": "johndoe",
                    "date_of_birth": "2010-01-15",
                    "gender": "M",
                    "parent_name": "",
                    "parent_email": "",
                    "parent_phone": "",
                    "class_name": "JSS 1",
                }
            ],
        )
        try:
            importer = StudentImporter(school=self.school)
            result = importer.import_csv(csv_path)

            self.assertEqual(result["created"], 1)
            user = User.objects.get(username="johndoe")
            self.assertEqual(user.role, Roles.STUDENT)
            self.assertTrue(
                Student.objects.filter(school=self.school, user=user).exists()
            )
        finally:
            os.unlink(csv_path)


class StudentImporterAutoInvoiceTest(BaseImportTestCase):
    """Imported students with a class get a current-term invoice automatically."""

    def setUp(self):
        super().setUp()
        from core.models import Term
        from fees.models import FeeCategory, FeePrice

        self.term = Term.objects.create(
            school=self.school,
            session=self.session,
            name="First Term",
            start_date="2025-09-01",
            end_date="2025-12-15",
            is_current=True,
        )
        self.school_class = SchoolClass.objects.create(
            school=self.school,
            name="JSS 1",
        )
        category = FeeCategory.objects.create(
            school=self.school,
            name="Tuition",
            billing_cycle="PER_TERM",
            is_compulsory=True,
        )
        FeePrice.objects.create(
            school=self.school,
            scope=FeePrice.SCOPE_CLASS,
            school_class=self.school_class,
            term=self.term,
            category=category,
            amount=Decimal("54000.00"),
        )

    def test_import_enrolls_and_generates_invoice(self):
        from fees.models import Invoice

        csv_path = _write_csv(
            [
                "first_name",
                "last_name",
                "username",
                "date_of_birth",
                "gender",
                "parent_name",
                "parent_email",
                "parent_phone",
                "class_name",
            ],
            [
                {
                    "first_name": "John",
                    "last_name": "Doe",
                    "username": "johndoe",
                    "date_of_birth": "2010-01-15",
                    "gender": "M",
                    "parent_name": "",
                    "parent_email": "",
                    "parent_phone": "",
                    "class_name": "JSS 1",
                }
            ],
        )
        try:
            importer = StudentImporter(school=self.school)
            result = importer.import_csv(csv_path)
            self.assertEqual(result["created"], 1)

            student = Student.objects.get(user__username="johndoe")
            enrollment = ClassEnrollment.objects.get(
                school=self.school,
                student=student,
                session=self.session,
            )
            self.assertEqual(enrollment.school_class, self.school_class)
            self.assertEqual(
                enrollment.class_offering,
                ClassOffering.objects.get(
                    school=self.school,
                    school_class=self.school_class,
                    academic_session=self.session,
                ),
            )
            invoice = Invoice.objects.filter(
                school=self.school,
                student=student,
                term=self.term,
            ).first()
            self.assertIsNotNone(
                invoice, "expected an auto-generated invoice on import"
            )
            self.assertEqual(invoice.total_amount, Decimal("54000.00"))
        finally:
            os.unlink(csv_path)

    def test_import_without_class_has_no_invoice(self):
        from fees.models import Invoice

        csv_path = _write_csv(
            [
                "first_name",
                "last_name",
                "username",
                "date_of_birth",
                "gender",
                "parent_name",
                "parent_email",
                "parent_phone",
                "class_name",
            ],
            [
                {
                    "first_name": "Jane",
                    "last_name": "Roe",
                    "username": "janeroe",
                    "date_of_birth": "2010-01-15",
                    "gender": "F",
                    "parent_name": "",
                    "parent_email": "",
                    "parent_phone": "",
                    "class_name": "",
                }
            ],
        )
        try:
            importer = StudentImporter(school=self.school)
            result = importer.import_csv(csv_path)
            self.assertEqual(result["created"], 1)

            student = Student.objects.get(user__username="janeroe")
            self.assertFalse(
                Invoice.objects.filter(school=self.school, student=student).exists()
            )
        finally:
            os.unlink(csv_path)


class StudentImporterWithParentTest(BaseImportTestCase):
    def test_creates_parent_with_full_info(self):
        SchoolClass.objects.create(school=self.school, name="JSS 1")

        csv_path = _write_csv(
            [
                "first_name",
                "last_name",
                "username",
                "date_of_birth",
                "gender",
                "parent_name",
                "parent_email",
                "parent_phone",
                "class_name",
            ],
            [
                {
                    "first_name": "John",
                    "last_name": "Doe",
                    "username": "johndoe",
                    "date_of_birth": "2010-01-15",
                    "gender": "M",
                    "parent_name": "Jane Doe",
                    "parent_email": "jane@example.com",
                    "parent_phone": "08012345678",
                    "class_name": "JSS 1",
                }
            ],
        )
        try:
            importer = StudentImporter(school=self.school)
            result = importer.import_csv(csv_path)

            self.assertEqual(result["created"], 1)
            parent = User.objects.get(role=Roles.PARENT, school=self.school)
            self.assertEqual(parent.first_name, "Jane")
            self.assertEqual(parent.last_name, "Doe")
            self.assertEqual(parent.email, "jane@example.com")
            self.assertEqual(parent.phone_number, "08012345678")
        finally:
            os.unlink(csv_path)


class StudentImporterParentWithoutEmailTest(BaseImportTestCase):
    def test_parent_without_email(self):
        SchoolClass.objects.create(school=self.school, name="JSS 1")

        csv_path = _write_csv(
            [
                "first_name",
                "last_name",
                "username",
                "date_of_birth",
                "gender",
                "parent_name",
                "parent_email",
                "parent_phone",
                "class_name",
            ],
            [
                {
                    "first_name": "John",
                    "last_name": "Doe",
                    "username": "johndoe",
                    "date_of_birth": "2010-01-15",
                    "gender": "M",
                    "parent_name": "Jane Doe",
                    "parent_email": "",
                    "parent_phone": "08012345678",
                    "class_name": "JSS 1",
                }
            ],
        )
        try:
            importer = StudentImporter(school=self.school)
            result = importer.import_csv(csv_path)

            self.assertEqual(result["created"], 1)
            parent = User.objects.get(role=Roles.PARENT, school=self.school)
            self.assertEqual(parent.email, "")
            self.assertEqual(parent.phone_number, "08012345678")
        finally:
            os.unlink(csv_path)


class StudentImporterParentWithoutPhoneTest(BaseImportTestCase):
    def test_parent_without_phone(self):
        SchoolClass.objects.create(school=self.school, name="JSS 1")

        csv_path = _write_csv(
            [
                "first_name",
                "last_name",
                "username",
                "date_of_birth",
                "gender",
                "parent_name",
                "parent_email",
                "parent_phone",
                "class_name",
            ],
            [
                {
                    "first_name": "John",
                    "last_name": "Doe",
                    "username": "johndoe",
                    "date_of_birth": "2010-01-15",
                    "gender": "M",
                    "parent_name": "Jane Doe",
                    "parent_email": "jane@example.com",
                    "parent_phone": "",
                    "class_name": "JSS 1",
                }
            ],
        )
        try:
            importer = StudentImporter(school=self.school)
            result = importer.import_csv(csv_path)

            self.assertEqual(result["created"], 1)
            parent = User.objects.get(role=Roles.PARENT, school=self.school)
            self.assertEqual(parent.email, "jane@example.com")
            self.assertEqual(parent.phone_number, "")
        finally:
            os.unlink(csv_path)


class StudentImporterParentWithoutEmailOrPhoneTest(BaseImportTestCase):
    def test_parent_without_email_or_phone(self):
        SchoolClass.objects.create(school=self.school, name="JSS 1")

        csv_path = _write_csv(
            [
                "first_name",
                "last_name",
                "username",
                "date_of_birth",
                "gender",
                "parent_name",
                "parent_email",
                "parent_phone",
                "class_name",
            ],
            [
                {
                    "first_name": "John",
                    "last_name": "Doe",
                    "username": "johndoe",
                    "date_of_birth": "2010-01-15",
                    "gender": "M",
                    "parent_name": "Jane Doe",
                    "parent_email": "",
                    "parent_phone": "",
                    "class_name": "JSS 1",
                }
            ],
        )
        try:
            importer = StudentImporter(school=self.school)
            result = importer.import_csv(csv_path)

            self.assertEqual(result["created"], 1)
            parent = User.objects.get(role=Roles.PARENT, school=self.school)
            self.assertEqual(parent.first_name, "Jane")
            self.assertEqual(parent.email, "")
            self.assertEqual(parent.phone_number, "")
        finally:
            os.unlink(csv_path)


class StudentImporterWithoutParentNameTest(BaseImportTestCase):
    def test_no_parent_created(self):
        SchoolClass.objects.create(school=self.school, name="JSS 1")

        csv_path = _write_csv(
            [
                "first_name",
                "last_name",
                "username",
                "date_of_birth",
                "gender",
                "parent_name",
                "parent_email",
                "parent_phone",
                "class_name",
            ],
            [
                {
                    "first_name": "John",
                    "last_name": "Doe",
                    "username": "johndoe",
                    "date_of_birth": "2010-01-15",
                    "gender": "M",
                    "parent_name": "",
                    "parent_email": "",
                    "parent_phone": "",
                    "class_name": "JSS 1",
                }
            ],
        )
        try:
            importer = StudentImporter(school=self.school)
            result = importer.import_csv(csv_path)

            self.assertEqual(result["created"], 1)
            self.assertFalse(
                User.objects.filter(role=Roles.PARENT, school=self.school).exists()
            )
        finally:
            os.unlink(csv_path)


class StudentImporterSkipsDuplicateUsernameTest(BaseImportTestCase):
    def test_skips_duplicate_username(self):
        User.objects.create_user(
            username="johndoe",
            password="test123",
            school=self.school,
            role=Roles.STUDENT,
        )

        csv_path = _write_csv(
            [
                "first_name",
                "last_name",
                "username",
                "date_of_birth",
                "gender",
                "parent_name",
                "parent_email",
                "parent_phone",
                "class_name",
            ],
            [
                {
                    "first_name": "John",
                    "last_name": "Doe",
                    "username": "johndoe",
                    "date_of_birth": "2010-01-15",
                    "gender": "M",
                    "parent_name": "",
                    "parent_email": "",
                    "parent_phone": "",
                    "class_name": "",
                }
            ],
        )
        try:
            importer = StudentImporter(school=self.school)
            result = importer.import_csv(csv_path)

            self.assertEqual(result["skipped"], 1)
            self.assertEqual(result["created"], 0)
        finally:
            os.unlink(csv_path)


class StudentImporterAutoGeneratesUsernameTest(BaseImportTestCase):
    def test_auto_generates_username(self):
        csv_path = _write_csv(
            [
                "first_name",
                "last_name",
                "username",
                "date_of_birth",
                "gender",
                "parent_name",
                "parent_email",
                "parent_phone",
                "class_name",
            ],
            [
                {
                    "first_name": "John",
                    "last_name": "Doe",
                    "username": "",
                    "date_of_birth": "2010-01-15",
                    "gender": "M",
                    "parent_name": "",
                    "parent_email": "",
                    "parent_phone": "",
                    "class_name": "",
                }
            ],
        )
        try:
            importer = StudentImporter(school=self.school)
            result = importer.import_csv(csv_path)

            self.assertEqual(result["created"], 1)
            self.assertTrue(User.objects.filter(username="john.doe").exists())
        finally:
            os.unlink(csv_path)


class StudentImporterAutoGeneratesAdmissionNumberTest(BaseImportTestCase):
    def test_auto_generates_admission_number(self):
        csv_path = _write_csv(
            [
                "first_name",
                "last_name",
                "username",
                "date_of_birth",
                "gender",
                "parent_name",
                "parent_email",
                "parent_phone",
                "class_name",
            ],
            [
                {
                    "first_name": "John",
                    "last_name": "Doe",
                    "username": "johndoe",
                    "date_of_birth": "2010-01-15",
                    "gender": "M",
                    "parent_name": "",
                    "parent_email": "",
                    "parent_phone": "",
                    "class_name": "",
                }
            ],
        )
        try:
            importer = StudentImporter(school=self.school)
            result = importer.import_csv(csv_path)

            student = Student.objects.get(school=self.school)
            self.assertTrue(student.admission_number.startswith("TES"))
            self.assertRegex(
                student.admission_number, r"^[A-Z]{3}\d{2}[A-Z0-9]{2}\d{3}$"
            )
        finally:
            os.unlink(csv_path)


class StudentImporterMultiGuardianTest(BaseImportTestCase):
    def test_creates_multiple_guardians(self):
        csv_path = _write_csv(
            [
                "first_name",
                "last_name",
                "date_of_birth",
                "gender",
                "guardian_1_name",
                "guardian_1_email",
                "guardian_1_phone",
                "guardian_1_relationship",
                "guardian_2_name",
                "guardian_2_email",
                "guardian_2_phone",
                "guardian_2_relationship",
                "class_name",
            ],
            [
                {
                    "first_name": "John",
                    "last_name": "Doe",
                    "date_of_birth": "2010-01-15",
                    "gender": "M",
                    "guardian_1_name": "Jane Doe",
                    "guardian_1_email": "jane@example.com",
                    "guardian_1_phone": "08011111111",
                    "guardian_1_relationship": "MOTHER",
                    "guardian_2_name": "John Doe Sr",
                    "guardian_2_email": "john.sr@example.com",
                    "guardian_2_phone": "08022222222",
                    "guardian_2_relationship": "FATHER",
                    "class_name": "",
                }
            ],
        )
        try:
            importer = StudentImporter(school=self.school)
            result = importer.import_csv(csv_path)

            self.assertEqual(result["created"], 1)
            student = Student.objects.get(school=self.school)
            links = StudentGuardianLink.objects.filter(student=student)
            self.assertEqual(links.count(), 2)
            self.assertTrue(links.filter(guardian__email="jane@example.com").exists())
            self.assertTrue(
                links.filter(guardian__email="john.sr@example.com").exists()
            )
        finally:
            os.unlink(csv_path)

    def test_deduplicates_parents_by_email_across_rows(self):
        parent_email = "shared@example.com"
        csv_path = _write_csv(
            [
                "first_name",
                "last_name",
                "date_of_birth",
                "gender",
                "guardian_1_name",
                "guardian_1_email",
                "guardian_1_phone",
                "guardian_1_relationship",
                "class_name",
            ],
            [
                {
                    "first_name": "Child1",
                    "last_name": "Doe",
                    "date_of_birth": "2010-01-15",
                    "gender": "M",
                    "guardian_1_name": "Jane Doe",
                    "guardian_1_email": parent_email,
                    "guardian_1_phone": "08011111111",
                    "guardian_1_relationship": "MOTHER",
                    "class_name": "",
                },
                {
                    "first_name": "Child2",
                    "last_name": "Doe",
                    "date_of_birth": "2011-02-15",
                    "gender": "F",
                    "guardian_1_name": "Jane Doe",
                    "guardian_1_email": parent_email,
                    "guardian_1_phone": "08011111111",
                    "guardian_1_relationship": "MOTHER",
                    "class_name": "",
                },
            ],
        )
        try:
            importer = StudentImporter(school=self.school)
            result = importer.import_csv(csv_path)

            self.assertEqual(result["created"], 2)
            parent_count = User.objects.filter(
                school=self.school, role=Roles.PARENT, email=parent_email
            ).count()
            self.assertEqual(parent_count, 1)
            children = Student.objects.filter(school=self.school)
            self.assertEqual(children.count(), 2)
            for child in children:
                self.assertEqual(child.guardian_links.count(), 1)
                self.assertEqual(
                    child.guardian_links.first().guardian.email, parent_email
                )
        finally:
            os.unlink(csv_path)

    def test_parses_delimited_guardians_column(self):
        csv_path = _write_csv(
            [
                "first_name",
                "last_name",
                "date_of_birth",
                "gender",
                "guardians",
                "class_name",
            ],
            [
                {
                    "first_name": "John",
                    "last_name": "Doe",
                    "date_of_birth": "2010-01-15",
                    "gender": "M",
                    "guardians": "Jane Doe|jane@example.com|08011111111|MOTHER;John Doe Sr|john.sr@example.com|08022222222|FATHER",
                    "class_name": "",
                }
            ],
        )
        try:
            importer = StudentImporter(school=self.school)
            result = importer.import_csv(csv_path)

            self.assertEqual(result["created"], 1)
            student = Student.objects.get(school=self.school)
            links = StudentGuardianLink.objects.filter(student=student)
            self.assertEqual(links.count(), 2)
        finally:
            os.unlink(csv_path)


# ─── StaffImporter tests ─────────────────────────────────────────────────


class StaffImporterCreatesStaffTest(BaseImportTestCase):
    def test_creates_staff(self):
        csv_path = _write_csv(
            ["first_name", "last_name", "username", "email", "phone_number", "role"],
            [
                {
                    "first_name": "Emeka",
                    "last_name": "Teacher",
                    "username": "emekat",
                    "email": "emeka@school.com",
                    "phone_number": "08011112222",
                    "role": "TEACHER",
                }
            ],
        )
        try:
            importer = StaffImporter(school=self.school)
            result = importer.import_csv(csv_path)

            self.assertEqual(result["created"], 1)
            user = User.objects.get(username="emekat")
            self.assertEqual(user.role, Roles.TEACHER)
            self.assertEqual(user.email, "emeka@school.com")
        finally:
            os.unlink(csv_path)


class StaffImporterSkipsDuplicateUsernameTest(BaseImportTestCase):
    def test_skips_duplicate_username(self):
        User.objects.create_user(
            username="emekat",
            password="test123",
            school=self.school,
            role=Roles.TEACHER,
        )

        csv_path = _write_csv(
            ["first_name", "last_name", "username", "email", "phone_number", "role"],
            [
                {
                    "first_name": "Emeka",
                    "last_name": "Teacher",
                    "username": "emekat",
                    "email": "",
                    "phone_number": "",
                    "role": "TEACHER",
                }
            ],
        )
        try:
            importer = StaffImporter(school=self.school)
            result = importer.import_csv(csv_path)

            self.assertEqual(result["skipped"], 1)
            self.assertEqual(result["created"], 0)
        finally:
            os.unlink(csv_path)


class StaffImporterDefaultsRoleToTeacherTest(BaseImportTestCase):
    def test_defaults_role_to_teacher(self):
        csv_path = _write_csv(
            ["first_name", "last_name", "username", "email", "phone_number", "role"],
            [
                {
                    "first_name": "Emeka",
                    "last_name": "Teacher",
                    "username": "emekat",
                    "email": "",
                    "phone_number": "",
                    "role": "",
                }
            ],
        )
        try:
            importer = StaffImporter(school=self.school)
            result = importer.import_csv(csv_path)

            user = User.objects.get(username="emekat")
            self.assertEqual(user.role, Roles.TEACHER)
        finally:
            os.unlink(csv_path)


# ─── Management command tests ────────────────────────────────────────────


class ImportDataCommandDryRunTest(BaseImportTestCase):
    def test_dry_run(self):
        csv_path = _write_csv(
            ["name", "section"],
            [{"name": "Primary 1", "section": "Primary"}],
        )
        try:
            call_command(
                "import_data",
                file=csv_path,
                type="classes",
                school="test-school",
                dry_run=True,
            )

            # Nothing should be created during dry run
            self.assertFalse(
                SchoolClass.objects.filter(
                    school=self.school, name="Primary 1"
                ).exists()
            )
            # No import log should be created
            self.assertFalse(ImportLog.objects.filter(school=self.school).exists())
        finally:
            os.unlink(csv_path)


class ImportDataCommandClassesTest(BaseImportTestCase):
    def test_import_classes(self):
        csv_path = _write_csv(
            ["name", "section"],
            [
                {"name": "Primary 1", "section": "Primary"},
                {"name": "JSS 1", "section": "Junior"},
            ],
        )
        try:
            call_command(
                "import_data", file=csv_path, type="classes", school="test-school"
            )

            self.assertEqual(SchoolClass.objects.filter(school=self.school).count(), 2)
        finally:
            os.unlink(csv_path)


class ImportDataCommandStudentsTest(BaseImportTestCase):
    def test_import_students(self):
        SchoolClass.objects.create(school=self.school, name="JSS 1")

        csv_path = _write_csv(
            [
                "first_name",
                "last_name",
                "username",
                "date_of_birth",
                "gender",
                "parent_name",
                "parent_email",
                "parent_phone",
                "class_name",
            ],
            [
                {
                    "first_name": "John",
                    "last_name": "Doe",
                    "username": "johndoe",
                    "date_of_birth": "2010-01-15",
                    "gender": "M",
                    "parent_name": "",
                    "parent_email": "",
                    "parent_phone": "",
                    "class_name": "JSS 1",
                }
            ],
        )
        try:
            call_command(
                "import_data", file=csv_path, type="students", school="test-school"
            )

            self.assertTrue(User.objects.filter(username="johndoe").exists())
            self.assertTrue(Student.objects.filter(school=self.school).exists())
        finally:
            os.unlink(csv_path)


class ImportLogCreatedTest(BaseImportTestCase):
    def test_import_log_created(self):
        csv_path = _write_csv(
            ["name", "section"],
            [{"name": "Primary 1", "section": "Primary"}],
        )
        try:
            call_command(
                "import_data", file=csv_path, type="classes", school="test-school"
            )

            log = ImportLog.objects.get(school=self.school)
            self.assertEqual(log.import_type, "classes")
            self.assertEqual(log.total_rows, 1)
            self.assertEqual(log.created_count, 1)
            self.assertFalse(log.dry_run)
        finally:
            os.unlink(csv_path)


class SubjectImportWebFlowTest(BaseImportTestCase):
    """The web flow applies one selected session to a subject CSV."""

    def setUp(self):
        super().setUp()
        self.admin = User.objects.create_user(
            username="subject-import-admin",
            password="testpass123",
            school=self.school,
            role=Roles.ADMIN,
        )
        self.school_class = SchoolClass.objects.create(
            school=self.school,
            name="Primary 1",
        )
        self.create_offering(self.school_class)
        self.client.force_login(self.admin)

    def _subject_upload(self, content=None):
        return SimpleUploadedFile(
            "subjects.csv",
            content or b"class_name,subject_name,pass_mark\nPrimary 1,Mathematics,40\n",
            content_type="text/csv",
        )

    def test_import_page_provides_school_sessions(self):
        response = self.client.get(
            reverse("data_import:import"),
            HTTP_HOST="localhost",
        )

        self.assertEqual(response.status_code, 200)
        self.assertIsNotNone(response.context.get("academic_sessions"))
        self.assertEqual(list(response.context["academic_sessions"]), [self.session])
        self.assertEqual(response.context["default_session"], self.session)

    def test_selected_session_applies_to_rows_without_session_column(self):
        preview = self.client.post(
            reverse("data_import:import"),
            {
                "import_type": "subjects",
                "academic_session_id": str(self.session.pk),
                "csv_file": self._subject_upload(),
            },
            HTTP_HOST="localhost",
        )

        self.assertEqual(preview.status_code, 200)
        self.assertEqual(preview.context["dry_result"]["errors"], [])
        self.assertFalse(ClassSubject.objects.filter(school=self.school).exists())
        self.assertEqual(preview.context["academic_session"], self.session)
        self.assertEqual(
            self.client.session["import_data"]["academic_session_id"],
            self.session.pk,
        )

        confirmed = self.client.post(
            reverse("data_import:import_confirm"),
            HTTP_HOST="localhost",
        )

        self.assertEqual(confirmed.status_code, 200)
        configuration = ClassSubject.objects.get(
            school=self.school,
            subject__name="Mathematics",
        )
        self.assertEqual(configuration.academic_session, self.session)
        self.assertEqual(configuration.pass_mark, 40)

    def test_blank_session_cells_use_selected_session(self):
        response = self.client.post(
            reverse("data_import:import"),
            {
                "import_type": "subjects",
                "academic_session_id": str(self.session.pk),
                "csv_file": self._subject_upload(
                    b"class_name,session_name,subject_name,pass_mark\n"
                    b"Primary 1,,Mathematics,40\n"
                ),
            },
            HTTP_HOST="localhost",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["dry_result"]["created"], 1)
        self.assertEqual(response.context["dry_result"]["errors"], [])

    def test_explicit_csv_session_overrides_page_selection(self):
        older_session = AcademicSession.objects.create(
            school=self.school,
            name="2024/2025",
            start_date="2024-09-01",
            end_date="2025-07-31",
        )
        ClassOffering.objects.create(
            school=self.school,
            school_class=self.school_class,
            academic_session=older_session,
        )
        self.client.post(
            reverse("data_import:import"),
            {
                "import_type": "subjects",
                "academic_session_id": str(older_session.pk),
                "csv_file": self._subject_upload(
                    b"class_name,session_name,subject_name,pass_mark\n"
                    b"Primary 1,2025/2026,Mathematics,40\n"
                    b"Primary 1,,English Studies,45\n"
                ),
            },
            HTTP_HOST="localhost",
        )

        response = self.client.post(
            reverse("data_import:import_confirm"), HTTP_HOST="localhost"
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            ClassSubject.objects.get(
                school=self.school, subject__name="Mathematics"
            ).academic_session,
            self.session,
        )
        self.assertEqual(
            ClassSubject.objects.get(
                school=self.school, subject__name="English Studies"
            ).academic_session,
            older_session,
        )

    def test_explicit_csv_sessions_work_without_page_selection(self):
        preview = self.client.post(
            reverse("data_import:import"),
            {
                "import_type": "subjects",
                "csv_file": self._subject_upload(
                    b"class_name,session_name,subject_name\n"
                    b"Primary 1,2025/2026,Mathematics\n"
                ),
            },
            HTTP_HOST="localhost",
        )

        self.assertEqual(preview.context["dry_result"]["errors"], [])
        response = self.client.post(
            reverse("data_import:import_confirm"), HTTP_HOST="localhost"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            ClassSubject.objects.get(school=self.school).academic_session, self.session
        )

    def test_all_invalid_rows_cannot_be_confirmed_from_preview(self):
        response = self.client.post(
            reverse("data_import:import"),
            {"import_type": "subjects", "csv_file": self._subject_upload()},
            HTTP_HOST="localhost",
        )

        self.assertEqual(response.context["dry_result"]["created"], 0)
        self.assertEqual(len(response.context["dry_result"]["errors"]), 1)
        self.assertNotContains(response, 'action="/school-admin/import/confirm/"')

    def test_confirmation_keeps_preview_session_when_current_session_changes(self):
        self.client.post(
            reverse("data_import:import"),
            {
                "import_type": "subjects",
                "academic_session_id": str(self.session.pk),
                "csv_file": self._subject_upload(),
            },
            HTTP_HOST="localhost",
        )
        AcademicSession.objects.create(
            school=self.school,
            name="2026/2027",
            start_date="2026-09-01",
            end_date="2027-07-31",
            is_current=True,
        )

        response = self.client.post(
            reverse("data_import:import_confirm"), HTTP_HOST="localhost"
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(ClassSubject.objects.filter(school=self.school).exists())
        self.assertEqual(
            ClassSubject.objects.get(school=self.school).academic_session, self.session
        )

    def test_confirmation_revalidates_staged_session(self):
        browser_session = self.client.session
        browser_session["import_data"] = {
            "type": "subjects",
            "filename": "subjects.csv",
            "academic_session_id": 999999,
            "rows": [{"class_name": "Primary 1", "subject_name": "Mathematics"}],
        }
        browser_session.save()

        response = self.client.post(
            reverse("data_import:import_confirm"), HTTP_HOST="localhost"
        )

        self.assertRedirects(
            response, reverse("data_import:import"), fetch_redirect_response=False
        )
        self.assertFalse(ClassSubject.objects.filter(school=self.school).exists())
        self.assertFalse(ImportLog.objects.filter(school=self.school).exists())
        self.assertNotIn("import_data", self.client.session)

    def test_confirmation_rejects_session_from_another_school(self):
        other_school = School.objects.create(name="Other", short_code="other-confirm")
        other_session = AcademicSession.objects.create(
            school=other_school,
            name="2025/2026",
            start_date="2025-09-01",
            end_date="2026-07-31",
        )
        browser_session = self.client.session
        browser_session["import_data"] = {
            "type": "subjects",
            "filename": "subjects.csv",
            "academic_session_id": other_session.pk,
            "rows": [{"class_name": "Primary 1", "subject_name": "Mathematics"}],
        }
        browser_session.save()

        response = self.client.post(
            reverse("data_import:import_confirm"), HTTP_HOST="localhost"
        )

        self.assertRedirects(
            response, reverse("data_import:import"), fetch_redirect_response=False
        )
        self.assertFalse(ImportLog.objects.filter(school=self.school).exists())

    def test_htmx_validation_errors_do_not_nest_a_full_page(self):
        response = self.client.post(
            reverse("data_import:import"),
            {
                "import_type": "subjects",
                "academic_session_id": "invalid-session",
                "csv_file": self._subject_upload(),
            },
            HTTP_HOST="localhost",
            HTTP_HX_REQUEST="true",
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response, "Select a valid academic session for this school."
        )
        self.assertNotContains(response, "<html")
        self.assertNotIn("import_data", self.client.session)

    def test_no_javascript_upload_and_confirmation_return_full_pages(self):
        preview = self.client.post(
            reverse("data_import:import"),
            {
                "import_type": "subjects",
                "academic_session_id": str(self.session.pk),
                "csv_file": self._subject_upload(),
            },
            HTTP_HOST="localhost",
        )

        self.assertContains(preview, "<html")
        response = self.client.post(
            reverse("data_import:import_confirm"), HTTP_HOST="localhost"
        )
        self.assertContains(response, "<html")
        self.assertTrue(ClassSubject.objects.filter(school=self.school).exists())

    def test_duplicate_csv_headers_are_rejected_before_preview(self):
        response = self.client.post(
            reverse("data_import:import"),
            {
                "import_type": "subjects",
                "academic_session_id": str(self.session.pk),
                "csv_file": self._subject_upload(
                    b"class_name,subject_name,subject_name\nPrimary 1,English,Maths\n"
                ),
            },
            HTTP_HOST="localhost",
            HTTP_HX_REQUEST="true",
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Duplicate column headers")
        self.assertNotIn("import_data", self.client.session)

    def test_non_htmx_upload_errors_have_visible_no_javascript_feedback(self):
        response = self.client.post(
            reverse("data_import:import"),
            {
                "import_type": "subjects",
                "academic_session_id": str(self.session.pk),
                "csv_file": self._subject_upload(
                    b"class_name,subject_name,subject_name\nPrimary 1,English,Maths\n"
                ),
            },
            HTTP_HOST="localhost",
            follow=True,
        )

        self.assertContains(
            response,
            "<li>Duplicate column headers are not supported. "
            "Give every column a unique name and upload the file again.</li>",
            html=True,
        )
        self.assertNotIn("import_data", self.client.session)

    def test_session_selection_is_tenant_scoped(self):
        other_school = School.objects.create(
            name="Other School",
            short_code="other-school",
        )
        other_session = AcademicSession.objects.create(
            school=other_school,
            name="2026/2027",
            start_date="2026-09-01",
            end_date="2027-07-31",
            is_current=True,
        )

        response = self.client.post(
            reverse("data_import:import"),
            {
                "import_type": "subjects",
                "academic_session_id": str(other_session.pk),
                "csv_file": self._subject_upload(),
            },
            HTTP_HOST="localhost",
        )

        self.assertRedirects(
            response,
            reverse("data_import:import"),
            fetch_redirect_response=False,
        )
        self.assertNotIn("import_data", self.client.session)

    def test_subject_template_uses_page_session_instead_of_row_session(self):
        response = self.client.get(
            reverse("data_import:import_template", kwargs={"type": "subjects"}),
            HTTP_HOST="localhost",
        )

        self.assertEqual(response.status_code, 200)
        rows = list(csv.reader(response.content.decode("utf-8").splitlines()))
        self.assertEqual(rows[0], ["class_name", "subject_name", "pass_mark"])


class ImportConfirmNotifiesAdminsTest(TestCase):
    """Confirming an import notifies all admins with a summary alert."""

    def setUp(self):
        self.school = School.objects.create(
            name="Test School", short_code="test-school"
        )
        self.admin = User.objects.create_user(
            username="import-admin",
            email="ia@test.com",
            password="testpass123",
            school=self.school,
            role=Roles.ADMIN,
        )
        SchoolClass.objects.create(school=self.school, name="JSS 1")

    def test_confirm_notifies_admins(self):
        from notifications.models import NotificationLog
        from django.urls import reverse

        self.client.force_login(self.admin)
        session = self.client.session
        session["import_data"] = {
            "type": "students",
            "filename": "students.csv",
            "rows": [
                {
                    "first_name": "Ada",
                    "last_name": "Obi",
                    "username": "adaobi",
                    "date_of_birth": "2012-01-01",
                    "gender": "F",
                    "parent_name": "",
                    "parent_email": "",
                    "parent_phone": "",
                    "class_name": "JSS 1",
                }
            ],
        }
        session.save()

        response = self.client.post(
            reverse("data_import:import_confirm"), HTTP_HOST="localhost"
        )
        self.assertEqual(response.status_code, 200)

        row = NotificationLog.objects.filter(
            recipient=self.admin,
            reference__startswith="import:",
        ).first()
        self.assertIsNotNone(row)
        self.assertEqual(row.channel, NotificationLog.Channel.IN_APP)
        self.assertTrue(row.subject.startswith("Import complete: 1"))
        self.assertEqual(row.url, reverse("data_import:import"))


class StudentImporterOptionAndDryRunTests(BaseImportTestCase):
    """WF-02, WF-04, WF-05 at the importer boundary."""

    def setUp(self):
        super().setUp()
        from core.models import Term
        from fees.models import FeeCategory, FeePrice

        self.term = Term.objects.create(
            school=self.school,
            session=self.session,
            name="First Term",
            start_date="2025-09-01",
            end_date="2025-12-15",
            is_current=True,
        )
        self.school_class = SchoolClass.objects.create(
            school=self.school,
            name="JSS 1",
        )
        self.category = FeeCategory.objects.create(
            school=self.school,
            name="Tuition",
            billing_cycle="PER_TERM",
            is_compulsory=True,
        )
        FeePrice.objects.create(
            school=self.school,
            scope=FeePrice.SCOPE_CLASS,
            school_class=self.school_class,
            term=self.term,
            category=self.category,
            amount=Decimal("54000.00"),
        )

    def _student_csv(self):
        return _write_csv(
            [
                "first_name",
                "last_name",
                "username",
                "date_of_birth",
                "gender",
                "parent_name",
                "parent_email",
                "parent_phone",
                "class_name",
            ],
            [
                {
                    "first_name": "Jane",
                    "last_name": "Doe",
                    "username": "janedoe",
                    "date_of_birth": "2010-01-15",
                    "gender": "F",
                    "parent_name": "Jane Parent",
                    "parent_email": "parent@example.com",
                    "parent_phone": "08012345678",
                    "class_name": "JSS 1",
                }
            ],
        )

    def test_dry_run_rolls_back_writes_and_matches_commit_counts(self):
        from unittest.mock import patch
        from fees.models import Invoice

        csv_path = self._student_csv()
        try:
            dry_result = StudentImporter(
                school=self.school, dry_run=True
            ).import_csv(csv_path)

            self.assertEqual(dry_result["created"], 1)
            self.assertEqual(dry_result["errors"], [])
            self.assertEqual(dry_result["credentials"], [])
            self.assertFalse(Student.objects.filter(school=self.school).exists())
            self.assertFalse(
                User.objects.filter(school=self.school, role=Roles.STUDENT).exists()
            )
            self.assertFalse(
                User.objects.filter(school=self.school, role=Roles.PARENT).exists()
            )
            self.assertFalse(ClassEnrollment.objects.filter(school=self.school).exists())
            self.assertFalse(Invoice.objects.filter(school=self.school).exists())

            with patch("fees.generation.notify_invoice_created") as notify:
                real_result = StudentImporter(
                    school=self.school
                ).import_csv(csv_path)

            self.assertEqual(real_result["created"], dry_result["created"])
            self.assertEqual(real_result["skipped"], dry_result["skipped"])
            self.assertEqual(real_result["errors"], dry_result["errors"])
            self.assertNotEqual(real_result["credentials"], [])
            self.assertEqual(len(real_result["credentials"]), 2)

            student = Student.objects.get(
                school=self.school, user__username="janedoe"
            )
            self.assertTrue(
                ClassEnrollment.objects.filter(
                    school=self.school,
                    student=student,
                    session=self.session,
                    is_current=True,
                ).exists()
            )
            invoice = Invoice.objects.get(
                school=self.school, student=student, term=self.term
            )
            self.assertEqual(invoice.total_amount, Decimal("54000.00"))
            notify.assert_called_once()
            self.assertEqual(notify.call_args.args[0].pk, invoice.pk)

            roles = set()
            for slip in real_result["credentials"]:
                user = slip["user"]
                password = slip["password"]
                self.assertEqual(len(password), 8)
                self.assertTrue(user.check_password(password))
                self.assertTrue(user.must_change_password)
                self.assertNotEqual(user.password, password)
                roles.add(user.role)
            self.assertEqual(roles, {Roles.STUDENT, Roles.PARENT})
        finally:
            os.unlink(csv_path)

    def test_import_without_enrolment_skips_enrolment_and_invoice(self):
        from fees.models import Invoice

        csv_path = self._student_csv()
        try:
            result = StudentImporter(
                school=self.school,
                enrol_students=False,
                generate_invoices=False,
            ).import_csv(csv_path)

            self.assertEqual(result["created"], 1)
            student = Student.objects.get(
                school=self.school, user__username="janedoe"
            )
            self.assertFalse(
                ClassEnrollment.objects.filter(
                    school=self.school, student=student
                ).exists()
            )
            self.assertFalse(
                Invoice.objects.filter(school=self.school, student=student).exists()
            )
        finally:
            os.unlink(csv_path)

    def test_import_with_enrolment_and_no_invoice(self):
        from fees.models import Invoice

        csv_path = self._student_csv()
        try:
            result = StudentImporter(
                school=self.school,
                enrol_students=True,
                generate_invoices=False,
            ).import_csv(csv_path)

            self.assertEqual(result["created"], 1)
            student = Student.objects.get(
                school=self.school, user__username="janedoe"
            )
            self.assertTrue(
                ClassEnrollment.objects.filter(
                    school=self.school,
                    student=student,
                    session=self.session,
                    school_class=self.school_class,
                    is_current=True,
                ).exists()
            )
            self.assertFalse(
                Invoice.objects.filter(school=self.school, student=student).exists()
            )
        finally:
            os.unlink(csv_path)

    def test_staff_import_provisions_one_time_password(self):
        csv_path = _write_csv(
            ["first_name", "last_name", "username", "email", "phone_number", "role"],
            [
                {
                    "first_name": "Emeka",
                    "last_name": "Teacher",
                    "username": "emekat",
                    "email": "emeka@school.com",
                    "phone_number": "08011112222",
                    "role": "TEACHER",
                }
            ],
        )
        try:
            dry_result = StaffImporter(
                school=self.school, dry_run=True
            ).import_csv(csv_path)
            self.assertEqual(dry_result["created"], 1)
            self.assertEqual(dry_result["credentials"], [])
            self.assertFalse(
                User.objects.filter(school=self.school, username="emekat").exists()
            )

            result = StaffImporter(school=self.school).import_csv(csv_path)
            self.assertEqual(result["created"], 1)
            self.assertEqual(len(result["credentials"]), 1)
            slip = result["credentials"][0]
            user = slip["user"]
            self.assertEqual(user.username, "emekat")
            self.assertEqual(len(slip["password"]), 8)
            self.assertTrue(user.check_password(slip["password"]))
            self.assertTrue(user.must_change_password)
            self.assertNotEqual(user.password, slip["password"])
        finally:
            os.unlink(csv_path)


class StudentImportWebOptionsAndCredentialsTests(BaseImportTestCase):
    """WF-02, WF-04, WF-05 through the web preview/confirm flow."""

    def setUp(self):
        super().setUp()
        from core.models import Term
        from fees.models import FeeCategory, FeePrice

        self.term = Term.objects.create(
            school=self.school,
            session=self.session,
            name="First Term",
            start_date="2025-09-01",
            end_date="2025-12-15",
            is_current=True,
        )
        self.school_class = SchoolClass.objects.create(
            school=self.school,
            name="JSS 1",
        )
        category = FeeCategory.objects.create(
            school=self.school,
            name="Tuition",
            billing_cycle="PER_TERM",
            is_compulsory=True,
        )
        FeePrice.objects.create(
            school=self.school,
            scope=FeePrice.SCOPE_CLASS,
            school_class=self.school_class,
            term=self.term,
            category=category,
            amount=Decimal("54000.00"),
        )
        self.admin = User.objects.create_user(
            username="student-import-admin",
            email="admin@example.com",
            password="testpass123",
            school=self.school,
            role=Roles.ADMIN,
        )
        self.client.force_login(self.admin)

    def _upload(self, *, enrol=None, invoice=None):
        from django.core.files.uploadedfile import SimpleUploadedFile

        content = (
            "first_name,last_name,username,date_of_birth,gender,"
            "parent_name,parent_email,parent_phone,class_name\n"
            "Jane,Doe,janedoe,2010-01-15,F,Jane Parent,parent@example.com,"
            "08012345678,JSS 1\n"
        )
        data = {
            "import_type": "students",
            "csv_file": SimpleUploadedFile(
                "students.csv",
                content.encode("utf-8"),
                content_type="text/csv",
            ),
        }
        if enrol is not None:
            data["enrol_students"] = enrol
        if invoice is not None:
            data["generate_invoices"] = invoice
        return data

    def test_import_page_exposes_explicit_student_options(self):
        response = self.client.get(
            reverse("data_import:import"),
            HTTP_HOST="localhost",
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["selected_enrol_students"])
        self.assertFalse(response.context["selected_generate_invoices"])
        self.assertContains(response, 'name="enrol_students"')
        self.assertContains(response, 'name="generate_invoices"')

    def test_preview_does_not_persist_or_store_passwords_then_confirm_shows_slips(self):
        import json
        from unittest.mock import patch
        from fees.models import Invoice
        from notifications.models import NotificationLog

        preview = self.client.post(
            reverse("data_import:import"),
            self._upload(enrol="on", invoice="on"),
            HTTP_HOST="localhost",
        )
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(preview.context["dry_result"]["created"], 1)
        self.assertContains(preview, "Student options")
        self.assertContains(preview, "Enrol in current session")
        self.assertContains(preview, "Yes (2025/2026)")
        self.assertContains(preview, "Generate current-term invoices")
        self.assertContains(preview, "Yes (First Term)")
        self.assertContains(
            preview,
            "Primary guardians receive an invoice email when the import completes.",
        )
        self.assertFalse(
            User.objects.filter(
                school=self.school, role__in=[Roles.STUDENT, Roles.PARENT]
            ).exists()
        )
        self.assertFalse(Student.objects.filter(school=self.school).exists())
        self.assertFalse(Invoice.objects.filter(school=self.school).exists())

        staged = self.client.session["import_data"]
        self.assertTrue(staged["enrol_students"])
        self.assertTrue(staged["generate_invoices"])
        self.assertTrue(staged["can_confirm"])
        self.assertFalse(
            "credential" in json.dumps(staged).lower()
            or "password" in json.dumps(staged).lower()
        )

        with patch("fees.generation.notify_invoice_created") as notify:
            response = self.client.post(
                reverse("data_import:import_confirm"),
                HTTP_HOST="localhost",
            )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "New account credentials")
        self.assertContains(response, "shown once")
        self.assertContains(response, "janedoe")
        result = response.context["result"]
        self.assertEqual(len(result["credentials"]), 2)
        body = response.content.decode("utf-8")
        for slip in result["credentials"]:
            self.assertIn(slip["user"].username, body)
            self.assertIn(slip["password"], body)
            self.assertTrue(slip["user"].check_password(slip["password"]))
            self.assertTrue(slip["user"].must_change_password)
        self.assertNotIn("import_data", self.client.session)

        invoice = Invoice.objects.get(school=self.school)
        notify.assert_called_once()
        self.assertEqual(notify.call_args.args[0].pk, invoice.pk)
        log = ImportLog.objects.get(school=self.school)
        self.assertEqual(log.status, ImportLog.Status.COMPLETED)
        self.assertEqual(log.created_count, 1)
        serialized_log = json.dumps(log.errors) + log.filename
        for slip in result["credentials"]:
            self.assertNotIn(slip["password"], serialized_log)
        self.assertTrue(
            NotificationLog.objects.filter(
                recipient=self.admin,
                reference=f"import:{log.id}",
            ).exists()
        )

    def test_confirm_with_row_errors_logs_completed_with_error_count(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        content = "name,section\nPrimary 1,Primary\n,Primary\n"
        upload = {
            "import_type": "classes",
            "csv_file": SimpleUploadedFile(
                "classes.csv", content.encode("utf-8"), content_type="text/csv"
            ),
        }
        preview = self.client.post(
            reverse("data_import:import"), upload, HTTP_HOST="localhost"
        )
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(preview.context["dry_result"]["created"], 1)
        self.assertEqual(len(preview.context["dry_result"]["errors"]), 1)
        self.assertTrue(preview.context["can_confirm"])

        response = self.client.post(
            reverse("data_import:import_confirm"),
            HTTP_HOST="localhost",
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Import finished with row errors")
        self.assertContains(response, "The other records were saved.")
        self.assertTrue(
            SchoolClass.objects.filter(school=self.school, name="Primary 1").exists()
        )
        log = ImportLog.objects.get(school=self.school)
        self.assertEqual(log.status, ImportLog.Status.COMPLETED)
        self.assertEqual(log.created_count, 1)
        self.assertEqual(log.error_count, 1)
        self.assertEqual(log.errors[0]["row"], 2)

    def test_form_rejects_invoices_without_enrolment(self):
        response = self.client.post(
            reverse("data_import:import"),
            self._upload(invoice="on"),
            HTTP_HOST="localhost",
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response, "Select student enrolment before generating invoices."
        )
        self.assertNotIn("import_data", self.client.session)
        self.assertFalse(Student.objects.filter(school=self.school).exists())

    def test_preview_and_confirm_respect_explicit_no_invoice_choice(self):
        from fees.models import Invoice

        preview = self.client.post(
            reverse("data_import:import"),
            self._upload(enrol="on"),
            HTTP_HOST="localhost",
        )
        self.assertEqual(preview.status_code, 200)
        self.assertContains(preview, "Enrol in current session")
        self.assertContains(preview, "Generate current-term invoices")
        self.assertContains(preview, "No")
        staged = self.client.session["import_data"]
        self.assertTrue(staged["enrol_students"])
        self.assertFalse(staged["generate_invoices"])

        response = self.client.post(
            reverse("data_import:import_confirm"),
            HTTP_HOST="localhost",
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Enrolment: <strong class=\"font-semibold\">Yes</strong>")
        self.assertContains(response, "invoices: <strong class=\"font-semibold\">No</strong>")
        student = Student.objects.get(
            school=self.school, user__username="janedoe"
        )
        self.assertTrue(
            ClassEnrollment.objects.filter(
                school=self.school, student=student, session=self.session
            ).exists()
        )
        self.assertFalse(
            Invoice.objects.filter(school=self.school, student=student).exists()
        )


class ImportFailureHandlingTests(BaseImportTestCase):
    """WF-03: per-row isolation, terminal logs and sanitized failures."""

    def setUp(self):
        super().setUp()
        self.admin = User.objects.create_user(
            username="failure-import-admin",
            email="failure-admin@example.com",
            password="testpass123",
            school=self.school,
            role=Roles.ADMIN,
        )
        self.client.force_login(self.admin)

    def test_importer_continues_after_unexpected_row_failure_with_sanitized_error(self):
        from unittest.mock import patch

        csv_path = _write_csv(
            ["name", "section"],
            [
                {"name": "Primary 1", "section": "Primary"},
                {"name": "Primary 2", "section": "Primary"},
            ],
        )
        original_create = SchoolClass.objects.create
        calls = {"count": 0}

        def flaky_create(*args, **kwargs):
            calls["count"] += 1
            if calls["count"] == 2:
                raise RuntimeError("sensitive database detail")
            return original_create(*args, **kwargs)

        try:
            with patch.object(
                SchoolClass.objects, "create", side_effect=flaky_create
            ):
                with self.assertLogs("data_import.importers", level="ERROR"):
                    result = ClassImporter(school=self.school).import_csv(csv_path)

            self.assertEqual(result["created"], 1)
            self.assertEqual(len(result["errors"]), 1)
            self.assertEqual(result["errors"][0]["row"], 2)
            self.assertEqual(
                result["errors"][0]["message"],
                "Could not save this row. Check the values and try again.",
            )
            self.assertNotIn("sensitive", result["errors"][0]["message"])
            self.assertTrue(
                SchoolClass.objects.filter(
                    school=self.school, name="Primary 1"
                ).exists()
            )
            self.assertFalse(
                SchoolClass.objects.filter(
                    school=self.school, name="Primary 2"
                ).exists()
            )
        finally:
            os.unlink(csv_path)

    def test_confirm_fatal_failure_rolls_back_and_writes_failed_log_and_notifies(self):
        from unittest.mock import patch
        from data_import.importers import ClassImporter
        from notifications.models import NotificationLog

        def exploding_import_csv(importer, file_path):
            SchoolClass.objects.create(
                school=importer.school,
                name="Ghost Class",
            )
            raise RuntimeError("sensitive failure detail")

        session = self.client.session
        session["import_data"] = {
            "type": "classes",
            "filename": "classes.csv",
            "rows": [{"name": "New Class", "section": ""}],
            "school_id": self.school.pk,
            "can_confirm": True,
        }
        session.save()

        with patch.object(ClassImporter, "import_csv", new=exploding_import_csv):
            with self.assertLogs("data_import.views", level="ERROR"):
                response = self.client.post(
                    reverse("data_import:import_confirm"),
                    HTTP_HOST="localhost",
                )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Import failed")
        self.assertContains(response, "No records from this file were saved.")
        self.assertFalse(
            SchoolClass.objects.filter(school=self.school, name="Ghost Class").exists()
        )
        log = ImportLog.objects.get(school=self.school)
        self.assertEqual(log.status, ImportLog.Status.FAILED)
        self.assertEqual(log.created_count, 0)
        self.assertEqual(log.error_count, 1)
        self.assertNotIn("sensitive", str(log.errors))
        self.assertContains(response, log.filename)
        self.assertTrue(
            NotificationLog.objects.filter(
                recipient=self.admin,
                reference=f"import:{log.id}",
                subject__startswith="Import failed:",
            ).exists()
        )

    def test_management_command_failure_writes_failed_log(self):
        from unittest.mock import patch
        from django.core.management.base import CommandError
        from notifications.models import NotificationLog

        csv_path = _write_csv(
            ["name", "section"],
            [{"name": "Primary 1", "section": "Primary"}],
        )
        try:
            with patch.object(
                ClassImporter,
                "import_csv",
                side_effect=RuntimeError("sensitive failure detail"),
            ):
                with self.assertRaises(CommandError):
                    call_command(
                        "import_data",
                        file=csv_path,
                        type="classes",
                        school="test-school",
                    )

            log = ImportLog.objects.get(school=self.school)
            self.assertEqual(log.status, ImportLog.Status.FAILED)
            self.assertEqual(log.error_count, 1)
            self.assertNotIn("sensitive", str(log.errors))
            self.assertTrue(
                NotificationLog.objects.filter(
                    recipient=self.admin,
                    reference=f"import:{log.id}",
                    subject__startswith="Import failed:",
                ).exists()
            )
        finally:
            os.unlink(csv_path)
