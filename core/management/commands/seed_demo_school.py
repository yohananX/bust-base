"""Seed the local dev database with a realistic, ~500-student synthetic school.

Fresh-start feel: students are newly admitted (recent admission dates), mostly
NEW intake, enrolled only in the current academic session. Builds on top of the
existing tenant data (school, users, classes, stages, progression) without
overwriting it.

Uses only existing application services:
  * students.services.confirm_enrolment
  * students.progression.update_progression_configuration
  * fees.generation.generate_invoice_for_student
  * academics.ranking.compute_positions / compute_term_summary
  * academics.publishing.notify_results_published
  * notifications.utils.notify / notify_many

Usage:
    python manage.py seed_demo_school          # seed (idempotent)
    python manage.py seed_demo_school --dry-run # preview, no writes

Test passwords (dev only): every demo user uses ``DemoPass2026!``.
"""

from datetime import date, datetime, time as dtime, timedelta
from decimal import Decimal
import random

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone
from django.conf import settings

# Use the console email backend so invoice/result notification emails are
# printed to stdout instead of hanging on an SMTP connection during seeding.
settings.EMAIL_BACKEND = "django.core.mail.backends.dummy.EmailBackend"

from accounts.models import Roles, User
from core.models import School, AcademicSession, Term
from students.models import (
    AcademicStage,
    SchoolClass,
    ClassOffering,
    ClassEnrollment,
    Student,
    StudentGuardianLink,
)
from students.services import confirm_enrolment
from students.progression import update_progression_configuration
from academics.models import Subject, ClassSubject, TeacherAssignment, Score, TermResult
from academics.ranking import compute_positions, compute_term_summary
from academics.publishing import notify_results_published
from fees.models import FeeCategory, FeePrice, Invoice, Payment
from fees.generation import generate_invoice_for_student
from notifications.utils import notify_many

DEMO_PASSWORD = "DemoPass2026!"  # LOCAL DEV ONLY — never for production

# ---------------------------------------------------------------------------
# Fictional name pools (Nigerian-styled, entirely made-up)
# ---------------------------------------------------------------------------
MALE_FIRST = [
    "Chukwuemeka",
    "Obinna",
    "Ikenna",
    "Tochukwu",
    "Uchenna",
    "Chinedu",
    "Emeka",
    "Kelechi",
    "Somto",
    "Chibueze",
    "Nnamdi",
    "Onyekachi",
    "Adebayo",
    "Tunde",
    "Femi",
    "Kunle",
    "Segun",
    "Oluwaseun",
    "Ayodeji",
    "Damilola",
    "Tobi",
    "Oluwafemi",
    "Babatunde",
    "Wale",
    "Kolawole",
    "Musa",
    "Ibrahim",
    "Abubakar",
    "Suleiman",
    "Abdullahi",
    "Usman",
    "Hassan",
    "Yusuf",
    "Bello",
    "Idris",
    "Emmanuel",
    "David",
    "Daniel",
    "Joshua",
    "Samuel",
    "Michael",
    "Peter",
    "John",
    "Joseph",
    "Victor",
    "Blessing",
    "Sunday",
    "Festus",
    "Godwin",
    "Chima",
    "Akin",
    "Dare",
    "Olumide",
    "Folarin",
    "Gbenga",
    "Yinka",
    "Seyi",
    "Lanre",
]
FEMALE_FIRST = [
    "Adaeze",
    "Ngozi",
    "Chiamaka",
    "Amarachi",
    "Chidinma",
    "Ifeoma",
    "Nkechi",
    "Ogechi",
    "Chinenye",
    "Uzoamaka",
    "Ezinne",
    "Kosisochukwu",
    "Funke",
    "Yemi",
    "Bisi",
    "Ronke",
    "Simisola",
    "Temitope",
    "Adesuwa",
    "Ayomide",
    "Folake",
    "Kemi",
    "Bose",
    "Modupe",
    "Yetunde",
    "Abike",
    "Aisha",
    "Fatima",
    "Amina",
    "Hauwa",
    "Zainab",
    "Maryam",
    "Safiya",
    "Rukaiya",
    "Halima",
    "Blessing",
    "Esther",
    "Ruth",
    "Deborah",
    "Grace",
    "Peace",
    "Faith",
    "Joy",
    "Patience",
    "Gloria",
    "Precious",
    "Queen",
    "Success",
    "Victoria",
    "Amara",
    "Adaobi",
    "Chioma",
    "Ifeyinwa",
    "Nkem",
    "Olanrewaju",
    "Adebisi",
    "Folashade",
    "Titilayo",
]
SURNAMES = [
    "Okonkwo",
    "Okafor",
    "Nwosu",
    "Eze",
    "Obi",
    "Umeh",
    "Anya",
    "Enyi",
    "Nnamdi",
    "Onyeka",
    "Ibe",
    "Uzo",
    "Eri",
    "Egbuna",
    "Obiadi",
    "Ajayi",
    "Adeleke",
    "Oyelaran",
    "Osun",
    "Osho",
    "Balogun",
    "Falade",
    "Adeosun",
    "Adewale",
    "Akinwunmi",
    "Ogunleye",
    "Adeyemi",
    "Bakare",
    "Alabi",
    "Ogundipe",
    "Ojo",
    "Lawal",
    "Suleiman",
    "Fagbemi",
    "Adeola",
    "Eno",
    "Bello",
    "Musa",
    "Ibrahim",
    "Abubakar",
    "Abdullahi",
    "Usman",
    "Hassan",
    "Yusuf",
    "Idris",
    "Adesina",
    "Afolabi",
    "Akanji",
    "Akinola",
    "Alao",
    "Adebayo",
    "Adeleke",
    "Adenuga",
    "Adepoju",
    "Ajagbe",
    "Akinwale",
    "Akinwumi",
    "Akintola",
    "Amaechi",
    "Anyadike",
    "Asoegwu",
    "Awosika",
    "Chukwu",
    "Dim",
    "Ekwueme",
    "Emeka",
    "Enwere",
    "Ezeilo",
    "Ezeugwu",
    "Iheanacho",
    "Ike",
    "Ikegwu",
    "Ilo",
    "Imoh",
    "Iwuchukwu",
    "Maduka",
    "Mba",
    "Nduka",
    "Nwachukwu",
    "Nwankwo",
    "Nwafor",
    "Nwogbo",
    "Obiagwu",
    "Odoemelam",
    "Ogunbiyi",
    "Ojewale",
    "Okeke",
    "Okoro",
    "Okpara",
    "Olowu",
    "Omojola",
    "Onwuchekwa",
    "Oparah",
    "Orji",
    "Osagie",
    "Osuji",
    "Ozoemena",
    "Ugwu",
    "Ukaegbu",
    "Umeadi",
    "Uzoma",
]

OCCUPATIONS = [
    "Civil Servant",
    "Trader",
    "Nurse",
    "Teacher",
    "Accountant",
    "Engineer",
    "Driver",
    "Tailor",
    "Farmer",
    "Retiree",
    "Business Owner",
    "Secretary",
    "Pharmacist",
    "Lawyer",
    "Artisan",
    "Unemployed",
]

STATES = [
    "Lagos",
    "Ogun",
    "Oyo",
    "Osun",
    "Ondo",
    "Ekiti",
    "Edo",
    "Delta",
    "Anambra",
    "Imo",
    "Enugu",
    "Rivers",
    "Kano",
    "Kaduna",
    "Abuja",
]

# ---------------------------------------------------------------------------
# Class distribution across the 15 existing classes (totals ~515)
# ---------------------------------------------------------------------------
CLASS_COUNTS = {
    "Pre-Nursery": 20,
    "Nursery 1": 25,
    "Nursery 2": 25,
    "Reception": 30,
    "Primary 1": 35,
    "Primary 2": 35,
    "Primary 3": 35,
    "Primary 4": 35,
    "Primary 5": 35,
    "JSS1": 40,
    "JSS2": 40,
    "JSS3": 40,
    "SS1": 40,
    "SS2": 40,
    "SS3": 40,
}
TOTAL_STUDENTS = sum(CLASS_COUNTS.values())

