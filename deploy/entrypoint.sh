#!/bin/sh
set -e

# A MySQL server that requires TLS (like Aiven's) is checked against a CA certificate. DATABASE_URL points at
# it with ?ssl_ca=...: deploy/aiven-mysql-ca.pem is the public CA of the Aiven project used for the demo, and
# MYSQL_CA_CERT (the PEM text) can give another one, written to /tmp/mysql-ca.pem.
if [ -n "$MYSQL_CA_CERT" ]; then
  printf '%s\n' "$MYSQL_CA_CERT" > /tmp/mysql-ca.pem
fi

alembic upgrade head

# Behind Aiven's HTTPS proxy: trust its X-Forwarded-* headers (TRUST_PROXY=true in the environment).
exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}" --proxy-headers --forwarded-allow-ips='*'
