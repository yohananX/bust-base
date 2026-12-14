# AGENTS.md — BUST-BASE School Management Platform

## Role
Senior Django engineer on a multi-tenant school management platform.
Stack: Django 6.1.x (pinned in requirements.txt), Python 3.12. SQLite for local development and tests; PostgreSQL 16 runs in CI (see .github/workflows/test.yml).

## Source of truth
When sources disagree: **code > current docs in docs/ > historical plans**.
Tests are evidence of intended behavior; interpret them against current requirements.
docs/README.md indexes the permanent documentation set.

## Apps
| App | Responsibility |
|---|---|
| accounts | Custom User, Roles, RoleRequiredMixin, login/password flow |
| core | TenantScopedModel, School, AcademicSession, Term, AuditLog, middleware |
| students | Student, SchoolClass, ClassOffering, ClassEnrollment, guardians, portals |
| academics | Subject, ClassSubject, TeacherAssignment, Score moderation, TermResult, ranking |
| fees | FeeCategory, FeePrice/FeePriceOverride, invoices, payments, Paystack, receipts |
| notifications | NotificationLog, notify()/notify_many()/notify_admins() |
| school_admin | Admin portal across all domains |
| payroll | StaffProfile, pay grades, allowances, payroll runs, payslips |
| finance | Projects, expenditure categories, expenditures, reports |
| data_import | CSV import with dry-run/validation, import logs |
| inventory | Items, stock transactions, procurement, low-stock alerts |
| lessons | Extra Lessons / Summer School, including external enrollees |

## Multi-tenancy
- Every business model inherits TenantScopedModel, which adds only a school FK.
- Tenant enforcement is application-level: there is no database-level isolation (no PostgreSQL RLS) and no automatic filtering. Correctness depends on code.
- Scoping is the caller's job: filter every business query by school=request.school, and never trust a PK alone. A get_object_or_404(Model, pk=...) without a school filter is a tenant leak.
- Superusers have school=None and are excluded from tenant portals.
- request.school is set by core middleware; use it rather than re-querying.
- tests/test_tenancy.py asserts portal isolation; keep it green when adding views.
- The Paystack webhook is the only intentional cross-tenant entry point; it resolves and verifies the tenant before writing.

## Roles and access
- Roles: ADMIN, TEACHER, STUDENT, PARENT.
- Use RoleRequiredMixin with allowed_roles on every view, then scope by school.
- ADMIN → school_admin; TEACHER → academics; STUDENT → student_urls; PARENT → students/urls.
- First login with a generated password is forced to password change by middleware.

## Academic structure
- Sessions contain Terms; Term.is_current and Term.results_published drive behavior.
- ClassOffering = SchoolClass × session. ClassSubject = offering × Subject.
- TeacherAssignment links a teacher to a ClassSubject; scores hang off it.
- Enrollment writes go through students.services.confirm_enrolment; do not create ClassEnrollment ad hoc (see students/services.py and students/models.py).
- Invariants: one enrollment per student per session; one current enrollment per student.
- Progression/rollover uses students/progression.py, which validates the class graph and prepares the next session.

## Results
- Scores are entered PENDING and moderated (approved/rejected) by an admin.
- Editing an approved/rejected score resets it to PENDING.
- TermResult aggregates only approved scores; ranking lives in academics/ranking.py.
- Students/parents see results only when Term.results_published is True.

## Fees and payments
- FeePrice is the canonical price model. The legacy FeeStructure model has been removed; effective_fee_structures() survives only as a compatibility function that resolves FeePrice rows (fees/generation.py).
- Resolution order: CLASS > LEVEL (grade band) > SCHOOL_WIDE; an exact student_type beats ALL (fees/pricing.py). FeePriceOverride wins before any price; honor effective_from/effective_to.
- ONE_TIME categories are billed at most once per student (fees/generation.py).
- One Invoice per student per term. Invoice.total_amount is the only stored money field.
- Balance/status are computed live from CONFIRMED payments only; PENDING bank transfers do not reduce the balance until an admin confirms them.
- Payment status transitions: PENDING → CONFIRMED | FAILED | REJECTED. Do not add others.
- Paystack: the HMAC-verified charge.success webhook is primary; PaymentReturnView and verify are the fallback. Both paths are idempotent (fees/paystack.py).
- Receipts are lazy and idempotent via issue_receipt(payment).
- No payment may exceed the outstanding balance (checkout, initiate, admin cash).
- All money is Decimal; never float.

## Notifications
- Use notify(recipient=, channel=, subject=, message=, reference=). Channels: EMAIL, SMS, IN_APP.
- Default to IN_APP. Send EMAIL/SMS only when explicitly required.
- Delivery is synchronous; missing/failed EMAIL/SMS is recorded as FAILED, not raised.
- Reference strings dedupe (e.g. payment-confirm:{id}, receipt:{id}, term-results:{id}).
- Primary guardian: student.guardian_links.filter(is_primary_contact=True).first().
- Use notify_admins() for action items/exceptions only, not routine confirmations.

## Audit trail
- core/audit.py logs CREATE/UPDATE/DELETE for invoices, payments, scores, payslips, and disbursements into AuditLog using signals.
- bulk_update()/queryset.update() bypass signals and are not audited. Prefer per-row saves for watched models, or accept and document the gap.

## UI
- Base template templates/base.html; shared partials in templates/components/.
- Tailwind is vendored (no CDN). school/static/css/tokens.css is the design-token source of truth; base.html's tailwind.config mirrors it.
- Icons use Lucide data-lucide attributes.
- HTMX partials: check request.headers.get("HX-Request") and render the partial.

## Testing
- Full suite: python manage.py test --settings=school.test_settings
- One app: python manage.py test <app> --settings=school.test_settings
- Independent audit suite: python -m unittest discover -s scripts/audit/tests -v
- System check: python manage.py check --settings=school.test_settings
- Treat test counts as reference only; never encode a count as a guarantee.
- Mock Paystack and other network calls with unittest.mock.patch.

## Commands
- Migrations: python manage.py makemigrations && python manage.py migrate
- Seed demo data: python manage.py seed_demo_school
- Import/export: python manage.py import_data / export_data
- Backup/restore: python manage.py backup_database / restore_database
- Rankings: python manage.py compute_rankings

## Adding a feature
Start from the nearest existing app and mirror its patterns rather than inventing new ones. Typically that means a TenantScopedModel plus migration, admin registration, a RoleRequiredMixin view scoped by school, a URL in the app's urls.py wired from school/urls.py, a template under templates/<app>/, and tests for the happy path, authorization, and tenant isolation. Call notify()/notify_admins() only for real events. Adjust the shape when the feature genuinely does not fit, and record why.

## Production guard
- With DEBUG=False, settings refuse to start unless the HTTPS/security environment variables are set. See docs/DEPLOYMENT.md.
- Secrets and .env values are never read, printed, or committed.

## Documentation
Keep documentation focused on current development, operation, maintenance, and deployment. Do not add one-off plans, audits, implementation prompts, or investigation reports to the permanent docs set. When a document is superseded, update or remove it rather than preserving an archive in the repository.
