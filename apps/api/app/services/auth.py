"""Authentication service contract.

The built-in implementation delegates to app.security; a plugin module can register a
different object under "auth.service" (password hashing and session tokens) without
touching the HTTP layer.
"""

from __future__ import annotations

import uuid
from typing import Protocol

from app.security import create_access_token, decode_access_token, hash_password, verify_password


class AuthService(Protocol):
    def hash_password(self, password: str) -> str: ...

    def verify_password(self, password: str, password_hash: str) -> bool: ...

    def issue_token(self, user_id: uuid.UUID) -> str: ...

    def read_token(self, token: str) -> uuid.UUID | None: ...


class DefaultAuthService:
    def hash_password(self, password: str) -> str:
        return hash_password(password)

    def verify_password(self, password: str, password_hash: str) -> bool:
        return verify_password(password, password_hash)

    def issue_token(self, user_id: uuid.UUID) -> str:
        return create_access_token(user_id)

    def read_token(self, token: str) -> uuid.UUID | None:
        return decode_access_token(token)