STATUS_WEIGHTS = [
    (Student.ACTIVE, 90),
    (Student.WITHDRAWN, 5),
    (Student.SUSPENDED, 3),
    (Student.GRADUATED, 2),
]
NEW_WEIGHT = 0.85  # 85% new intake — fresh-start feel

# ---------------------------------------------------------------------------
# Real Nigerian school subjects (UBE / current national curriculum)
# ---------------------------------------------------------------------------
PRIMARY_SUBJECTS = [
    ("English Language", "ENG", 40),
    ("Mathematics", "MTH", 40),
    ("Basic Science and Technology", "BST", 40),
    ("National Values Education", "NVE", 40),
    ("Cultural and Creative Arts", "CCA", 40),
    ("Religious and National Values", "RNV", 40),
    ("Nigerian Language", "NGL", 40),
    ("Pre-Vocational Studies", "PVS", 40),
    ("Physical and Health Education", "PHE", 40),
]

JSS_SUBJECTS = [
    ("English Language", "ENG", 40),
    ("Mathematics", "MTH", 40),
    ("Basic Science", "BSC", 40),
    ("Basic Technology", "BTE", 40),
    ("Business Studies", "BUS", 40),
    ("Civic Education", "CVE", 40),
    ("Social Studies", "SOS", 40),
    ("Christian Religious Studies", "CRS", 40),
    ("Yoruba Language", "YOR", 40),
    ("Computer Studies", "CPS", 40),
    ("Agricultural Science", "AGR", 40),
    ("Home Economics", "HEC", 40),
    ("Physical and Health Education", "PHE", 40),
]

SS_SUBJECTS = [
    ("English Language", "ENG", 40),
    ("Mathematics", "MTH", 40),
    ("Biology", "BIO", 40),
    ("Chemistry", "CHE", 40),
    ("Physics", "PHY", 40),
    ("Economics", "ECO", 40),
    ("Government", "GOV", 40),
    ("Literature-in-English", "LIT", 40),
    ("Christian Religious Studies", "CRS", 40),
    ("Yoruba Language", "YOR", 40),
    ("Geography", "GEO", 40),
    ("Further Mathematics", "FMT", 40),
    ("Computer Science", "CSC", 40),
    ("Civic Education", "CVE", 40),
    ("Agricultural Science", "AGR", 40),
]

CURRICULUM_BY_CLASS = {
    "Pre-Nursery": PRIMARY_SUBJECTS,
    "Nursery 1": PRIMARY_SUBJECTS,
    "Nursery 2": PRIMARY_SUBJECTS,
    "Reception": PRIMARY_SUBJECTS,
    "Primary 1": PRIMARY_SUBJECTS,
    "Primary 2": PRIMARY_SUBJECTS,
    "Primary 3": PRIMARY_SUBJECTS,
    "Primary 4": PRIMARY_SUBJECTS,
    "Primary 5": PRIMARY_SUBJECTS,
    "JSS1": JSS_SUBJECTS,
    "JSS2": JSS_SUBJECTS,
    "JSS3": JSS_SUBJECTS,
    "SS1": SS_SUBJECTS,
    "SS2": SS_SUBJECTS,
    "SS3": SS_SUBJECTS,
}

# Tuition per class (per term).
TUITION_BY_CLASS = {
    "Pre-Nursery": Decimal("20000.00"),
    "Nursery 1": Decimal("22000.00"),
    "Nursery 2": Decimal("22000.00"),
    "Reception": Decimal("24000.00"),
    "Primary 1": Decimal("25000.00"),
    "Primary 2": Decimal("26000.00"),
    "Primary 3": Decimal("27000.00"),
    "Primary 4": Decimal("28000.00"),
    "Primary 5": Decimal("30000.00"),
    "JSS1": Decimal("33000.00"),
    "JSS2": Decimal("35000.00"),
    "JSS3": Decimal("38000.00"),
    "SS1": Decimal("70000.00"),
    "SS2": Decimal("75000.00"),
    "SS3": Decimal("80000.00"),
}

# ---------------------------------------------------------------------------
# Term specifications for the current session (2026/2027)
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# Single‑session / single‑term configuration for the simplified demo.
# ---------------------------------------------------------------------------
TERM_SPECS = [
    {"name": "First Term", "start": date(2026, 9, 7), "end": date(2026, 12, 18)},
]
CURRENT_TERM_INDEX = 0

# ---------------------------------------------------------------------------
# Fee structure (prospectus-style)
# ---------------------------------------------------------------------------
FEE_CATEGORIES = [
    {
        "name": "Registration Form",
        "cycle": "ONE_TIME",
        "type": "NEW",
        "compulsory": True,
    },
    {"name": "Tuition Fee", "cycle": "PER_TERM", "type": "ALL", "compulsory": True},
    {"name": "Uniforms", "cycle": "ONE_TIME", "type": "NEW", "compulsory": True},
    {"name": "PTA", "cycle": "ONE_TIME", "type": "NEW", "compulsory": True},
    {"name": "File Jacket", "cycle": "ONE_TIME", "type": "NEW", "compulsory": True},
    {"name": "Maintenance", "cycle": "ONE_TIME", "type": "NEW", "compulsory": True},
    {"name": "Examination Fee", "cycle": "ONE_TIME", "type": "NEW", "compulsory": True},
    {
        "name": "Christmas/End of Term Party Fee",
        "cycle": "PER_TERM",
        "type": "ALL",
        "compulsory": True,
    },
    {
        "name": "Extension Class Fee",
        "cycle": "PER_TERM",
        "type": "ALL",
        "compulsory": False,
    },
]

ONE_TIME_AMOUNTS = {
    "Registration Form": Decimal("2000.00"),
    "Uniforms": Decimal("40000.00"),
    "PTA": Decimal("1000.00"),
    "File Jacket": Decimal("500.00"),
    "Maintenance": Decimal("1000.00"),
    "Examination Fee": Decimal("2500.00"),
}
CHRISTMAS_FEE = Decimal("5000.00")
EXTENSION_FEE = Decimal("10000.00")

# ---------------------------------------------------------------------------
# Staffing
# ---------------------------------------------------------------------------
TEACHERS = [
    ("Adaeze", "Okonkwo", "Primary"),
    ("Emeka", "Okafor", "Primary"),
    ("Funke", "Adeyemi", "Primary"),
    ("Tunde", "Bakare", "Primary"),
    ("Ngozi", "Eze", "Primary"),
    ("Samuel", "Adebayo", "Secondary"),
    ("Grace", "Obi", "Secondary"),
    ("Chinedu", "Nwosu", "Secondary"),
    ("Ibrahim", "Musa", "Secondary"),
    ("Fatima", "Bello", "Secondary"),
    ("Kayode", "Ogunleye", "Secondary"),
    ("Daniel", "Umeh", "Secondary"),
    ("Yemi", "Alabi", "Secondary"),
    ("Tobi", "Adewale", "Secondary"),
    ("Chiamaka", "Anya", "Secondary"),
    ("Bola", "Akinwunmi", "Secondary"),
    ("Sarah", "Eno", "Secondary"),
    ("Peter", "Obiadi", "Secondary"),
    ("Helen", "Ogundipe", "Secondary"),
    ("Femi", "Ajayi", "Secondary"),
    ("Uche", "Ibe", "Secondary"),
    ("Joseph", "Adeleke", "Secondary"),
    ("Ronke", "Oyelaran", "Secondary"),
    ("Dele", "Osun", "Secondary"),
    ("Kola", "Osho", "Secondary"),
    ("Amaka", "Uzo", "Secondary"),
    ("Bayo", "Fashola", "Secondary"),
    ("Chioma", "Nnamdi", "Secondary"),
    ("Segun", "Balogun", "Secondary"),
    ("Bose", "Kuti", "Secondary"),
    ("Olu", "Falade", "Secondary"),
    ("Rita", "Okafor", "Secondary"),
    ("John", "Adeosun", "Secondary"),
    ("Dorcas", "Eri", "Secondary"),
    ("Wale", "Ojo", "Secondary"),
    ("Bisi", "Lawal", "Secondary"),
    ("Hamza", "Suleiman", "Secondary"),
    ("Ify", "Egbuna", "Secondary"),
    ("Lanre", "Fagbemi", "Secondary"),
    ("Kemi", "Adeola", "Secondary"),
]

