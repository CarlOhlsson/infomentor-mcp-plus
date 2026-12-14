from urllib.parse import parse_qs

import keyring.errors
import pytest

from infomentor_mcp.app.cli import Cli
from infomentor_mcp.auth.password import (
    PASSWORD_FIELD,
    PASSWORD_LOGIN_URL,
    USERNAME_FIELD,
    PasswordLogin,
)
from infomentor_mcp.auth.renewal import Renewal
from infomentor_mcp.errors import InfoMentorError, UnsafeRedirectError
from infomentor_mcp.hub.transport import HUB_ORIGIN
from infomentor_mcp.storage.login_credentials import LoginCredentials, LoginCredentialStore
from infomentor_mcp.storage.session import AuthSession, SessionStore

LOGIN_FORM = f"""
<form action="./" method="post">
  <input name="__VIEWSTATE" value="synthetic-state">
  <input name="__EVENTVALIDATION" value="synthetic-validation">
  <input name="{USERNAME_FIELD}" value="">
  <input name="{PASSWORD_FIELD}" value="">
  <input name="login_ascx$btnLogin" value="Logga in">
</form>
"""
RELAY_FORM = """
<form id="openid_message" action="./" method="post">
  <input name="oauth_token" value="synthetic-relay">
</form>
"""
HUB_HOME = """
<script>var pupil = '/Account/PupilSwitcher/SwitchPupil/pupil-1';</script>
"""


def test_swedish_password_login_submits_form_and_verifies_hub(httpx_mock):
    httpx_mock.add_response(url=PASSWORD_LOGIN_URL, text=LOGIN_FORM)
    httpx_mock.add_response(url=PASSWORD_LOGIN_URL, method="POST", text=RELAY_FORM)
    httpx_mock.add_response(
        url=PASSWORD_LOGIN_URL, method="POST", text="Signed in.",
        headers={"set-cookie": "IMHome=synthetic-cookie; Domain=.infomentor.se; Path=/; Secure"},
    )
    httpx_mock.add_response(
        url=HUB_ORIGIN + "/timetable/timetable/appData", method="POST", json={"items": []},
    )
    httpx_mock.add_response(url=HUB_ORIGIN + "/", text=HUB_HOME)

    session, child_scope = PasswordLogin().authenticate("synthetic-user", "synthetic-password")

    assert session.auth_method == "password"
    assert any(cookie.value == "synthetic-cookie" for cookie in session.cookies)
    assert len(child_scope) == 64
    requests = httpx_mock.get_requests()
    credential_post = requests[1]
    fields = parse_qs(credential_post.content.decode())
    assert fields[USERNAME_FIELD] == ["synthetic-user"]
    assert fields[PASSWORD_FIELD] == ["synthetic-password"]
    assert requests[2].content == b"oauth_token=synthetic-relay"
    assert requests[3].url.host == "hub.infomentor.se"


def test_password_is_not_submitted_to_an_unapproved_form_action(httpx_mock):
    form = LOGIN_FORM.replace('./', 'https://example.invalid/collect')
    httpx_mock.add_response(url=PASSWORD_LOGIN_URL, text=form)

    with pytest.raises(UnsafeRedirectError):
        PasswordLogin().authenticate("synthetic-user", "synthetic-password")

    assert len(httpx_mock.get_requests()) == 1


def test_unsupported_login_form_stops_before_submitting_credentials(httpx_mock):
    httpx_mock.add_response(url=PASSWORD_LOGIN_URL, text="<form><input name='other'></form>")

    with pytest.raises(InfoMentorError, match="form changed"):
        PasswordLogin().authenticate("synthetic-user", "synthetic-password")

    assert len(httpx_mock.get_requests()) == 1


def test_login_credentials_are_keyring_only_and_redacted(monkeypatch):
    saved = {}
    monkeypatch.setattr(
        "keyring.set_password",
        lambda service, account, value: saved.update(service=service, account=account, value=value),
    )
    monkeypatch.setattr(
        "keyring.get_password",
        lambda service, account: saved.get("value"),
    )
    store = LoginCredentialStore()
    store.save_login("synthetic-user", "synthetic-password", "scope")
    loaded = store.load()

    assert loaded is not None
    assert loaded.username.get_secret_value() == "synthetic-user"
    assert loaded.password.get_secret_value() == "synthetic-password"
    assert "synthetic-user" not in repr(loaded)
    assert "synthetic-password" not in repr(loaded)
    assert saved["service"] == "infomentor-mcp"


