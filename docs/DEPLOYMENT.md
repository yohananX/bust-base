# Production Runbook

## Deployment topology

- **Web:** the Docker image runs `uvicorn school.asgi:application` on port 8000
  (see `Dockerfile`). `entrypoint.sh` waits for PostgreSQL, takes a pre-migration
  database + media backup when `migrate --check` reports pending migrations, runs
  `migrate --noinput`, ensures maintenance schedules, collects static files, then
  starts the web process. A failed backup or migration aborts startup; Compose
  caps restarts with `restart: on-failure:3` so the rollout stops instead of
  crash-looping.
- **Scheduler:** runs `python manage.py run_scheduler` with
  `SKIP_MIGRATE=1`/`SKIP_COLLECTSTATIC=1`, so migrations and static collection
  happen once per deployment (in `web`), not concurrently in both services. The
  scheduler wakes on a short poll interval and runs each daily maintenance task
  at most once per UTC day after its target hour: database + media backup at
  02:00 UTC and `compute_rankings` at 03:00 UTC. Notification delivery is
  synchronous. Compose starts it with `restart: unless-stopped`.
- **Database:** `docker-compose.yml` runs PostgreSQL 16. The container is
  initialised from `POSTGRES_DB`/`POSTGRES_USER`/`POSTGRES_PASSWORD`, which must
  match `DATABASE_URL`. The `web` image ships `postgresql-client-16`
  (`pg_dump`, `psql`, `pg_restore`), so backups and restores run in-container.
- **Backups:** the `backup_data` volume is mounted at `/app/backups` on both
  `web` and `scheduler`. It persists across `docker compose up --force-recreate`
  and container rebuilds, but is still host-local: copy backups off-host on a
  schedule (see **Database and Media Backups**).
- **Image tags:** `docker-compose.yml` references
  `ghcr.io/yohananx/bust-base:${IMAGE_TAG:-latest}`. Deploy and roll back by
  setting `IMAGE_TAG` to an immutable commit SHA and running `docker compose
  pull`. `build: .` remains available for local development.
- **Cache:** Redis 7 is the Django cache, bound to `127.0.0.1:6379` in Compose.
- **TLS:** Compose publishes the app on `127.0.0.1:8000`. A TLS-terminating
  reverse proxy on the host (Caddy, nginx, or a cloud load balancer) publishes
  443 and forwards to it. `SECURE_SSL_REDIRECT=True` does **not** create an
  HTTPS endpoint; without a proxy the app redirects to a port that is not
  listening. Set `SECURE_PROXY_SSL_HEADER=HTTP_X_FORWARDED_PROTO,https` so Django
  trusts the proxy's protocol header (leave it unset for direct TLS).
- **Health:** `/health/` is exempt from `SECURE_SSL_REDIRECT` so the container
  healthcheck can probe plain HTTP on `127.0.0.1:8000`.
- **Static files:** WhiteNoise serves `/static/` from the web container.
- The Windows LAN/SQLite path is separate; see `LAN_DEPLOYMENT.md`.

## CI/CD Pipeline

GitHub Actions workflows live in `.github/workflows/`.

### CI (`.github/workflows/test.yml`)
- Triggers: push to `main`/`master`, every pull request
- Jobs:
  - **test**: spins up PostgreSQL, installs deps, runs migrations, then `python manage.py test --verbosity=2`
  - **audit**: runs `pip-audit -r requirements.txt`
  - **lint**: runs `python manage.py check` and `py_compile` across Python files

### Deploy (`.github/workflows/deploy.yml`)
- Triggers: push to `main`, manual `workflow_dispatch`
- Builds Docker image and pushes to GitHub Container Registry (`ghcr.io`)
- Image tags: `<commit-sha>` and `latest`

### Required GitHub Secrets
- `GHCR_PAT`: token with `write:packages` for pushing to `ghcr.io`

---

## Database and Media Backups

`backup_database` writes three artifacts to `BACKUP_DIR` (default `./backups`;
`/app/backups` in Compose, backed by the `backup_data` volume):

