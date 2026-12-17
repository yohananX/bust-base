FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV DEBUG=False

# libpq: psycopg2 | pango/cairo/gdk-pixbuf: WeasyPrint PDF rendering | fonts: PDF text
# postgresql-client-16 from PGDG provides pg_dump/psql/pg_restore matching the
# PostgreSQL 16 server used in docker-compose.yml.
RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends \
        ca-certificates curl gnupg libpq-dev gcc \
        libpango-1.0-0 libpangoft2-1.0-0 libcairo2 libgdk-pixbuf-2.0-0 libharfbuzz-subset0 \
        fonts-dejavu-core; \
    install -d /usr/share/postgresql-common/pgdg; \
    curl -fsSL https://www.postgresql.org/media/keys/ACCC4CF8.asc \
        | gpg --dearmor -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.gpg; \
    . /etc/os-release; \
    echo "deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.gpg] https://apt.postgresql.org/pub/repos/apt ${VERSION_CODENAME}-pgdg main" \
        > /etc/apt/sources.list.d/pgdg.list; \
    apt-get update; \
    apt-get install -y --no-install-recommends postgresql-client-16; \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Static collection only needs Django settings, not production credentials.
# Runtime production checks remain enforced when the container starts.
RUN DEBUG=True SECRET_KEY=build-only-not-a-runtime-secret ALLOWED_HOSTS=* \
    python manage.py collectstatic --noinput

RUN mkdir -p /app/media /app/staticfiles /app/backups && addgroup --system --gid 1001 appgroup && adduser --system --uid 1001 --gid 1001 appuser && chown -R appuser:appgroup /app
USER appuser

EXPOSE 8000
ENTRYPOINT ["/app/entrypoint.sh"]
CMD ["uvicorn", "school.asgi:application", "--host", "0.0.0.0", "--port", "8000", "--workers", "4"]
