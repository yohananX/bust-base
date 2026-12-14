"""
Initialize the class hierarchy and progression graph for the demo school.

Run this **before** the seed command to create the 15 core classes and link
them in the required progression chain.

Usage:
    python manage.py init_demo_structure
"""

from django.core.management.base import BaseCommand
from django.db import transaction
from core.models import School
from students.models import AcademicStage, SchoolClass
from students.progression import update_progression_configuration

CLASSES_IN_ORDER = [
    "Pre-Nursery",
    "Nursery 1",
    "Nursery 2",
    "Reception",
    "Primary 1",
    "Primary 2",
    "Primary 3",
    "Primary 4",
    "Primary 5",
    "JSS1",
    "JSS2",
    "JSS3",
    "SS1",
    "SS2",
    "SS3",
]

# Map class names to their academic stages
CLASS_STAGE_MAP = {
    "Pre-Nursery": "Nursery",
    "Nursery 1": "Nursery",
    "Nursery 2": "Nursery",
    "Reception": "Nursery",
    "Primary 1": "Primary",
    "Primary 2": "Primary",
    "Primary 3": "Primary",
    "Primary 4": "Primary",
    "Primary 5": "Primary",
    "JSS1": "Junior Secondary",
    "JSS2": "Junior Secondary",
    "JSS3": "Junior Secondary",
    "SS1": "Senior Secondary",
    "SS2": "Senior Secondary",
    "SS3": "Senior Secondary",
}


class Command(BaseCommand):
    help = "Create core classes and set up progression for the demo school."

    def handle(self, *args, **options):
        school = School.objects.filter(short_code="ghis").first()
        if not school:
            self.stdout.write(
                self.style.ERROR("School 'ghis' not found. Create the school first.")
            )
            return

        # Ensure stages exist
        stages = {}
        stage_order = [
            "Nursery",
            "Primary",
            "Junior Secondary",
            "Senior Secondary",
        ]
        for name in stage_order:
            stages[name], _ = AcademicStage.objects.get_or_create(
                school=school, name=name
            )

        # Link stage progression: Nursery → Primary → Junior Secondary → Senior Secondary
        previous_stage = None
        for name in stage_order:
            current_stage = stages[name]
            if previous_stage:
                if previous_stage.next_stage_id != current_stage.id:
                    previous_stage.next_stage = current_stage
                    previous_stage.save(update_fields=["next_stage_id"])
            previous_stage = current_stage
        # Last stage points to None
        if previous_stage and previous_stage.next_stage:
            previous_stage.next_stage = None
            previous_stage.save(update_fields=["next_stage_id"])

        # Create or get classes
        class_objs = {}
        for name in CLASSES_IN_ORDER:
            class_obj, _ = SchoolClass.objects.get_or_create(
                school=school,
                name=name,
                defaults={"academic_stage": stages[CLASS_STAGE_MAP[name]]},
            )
            class_objs[name] = class_obj

        # Link progression: next_class
        previous = None
        for name in CLASSES_IN_ORDER:
            current = class_objs[name]
            if previous:
                if previous.next_class_id != current.id:
                    previous.next_class = current
                    previous.save(update_fields=["next_class_id"])
            previous = current

        # Ensure the last class points to None
        if previous and previous.next_class:
            previous.next_class = None
            previous.save(update_fields=["next_class_id"])

        # Prepare class mapping for update_progression_configuration
        class_mapping = {
            cls.pk: cls.next_class_id
            for cls in SchoolClass.objects.filter(school=school)
        }

        try:
            update_progression_configuration(school, class_mapping=class_mapping)
            self.stdout.write(
                self.style.SUCCESS("Progression graph updated successfully.")
            )
        except Exception as exc:
            self.stdout.write(self.style.ERROR(f"Failed to update progression: {exc}"))

        self.stdout.write(self.style.SUCCESS("Demo class structure initialized."))
