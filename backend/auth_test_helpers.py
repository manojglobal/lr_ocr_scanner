"""Isolated, in-memory login session for tests (never touches sessions.json / users.json)."""
import time
import uuid
from contextlib import contextmanager
from unittest.mock import patch

import auth_service


@contextmanager
def test_session(mobile: str = "9876543210", user_id: str = "test-user-1", name: str = "Test User", role: str = "operator"):
    token = f"test-{uuid.uuid4().hex}"
    entry = {
        "token": token, "mobile": mobile, "user_id": user_id, "name": name, "role": role,
        "expires_at_epoch": time.time() + 3600,
    }
    users = {mobile: {"mobile": mobile, "user_id": user_id, "name": name, "role": role}}
    with patch.object(auth_service, "_load_users", return_value=users), \
         patch.object(auth_service, "_load_sessions", return_value={}), \
         patch.object(auth_service, "_save_sessions", return_value=None), \
         patch.dict(auth_service._sessions, {token: entry}):
        yield f"Bearer {token}"