- a database dump: PostgreSQL custom-format `backup_<timestamp>.dump` (written
  by `pg_dump --format=custom`) or SQLite `backup_<timestamp>.sqlite3` (copied
  through the sqlite3 backup API, so committed WAL pages are included);
- a `media_<timestamp>.tar.gz` snapshot of `MEDIA_ROOT` (skip with
  `--skip-media`);
- a `<artifact>.sha256` sidecar for each file. `restore_database` and
  `restore_media` verify the sidecar when present and abort on mismatch.

Files older than `BACKUP_RETENTION_DAYS` (default `30`; `0` disables pruning)
are deleted after each successful backup. Override per run with
`--retention-days`. Keep at least three backup generations and copy
`backup_data` off-host on a schedule; a volume on the same host does not
survive disk loss.

### Manual backup

```powershell
# SQLite (local/dev)
python manage.py backup_database

# PostgreSQL (production container; includes database + media)
docker compose exec web python manage.py backup_database --compress

# Database only
docker compose exec web python manage.py backup_database --skip-media
```

`--output-dir` overrides `BACKUP_DIR`. For PostgreSQL the custom archive is
already compressed; `--compress` selects maximum compression (`--compress=9`).

### Automated backup schedules

The `scheduler` service runs `python manage.py run_scheduler`, which loops on a
60-second poll (`--poll-seconds`) and runs each daily job at most once per UTC
day once its hour has passed:

- `daily-backup-and-media` (`core.tasks.scheduled_backup`, 02:00 UTC):
  runs `backup_database` (database + media + checksums + pruning).
- `daily-rankings-recompute` (`core.tasks.scheduled_rankings`, 03:00 UTC):
  runs `compute_rankings` as a full backfill; moderation changes already
  recompute incrementally.

Keep the `scheduler` service running for schedules to fire. It keeps its
"already ran today" state in memory, so a restart may re-run a job after its
scheduled hour. For manual runs use `python manage.py run_scheduler --once`.
For the off-host copy, schedule a host cron/rsync or use managed database
backups (RDS, Cloud SQL, Supabase) and object storage; the container backup
command only writes to `BACKUP_DIR`.

**Pre-migration backup:** when migrations are pending, `entrypoint.sh` runs
`backup_database` before `migrate --noinput`. If the dump fails, startup
aborts and `restart: on-failure:3` stops the rollout after three attempts.

---

## Database and Media Restore

**Important:** restore overwrites the current database (and merges restored
media files over `MEDIA_ROOT`). Stop writers first so no transaction or upload
is in flight:

```powershell
docker compose stop web scheduler
```

With `DEBUG=False`, restore commands additionally require
`ALLOW_PRODUCTION_RESTORE=1`. For local commands set
`$env:ALLOW_PRODUCTION_RESTORE='1'`; for `docker compose run` pass
`-e ALLOW_PRODUCTION_RESTORE=1`.

### List available backups

```powershell
# Local backups directory
dir backups\

# Docker volume (bypass the web entrypoint)
docker compose run --rm --no-deps --entrypoint ls web -l /app/backups
```

### Restore database

Use `--entrypoint python` so the web entrypoint does not migrate or take a new
backup while you are restoring over the database.

```powershell
# SQLite (local/dev) - .sqlite3 or .sqlite3.gz
python manage.py restore_database backup_20260101_020000.sqlite3 --confirm

# PostgreSQL (production container)
docker compose run --rm --no-deps --entrypoint python -e ALLOW_PRODUCTION_RESTORE=1 web manage.py restore_database backup_20260101_020000.dump --confirm

# Legacy plain SQL and gzip SQL are also accepted
docker compose run --rm --no-deps --entrypoint python -e ALLOW_PRODUCTION_RESTORE=1 web manage.py restore_database backup_20260101_020000.sql.gz --confirm
```

Restore verifies the `.sha256` sidecar, writes a safety backup
(`pre_restore_backup_*.dump|.sqlite3` in `BACKUP_DIR`), and applies PostgreSQL
dumps inside a single transaction (`pg_restore --single-transaction
--exit-on-error` for custom archives, `psql --single-transaction
ON_ERROR_STOP=1` for plain/gzip SQL). SQLite restores use the sqlite3 backup
API into the live database path. If the restore fails, the safety backup path
is printed.

