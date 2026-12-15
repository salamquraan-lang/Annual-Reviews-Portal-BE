# Backend image for Aiven Runtime (or any container host).
# Settings come from environment variables; see deploy/README.md.
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    POETRY_VIRTUALENVS_CREATE=false

WORKDIR /app

RUN pip install "poetry==2.1.4"
COPY pyproject.toml poetry.lock ./
RUN poetry install --only main --no-root --no-interaction

COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app
COPY deploy/entrypoint.sh deploy/aiven-mysql-ca.pem ./deploy/
RUN chmod +x deploy/entrypoint.sh && useradd --create-home appuser && mkdir -p tmp && chown appuser tmp
USER appuser

EXPOSE 8000
CMD ["./deploy/entrypoint.sh"]
