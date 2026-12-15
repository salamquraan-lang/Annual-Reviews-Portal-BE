# Deploying the backend in a container

`Dockerfile` builds the API. On start, `deploy/entrypoint.sh` runs the Alembic migrations and then serves the
app on port 8000 (or `PORT`).

## Environment variables

| Name | Example | Notes |
|---|---|---|
| `DATABASE_URL` | `mysql://USER:PASSWORD@HOST:PORT/defaultdb?ssl_ca=/app/deploy/aiven-mysql-ca.pem` | Secret. `?ssl_ca=` names the CA certificate of a MySQL server that requires TLS. |
| `MYSQL_CA_CERT` | `-----BEGIN CERTIFICATE-----...` | Optional: another CA certificate, as text. Written to `/tmp/mysql-ca.pem` on start. `deploy/aiven-mysql-ca.pem` already holds the demo's. |
| `JWT_ACCESS_SECRET` | 64 random characters | Secret. At least 32 characters. |
| `NODE_ENV` | `production` | Makes the refresh cookie `Secure`. |
| `APP_URL` | `https://frontend.example.com` | The frontend's address: used in email links and for CORS. |
| `TRUST_PROXY` | `true` | The app runs behind an HTTPS proxy. |
| `APP_TIMEZONE` | `Asia/Hebron` | Decides what "today" is. |
| `SMTP_HOST` etc. | empty | Without SMTP, emails are written inside the container and never sent. |