### Restore media

```powershell
docker compose run --rm --no-deps --entrypoint python -e ALLOW_PRODUCTION_RESTORE=1 web manage.py restore_media media_20260101_020000.tar.gz --confirm
```

The archive is verified against its `.sha256` sidecar and extracted safely
into `MEDIA_ROOT` (`--media-root` overrides the destination). This recovers
passport photographs and bank-transfer proof images.

### Post-restore steps

1. Restart the stack:
   ```powershell
   docker compose up -d web scheduler
   ```
   The web entrypoint runs any migrations needed by the current image and
   starts the scheduler service.
2. Run collectstatic if serving static files from a fresh volume:
   ```powershell
   docker compose exec web python manage.py collectstatic --noinput
   ```
3. Verify `/health/` returns `{"status": "ok"}`.
4. Spot-check a student passport and a confirmed payment's transfer proof.

### What restore covers

- **Database data**: all tables, users, students, fees, payments, etc.
- **Media**: files from the `media_*.tar.gz` archive when restored with
  `restore_media`.
- **NOT covered**: static files (rebuilt by `collectstatic`), logs, Redis
  cache (restart clears it).

### Safety notes

- Restore checks the checksum sidecar automatically; do not edit backups or
  their `.sha256` files in place.
- Always stop `web` and `scheduler` before restoring.
- Test the restore procedure in staging first.
- Keep at least 3 backup generations and copy `backup_data` off-server.
- `--confirm` plus `ALLOW_PRODUCTION_RESTORE=1` (when `DEBUG=False`) prevent
  accidental production restores.

---

## Credential Setup Guide

### SECRET_KEY
```powershell
python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"
```

### Database
- Create a PostgreSQL database and user
- Set `DATABASE_URL` in `.env`
- Example: `postgres://bust_user:strong_password@db.example.com:5432/bustbase`
- With Compose, also set `POSTGRES_DB`, `POSTGRES_USER`, and `POSTGRES_PASSWORD`
  to the same values; the db container uses them to initialise and health-check.

### Paystack
1. Sign up at https://paystack.com
2. Go to Settings → Developers → API Keys
3. Copy live secret key (`sk_live_*`) and public key (`pk_live_*`)
4. Set in `.env`
5. With `DEBUG=False`, startup is refused when `PAYSTACK_SECRET_KEY` is empty,
   placeholder text, or only the provider prefix (`sk_live_`/`sk_test_`).

#### Payment reconciliation
Webhook signatures fail closed when the secret key is missing or a
placeholder. A Paystack `charge.success` (webhook or verify) that does not
match the stored `Payment.amount` or that would exceed the invoice's
outstanding balance never confirms and never issues a receipt. Instead the
row stays `PENDING` with `requires_review=True`; the review flag change is
recorded in `AuditLog`.

To resolve a flagged payment:
1. Open School Admin → Awaiting Confirmation (bank transfers and flagged
   Paystack payments are listed together).
2. Reconcile against the Paystack dashboard for the payment reference.
3. Either edit the payment amount to the verified, allowable amount and
   confirm it (confirmation clears the flag and issues a receipt), or reject
   it with a reason shown to the payer.
4. Never confirm more than the invoice's outstanding balance; cancel or
   refund the excess with Paystack directly.

### Brevo (Email)
1. Sign up at https://app.brevo.com
2. Go to SMTP & API → API Keys
3. Create a new API key
4. Set `BREVO_API_KEY` in `.env`
5. Verify your sender domain in Brevo

### AWS S3 (Optional)
1. Create S3 bucket
2. Create IAM user with S3 access
3. Get Access Key ID and Secret Access Key
4. Set `USE_S3=True` and AWS credentials in `.env`

### Sentry (Optional)
1. Sign up at https://sentry.io
2. Create a project
3. Copy DSN from Project Settings → Client Keys
4. Set `SENTRY_DSN` in `.env`

---

## Deployment Checklist

