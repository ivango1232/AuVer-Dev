import hashlib
import hmac
import os
import sys

import psycopg


def application_env(source):
    password = hmac.new(source["PGPASSWORD"].encode(), b"auver_app", hashlib.sha256).hexdigest()
    return dict(source, PGUSER="auver_app", PGPASSWORD=password)


if __name__ == "__main__":
    env = application_env(os.environ)
    with psycopg.connect(autocommit=True) as db:
        db.pgconn.change_password(b"auver_app", env["PGPASSWORD"].encode())
    os.execve(sys.executable, [sys.executable, "-m", "uvicorn", "app.main:app",
                              "--host", "0.0.0.0", "--port", "8000", "--no-server-header"], env)
