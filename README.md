# BUST-BASE School Management Platform

BUST-BASE is a multi-tenant school management platform. Its current deployment
is **Grace House International School**; the product name and the tenant name are
not interchangeable.

BUST-BASE provides admin, teacher, parent, and student portals covering
academics, fees (Paystack), payroll, finance, inventory, extra lessons, and CSV
data import.

Django 6.1 · Python 3.12 · SQLite (dev) / PostgreSQL (prod) · HTMX + Tailwind ·
Paystack (payments) · Chart.js (parent dashboard).

## Quickstart (local dev)

```powershell
python -m venv venv; .\venv\Scripts\Activate
pip install -r requirements.txt
Copy-Item .env.example .env   # set SECRET_KEY, DEBUG=True, and
                             # DATABASE_URL=sqlite:///db.sqlite3 for local dev
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```

Optional demo data: `python manage.py seed_demo_school` (or the scripts under
`seed_data/`).

Docker (prod-like): `docker compose up --build` — PostgreSQL + Redis + web
(Uvicorn ASGI) + Django-Q2 worker. Copy `.env.production.example` to `.env`
first.

The Django-Q2 worker is configured, but there are currently no `async_task` call
sites; notification delivery is synchronous. Do not describe queued work as part
of the active runtime until tasks are actually enqueued.

## Architecture in 60 seconds

**Multi-tenancy.** Every business model inherits `core.TenantScopedModel`
(a `school` FK). Views scope by `school=request.school` (set by
`SchoolMiddleware`); superusers have `school=None` and are rejected from
tenant portals. Rule of thumb: no `school=` on a queryset is a bug —
see `tests/test_tenancy.py`.

| App | Owns |
|---|---|
| `accounts` | `User` (ADMIN/TEACHER/STUDENT/PARENT), login, `RoleRequiredMixin` |
| `core` | `TenantScopedModel`, `School`, `AcademicSession`, `Term` |
| `students` / `academics` | Enrollments, guardian links, scores, moderation, publishing |
| `fees` | Invoices, payments, Paystack webhook/verify, receipts |
| `notifications` | `notify()` / `notify_admins()` → `NotificationLog` (IN_APP bell) |
| `school_admin` | Admin portal (students, fees, results, settings) |
| `payroll` / `finance` / `inventory` / `lessons` / `data_import` | Payslips, expenditures, stock, extra lessons, CSV import |

**Fee pricing.** `FeePrice` is canonical. The legacy `FeeStructure` model has been
removed; `effective_fee_structures()` is only a compatibility helper that
resolves `FeePrice` rows. Scopes nest `SCHOOL_WIDE` → `LEVEL` → `CLASS`,
most-specific wins; `fees.pricing.resolve_prices(school, class, term)` is the
only resolver, with `FeePriceOverride` handling scholarships/discounts.

**Payments.** Webhook-first: `charge.success` → `_handle_charge_success`
(HMAC + amount tamper-check + idempotency), with a verify-endpoint fallback
(`confirm_payment_from_verify`). Both paths share one field mapper
(`_payment_kwargs_from_webhook`). Receipts are lazy + idempotent
(`issue_receipt`). Transfer payments stay PENDING until an admin confirms.

**Notifications.** `notify(recipient, channel, subject, message, reference)` —
one durable row per recipient; `IN_APP` rows power the bell (toast if online).
EMAIL/SMS are delivered synchronously and recorded as audit rows; failures are
stored as FAILED rather than raised. `notify_admins` is for action
items/exceptions only, never routine confirmations. References
(`payment-confirm:{id}`, `term-results:{id}`…) dedup retried webhooks.

**Results.** Scores enter PENDING → admin approves in moderation;
`Term.results_published` gates student/parent visibility.

## Testing

```powershell
python manage.py test            # full suite
python manage.py test fees       # one app
```

Mock Paystack with `unittest.mock.patch` (see `fees/tests.py`:
`WebhookSecurityTest`, `VerifyTransactionFallbackTest`). Portal-leakage
tests live in `tests/test_tenancy.py` — keep them green.

## Docs

All permanent documentation lives in `docs/`, indexed by `docs/README.md`:

| File | What |
|---|---|
| `docs/README.md` | Documentation index |
| `docs/CONTEXT.md` | Domain glossary, tenancy, notification and lessons context |
| `docs/DEPLOYMENT.md` | Docker/PostgreSQL production runbook |
| `docs/LAN_DEPLOYMENT.md` | Windows LAN/SQLite deployment (`DEBUG=True` is LAN-only) |
| `docs/CSV_IMPORT.md` | CSV templates, preview/confirm, and import recovery |
| `docs/ASSIGNMENT_WORKSPACE.md` | Administrator and teacher assignment workspace |
| `AGENTS.md` | Contributor and agent rules |

## Security notes

- `docker-compose.yml` binds Redis to localhost only — do not expose 6379.
- Dependabot + `pip-audit` track vulns on `requests`/`boto3`/`Pillow`
  (see `.github/`).
- Never commit `.env` or `backups/`; both are gitignored.
