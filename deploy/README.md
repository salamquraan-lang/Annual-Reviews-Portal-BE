# Deploying the backend in a container

`Dockerfile` builds the API. On start, `deploy/entrypoint.sh` runs the Alembic migrations and then serves the
app on port 8000 (or `PORT`).

## Environment variables

| Name | Example | Notes |
|---|---|---|
| `DATABASE_URL` | `mysql://USER:PASSWORD@HOST:PORT/defaultdb?ssl_ca=/app/deploy/aiven-mysql-ca.pem` | Secret. `?ssl_ca=` names the CA certificate of a MySQL server that requires TLS. Aiven's `?ssl-mode=REQUIRED` form (from connecting the MySQL service) is turned into that on start. |
| `MYSQL_CA_CERT` | `-----BEGIN CERTIFICATE-----...` | Optional: another CA certificate, as text. Written to `/tmp/mysql-ca.pem` on start. `deploy/aiven-mysql-ca.pem` already holds the demo's. |
| `JWT_ACCESS_SECRET` | 64 random characters | Secret. At least 32 characters. Without it, a random one is made on each start (everyone is signed out on restart). |
| `NODE_ENV` | `production` | Makes the refresh cookie `Secure`. |
| `APP_URL` | `https://frontend.example.com` | The frontend's address: used in email links and for CORS. |
| `TRUST_PROXY` | `true` | The app runs behind an HTTPS proxy. |
| `APP_TIMEZONE` | `Asia/Hebron` | Decides what "today" is. |
| `LOAD_DEMO_DATA` | `true` | Loads `deploy/demo_data.sql` (mock people, see the demo logins file) into an empty database on start. |
| `RESET_DEMO_PASSWORDS` | `true` | On every start, sets the demo accounts' passwords to `admin123` (admins) and `emp123` (everyone else). |
| `SKIP_EMAIL_VERIFICATION` | `true` | Demo without email: a sign-up (or a resend of the verification email) verifies the account at once. |
| `SMTP_HOST` etc. | empty | Without SMTP, emails are written inside the container and never sent. |
