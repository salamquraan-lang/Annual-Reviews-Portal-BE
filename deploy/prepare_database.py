"""Gets the database ready before the migrations run.

1. Lets the migration create the audit log's triggers: with binary logging on (as on Aiven), MySQL refuses
   CREATE TRIGGER from a user without SUPER unless log_bin_trust_function_creators is on (error 1419).
2. With LOAD_DEMO_DATA=true, loads deploy/demo_data.sql into an empty database (first start of a demo).
   A database that already has tables is never touched, so a restart keeps its data.
3. With RESET_DEMO_PASSWORDS=true, sets the demo accounts' passwords on every start: admin123 for admins
   and super admins, emp123 for everyone else. Only the demo's own addresses are touched.
"""

import os
from pathlib import Path

import pymysql
from pymysql.constants import CLIENT
from sqlalchemy.engine import make_url

from app.config import get_settings

# bcrypt hashes of the demo passwords: "admin123" (admins) and "emp123" (managers and employees).
ADMIN_PASSWORD_HASH = "$2b$12$GsCtPqaJgv2CM3vHH.8eNO/tF4pSSWNHfq.p8jXY74gHtv1l6ix0O"
OTHER_PASSWORD_HASH = "$2b$12$cYfNVRrZpU/28/WapDsaGeEB/wCI91ZnPiMcObutR2YCFnsewpR72"
DEMO_EMAILS = "email LIKE '%%@example.test' OR email LIKE '%%@mail.com'"  # %% for PyMySQL's formatting


def main() -> None:
    url = make_url(get_settings().database_url)
    query = dict(url.query)
    connection = pymysql.connect(
        host=url.host,
        port=url.port or 3306,
        user=url.username,
        password=url.password,
        database=url.database,
        ssl={"ca": query["ssl_ca"]} if "ssl_ca" in query else None,
        charset="utf8mb4",
        client_flag=CLIENT.MULTI_STATEMENTS,
    )
    with connection, connection.cursor() as cursor:
        try:
            cursor.execute("SET GLOBAL log_bin_trust_function_creators = 1")
            print("Database: log_bin_trust_function_creators is on.")
        except pymysql.MySQLError as error:
            print(
                f"Database: could not turn on log_bin_trust_function_creators ({error.args[0]})."
            )

        if os.environ.get("LOAD_DEMO_DATA") == "true":
            load_demo_data(cursor)
            connection.commit()
        if os.environ.get("RESET_DEMO_PASSWORDS") == "true":
            reset_demo_passwords(cursor)
            connection.commit()


def load_demo_data(cursor) -> None:
    cursor.execute("SHOW TABLES")
    if cursor.fetchall():
        print("Demo data: the database already has tables, nothing loaded.")
        return
    cursor.execute(
        Path(__file__).with_name("demo_data.sql").read_text(encoding="utf-8")
    )
    while cursor.nextset():
        pass
    cursor.execute("SELECT COUNT(*) FROM users")
    print(f"Demo data loaded: {cursor.fetchone()[0]} users.")


def reset_demo_passwords(cursor) -> None:
    admins = cursor.execute(
        "UPDATE users SET password_hash = %s, must_change_password = 0 "
        f"WHERE role IN ('admin', 'super_admin') AND ({DEMO_EMAILS})",
        (ADMIN_PASSWORD_HASH,),
    )
    others = cursor.execute(
        "UPDATE users SET password_hash = %s, must_change_password = 0 "
        f"WHERE role IN ('manager', 'employee') AND ({DEMO_EMAILS})",
        (OTHER_PASSWORD_HASH,),
    )
    print(f"Demo passwords set: {admins} admins (admin123), {others} others (emp123).")


if __name__ == "__main__":
    main()
