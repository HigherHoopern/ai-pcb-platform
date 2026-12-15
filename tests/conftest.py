"""Keep test accounts, their personal workspaces and billing separate from the running studio."""
import tempfile
from pathlib import Path

import pytest


def pytest_configure(config):
    # web.server bootstraps the admin and ledger at import time, during collection.
    from core import user_auth

    temp = tempfile.TemporaryDirectory(prefix="turbopcb-accounts-")
    config.add_cleanup(temp.cleanup)
    root = Path(temp.name)
    patch = pytest.MonkeyPatch()
    config.add_cleanup(patch.undo)
    patch.setattr(user_auth, "USERS_DB_FILE", str(root / "users.json"))
    patch.setattr(user_auth, "AUTH_SECRET_FILE", str(root / "auth_secret.key"))
    patch.setattr(user_auth, "USER_STATE_DIR", str(root / "user_state"))
    patch.setattr(user_auth, "USERS_WORKSPACES_ROOT", str(root / "workspaces" / "users"))
    patch.setenv("TURBOPCB_DB_PATH", str(root / "billing.db"))