1. Copy `.env.production.example` to `.env` on your production server
2. Generate a real `SECRET_KEY` and set it in `.env` (placeholders are refused)
3. Set `DEBUG=False` in `.env`
4. Configure `ALLOWED_HOSTS` with your real domain(s) (`*` and localhost-only are refused)
5. Set `CSRF_TRUSTED_ORIGINS` to the same domains, with scheme (`https://…`)
6. Set `DATABASE_URL`, plus matching `POSTGRES_DB`/`POSTGRES_USER`/`POSTGRES_PASSWORD` for Compose
7. Add Paystack live keys (`sk_live_*`, `pk_live_*`); empty or placeholder keys block startup
8. Add Brevo API key from https://app.brevo.com/settings/keys/api-key
9. Configure `DEFAULT_FROM_EMAIL` with your verified domain
10. Confirm `SECURE_SSL_REDIRECT=True` and HSTS settings
11. Terminate TLS in front of the app and set
    `SECURE_PROXY_SSL_HEADER=HTTP_X_FORWARDED_PROTO,https` when a proxy is used
12. For S3 media: set `USE_S3=True` and AWS credentials (objects stay private;
    URLs are signed unless `AWS_QUERYSTRING_AUTH=False`)
13. For error monitoring: set `SENTRY_DSN`
14. Set `IMAGE_TAG` to the deployed commit SHA (or `latest` for a local build) and
    `BACKUP_RETENTION_DAYS` (default 30; `0` disables pruning).
15. Start `db`, `redis`, `web`, and `scheduler` services. The `web` entrypoint
    takes a pre-migration backup if needed, applies migrations, and collects
    static files. Keep `scheduler` running so scheduled backups and rankings
    run.
16. Verify `/health/` returns `{"status": "ok"}` and `docker compose exec web
    pg_dump --version` reports 16.x.
17. Run a manual backup (`docker compose exec web python manage.py backup_database`),
    confirm `backup_*.dump`, `media_*.tar.gz`, and `.sha256` files appear in the
    `backup_data` volume, and copy a backup off-host.

---

## Rollback

1. Find the last good commit-SHA image tag in the registry (SHA tags are immutable).
2. Set `IMAGE_TAG` to that tag in `.env` (or export it for the command).
3. Pull the exact image and recreate both services:
   ```powershell
   docker compose pull web scheduler
   docker compose up -d --force-recreate web scheduler
   ```
4. Verify `/health/` and the scheduler log.
5. If the failed release included migrations, stop `web`/`scheduler` and restore
   the pre-release database and media backups (see **Database and Media
   Restore**) before rolling the image back. The pre-migration backup taken by
   the entrypoint is in the `backup_data` volume (`/app/backups`).

## Caching

- **Development**: `locmem` cache backend (no Redis required)
- **Production**: Redis via `django-redis` at `REDIS_URL`
- Docker Compose includes a `redis` service on port `6379`
- Cache invalidation: restart `web` and `scheduler` services

## S3 / Media Storage

- Set `USE_S3=True` and configure `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_STORAGE_BUCKET_NAME`, `AWS_S3_REGION_NAME`
- Media files upload to `<bucket>.s3.amazonaws.com/media/`
- Objects are private by default (`AWS_DEFAULT_ACL=None`) and served through
  expiring signed URLs (`AWS_QUERYSTRING_AUTH=True`). Set
  `AWS_QUERYSTRING_AUTH=False` only for a deliberately public bucket.
- Static files remain on WhiteNoise / local storage
- Local fallback: `USE_S3=False` uses filesystem storage at `MEDIA_ROOT`

## Error Monitoring

- Set `SENTRY_DSN` to enable Sentry integration
- Optional: `SENTRY_ENVIRONMENT`, `SENTRY_TRACES_SAMPLE_RATE`, `SENTRY_PROFILES_SAMPLE_RATE`
- `send_default_pii=False` — no PII sent to Sentry
- Django exceptions, unhandled errors, and performance traces captured

---

## Monitoring

- Logs: structured JSON to stdout, captured by Docker/Kubernetes
- Health: `/health/` endpoint checks DB connectivity
- Maintenance: the `scheduler` service runs daily backups and ranking rebuilds;
  notifications are delivered synchronously.
- Payments: webhook logs in `fees_webhooklog` table
