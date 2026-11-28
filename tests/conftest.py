import os
import tempfile
from pathlib import Path

# Settings are read at import time, so the test environment must be set up
# before anything from `app` is imported. Tests never touch the real .env/storage.
_TMP = Path(tempfile.mkdtemp(prefix="dersnotu-tests-"))
os.environ["SECRET_KEY"] = "test-secret-key-that-is-long-enough-0123456789"
os.environ["DEBUG"] = "false"
os.environ["DATABASE_URL"] = f"sqlite:///{(_TMP / 'app.db').as_posix()}"
os.environ["STORAGE_DIR"] = str(_TMP / "storage")

import pytest  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402

from app.db import Base, build_engine  # noqa: E402


@pytest.fixture
def db(tmp_path) -> Session:
    """A fresh, empty database for each test."""
    engine = build_engine(f"sqlite:///{(tmp_path / 'test.db').as_posix()}")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()
