"""Synthetic assignment workload used only by browser verification."""

from accounts.models import Roles, User
from academics.models import ClassSubject, Score, Subject, TeacherAssignment
from core.models import AcademicSession, School, Term
from students.models import ClassEnrollment, ClassOffering, SchoolClass, Student


def create_assignment_browser_fixture():
    school = School.objects.create(
        name="Grace House — synthetic UI fixtures", short_code="assignment-browser"
    )
    admin = User.objects.create_user(
        username="assignment-browser-admin",
        first_name="School",
        last_name="Admin",
        school=school,
        role=Roles.ADMIN,
    )
    teacher = User.objects.create_user(
        username="assignment-browser-teacher",
        first_name="Kaeside",
        last_name="Emeka",
        email="teacher@example.invalid",
        school=school,
        role=Roles.TEACHER,
    )
    peer = User.objects.create_user(
        username="assignment-browser-peer",
        first_name="Ada",
        last_name="Okon",
        email="ada@example.invalid",
        school=school,
        role=Roles.TEACHER,
    )
    session = AcademicSession.objects.create(
        school=school,
        name="2026/2027",
        start_date="2026-09-07",
        end_date="2027-07-16",
        is_current=True,
    )
    term = Term.objects.create(
        school=school,
        session=session,
        name="First Term",
        start_date="2026-09-07",
        end_date="2026-12-11",
        is_current=True,
    )
    subjects = [
        Subject.objects.create(school=school, name=name, code=code)
        for name, code in (
            ("Mathematics", "MTH"),
            ("English Studies", "ENG"),
            ("Basic Science", "BS"),
            ("Diction", "DICT"),
            ("French", "FREN"),
            ("Christian Religious Studies", "CRS"),
            ("Citizenship and Social Studies", "CSS"),
            ("Cultural and Creative Arts", "CCA"),
            ("Physical and Health Education", "PHE"),
        )
    ]
    offerings = {}
    for index, name in enumerate(
        (
            "Pre-Nursery",
            "Reception",
            "Nursery 1",
            "Nursery 2",
            "Basic 1",
            "Basic 2",
            "Basic 3",
            "Basic 4",
            "Basic 5",
            "JSS1",
            "JSS2",
            "JSS3",
            "SS1",
        )
    ):
        school_class = SchoolClass.objects.create(school=school, name=name)
        offering = ClassOffering.objects.create(
            school=school, school_class=school_class, academic_session=session
        )
        offerings[name] = offering
        configurations = []
        for subject in subjects:
            configuration = ClassSubject.objects.create(
                school=school, class_offering=offering, subject=subject, pass_mark=40
            )
            configurations.append(configuration)
            TeacherAssignment.objects.create(
                school=school, teacher=teacher, class_subject=configuration
            )
        if name == "Basic 1":
            TeacherAssignment.objects.create(
                school=school, teacher=peer, class_subject=configurations[0]
            )
        if name == "Pre-Nursery":
            continue
        for pupil_index in range(2):
            user = User.objects.create_user(
                username=f"ui-pupil-{index}-{pupil_index}",
                first_name="Demo",
                last_name=f"Pupil {index}-{pupil_index}",
                school=school,
                role=Roles.STUDENT,
            )
            student = Student.objects.create(
                school=school,
                user=user,
                admission_number=f"UI{index:02}{pupil_index}",
                date_of_birth="2015-01-01",
                gender=Student.MALE,
                admission_date="2026-09-07",
            )
            ClassEnrollment.objects.create(
                school=school,
                student=student,
                school_class=school_class,
                class_offering=offering,
                session=session,
            )
            Score.objects.create(
                school=school,
                student=student,
                class_subject=configurations[0],
                term=term,
                test_1=8,
                test_2=7,
                test_3=9,
                exam_score=60,
                entered_by=teacher,
            )
    return {
        "school": school,
        "admin": admin,
        "teacher": teacher,
        "peer": peer,
        "session": session,
        "term": term,
        "subjects": subjects,
        "offerings": offerings,
    }
