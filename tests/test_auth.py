"""Sign in with ChatGPT against a fake OpenAI auth server; the browser is simulated by following the redirect."""
from __future__ import annotations

import base64
import hashlib
import json
import stat
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from fakes import SERVER_POLL_INTERVAL, FakeAuth, send_json, signed_in_store
from freehand.runtime import auth


@pytest.fixture()
def fake_auth(monkeypatch):
    srv = FakeAuth()
    monkeypatch.setenv("FREEHAND_AUTH_BASE", srv.url)
    yield srv
    srv.close()


def browser(srv, *, client_id="oaiapp_test", state=None, seen=None):
    """Plays the user's browser: records the authorize URL, then lands on the redirect URI."""
    def open_browser(url):
        q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).items()}
        if seen is not None:
            seen.update(q)
        srv.nonce = q["nonce"]
        params = {"code": "code-1", "state": state or q["state"],
                  "scope": "chatgpt.tokens.use.direct email offline_access openid profile resource.invoke"}
        if client_id:
            params["client_id"] = client_id
        try:
            urllib.request.urlopen(f"{q['redirect_uri']}?{urllib.parse.urlencode(params)}").read()
        except urllib.error.HTTPError:
            pass
    return open_browser


def test_first_sign_in_registers_and_stores_credentials_privately(fake_auth, isolated_home):
    store = auth.Store()
    seen: dict = {}
    acct, first = auth.login(store, port=0, open_browser=browser(fake_auth, seen=seen), notify=lambda s: None)

    assert first and acct["client_id"] == "oaiapp_test" and acct["email"] == "dev@example.com"
    assert acct["plan_usage"] is True and store.has_login()
    assert seen["client_id"] == "dynamic_agent_client" and seen["agent_name_hint"] == "Freehand"
    assert seen["ext_agent_host_id"].startswith("urn:uuid:") and seen["ext_agent_host_id"] == store.host_id()
    assert seen["scope"].split() == ["openid", "profile", "email", "offline_access", "resource.invoke",
                                     "chatgpt.tokens.use.direct"]
    assert seen["resource"] == "https://api.openai.com/v1" and seen["code_challenge_method"] == "S256"
    assert seen["redirect_uri"].startswith("http://127.0.0.1:") and seen["redirect_uri"].endswith("/auth/callback")

    form = fake_auth.forms[0]
    assert form["grant_type"] == "authorization_code" and form["client_id"] == "oaiapp_test"
    assert form["redirect_uri"] == seen["redirect_uri"] and form["resource"] == "https://api.openai.com/v1"
    challenge = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest()).rstrip(b"=").decode()
    assert challenge == seen["code_challenge"]

    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    saved = json.loads(store.path.read_text())
    assert saved["active"] == "user-1" and saved["accounts"]["user-1"]["refresh_token"] == "refresh-1"


def test_wrong_state_is_ignored_and_the_real_callback_still_completes(fake_auth):
    store = auth.Store()
    real = browser(fake_auth)

    def open_browser(url):
        browser(fake_auth, state="forged")(url)     # rejected with 400, sign-in keeps waiting
        real(url)
    acct, _ = auth.login(store, port=0, open_browser=open_browser, notify=lambda s: None)
    assert acct["client_id"] == "oaiapp_test" and len(fake_auth.forms) == 1


def test_registration_without_issued_client_id_is_incomplete(fake_auth):
    with pytest.raises(auth.AuthError, match="registration incomplete"):
        auth.login(auth.Store(), port=0, open_browser=browser(fake_auth, client_id=None), notify=lambda s: None)
    assert not fake_auth.forms


def test_later_sign_in_reuses_the_issued_client_id(fake_auth):
    store = auth.Store()
    auth.login(store, port=0, open_browser=browser(fake_auth), notify=lambda s: None)
    auth.logout(store)
    seen: dict = {}
    acct, first = auth.login(store, port=0, open_browser=browser(fake_auth, client_id=None, seen=seen),
                             notify=lambda s: None)
    assert not first and acct["client_id"] == "oaiapp_test"
    assert seen["client_id"] == "oaiapp_test" and "agent_name_hint" not in seen
    assert seen["login_hint"] == "dev@example.com" and seen["ext_agent_host_id"] == store.host_id()


def test_nonce_mismatch_is_rejected(fake_auth, monkeypatch):
    real_post = auth.post_form

    def post_form(url, fields, timeout=60):
        fake_auth.nonce = "another-sign-in"             # the ID token now answers a different sign-in
        return real_post(url, fields, timeout)
    monkeypatch.setattr(auth, "post_form", post_form)
    with pytest.raises(auth.AuthError, match="nonce"):
        auth.login(auth.Store(), port=0, open_browser=browser(fake_auth), notify=lambda s: None)
    assert not auth.Store().active()


def test_grant_without_plan_scope_disables_plan_usage(monkeypatch):
    srv = FakeAuth(scope="openid profile email offline_access")
    monkeypatch.setenv("FREEHAND_AUTH_BASE", srv.url)
    try:
        acct, _ = auth.login(auth.Store(), port=0, open_browser=browser(srv), notify=lambda s: None)
    finally:
        srv.close()
    assert acct["plan_usage"] is False and not auth.Store().has_login()


