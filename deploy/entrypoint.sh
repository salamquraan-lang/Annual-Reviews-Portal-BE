#!/bin/sh
set -e

# Aiven MySQL only accepts TLS connections signed by the project's own CA. Its certificate is given in
# MYSQL_CA_CERT (the PEM text) and DATABASE_URL points at the file with ?ssl_ca=/tmp/mysql-ca.pem.
if [ -n "$MYSQL_CA_CERT" ]; then
  printf '%s\n' "$MYSQL_CA_CERT" > /tmp/mysql-ca.pem
fi

alembic upgrade head

# Behind Aiven's HTTPS proxy: trust its X-Forwarded-* headers (TRUST_PROXY=true in the environment).
exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}" --proxy-headers --forwarded-allow-ips='*'