PRIMARY_CLASSES = {
    "Pre-Nursery",
    "Nursery 1",
    "Nursery 2",
    "Reception",
    "Primary 1",
    "Primary 2",
    "Primary 3",
    "Primary 4",
    "Primary 5",
}

# ---------------------------------------------------------------------------
# Designated test users (dev-only credentials)
# ---------------------------------------------------------------------------
TEST_ADMINS = [("demo_admin", "Demo", "Admin", "demo.admin@ghis.example")]
TEST_TEACHERS = [
    ("demo_teacher_01", "Samuel", "Adebayo", "demo.t1@ghis.example"),
    ("demo_teacher_02", "Grace", "Obi", "demo.t2@ghis.example"),
    ("demo_teacher_03", "Tobi", "Adewale", "demo.t3@ghis.example"),
    ("demo_teacher_04", "Chiamaka", "Anya", "demo.t4@ghis.example"),
    ("demo_teacher_05", "Femi", "Ajayi", "demo.t5@ghis.example"),
]
TEST_PARENTS = [
    ("demo_parent_01", "Olufunke", "Adewale", "demo.p1@ghis.example"),
    ("demo_parent_02", "Ibrahim", "Suleiman", "demo.p2@ghis.example"),
    ("demo_parent_03", "Grace", "Okonkwo", "demo.p3@ghis.example"),
    ("demo_parent_04", "Chioma", "Peter", "demo.p4@ghis.example"),
    ("demo_parent_05", "Yusuf", "Bello", "demo.p5@ghis.example"),
]
TEST_STUDENTS = [
    ("demo_student_01", "Kosi", "Okonkwo", "demo.s1@ghis.example"),
    ("demo_student_02", "Jide", "Adebayo", "demo.s2@ghis.example"),
    ("demo_student_03", "Zainab", "Musa", "demo.s3@ghis.example"),
    ("demo_student_04", "Amara", "Nwosu", "demo.s4@ghis.example"),
    ("demo_student_05", "Tolu", "Adeyemi", "demo.s5@ghis.example"),
]