def test_refresh_rotates_tokens_without_sending_scope(fake_auth, isolated_home):
    signed_in_store(isolated_home, expires_in=10)       # inside the refresh margin
    store = auth.Store()
    assert store.access_token() == "access-1"
    form = fake_auth.forms[0]
    assert form == {"grant_type": "refresh_token", "client_id": "oaiapp_test", "refresh_token": "refresh-0",
                    "resource": "https://api.openai.com/v1"}
    assert store.active()["refresh_token"] == "refresh-1"
    assert store.access_token() == "access-1" and len(fake_auth.forms) == 1      # still valid: no second refresh


def test_terminal_refresh_error_clears_tokens_but_keeps_the_registration(fake_auth, isolated_home):
    signed_in_store(isolated_home, expires_in=10)
    fake_auth.refresh_error = "refresh_token_reused"
    store = auth.Store()
    with pytest.raises(auth.NeedLogin):
        store.access_token()
    acct = store.active()
    assert "refresh_token" not in acct and "access_token" not in acct and acct["client_id"] == "oaiapp_test"


def test_logout_revokes_the_refresh_token(fake_auth, isolated_home):
    signed_in_store(isolated_home)
    store = auth.Store()
    host = store.host_id()
    assert auth.logout(store) is True
    assert fake_auth.revoked == [{"token": "refresh-0", "token_type_hint": "refresh_token", "client_id": "oaiapp_test"}]
    acct = store.active()
    assert "refresh_token" not in acct and acct["client_id"] == "oaiapp_test" and store.host_id() == host


def test_list_models_shows_only_listed_plan_models_and_reads_api_key_lists(fake_auth, monkeypatch):
    assert auth.list_models("t", fake_auth.url + "/v1") == [{"slug": "gpt-6.1-sol", "name": "GPT-6.1 Sol"}]
    monkeypatch.setattr(auth, "get_json",
                        lambda url, token=None, timeout=5: {"data": [{"id": "gpt-x"}, {"object": "model"}]})
    assert auth.list_models("sk-test") == [{"slug": "gpt-x", "name": "gpt-x"}]


def test_a_chatgpt_sign_in_is_never_sent_to_another_address_or_over_a_named_key(monkeypatch):
    from freehand.runtime import agent as agent_mod
    monkeypatch.setattr(auth.Store, "has_login", lambda self: True)
    monkeypatch.setenv("FAKEKEY", "k")
    resp = {"provider": "openai-responses", "auth": "auto"}
    assert agent_mod.plan_signs(resp)                                               # OpenAI's own address
    assert agent_mod.plan_signs({**resp, "api_base": "https://api.openai.com/v1/"})
    assert not agent_mod.plan_signs({**resp, "api_base": "http://127.0.0.1:18990/v1"})   # a gateway, a local server
    assert not agent_mod.plan_signs({**resp, "api_key_env": "FAKEKEY"})                # a key of its own, named
    assert not agent_mod.plan_signs({**resp, "auth": "api_key"})
    assert agent_mod.plan_signs({**resp, "auth": "chatgpt", "api_base": "http://127.0.0.1:1/v1"})   # asked for
    assert not agent_mod.plan_signs({"provider": "anthropic", "auth": "auto"})


class ModelsServer:
    """A /v1/models endpoint shaped like fakes.FakeAuth: records every Authorization header it receives;
    answers 302 to *location* when one is given, else a 200 API-key model list."""

    def __init__(self, location=None):
        self.location = location
        self.auths: list = []
        srv = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                srv.auths.append(self.headers.get("Authorization"))
                if srv.location:
                    self.send_response(302)
                    self.send_header("Location", srv.location)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                else:
                    send_json(self, 200, {"data": [{"id": "m1"}]})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": SERVER_POLL_INTERVAL},
                         daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def test_get_json_does_not_send_the_key_to_a_redirect_to_another_host():
    dest = ModelsServer()
    src = ModelsServer(location=f"http://localhost:{dest.httpd.server_address[1]}/v1/models")
    try:
        with pytest.raises(urllib.error.HTTPError) as ei:
            auth.get_json(src.url + "/v1/models", "sk-test")
        assert ei.value.code == 302
        assert src.auths == ["Bearer sk-test"]
        assert dest.auths == []                                  # the key never reached the other host
    finally:
        src.close()
        dest.close()


def test_get_json_does_not_send_the_key_to_a_redirect_to_plain_http():
    dest = ModelsServer()
    src = ModelsServer(location=dest.url + "/v1/models")         # an http:// Location
    try:
        with pytest.raises(urllib.error.HTTPError) as ei:
            auth.get_json(src.url + "/v1/models", "sk-test")
        assert ei.value.code == 302
        assert dest.auths == []
    finally:
        src.close()
        dest.close()


def test_get_json_keeps_direct_reads_and_tokenless_redirects_unchanged():
    srv = ModelsServer()
    dest = ModelsServer()
    src = ModelsServer(location=dest.url + "/v1/models")
    try:
        assert auth.get_json(srv.url + "/v1/models", "sk-test") == {"data": [{"id": "m1"}]}
        assert srv.auths == ["Bearer sk-test"]                   # same-host direct read still carries the key
        assert auth.get_json(src.url + "/v1/models") == {"data": [{"id": "m1"}]}
        assert dest.auths == [None]                              # tokenless OAuth discovery still redirects
    finally:
        srv.close()
        src.close()
        dest.close()
