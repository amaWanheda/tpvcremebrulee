import os
import tempfile

import pytest


_database_file = os.path.join(
    tempfile.gettempdir(),
    "tpv-superadmin-tests-{}.db".format(os.getpid())
)
os.environ["DATABASE_URL"] = "sqlite:///" + _database_file.replace("\\", "/")
os.environ["SECRET_KEY"] = "test-secret-" + ("x" * 48)
os.environ["SESSION_COOKIE_SECURE"] = "false"


@pytest.fixture(autouse=True)
def isolated_database():
    from app import app, db

    with app.app_context():
        db.session.remove()
        db.drop_all()
        db.create_all()
        yield
        db.session.remove()
        db.drop_all()


def pytest_sessionfinish(session, exitstatus):
    from app import app, db

    with app.app_context():
        db.session.remove()
        db.engine.dispose()
    for suffix in ("", "-wal", "-shm"):
        path = _database_file + suffix
        if os.path.exists(path):
            os.remove(path)
