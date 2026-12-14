"""Keyring-only storage for credentials used by Swedish username/password sessions."""

from __future__ import annotations

import json

import keyring
import keyring.errors
from pydantic import BaseModel, SecretStr

from infomentor_mcp.errors import InfoMentorError
from infomentor_mcp.storage.secrets import KEYRING_ERRORS

ACCOUNT_NAME = "swedish-guardian-login"
SERVICE_NAME = "infomentor-mcp"


class LoginCredentials(BaseModel):
    username: SecretStr
    password: SecretStr
    child_scope: str


class LoginCredentialStore:
    """Persist credentials only through the OS keyring; never fall back to plaintext."""

    def load(self) -> LoginCredentials | None:
        try:
            value = keyring.get_password(SERVICE_NAME, ACCOUNT_NAME)
        except KEYRING_ERRORS:
            raise self._unavailable() from None
        if value is None:
            return None
        try:
            return LoginCredentials.model_validate_json(value)
        except ValueError:
            raise InfoMentorError(
                "Stored sign-in is invalid; run auth login --method password again.",
                code="credential_storage_error",
            ) from None

    def save(self, credentials: LoginCredentials) -> None:
        payload = credentials.model_dump(mode="json")
        payload["username"] = credentials.username.get_secret_value()
        payload["password"] = credentials.password.get_secret_value()
        try:
            keyring.set_password(SERVICE_NAME, ACCOUNT_NAME, json.dumps(payload))
        except KEYRING_ERRORS:
            raise self._unavailable() from None

    def clear(self) -> None:
        try:
            keyring.delete_password(SERVICE_NAME, ACCOUNT_NAME)
        except keyring.errors.PasswordDeleteError:
            return
        except KEYRING_ERRORS:
            raise self._unavailable() from None

    def save_login(self, username: str, password: str, child_scope: str) -> None:
        self.save(LoginCredentials(
            username=username, password=password, child_scope=child_scope,
        ))

    @staticmethod
    def _unavailable() -> InfoMentorError:
        return InfoMentorError(
            "The OS keyring is unavailable; sign-in credentials were not saved.",
            code="credential_storage_unavailable",
        )
