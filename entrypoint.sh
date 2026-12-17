#!/bin/bash
set -e

if [ "${DATABASE_URL#postgres}" != "$DATABASE_URL" ]; then
    echo "Waiting for PostgreSQL..."
    python -c "
import os, psycopg2, sys, time

attempts = int(os.environ.get('DB_WAIT_ATTEMPTS', '60'))
for attempt in range(1, attempts + 1):
    try:
        psycopg2.connect(os.environ['DATABASE_URL'])
        break
    except Exception:
        if attempt == attempts:
            print('PostgreSQL did not become ready in time.', file=sys.stderr)
            sys.exit(1)
        time.sleep(1)
"
    echo "PostgreSQL is ready."
else
    echo "DATABASE_URL is not PostgreSQL; skipping database wait."
fi

# Ensure media and static directories exist.
# NOTE: no chown here - the container runs as non-root `appuser` (see Dockerfile),
# so chown would always fail with "Operation not permitted" and, with `set -e`,
# kill the container before migrations. Ownership is set at build time and
# preserved via named volumes (see docker-compose.yml). WhiteNoise serves
# /static/ directly from Django, so no host bind-mount is required.
mkdir -p /app/media /app/staticfiles /app/backups

# Migrations and collectstatic must run once per deployment, not once per
# process. The web service owns both; the worker sets the SKIP_* flags.
# Before applying pending migrations, take a durable pre-migration backup
# (database + media). If the backup or migration fails, `set -e` stops the
# rollout instead of leaving a half-migrated database with no dump.
if [ "${SKIP_MIGRATE:-0}" != "1" ]; then
    if ! python manage.py migrate --check >/dev/null 2>&1; then
        echo "Pending migrations detected; creating pre-migration backup..."
        python manage.py backup_database
    fi
    echo "Applying database migrations..."
    python manage.py migrate --noinput
    if [ "${SKIP_SCHEDULES:-0}" != "1" ]; then
        echo "Ensuring maintenance schedules..."
        python manage.py setup_schedules
    fi
else
    echo "Skipping migrations (SKIP_MIGRATE=1)."
fi

if [ "${SKIP_COLLECTSTATIC:-0}" != "1" ]; then
    echo "Collecting static files..."
    python manage.py collectstatic --noinput
else
    echo "Skipping collectstatic (SKIP_COLLECTSTATIC=1)."
fi

# Execute the command passed to the container
exec "$@"
