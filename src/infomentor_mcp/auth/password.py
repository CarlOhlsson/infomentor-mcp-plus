"""Username/password authentication for the Swedish InfoMentor legacy login form."""

from __future__ import annotations

import hashlib
import json
from urllib.parse import urlsplit

from infomentor_mcp.auth.saml import (
    MAX_HOPS,
    PASSWORD_LOGIN_URL,
    LoginPage,
    SamlFlow,
)
from infomentor_mcp.errors import AuthenticationExpiredError, InfoMentorError
from infomentor_mcp.hub.pupils import parse_child_ids
from infomentor_mcp.hub.transport import HubTransport, validate_auth_url
from infomentor_mcp.storage.login_credentials import LoginCredentials
from infomentor_mcp.storage.session import AuthSession

USERNAME_FIELD = "login_ascx$txtNotandanafn"
PASSWORD_FIELD = "login_ascx$txtLykilord"
SUBMIT_FIELD = "login_ascx$btnLogin"


class PasswordLogin:
    """Submit credentials to the known first-party form and verify a Hub session."""

    def authenticate(self, username: str, password: str) -> tuple[AuthSession, str]:
        if not username.strip() or not password:
            raise InfoMentorError(
                "Enter both an InfoMentor username and password.",
                code="invalid_credentials",
            )
        with HubTransport() as web:
            response = web.request_auth("GET", PASSWORD_LOGIN_URL)
            form = LoginPage(response.text).form_with(USERNAME_FIELD, PASSWORD_FIELD)
            if (
                form is None
                or USERNAME_FIELD not in form.fields
                or PASSWORD_FIELD not in form.fields
            ):
                raise InfoMentorError(
                    "InfoMentor's Swedish login form changed; no credentials were submitted.",
                    code="unsupported_login_form",
                )
            action = validate_auth_url(form.action, str(response.url))
            if urlsplit(action).netloc.lower() != "infomentor.se":
                raise InfoMentorError(
                    "The login form destination was not the approved Swedish login host.",
                    code="unsafe_login_form",
                )
            fields = dict(form.fields)
            fields[USERNAME_FIELD] = username
            fields[PASSWORD_FIELD] = password
            fields[SUBMIT_FIELD] = "Logga in"
            try:
                response = web.request_auth("POST", action, data=fields)
            finally:
                fields.pop(PASSWORD_FIELD, None)

            for _ in range(MAX_HOPS):
                if response.is_redirect:
                    location = response.headers.get("location")
                    if not location:
                        raise InfoMentorError("Login redirect had no destination.")
                    response = web.request_auth(
                        "GET", validate_auth_url(location, str(response.url)),
                    )
                    continue
                response.raise_for_status()
                page = LoginPage(response.text)
                relay = page.form_with("oauth_token")
                if relay is not None:
                    if "oauth_token" not in relay.fields:
                        raise InfoMentorError("InfoMentor returned an unsupported login handoff.")
                    destination = validate_auth_url(relay.action, str(response.url))
                    if urlsplit(destination).netloc.lower() != "infomentor.se":
                        raise InfoMentorError("Login handoff left the approved login host.")
                    response = web.request_auth("POST", destination, data=relay.fields)
                    continue
                hop = SamlFlow.next_request(response)
                if hop is None:
                    break
                method, destination, data = hop
                response = web.request_auth(method, destination, data=data)
            else:
                raise InfoMentorError("Login redirect/form limit reached.")

            web.verify_authenticated_read()
            home = web.get_page("/")
            child_ids = sorted(parse_child_ids(home))
            if not child_ids:
                raise InfoMentorError(
                    "Cannot verify the linked-child scope for this login; session not saved.",
                    code="account_scope_unverified",
                )
            fingerprint = hashlib.sha256(json.dumps(child_ids).encode()).hexdigest()
            session = web.session()
            session.auth_method = "password"
            return session, fingerprint

    def renew(self, credentials: LoginCredentials) -> AuthSession:
        session, fingerprint = self.authenticate(
            credentials.username.get_secret_value(), credentials.password.get_secret_value(),
        )
        if fingerprint != credentials.child_scope:
            raise AuthenticationExpiredError(
                "Password sign-in resolved to a different linked-child scope; "
                "the saved session was not replaced."
            )
        return session