def test_keyring_failure_does_not_fall_back_to_plaintext(monkeypatch):
    def unavailable(*args, **kwargs):
        raise keyring.errors.NoKeyringError("synthetic backend failure")

    monkeypatch.setattr("keyring.set_password", unavailable)

    with pytest.raises(InfoMentorError, match="OS keyring is unavailable"):
        LoginCredentialStore().save_login("user", "password", "scope")


def test_logout_clears_password_sign_in_from_keyring(monkeypatch, tmp_path):
    deleted = []
    monkeypatch.setattr("keyring.delete_password", lambda service, account: deleted.append(account))
    store = SessionStore(tmp_path / "session.json")
    store.save(AuthSession(auth_method="password"))

    assert Cli(store).run(["auth", "logout"]) == 0

    assert store.load() is None
    assert deleted == ["swedish-guardian-login", "swedish-guardian-session"]


def test_password_renewal_uses_keyring_credentials_and_persists_session(
    monkeypatch, tmp_path,
):
    store = SessionStore(tmp_path / "session.json")
    current = AuthSession(auth_method="password")
    store.save(current)
    credentials = LoginCredentials(
        username="synthetic-user", password="synthetic-password", child_scope="scope",
    )
    renewed = AuthSession(auth_method="password")
    monkeypatch.setattr(LoginCredentialStore, "load", lambda self: credentials)
    monkeypatch.setattr(PasswordLogin, "renew", lambda self, saved: renewed)

    result = Renewal(store).renew(current)

    assert result == renewed
    assert store.load() == renewed


def test_password_renewal_rejects_a_different_child_scope(monkeypatch):
    credentials = LoginCredentials(
        username="synthetic-user", password="synthetic-password", child_scope="saved-scope",
    )
    monkeypatch.setattr(
        PasswordLogin, "authenticate",
        lambda self, user, password: (AuthSession(auth_method="password"), "other-scope"),
    )

    with pytest.raises(InfoMentorError, match="different linked-child scope"):
        PasswordLogin().renew(credentials)


def test_cli_password_login_prompts_locally_and_saves_verified_session(
    monkeypatch, capsys, tmp_path,
):
    store = SessionStore(tmp_path / "session.json")
    session = AuthSession(auth_method="password")
    saved = {}
    monkeypatch.setattr("builtins.input", lambda prompt: "synthetic-user")
    monkeypatch.setattr("getpass.getpass", lambda prompt: "synthetic-password")
    monkeypatch.setattr(
        PasswordLogin, "authenticate", lambda self, user, password: (session, "scope"),
    )
    monkeypatch.setattr(
        LoginCredentialStore, "save_login",
        lambda self, username, password, scope: saved.update(
            username=username, password=password, scope=scope,
        ),
    )

    assert Cli(store).run(["auth", "login", "--method", "password"]) == 0

    assert store.load() == session
    assert saved == {
        "username": "synthetic-user", "password": "synthetic-password", "scope": "scope",
    }
    assert "synthetic-password" not in capsys.readouterr().out


def test_password_login_does_not_start_a_bankid_attempt(monkeypatch, tmp_path):
    monkeypatch.setattr("builtins.input", lambda prompt: "synthetic-user")
    monkeypatch.setattr("getpass.getpass", lambda prompt: "synthetic-password")
    monkeypatch.setattr(
        PasswordLogin, "authenticate",
        lambda self, user, password: (AuthSession(auth_method="password"), "scope"),
    )
    monkeypatch.setattr(
        "infomentor_mcp.app.cli.complete_mobile_login",
        lambda *args: pytest.fail("password login must not start mobile pairing"),
    )
    monkeypatch.setattr(LoginCredentialStore, "save_login", lambda *args: None)

    assert Cli(SessionStore(tmp_path / "session.json")).run(
        ["auth", "login", "--method", "password"]
    ) == 0


def test_unexpected_password_login_error_reports_only_safe_type(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr("builtins.input", lambda prompt: "synthetic-user")
    monkeypatch.setattr("getpass.getpass", lambda prompt: "synthetic-password")

    def fail(self, username, password):
        raise RuntimeError("synthetic-secret-error")

    monkeypatch.setattr(PasswordLogin, "authenticate", fail)

    assert Cli(SessionStore(tmp_path / "session.json")).run(
        ["auth", "login", "--method", "password"]
    ) == 1

    output = capsys.readouterr().out
    assert "RuntimeError" in output
    assert "synthetic-secret-error" not in output
    assert "synthetic-password" not in output
