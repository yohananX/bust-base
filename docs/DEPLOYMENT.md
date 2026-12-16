# Production Runbook

## Deployment topology

- **Web:** the Docker image runs `uvicorn school.asgi:application` on port 8000
  (see `Dockerfile`). `entrypoint.sh` waits for PostgreSQL, runs
  `migrate --noinput`, collects static files, then starts the web process.
- **Worker:** runs `python manage.py qcluster` with
  `SKIP_MIGRATE=1`/`SKIP_COLLECTSTATIC=1`, so migrations and static collection
  happen once per deployment (in `web`), not concurrently in both services.
  No `async_task` call sites currently exist; notification delivery is
  synchronous. Treat the worker as configured but idle.
- **Database:** `docker-compose.yml` runs PostgreSQL 16. The container is
  initialised from `POSTGRES_DB`/`POSTGRES_USER`/`POSTGRES_PASSWORD`, which must
  match `DATABASE_URL`.
- **Cache:** Redis 7, bound to `127.0.0.1:6379` in Compose. Redis is the Django
  cache; Django-Q2 uses the database ORM as its broker.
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

## Database Backups

### Manual Backup

```powershell
# SQLite (local/dev)
python manage.py backup_database

# PostgreSQL (production)
$env:DATABASE_URL='postgres://user:pass@host:5432/dbname'
python manage.py backup_database --compress
```

Backups are stored in `./backups/` by default. Use `--output-dir` to change location.

### Automated Backups

**Option A — Cron on host:**
```cron
0 2 * * * cd /app && python manage.py backup_database --compress >> /var/log/db-backup.log 2>&1
```

**Option B — Docker Compose scheduled task:**
Add a `backup` service to `docker-compose.yml`:
```yaml
backup:
  image: ghcr.io/your-org/bust-base:latest
  command: python manage.py backup_database --compress
  env_file: .env
  volumes:
    - media_data:/app/media
    - backup_data:/app/backups
  restart: unless-stopped
```
Then trigger via `docker compose exec backup python manage.py backup_database`.

**Option C — Managed DB backups:**
Use your cloud provider's automated PostgreSQL backups (RDS, Cloud SQL, Supabase, etc.).

---

## Database Restore

### List available backups

```powershell
# Local backups directory
dir backups\

# Docker volume
docker compose exec web dir /app/backups
```

### Restore from backup

**Important:** Restore overwrites the current database. All data since the backup will be lost.

```powershell
# SQLite (local/dev)
python manage.py restore_database backup_20260101_020000.sqlite3 --confirm

# PostgreSQL (production)
$env:DATABASE_URL='postgres://user:pass@host:5432/dbname'
python manage.py restore_database backup_20260101_020000.sql --confirm
```

### Post-restore steps

1. Run migrations if needed:
   ```powershell
   python manage.py migrate --noinput
   ```
2. Collect static files:
   ```powershell
   python manage.py collectstatic --noinput
   ```
3. Restart the `web` service (and `worker` if it is running):
   ```powershell
   docker compose up -d --force-recreate web worker
   ```
4. Verify `/health/` returns `{"status": "ok"}`

### What restore covers

- **Database data**: all tables, users, students, fees, payments, etc.
- **NOT covered**: media files (logos, receipts, proof images), static files, logs
- For full recovery, also backup the `media/` directory:
  ```powershell
  # Tar media directory alongside DB backup
  tar -czf backups/media_20260101.tar.gz media/
  ```

### Safety notes

- Always verify the backup file integrity before restoring
- Test restore procedure in staging first
- Keep at least 3 backup generations
- Store backups off-server (S3, GCS, separate host)
- The `--confirm` flag prevents accidental restores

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
14. Run migrations: `python manage.py migrate --noinput`
15. Collect static files: `python manage.py collectstatic --noinput`
16. Start `db`, `redis`, and `web` services. The `worker` service is optional
    until async tasks are added.
17. Verify `/health/` endpoint returns `{"status": "ok"}`
18. If the worker is running, confirm `python manage.py qcluster` is healthy;
    it currently has no async work to process.

---

## Rollback

1. Find the last good image tag in the registry (commit SHA tags are immutable).
2. Set that tag in `docker-compose.yml` (or `docker compose pull` the tag).
3. Recreate both services:
   ```powershell
   docker compose up -d --force-recreate web worker
   ```
4. Verify `/health/` and the worker log.
5. If the failed release included migrations, restore the pre-release database
   backup (see **Database Restore**) before rolling the image back.

## Caching

- **Development**: `locmem` cache backend (no Redis required)
- **Production**: Redis via `django-redis` at `REDIS_URL`
- Docker Compose includes a `redis` service on port `6379`
- Cache invalidation: restart `web` and `worker` services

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
- Queue: Django-Q2 is configured with `queue_limit=50`, but no async tasks are
  currently enqueued; notifications are synchronous.
- Payments: webhook logs in `fees_webhooklog` table
