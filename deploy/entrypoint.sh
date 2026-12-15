#!/bin/sh
set -e

# A MySQL server that requires TLS (like Aiven's) is checked against a CA certificate: deploy/aiven-mysql-ca.pem
# is the public CA of the Aiven project used for the demo, and MYSQL_CA_CERT (the PEM text) can give another one.
ca=/app/deploy/aiven-mysql-ca.pem
if [ -n "$MYSQL_CA_CERT" ]; then
  printf '%s\n' "$MYSQL_CA_CERT" > /tmp/mysql-ca.pem
  ca=/tmp/mysql-ca.pem
fi

# Aiven's service integration gives DATABASE_URL as mysql://...?ssl-mode=REQUIRED; PyMySQL takes ssl_ca instead.
case "$DATABASE_URL" in
  *ssl-mode=*)
    DATABASE_URL="${DATABASE_URL%%\?*}?ssl_ca=$ca"
    export DATABASE_URL
    ;;
esac

# Without a JWT_ACCESS_SECRET, use a random one: everyone is signed out when the app restarts.
if [ -z "$JWT_ACCESS_SECRET" ]; then
  JWT_ACCESS_SECRET=$(python -c 'import secrets; print(secrets.token_urlsafe(48))')
  export JWT_ACCESS_SECRET
  echo "JWT_ACCESS_SECRET is not set: using a random one until the app restarts."
fi

# Lets the audit log migration create its triggers, and loads deploy/demo_data.sql into an empty database
# when LOAD_DEMO_DATA=true. See deploy/prepare_database.py.
python -m deploy.prepare_database

alembic upgrade head

# Behind Aiven's HTTPS proxy: trust its X-Forwarded-* headers (TRUST_PROXY=true in the environment).
exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}" --proxy-headers --forwarded-allow-ips='*'
