# Deploying the backend in a container

`Dockerfile` builds the API. On start, `deploy/entrypoint.sh` runs the Alembic migrations and then serves the
app on port 8000 (or `PORT`).

## Environment variables

| Name | Example | Notes |
|---|---|---|
| `DATABASE_URL` | `mysql://USER:PASSWORD@HOST:PORT/employee_review?ssl_ca=/tmp/mysql-ca.pem` | Secret. Keep `?ssl_ca=...` for a MySQL server that requires TLS. |
| `MYSQL_CA_CERT` | `-----BEGIN CERTIFICATE-----...` | The CA certificate of the MySQL server, as text. Written to `/tmp/mysql-ca.pem` on start. |
| `JWT_ACCESS_SECRET` | 64 random characters | Secret. At least 32 characters. |
| `NODE_ENV` | `production` | Makes the refresh cookie `Secure`. |
| `APP_URL` | `https://frontend.example.com` | The frontend's address: used in email links and for CORS. |
| `TRUST_PROXY` | `true` | The app runs behind an HTTPS proxy. |
| `APP_TIMEZONE` | `Asia/Hebron` | Decides what "today" is. |
| `SMTP_HOST` etc. | empty | Without SMTP, emails are written inside the container and never sent. |