class Command(BaseCommand):
    help = (
        "Seed the local dev database with a realistic ~500-student synthetic "
        "school dataset for manual MVP acceptance testing. Fresh-start feel "
        "(recent admissions, current session only). Idempotent."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Preview what would be created without writing anything.",
        )
        parser.add_argument(
            "--school-short-code",
            default="ghis",
            help="Short code of the school to seed (default: ghis).",
        )

    def handle(self, *args, **options):
        self.dry_run = options["dry_run"]
        self.verbosity = options["verbosity"]
        self.rng = random.Random(20261119)
        self.created = {}
        self.existing = {}
        self.warnings = []

        if self.dry_run:
            self.stdout.write(
                self.style.WARNING(
                    "DRY-RUN MODE — preview only, nothing will be written"
                )
            )

        with transaction.atomic():
            school = self._get_or_fail_school(options["school_short_code"])
            self._log(School, school, created=False)

            # 1. Current session + 3 terms
            session = self._setup_session(school)
            terms = self._setup_terms(school, session)
            session.is_current = True
            session.save()
            terms[CURRENT_TERM_INDEX].is_current = True
            terms[CURRENT_TERM_INDEX].save()

            # 2. Re-assert progression graph via the app mechanism (idempotent)
            self._configure_progression(school)

            # 3. Subjects (real Nigerian curriculum)
            subjects = self._setup_subjects(school)

            # 4. Offerings (all classes x current session)
            classes = list(SchoolClass.objects.filter(school=school).order_by("name"))
            offerings = self._ensure_offerings(school, classes, session)

            # 5. Class subjects
            class_subjects = self._setup_class_subjects(school, offerings, subjects)

            # 6. Teachers
            teachers = self._setup_teachers(school)
            self._setup_teacher_assignments(school, class_subjects, teachers)

            # 7. Users: admins, teachers, parents, students + profiles
            admins = self._setup_admin_users(school)
            teacher_users = [t["user"] for t in teachers]
            parent_pool = self._build_parent_pool(school)
            students, student_users, student_class_pk = self._setup_students(
                school, classes
            )

            # 8. Enrolments (current session only — fresh start)
            enrollments = self._enrol_students(
                school, students, student_class_pk, session, offerings
            )
            self.stdout.write(f"  enrolments: {len(enrollments)}")

            # 9. Guardian links
            guardian_links = self._setup_guardians(school, students, parent_pool)

            # 10. Fees
            fee_categories, fee_prices = self._setup_fees(
                school, session, terms, classes
            )

            # 11. Invoices (via real generation service) — current term only
            invoice_stats = self._generate_invoices(
                school, students, enrollments, terms[:1], fee_categories
            )

            # 12. Payments (real recording; balance computed by model)
            admin = self._first_admin(school)
            payment_stats = self._create_payments(school, admin, terms[:1])

            # 13. Scores — current term only
            score_stats = self._create_scores(
                school,
                students,
                enrollments,
                class_subjects,
                terms[:1],
            )

            # 14. Rankings + term results — current term
            ranking_stats = self._compute_rankings_and_results(
                school, class_subjects, terms[:1]
            )

            # 15. Publish current term results (visibility gate ON)
            published = self._publish_term_results(school, terms[0], score_stats)

            # 16. Designated test users
            test_users = self._create_test_users(
                school, admins, teacher_users, parent_pool, students
            )

            # 17. Optional notifications (real notify usage)
            self._seed_notifications(school, students[:10], terms[0])

        # Report (reads uncommitted state inside the atomic block)
        self._print_report(
            school,
            session,
            terms,
            classes,
            offerings,
            class_subjects,
            teachers,
            admins,
            teacher_users,
            parent_pool,
            students,
            student_users,
            guardian_links,
            enrollments,
            fee_categories,
            fee_prices,
            invoice_stats,
            payment_stats,
            score_stats,
            ranking_stats,
            published,
        )
        if self.warnings:
            self.stdout.write(self.style.WARNING("Warnings:"))
            for w in self.warnings:
                self.stdout.write("  - " + w)

        if self.dry_run:
            transaction.set_rollback(True)
            self.stdout.write(
                self.style.WARNING(
                    "\nDRY-RUN complete — transaction rolled back, nothing persisted."
                )
            )
            return

    # ------------------------------------------------------------------
    def _log(self, model, instance, created=True):
        name = model.__name__ if hasattr(model, "__name__") else str(model)
        self.created[name] = self.created.get(name, 0) + (1 if created else 0)
        self.existing[name] = self.existing.get(name, 0) + (0 if created else 1)

    def _get_or_fail_school(self, short_code):
        school = School.objects.filter(short_code=short_code).first()
        if school is None:
            school = School.objects.first()
        if school is None:
            raise CommandError("No school found. Create a school first.")
        return school

    def _first_admin(self, school):
        return (
            User.objects.filter(
                school=school, role=Roles.ADMIN, is_superuser=False
            ).first()
            or User.objects.filter(school=school, role=Roles.ADMIN).first()
        )

    def _wr(self, message):
        self.warnings.append(message)

    # ------------------------------------------------------------------
    # Session / terms
    # ------------------------------------------------------------------
    def _setup_session(self, school):
        name = "2026/2027 Academic Session"
        session = AcademicSession.objects.filter(school=school, name=name).first()
        created = session is None
        if session is None:
            session = AcademicSession.objects.create(
                school=school,
                name=name,
                start_date=date(2026, 9, 7),
                end_date=date(2027, 7, 31),
                is_current=True,
            )
        else:
            # Pre-existing session: extend end date so 3 terms fit (config only)
            if session.end_date < date(2027, 7, 31):
                session.end_date = date(2027, 7, 31)
                session.save()
        self._log(AcademicSession, session, created=created)
        return session

    def _setup_terms(self, school, session):
        terms = []
        for i, spec in enumerate(TERM_SPECS):
            term = Term.objects.filter(
                school=school, session=session, name=spec["name"]
            ).first()
            created = term is None
            if term is None:
                term = Term.objects.create(
                    school=school,
                    session=session,
                    name=spec["name"],
                    start_date=spec["start"],
                    end_date=spec["end"],
                    is_current=(i == CURRENT_TERM_INDEX),
                    results_published=False,
                )
            else:
                changed = False
                if term.start_date != spec["start"]:
                    term.start_date = spec["start"]
                    changed = True
                if term.end_date != spec["end"]:
                    term.end_date = spec["end"]
                    changed = True
                if term.is_current != (i == CURRENT_TERM_INDEX):
                    term.is_current = i == CURRENT_TERM_INDEX
                    changed = True
                if changed:
                    term.save()
            self._log(Term, term, created=created)
            terms.append(term)
        return terms

    # ------------------------------------------------------------------
    # Progression
    # ------------------------------------------------------------------
    def _configure_progression(self, school):
        stage_map = {}
        class_map = {}
        stages = {s.name: s for s in AcademicStage.objects.filter(school=school)}
        order = ["Nursery", "Primary", "Junior Secondary", "Senior Secondary"]
        for i, name in enumerate(order):
            stage = stages.get(name)
            nxt = stages.get(order[i + 1]) if i + 1 < len(order) else None
            if stage and nxt:
                stage_map[stage.pk] = nxt.pk
        for c in SchoolClass.objects.filter(school=school):
            if c.next_class_id:
                class_map[c.pk] = c.next_class_id
        try:
            cs, cc = update_progression_configuration(
                school,
                stage_mapping=stage_map,
                class_mapping=class_map,
            )
        except Exception as exc:  # pragma: no cover
            self._wr(f"progression configuration skipped: {exc}")
            cs, cc = 0, 0
        self.stdout.write(f"  progression: stages_changed={cs} classes_changed={cc}")

    # ------------------------------------------------------------------
    # Subjects
    # ------------------------------------------------------------------
    def _setup_subjects(self, school):
        subjects = {}
        all_subjects = PRIMARY_SUBJECTS + JSS_SUBJECTS + SS_SUBJECTS
        seen_codes = set()
        for name, code, pass_mark in all_subjects:
            if code in seen_codes:
                continue
            seen_codes.add(code)
            subj = Subject.objects.filter(school=school, code=code).first()
            created = subj is None
            if subj is None:
                subj = Subject.objects.create(
                    school=school,
                    name=name,
                    code=code,
                    pass_mark=pass_mark,
                )
            else:
                changed = False
                if subj.pass_mark != pass_mark:
                    subj.pass_mark = pass_mark
                    changed = True
                if changed:
                    subj.save()
            self._log(Subject, subj, created=created)
            subjects[name] = subj
        return subjects

    # ------------------------------------------------------------------
    # Offerings
    # ------------------------------------------------------------------
    def _ensure_offerings(self, school, classes, session):
        offerings = {}
        for c in classes:
            offering = ClassOffering.objects.filter(
                school=school,
                school_class=c,
                academic_session=session,
            ).first()
            created = offering is None
            if offering is None:
                offering = ClassOffering.objects.create(
                    school=school,
                    school_class=c,
                    academic_session=session,
                )
            self._log(ClassOffering, offering, created=created)
            offerings[c.pk] = offering
        return offerings

    # ------------------------------------------------------------------
    # Class subjects
    # ------------------------------------------------------------------
    def _setup_class_subjects(self, school, offerings, subjects):
        configs = {}
        for class_pk, offering in offerings.items():
            class_name = offering.school_class.name
            subject_names_entries = CURRICULUM_BY_CLASS.get(
                class_name, PRIMARY_SUBJECTS
            )
            for sname, code, pass_mark in subject_names_entries:
                subj = subjects[sname]
                cs = ClassSubject.objects.filter(
                    school=school,
                    class_offering=offering,
                    subject=subj,
                ).first()
                created = cs is None
                if cs is None:
                    cs = ClassSubject.objects.create(
                        school=school,
                        class_offering=offering,
                        subject=subj,
                        pass_mark=pass_mark,
                    )
                self._log(ClassSubject, cs, created=created)
                configs[(class_pk, sname)] = cs
        return configs

    # ------------------------------------------------------------------
    # Teachers
    # ------------------------------------------------------------------
    def _setup_teachers(self, school):
        teacher_objs = []
        for first, last, level in TEACHERS:
            username = f"{first.lower()}.{last.lower()}"
            user = User.objects.filter(school=school, username=username).first()
            created = user is None
            if user is None:
                user = User.objects.create_user(
                    username=username,
                    email=f"{username}@ghis.example",
                    password=DEMO_PASSWORD,
                    school=school,
                    role=Roles.TEACHER,
                    first_name=first,
                    last_name=last,
                    phone_number=self._fake_phone(),
                    must_change_password=False,
                )
            else:
                changed = False
                if user.role != Roles.TEACHER:
                    user.role = Roles.TEACHER
                    changed = True
                if user.school_id != school.pk:
                    user.school = school
                    changed = True
                if changed:
                    user.save()
            self._log(User, user, created=created)
            teacher_objs.append(
                {
                    "user": user,
                    "first": first,
                    "last": last,
                    "level": level,
                }
            )
        return teacher_objs

    def _setup_teacher_assignments(self, school, class_subjects, teachers):
        """Link one teacher (round-robin by level) to each class-subject config.

        Idempotent via the unique_together on (teacher, class_subject).
        """
        created = 0
        existing = 0
        primary_teachers = [t["user"] for t in teachers if t["level"] == "Primary"]
        secondary_teachers = [t["user"] for t in teachers if t["level"] == "Secondary"]
        for (class_pk, sname), config in class_subjects.items():
            class_name = config.class_offering.school_class.name
            pool = (
                primary_teachers
                if class_name in PRIMARY_CLASSES
                else secondary_teachers
            )
            if not pool:
                continue
            teacher = pool[(class_pk + hash(sname)) % len(pool)]
            obj, was_created = TeacherAssignment.objects.get_or_create(
                school=school,
                teacher=teacher,
                class_subject=config,
            )
            if was_created:
                created += 1
            else:
                existing += 1
        if created or existing:
            self.stdout.write(
                f"  teacher assignments: created={created} existing={existing}"
            )

    def _setup_admin_users(self, school):
        admins = []
        existing_admin = User.objects.filter(
            school=school,
            role=Roles.ADMIN,
            is_superuser=False,
        ).first()
        if existing_admin:
            admins.append(existing_admin)
            self._log(User, existing_admin, created=False)
        for first, last, email in [
            ("Demo", "Admin", "demo.admin@ghis.example"),
            ("Titilayo", "Afolabi", "demo.admin2@ghis.example"),
            ("Olumide", "Adesina", "demo.admin3@ghis.example"),
        ]:
            username = f"{first.lower()}.{last.lower()}"
            user = User.objects.filter(school=school, username=username).first()
            created = user is None
            if user is None:
                user = User.objects.create_user(
                    username=username,
                    email=email,
                    password=DEMO_PASSWORD,
                    school=school,
                    role=Roles.ADMIN,
                    first_name=first,
                    last_name=last,
                    phone_number=self._fake_phone(),
                    must_change_password=False,
                )
            else:
                changed = False
                if user.role != Roles.ADMIN:
                    user.role = Roles.ADMIN
                    changed = True
                if changed:
                    user.save()
            self._log(User, user, created=created)
            admins.append(user)
        return admins

    def _build_parent_pool(self, school):
        parents = []
        names = [
            ("Olufunke", "Adewale"),
            ("Ibrahim", "Suleiman"),
            ("Grace", "Okonkwo"),
            ("Chioma", "Peter"),
            ("Yusuf", "Bello"),
            ("Folashade", "Ogunleye"),
            ("Hauwa", "Abdullahi"),
            ("Nkem", "Okafor"),
            ("Temitope", "Ajayi"),
            ("Chidi", "Nwosu"),
            ("Bisi", "Lawal"),
            ("Aisha", "Yusuf"),
            ("Segun", "Balogun"),
            ("Rukaiya", "Musa"),
            ("Yetunde", "Adeyemi"),
            ("Chinonso", "Eri"),
            ("Kunle", "Osho"),
            ("Halima", "Idris"),
            ("Lanre", "Fagbemi"),
            ("Zainab", "Bello"),
            ("Gbenga", "Akinola"),
            ("Adaobi", "Umeh"),
            ("Olanrewaju", "Adeleke"),
            ("Maryam", "Hassan"),
            ("Tunde", "Bakare"),
            ("Funke", "Adeyemi"),
            ("Chima", "Adesina"),
        ]
        seen = set()
        for first, last in names:
            username = f"parent.{first.lower()}.{last.lower()}"
            if username in seen:
                continue
            seen.add(username)
            user = User.objects.filter(school=school, username=username).first()
            created = user is None
            if user is None:
                user = User.objects.create_user(
                    username=username,
                    email=f"{username}@ghis.example",
                    password=DEMO_PASSWORD,
                    school=school,
                    role=Roles.PARENT,
                    first_name=first,
                    last_name=last,
                    phone_number=self._fake_phone(),
                    must_change_password=False,
                )
            else:
                changed = False
                if user.role != Roles.PARENT:
                    user.role = Roles.PARENT
                    changed = True
                if changed:
                    user.save()
            self._log(User, user, created=created)
            parents.append(user)
        self.rng.shuffle(parents)
        return parents

    # ------------------------------------------------------------------
    # Students
    # ------------------------------------------------------------------
    def _setup_students(self, school, classes):
        students = []
        student_users = []
        student_class_pk = {}
        # Recent admissions: session start (2026-09-07) to today (2026-11-19)
        admission_from = date(2026, 9, 7)
        admission_to = date(2026, 11, 19)
        day_range = (admission_to - admission_from).days
        seq = 0
        for class_name, count in CLASS_COUNTS.items():
            school_class = next(c for c in classes if c.name == class_name)
            for _ in range(count):
                seq += 1
                gender = self.rng.choice([Student.MALE, Student.FEMALE])
                first = self.rng.choice(
                    MALE_FIRST if gender == Student.MALE else FEMALE_FIRST
                )
                last = self.rng.choice(SURNAMES)
                username = f"student.{first.lower()}.{last.lower()}.{seq:04d}"
                while User.objects.filter(school=school, username=username).exists():
                    seq += 1
                    username = f"student.{first.lower()}.{last.lower()}.{seq:04d}"
                user = User.objects.filter(school=school, username=username).first()
                user_created = user is None
                if user is None:
                    user = User.objects.create_user(
                        username=username,
                        email=f"{username}@ghis.example",
                        password=DEMO_PASSWORD,
                        school=school,
                        role=Roles.STUDENT,
                        first_name=first,
                        last_name=last,
                        phone_number=self._fake_phone(),
                        must_change_password=False,
                    )
                else:
                    changed = False
                    if user.role != Roles.STUDENT:
                        user.role = Roles.STUDENT
                        changed = True
                    if changed:
                        user.save()
                self._log(User, user, created=user_created)

                admission_number = f"GHIS-DEMO-{seq:04d}"
                student = Student.objects.filter(
                    school=school,
                    admission_number=admission_number,
                ).first()
                s_created = student is None
                if student is None:
                    status = self._weighted_choice(STATUS_WEIGHTS)
                    student_type = (
                        "NEW" if self.rng.random() < NEW_WEIGHT else "RETURNING"
                    )
                    admission_date = admission_from + timedelta(
                        days=self.rng.randint(0, day_range)
                    )
                    student = Student.objects.create(
                        school=school,
                        user=user,
                        admission_number=admission_number,
                        date_of_birth=self._dob_for_class(class_name),
                        gender=gender,
                        admission_date=admission_date,
                        status=status,
                        student_type=student_type,
                        state_of_origin=self.rng.choice(STATES),
                        local_government_area="Ikeja",
                    )
                self._log(Student, student, created=s_created)
                students.append(student)
                student_users.append(user)
                student_class_pk[student.pk] = school_class.pk
                if seq % 100 == 0:
                    self.stdout.write(
                        f"    ... {seq}/{TOTAL_STUDENTS} students created"
                    )
        return students, student_users, student_class_pk

    def _weighted_choice(self, weighted):
        r = self.rng.random() * sum(w for _, w in weighted)
        acc = 0
        for value, w in weighted:
            acc += w
            if r <= acc:
                return value
        return weighted[-1][0]

    def _dob_for_class(self, class_name):
        base = {
            "Pre-Nursery": 2022,
            "Reception": 2022,
            "Nursery 1": 2021,
            "Nursery 2": 2020,
            "Primary 1": 2019,
            "Primary 2": 2018,
            "Primary 3": 2017,
            "Primary 4": 2016,
            "Primary 5": 2015,
            "JSS1": 2013,
            "JSS2": 2012,
            "JSS3": 2011,
            "SS1": 2010,
            "SS2": 2009,
            "SS3": 2008,
        }[class_name]
        return date(
            base + self.rng.randint(0, 1),
            self.rng.randint(1, 12),
            self.rng.randint(1, 28),
        )

    def _fake_phone(self):
        return f"08{self.rng.randint(10, 99)}{self.rng.randint(1000000, 9999999)}"

    # ------------------------------------------------------------------
    # Enrolments
    # ------------------------------------------------------------------
    def _enrol_students(self, school, students, student_class_pk, session, offerings):
        enrollments = {}
        class_by_pk = {c.pk: c for c in SchoolClass.objects.filter(school=school)}
        for student in students:
            class_pk = student_class_pk.get(student.pk)
            if class_pk is None:
                self._wr(
                    f"No class recorded for {student.admission_number}; skipping enrolment"
                )
                continue
            school_class = class_by_pk.get(class_pk)
            offering = offerings.get(school_class.pk)
            if offering is None:
                self._wr(
                    f"No offering for {school_class.name}; skipping {student.admission_number}"
                )
                continue
            try:
                enrolment = confirm_enrolment(
                    student=student,
                    school_class=school_class,
                    session=session,
                )
            except Exception as exc:
                self._wr(f"enrolment failed for {student.admission_number}: {exc}")
                continue
            enrollments[(student.pk, session.pk)] = enrolment
        return enrollments

    # ------------------------------------------------------------------
    # Guardians
    # ------------------------------------------------------------------
    def _setup_guardians(self, school, students, parent_pool):
        links = []
        parent_idx = 0
        for student in students:
            n_guardians = self.rng.choices([1, 2], weights=[65, 35])[0]
            for g in range(n_guardians):
                guardian = parent_pool[parent_idx % len(parent_pool)]
                parent_idx += 1
                link = StudentGuardianLink.objects.filter(
                    school=school,
                    student=student,
                    guardian=guardian,
                ).first()
                created = link is None
                if link is None:
                    link = StudentGuardianLink.objects.create(
                        school=school,
                        student=student,
                        guardian=guardian,
                        relationship=self.rng.choice(
                            [
                                StudentGuardianLink.FATHER,
                                StudentGuardianLink.MOTHER,
                                StudentGuardianLink.GUARDIAN,
                                StudentGuardianLink.OTHER,
                            ]
                        ),
                        is_primary_contact=(g == 0),
                        occupation=self.rng.choice(OCCUPATIONS),
                        address=self._fake_address(),
                        authorized_pickup_person="",
                        other_phones=[],
                    )
                else:
                    changed = False
                    if link.is_primary_contact != (g == 0):
                        link.is_primary_contact = g == 0
                        changed = True
                    if changed:
                        link.save()
                self._log(StudentGuardianLink, link, created=created)
                links.append(link)
        # Ensure exactly one primary contact per student
        for student in students:
            primaries = StudentGuardianLink.objects.filter(
                school=school,
                student=student,
                is_primary_contact=True,
            )
            if primaries.count() == 0:
                first = StudentGuardianLink.objects.filter(
                    school=school,
                    student=student,
                ).first()
                if first:
                    first.is_primary_contact = True
                    first.save(update_fields=["is_primary_contact"])
            elif primaries.count() > 1:
                for p in primaries[1:]:
                    p.is_primary_contact = False
                    p.save(update_fields=["is_primary_contact"])
        return links

    def _fake_address(self):
        return f"{self.rng.randint(1, 99)} {self.rng.choice(['Adejoke', 'Awolowo', 'Muritala', 'Bode Thomas', 'Allen'])} Ave, Ikeja, Lagos"

    # ------------------------------------------------------------------
    # Fees
    # ------------------------------------------------------------------
    def _setup_fees(self, school, session, terms, classes):
        categories = {}
        for cat in FEE_CATEGORIES:
            c = FeeCategory.objects.filter(school=school, name=cat["name"]).first()
            created = c is None
            if c is None:
                c = FeeCategory.objects.create(
                    school=school,
                    name=cat["name"],
                    billing_cycle=cat["cycle"],
                    student_type=cat["type"],
                    is_compulsory=cat["compulsory"],
                )
            else:
                changed = False
                for f, v in [
                    ("billing_cycle", cat["cycle"]),
                    ("student_type", cat["type"]),
                    ("is_compulsory", cat["compulsory"]),
                ]:
                    if getattr(c, f) != v:
                        setattr(c, f, v)
                        changed = True
                if changed:
                    c.save()
            self._log(FeeCategory, c, created=created)
            categories[cat["name"]] = c

        stages = {s.name: s for s in AcademicStage.objects.filter(school=school)}
        class_objs = {c.name: c for c in SchoolClass.objects.filter(school=school)}
        prices = []

        # School-wide one-time NEW fees (term=None)
        for cat_name in [
            "Registration Form",
            "Uniforms",
            "PTA",
            "File Jacket",
            "Maintenance",
            "Examination Fee",
        ]:
            cat = categories[cat_name]
            p = FeePrice.objects.filter(
                school=school,
                scope=FeePrice.SCOPE_SCHOOL_WIDE,
                school_class=None,
                academic_stage=None,
                term=None,
                category=cat,
                student_type="NEW",
            ).first()
            created = p is None
            if p is None:
                p = FeePrice.objects.create(
                    school=school,
                    scope=FeePrice.SCOPE_SCHOOL_WIDE,
                    school_class=None,
                    academic_stage=None,
                    term=None,
                    category=cat,
                    amount=ONE_TIME_AMOUNTS[cat_name],
                    student_type="NEW",
                    is_active=True,
                )
            else:
                if p.amount != ONE_TIME_AMOUNTS[cat_name]:
                    p.amount = ONE_TIME_AMOUNTS[cat_name]
                    p.save()
            self._log(FeePrice, p, created=created)
            prices.append(p)

        # Christmas party fee (school-wide, per term)
        cat = categories["Christmas/End of Term Party Fee"]
        for term in terms:
            p = FeePrice.objects.filter(
                school=school,
                scope=FeePrice.SCOPE_SCHOOL_WIDE,
                school_class=None,
                academic_stage=None,
                term=term,
                category=cat,
                student_type="ALL",
            ).first()
            created = p is None
            if p is None:
                p = FeePrice.objects.create(
                    school=school,
                    scope=FeePrice.SCOPE_SCHOOL_WIDE,
                    school_class=None,
                    academic_stage=None,
                    term=term,
                    category=cat,
                    amount=CHRISTMAS_FEE,
                    student_type="ALL",
                    is_active=True,
                )
            else:
                if p.amount != CHRISTMAS_FEE:
                    p.amount = CHRISTMAS_FEE
                    p.save()
            self._log(FeePrice, p, created=created)
            prices.append(p)

        # Extension class fee (school-wide optional, per term)
        cat = categories["Extension Class Fee"]
        for term in terms:
            p = FeePrice.objects.filter(
                school=school,
                scope=FeePrice.SCOPE_SCHOOL_WIDE,
                school_class=None,
                academic_stage=None,
                term=term,
                category=cat,
                student_type="ALL",
            ).first()
            created = p is None
            if p is None:
                p = FeePrice.objects.create(
                    school=school,
                    scope=FeePrice.SCOPE_SCHOOL_WIDE,
                    school_class=None,
                    academic_stage=None,
                    term=term,
                    category=cat,
                    amount=EXTENSION_FEE,
                    student_type="ALL",
                    is_active=True,
                )
            else:
                if p.amount != EXTENSION_FEE:
                    p.amount = EXTENSION_FEE
                    p.save()
            self._log(FeePrice, p, created=created)
            prices.append(p)

        # Stage-wide tuition levy + class-specific tuition per term
        for class_name, cls in class_objs.items():
            stage = cls.academic_stage
            stage_cat = categories["Tuition Fee"]
            p = FeePrice.objects.filter(
                school=school,
                scope=FeePrice.SCOPE_STAGE,
                school_class=None,
                academic_stage=stage,
                term=None,
                category=stage_cat,
                student_type="ALL",
            ).first()
            created = p is None
            if p is None:
                p = FeePrice.objects.create(
                    school=school,
                    scope=FeePrice.SCOPE_STAGE,
                    school_class=None,
                    academic_stage=stage,
                    term=None,
                    category=stage_cat,
                    amount=Decimal("5000.00"),
                    student_type="ALL",
                    is_active=True,
                )
            else:
                if p.amount != Decimal("5000.00"):
                    p.amount = Decimal("5000.00")
                    p.save()
            self._log(FeePrice, p, created=created)
            prices.append(p)

            for term in terms[:1]:  # current term only — fresh start
                p = FeePrice.objects.filter(
                    school=school,
                    scope=FeePrice.SCOPE_CLASS,
                    school_class=cls,
                    academic_stage=None,
                    term=term,
                    category=stage_cat,
                    student_type="ALL",
                ).first()
                created = p is None
                if p is None:
                    p = FeePrice.objects.create(
                        school=school,
                        scope=FeePrice.SCOPE_CLASS,
                        school_class=cls,
                        academic_stage=None,
                        term=term,
                        category=stage_cat,
                        amount=TUITION_BY_CLASS[class_name],
                        student_type="ALL",
                        is_active=True,
                    )
                else:
                    if p.amount != TUITION_BY_CLASS[class_name]:
                        p.amount = TUITION_BY_CLASS[class_name]
                        p.save()
                self._log(FeePrice, p, created=created)
                prices.append(p)
        return categories, prices

    # ------------------------------------------------------------------
    # Invoices (real generation service)
    # ------------------------------------------------------------------
    def _generate_invoices(self, school, students, enrollments, terms, fee_categories):
        stats = {"generated": 0, "skipped": 0, "by_term": {}}
        enrol_by_student_session = {}
        for (student_pk, session_pk), enrolment in enrollments.items():
            enrol_by_student_session[(student_pk, session_pk)] = enrolment

        for term in terms:
            session = term.session
            generated = 0
            skipped = 0
            for student in students:
                enrolment = enrol_by_student_session.get((student.pk, session.pk))
                if enrolment is None:
                    continue
                if student.status != Student.ACTIVE:
                    skipped += 1
                    continue
                inv = generate_invoice_for_student(student, term)
                if inv is None:
                    skipped += 1
                else:
                    generated += 1
            stats["by_term"][term.pk] = {
                "term": term.name,
                "session": session.name,
                "generated": generated,
                "skipped": skipped,
            }
            stats["generated"] += generated
            stats["skipped"] += skipped
        return stats

    # ------------------------------------------------------------------
    # Payments (real recording; balance computed by model — never set manually)
    # ------------------------------------------------------------------
    def _create_payments(self, school, admin, terms):
        stats = {
            "created": 0,
            "by_status": {},
            "by_method": {},
            "invoices_paid": 0,
            "invoices_partial": 0,
            "invoices_unpaid": 0,
            "confirmed_total": Decimal("0.00"),
        }
        methods = [
            Payment.Method.CASH,
            Payment.Method.POS,
            Payment.Method.BANK_TRANSFER,
            Payment.Method.CARD,
        ]
        weights = [0.25, 0.25, 0.30, 0.20]

        invoices = []
        for term in terms:
            invoices.extend(
                Invoice.objects.filter(school=school, term=term).select_related(
                    "student"
                )
            )

        for invoice in invoices:
            student = invoice.student
            total = invoice.total_amount
            r = self.rng.random()
            if r < 0.50:
                payments = [(total, Payment.Status.CONFIRMED)]
                if total > Decimal("10000") and self.rng.random() < 0.4:
                    half = (total / 2).quantize(Decimal("0.01"))
                    payments = [
                        (half, Payment.Status.CONFIRMED),
                        (total - half, Payment.Status.CONFIRMED),
                    ]
            elif r < 0.72:
                part = (total * Decimal(self.rng.uniform(0.30, 0.75))).quantize(
                    Decimal("0.01")
                )
                payments = [(part, Payment.Status.CONFIRMED)]
            elif r < 0.82:
                payments = [(total, Payment.Status.PENDING)]
            elif r < 0.90:
                payments = [(total, Payment.Status.FAILED)]
            else:
                payments = []

            for amount, status in payments:
                method = self.rng.choices(methods, weights=weights)[0]
                reference = f"DEMO-{timezone.now().strftime('%Y%m%d')}-{self.rng.randint(100000, 999999)}"
                while Payment.objects.filter(
                    school=school, reference=reference
                ).exists():
                    reference = f"DEMO-{timezone.now().strftime('%Y%m%d')}-{self.rng.randint(100000, 999999)}"
                term = invoice.term
                paid_day = date.fromordinal(
                    self.rng.randint(
                        term.start_date.toordinal(), term.end_date.toordinal()
                    )
                )
                paid_on = timezone.make_aware(
                    datetime.combine(
                        paid_day,
                        dtime(hour=self.rng.randint(8, 17)),
                    )
                )
                payment = Payment.objects.filter(
                    school=school, reference=reference
                ).first()
                created = payment is None
                if payment is None:
                    payment = Payment.objects.create(
                        school=school,
                        invoice=invoice,
                        student=student,
                        amount=amount,
                        method=method,
                        reference=reference,
                        status=status,
                        paid_on=paid_on,
                        recorded_by=admin,
                        description=f"Fee payment - {term.name}",
                        paid_by_name=student.user.get_full_name(),
                        paid_by_relation="Student",
                        currency="NGN",
                    )
                    self._log(Payment, payment, created=created)
                stats["created"] += 1 if created else 0
                stats["by_status"][status] = stats["by_status"].get(status, 0) + 1
                stats["by_method"][method] = stats["by_method"].get(method, 0) + 1
                if status == Payment.Status.CONFIRMED:
                    stats["confirmed_total"] += amount

        all_inv = Invoice.objects.filter(school=school, term__in=terms)
        for inv in all_inv:
            b = inv.balance
            if b > 0:
                stats["confirmed_total"]  # no-op, keep
            if inv.status == "PAID":
                stats["invoices_paid"] += 1
            elif inv.status == "PARTIAL":
                stats["invoices_partial"] += 1
            else:
                stats["invoices_unpaid"] += 1
        return stats

    # ------------------------------------------------------------------
    # Scores
    # ------------------------------------------------------------------
    def _create_scores(self, school, students, enrollments, class_subjects, terms):
        stats = {"created": 0, "by_moderation": {}, "complete": 0, "incomplete": 0}
        admin = self._first_admin(school)
        maxima = school.score_component_maxima()
        test_max = maxima.get("test_1", 10)
        exam_max = maxima.get("exam_score", 70)

        student_class = {}
        for (student_pk, session_pk), enrolment in enrollments.items():
            student_class[student_pk] = enrolment.school_class_id

        for term in terms:
            session = term.session
            for student in students:
                if student.pk not in student_class:
                    continue
                class_pk = student_class[student.pk]
                if student.status != Student.ACTIVE and self.rng.random() > 0.5:
                    continue
                for (config_class_pk, sname), config in class_subjects.items():
                    if config_class_pk != class_pk:
                        continue
                    if config.class_offering.academic_session_id != session.pk:
                        continue
                    score = Score.objects.filter(
                        school=school,
                        student=student,
                        class_subject=config,
                        term=term,
                    ).first()
                    created = score is None
                    if score is None:
                        complete = self.rng.random() < 0.85
                        if complete:
                            t1 = min(self.rng.randint(4, 10), test_max)
                            t2 = min(self.rng.randint(4, 10), test_max)
                            t3 = min(self.rng.randint(4, 10), test_max)
                            exam = min(self.rng.randint(25, exam_max - 5), exam_max)
                        else:
                            t1 = (
                                self.rng.randint(4, 10)
                                if self.rng.random() < 0.7
                                else None
                            )
                            t2 = (
                                self.rng.randint(4, 10)
                                if self.rng.random() < 0.7
                                else None
                            )
                            t3 = None
                            exam = (
                                self.rng.randint(25, exam_max - 5)
                                if self.rng.random() < 0.6
                                else None
                            )
                            t1 = min(t1, test_max) if t1 is not None else None
                            t2 = min(t2, test_max) if t2 is not None else None
                            exam = min(exam, exam_max) if exam is not None else None
                        r2 = self.rng.random()
                        if r2 < 0.70:
                            mod = Score.MODERATION_APPROVED
                            mod_by = admin
                            mod_at = timezone.now()
                        elif r2 < 0.85:
                            mod = Score.MODERATION_PENDING
                            mod_by = None
                            mod_at = None
                        else:
                            mod = Score.MODERATION_REJECTED
                            mod_by = admin
                            mod_at = timezone.now()
                        entered_by = self._teacher_for_offering(school, config)
                        score = Score.objects.create(
                            school=school,
                            student=student,
                            class_subject=config,
                            term=term,
                            test_1=t1,
                            test_2=t2,
                            test_3=t3,
                            exam_score=exam,
                            entered_by=entered_by or admin,
                            moderation_status=mod,
                            moderated_by=mod_by,
                            moderated_at=mod_at,
                        )
                        self._log(Score, score, created=created)
                    stats["created"] += 1 if created else 0
                    stats["by_moderation"][score.moderation_status] = (
                        stats["by_moderation"].get(score.moderation_status, 0) + 1
                    )
                    if score.is_complete:
                        stats["complete"] += 1
                    else:
                        stats["incomplete"] += 1
        return stats

    def _teacher_for_offering(self, school, class_subject):
        ta = TeacherAssignment.objects.filter(
            school=school,
            class_subject=class_subject,
        ).first()
        return ta.teacher if ta else None

    # ------------------------------------------------------------------
    # Rankings & results
    # ------------------------------------------------------------------
    def _compute_rankings_and_results(self, school, class_subjects, terms):
        stats = {"positions_computed": 0, "term_results": 0}
        processed = set()
        for term in terms:
            session = term.session
            for (class_pk, sname), config in class_subjects.items():
                if config.class_offering.academic_session_id != session.pk:
                    continue
                key = (config.class_offering_id, term.pk)
                if key in processed:
                    continue
                processed.add(key)
                try:
                    stats["positions_computed"] += compute_positions(config, term)
                except Exception as exc:
                    self._wr(f"compute_positions failed for {config}: {exc}")
                try:
                    stats["term_results"] += compute_term_summary(
                        config.class_offering, term
                    )
                except Exception as exc:
                    self._wr(
                        f"compute_term_summary failed for {config.class_offering}: {exc}"
                    )
        return stats

    # ------------------------------------------------------------------
    # Publish results
    # ------------------------------------------------------------------
    def _publish_term_results(self, school, term, score_stats):
        student_ids = list(
            Score.objects.filter(school=school, term=term)
            .values_list("student_id", flat=True)
            .distinct()
        )
        term.results_published = True
        term.save(update_fields=["results_published"])
        notify_results_published(term, student_ids)
        return len(student_ids)

    # ------------------------------------------------------------------
    # Notifications (real notify usage)
    # ------------------------------------------------------------------
    def _seed_notifications(self, school, sample_students, term):
        admin = self._first_admin(school)
        if not admin:
            return
        for student in sample_students:
            guardian_link = StudentGuardianLink.objects.filter(
                school=school,
                student=student,
                is_primary_contact=True,
            ).first()
            recipients = [student.user]
            if guardian_link:
                recipients.append(guardian_link.guardian)
            notify_many(
                recipients=recipients,
                channel="IN_APP",
                subject="Welcome to the demo session",
                message=f"Welcome to {term.name}. This is a seeded demo notification.",
                reference=f"seed:welcome:{term.pk}",
            )

    # ------------------------------------------------------------------
    # Designated test users
    # ------------------------------------------------------------------
    def _create_test_users(self, school, admins, teacher_users, parent_pool, students):
        test_users = []
        created = []
        for username, first, last, email in TEST_ADMINS:
            user = User.objects.filter(school=school, username=username).first()
            if user is None:
                user = User.objects.create_user(
                    username=username,
                    email=email,
                    password=DEMO_PASSWORD,
                    school=school,
                    role=Roles.ADMIN,
                    first_name=first,
                    last_name=last,
                    phone_number=self._fake_phone(),
                    must_change_password=False,
                )
                created.append(username)
            test_users.append(("Administrator", username, first, last, email))
        for username, first, last, email in TEST_TEACHERS:
            user = User.objects.filter(school=school, username=username).first()
            if user is None:
                user = User.objects.create_user(
                    username=username,
                    email=email,
                    password=DEMO_PASSWORD,
                    school=school,
                    role=Roles.TEACHER,
                    first_name=first,
                    last_name=last,
                    phone_number=self._fake_phone(),
                    must_change_password=False,
                )
                created.append(username)
            test_users.append(("Teacher", username, first, last, email))
        for username, first, last, email in TEST_PARENTS:
            user = User.objects.filter(school=school, username=username).first()
            if user is None:
                user = User.objects.create_user(
                    username=username,
                    email=email,
                    password=DEMO_PASSWORD,
                    school=school,
                    role=Roles.PARENT,
                    first_name=first,
                    last_name=last,
                    phone_number=self._fake_phone(),
                    must_change_password=False,
                )
                created.append(username)
            test_users.append(("Parent", username, first, last, email))
        # Students: reuse existing student profiles whose names match, else create
        for username, first, last, email in TEST_STUDENTS:
            user = User.objects.filter(school=school, username=username).first()
            if user is None:
                stu = None
                for s in students:
                    if s.user.first_name == first and s.user.last_name == last:
                        stu = s
                        break
                if stu is None:
                    cls = SchoolClass.objects.filter(school=school, name="JSS1").first()
                    user = User.objects.create_user(
                        username=username,
                        email=email,
                        password=DEMO_PASSWORD,
                        school=school,
                        role=Roles.STUDENT,
                        first_name=first,
                        last_name=last,
                        phone_number=self._fake_phone(),
                        must_change_password=False,
                    )
                    Student.objects.create(
                        school=school,
                        user=user,
                        admission_number=f"GHIS-DEMO-{username[-1]}",
                        date_of_birth=date(2010, 1, 1),
                        gender=Student.MALE,
                        admission_date=date(2026, 9, 7),
                        status=Student.ACTIVE,
                        student_type="NEW",
                    )
                    created.append(username)
                else:
                    user = stu.user
            else:
                if not hasattr(user, "student_profile"):
                    cls = SchoolClass.objects.filter(school=school, name="JSS1").first()
                    Student.objects.create(
                        school=school,
                        user=user,
                        admission_number=f"GHIS-DEMO{username[-1]}",
                        date_of_birth=date(2010, 1, 1),
                        gender=Student.MALE,
                        admission_date=date(2026, 9, 7),
                        status=Student.ACTIVE,
                        student_type="NEW",
                    )
            test_users.append(("Student", username, first, last, email))
        self.stdout.write(
            f"  demo users created: {', '.join(created) if created else 'none (already existed)'}"
        )
        return test_users

    # ------------------------------------------------------------------
    # Report
    # ------------------------------------------------------------------
    def _print_report(
        self,
        school,
        session,
        terms,
        classes,
        offerings,
        class_subjects,
        teachers,
        admins,
        teacher_users,
        parent_pool,
        students,
        student_users,
        guardian_links,
        enrollments,
        fee_categories,
        fee_prices,
        invoice_stats,
        payment_stats,
        score_stats,
        ranking_stats,
        published,
    ):
        self.stdout.write("")
        self.stdout.write("=== SEED DEMO SCHOOL — REPORT ===")
        self.stdout.write(f"School: {school.name} ({school.short_code})")

        n_students = Student.objects.filter(school=school).count()
        n_guardians = User.objects.filter(school=school, role=Roles.PARENT).count()
        n_teachers = User.objects.filter(school=school, role=Roles.TEACHER).count()
        n_admins = User.objects.filter(school=school, role=Roles.ADMIN).count()
        self.stdout.write("")
        self.stdout.write("1. People")
        self.stdout.write(
            f"   Students: {n_students}  Guardians(parents): {n_guardians}  "
            f"Teachers: {n_teachers}  Administrators: {n_admins}"
        )
        by_status = {
            st[0]: Student.objects.filter(school=school, status=st[0]).count()
            for st in Student.STATUS_CHOICES
        }
        self.stdout.write(f"   Student statuses: {by_status}")
        by_type = {
            t: Student.objects.filter(school=school, student_type=t).count()
            for t in ("NEW", "RETURNING")
        }
        self.stdout.write(f"   Student types: {by_type}")

        self.stdout.write("")
        self.stdout.write("2. Academic structure")
        self.stdout.write(
            f"   Sessions: {AcademicSession.objects.filter(school=school).count()}  "
            f"Terms: {Term.objects.filter(school=school).count()}"
        )
        self.stdout.write(
            f"   Classes: {SchoolClass.objects.filter(school=school).count()}  "
            f"Offerings: {ClassOffering.objects.filter(school=school).count()}"
        )
        self.stdout.write(
            f"   Current session: {session.name} | Current term: {terms[0].name}"
        )

        n_subjects = Subject.objects.filter(school=school).count()
        n_cs = ClassSubject.objects.filter(school=school).count()
        n_ta = TeacherAssignment.objects.filter(school=school).count()
        self.stdout.write("")
        self.stdout.write("3. Subjects & teacher assignments")
        self.stdout.write(
            f"   Subjects: {n_subjects}  Class-subject configs: {n_cs}  "
            f"Teacher assignments: {n_ta}"
        )

        n_scores = Score.objects.filter(school=school).count()
        n_results = TermResult.objects.filter(school=school).count()
        self.stdout.write("")
        self.stdout.write("4. Scores & computed results")
        self.stdout.write(
            f"   Scores: {n_scores}  (complete {score_stats['complete']}, "
            f"incomplete {score_stats['incomplete']})"
        )
        self.stdout.write(f"   Moderation: {score_stats['by_moderation']}")
        self.stdout.write(
            f"   TermResults: {n_results}  Positions computed: "
            f"{ranking_stats['positions_computed']}  Summaries: {ranking_stats['term_results']}"
        )
        self.stdout.write(
            f"   Results published (Term 1): {published} recipients notified"
        )

        all_invoices = list(Invoice.objects.filter(school=school))
        all_payments = Payment.objects.filter(school=school)
        by_status = {
            ps[0]: all_payments.filter(status=ps[0]).count()
            for ps in Payment.Status.choices
        }
        by_method = {
            ms[0]: all_payments.filter(method=ms[0]).count()
            for ms in Payment.Method.choices
        }
        confirmed_total = sum(
            (p.amount for p in all_payments.filter(status=Payment.Status.CONFIRMED)),
            Decimal("0.00"),
        )
        outstanding = sum((inv.balance for inv in all_invoices), Decimal("0.00"))
        self.stdout.write("")
        self.stdout.write("5. Invoices & payments")
        self.stdout.write(
            f"   Invoices: {len(all_invoices)}  Payments: {all_payments.count()}"
        )
        self.stdout.write(f"   Payments by status: {by_status}")
        self.stdout.write(f"   Payments by method: {by_method}")
        paid = partial = unpaid = 0
        for inv in all_invoices:
            st = inv.status
            if st == "PAID":
                paid += 1
            elif st == "PARTIAL":
                partial += 1
            else:
                unpaid += 1
        self.stdout.write(
            f"   Invoice status: PAID={paid} PARTIAL={partial} UNPAID={unpaid}"
        )

        self.stdout.write("")
        self.stdout.write("6. Money")
        self.stdout.write(f"   Total confirmed income: NGN {confirmed_total:,.2f}")
        self.stdout.write(f"   Total outstanding balance: NGN {outstanding:,.2f}")

        self.stdout.write("")
        self.stdout.write("7. Students per class (current session)")
        for c in classes:
            n = ClassEnrollment.objects.filter(
                school=school,
                school_class=c,
                session=session,
                is_current=True,
            ).count()
            self.stdout.write(f"   {c.name}: {n}")

        self.stdout.write("")
        self.stdout.write("8. Records not generated / notes")
        if self.warnings:
            for w in self.warnings:
                self.stdout.write(f"   - {w}")
        else:
            self.stdout.write("   None — all planned records generated.")

        self.stdout.write("")
        self.stdout.write("=== END REPORT ===")
