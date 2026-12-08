"""Provider HTTP headers on the wire, including the standalone runtime copied into containers."""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

from fake_providers import FakeChat, _Server
from fakes import FakeResponses, make_session, meta, say, send_json
from freehand import __version__
from freehand.runtime import agent as runtime, providers


@pytest.mark.parametrize("provider", ["openai-chat", "openai-responses"])
@pytest.mark.parametrize("stream", [False, True], ids=["json", "sse"])
@pytest.mark.parametrize("standalone", [False, True], ids=["package", "standalone"])
def test_provider_http_user_agent_passes_gateway_check(tmp_path, monkeypatch, provider, stream, standalone):
    if provider == "openai-chat":
        entry = {"content": "ok"}
        srv = FakeChat([entry if stream else ("json", entry)])
    else:
        srv = FakeResponses([[say("ok")]])
    handler_class = srv.httpd.RequestHandlerClass
    original_post = handler_class.do_POST

    def check_user_agent(handler):
        # Simulate the reported gateway rule without contacting Cloudflare or a real model API.
        if handler.headers.get("User-Agent", "").startswith("Python-urllib/"):
            handler.rfile.read(int(handler.headers.get("Content-Length") or 0))
            handler.send_response(403)
            handler.end_headers()
            handler.wfile.write(b"error code: 1010")
        else:
            original_post(handler)

    monkeypatch.setattr(handler_class, "do_POST", check_user_agent)
    try:
        h = make_session(tmp_path, srv.url + "/v1", provider=provider, stream=stream)
        if standalone:
            result = subprocess.run([sys.executable, "-I", str(h / "src" / "agent.py")],
                                    env={**os.environ, "FREEHAND_SESSION": str(h)},
                                    capture_output=True, text=True, timeout=20)
            assert result.returncode == 0, result.stderr
        else:
            assert runtime.Agent(h).run() == 0
    finally:
        srv.close()
    assert meta(h)["finish_summary"] == "ok"
    assert len(srv.headers) == 1
    headers = {k.lower(): v for k, v in srv.headers[0].items()}
    assert headers["user-agent"] == f"freehand/{__version__}"
    assert headers["content-type"] == "application/json"
    path = "/chat/completions" if provider == "openai-chat" else "/responses"
    assert srv.paths == ["/v1" + path]


@pytest.mark.parametrize("header_name", [None, "User-Agent", "user-agent", "USER-AGENT", "uSeR-aGeNt"])
def test_post_user_agent_preserves_explicit_headers_and_uses_running_version(tmp_path, header_name):
    received = []

    def respond(handler, index, body):
        received.append(handler.headers.get_all("User-Agent"))
        send_json(handler, 200, {"ok": True})

    srv = _Server(respond)
    headers = {"Content-Type": "application/json", "X-Test-Header": "unchanged"}
    expected = f"freehand/{runtime.VERSION}"
    if header_name:
        headers[header_name] = expected = "custom-client/1.0"
    original_headers = dict(headers)
    agent = runtime.Agent(tmp_path / "session")
    # Resuming a session from an older release must not misidentify the running client.
    agent.meta["version"] = "0.0.0"
    body = {"model": "fake", "stream": False}
    try:
        assert providers._post(agent, srv.url, headers, body, None) == {"ok": True}
    finally:
        srv.close()
    assert received == [[expected]]
    assert headers == original_headers
    assert srv.headers[0]["x-test-header"] == "unchanged"
    assert srv.headers[0]["content-type"] == "application/json"
    assert srv.requests == [body]


def test_post_user_agent_does_not_hide_unrelated_forbidden_errors(tmp_path):
    def respond(handler, index, body):
        send_json(handler, 403, {"error": {"message": "permission denied"}})

    srv = _Server(respond)
    try:
        with pytest.raises(providers.HTTPStatusError) as error:
            providers._post(runtime.Agent(tmp_path / "session"), srv.url, {}, {}, None)
    finally:
        srv.close()
    assert error.value.status == 403 and "permission denied" in error.value.body
    assert len(srv.requests) == 1
    assert srv.headers[0]["user-agent"] == f"freehand/{__version__}"


@pytest.mark.parametrize("effort", ["none", "low"])
def test_mistral_hosted_deepseek_passes_strict_schema_and_tool_round_trip(tmp_path, monkeypatch, effort):
    def strict_reply(body):
        if "thinking" in body:
            return ("error", 422, {"detail": [{"type": "extra_forbidden", "loc": ["body", "thinking"]}]})
        assert body["reasoning_effort"] == effort
        return {"tool_calls": [("bash", {"command": "echo freehand-check"})]}

    srv = FakeChat([strict_reply, {"content": "ok"}])
    post = providers._post

    def local_post(agent, url, *args, **kwargs):
        assert url == "https://api.mistral.ai/v1/chat/completions"
        return post(agent, srv.url + "/v1/chat/completions", *args, **kwargs)

    monkeypatch.setattr(providers, "_post", local_post)
    try:
        h = make_session(tmp_path, "https://api.mistral.ai/v1", provider="openai-chat",
                         model="deepseek-v4-1-flash-1017", reasoning_effort=effort)
        assert runtime.Agent(h).run() == 0
    finally:
        srv.close()
    assert meta(h)["finish_summary"] == "ok"
    assert len(srv.requests) == 2
    assert all("thinking" not in request and request["reasoning_effort"] == effort for request in srv.requests)
    messages = srv.requests[1]["messages"]
    tool = next(m for m in messages if m["role"] == "tool")
    call = next(m for m in messages if m.get("tool_calls"))["tool_calls"][0]
    assert tool["tool_call_id"] == call["id"] and "freehand-check" in tool["content"]


def _redirect_to(location):
    def respond(handler, index, body):
        send_json(handler, 302, {}, headers={"Location": location})
    return respond


@pytest.mark.parametrize("provider", ["openai-chat", "openai-responses"])
@pytest.mark.parametrize("target", ["other-host", "plain-http"])
def test_keyed_request_does_not_send_the_key_to_a_redirect(tmp_path, monkeypatch, provider, target):
    got = []
    dest = _Server(lambda handler, index, body: send_json(handler, 200, {"ok": True}))

    def record_get(handler):
        got.append(handler.headers.get("Authorization"))
        send_json(handler, 200, {"ok": True})

    monkeypatch.setattr(dest.httpd.RequestHandlerClass, "do_GET", record_get, raising=False)
    path = "/v1/" + ("chat/completions" if provider == "openai-chat" else "responses")
    port = dest.httpd.server_address[1]
    location = f"http://localhost:{port}{path}" if target == "other-host" else f"http://127.0.0.1:{port}{path}"
    src = _Server(_redirect_to(location))
    monkeypatch.setenv("FREEHAND_TEST_KEY", "sk-test-not-a-real-key")
    try:
        h = make_session(tmp_path, src.url + "/v1", provider=provider, auth="api_key",
                         api_key_env="FREEHAND_TEST_KEY", stream=False)
        assert runtime.Agent(h).run() == 1
    finally:
        src.close()
        dest.close()
    assert dest.requests == [] and got == []               # neither the key nor the transcript reached the target
    assert src.paths == [path]                             # the turn failed at once instead of retrying or hanging
    assert src.headers[0]["authorization"] == "Bearer sk-test-not-a-real-key"
    summary = meta(h)["finish_summary"]
    assert "redirect" in summary and "api_base" in summary


def test_keyless_request_still_follows_a_redirect(tmp_path, monkeypatch):
    seen = []
    dest = _Server(lambda handler, index, body: send_json(handler, 200, {"ok": True}))

    def get_ok(handler):
        seen.append(handler.path)
        send_json(handler, 200, {"ok": True})

    monkeypatch.setattr(dest.httpd.RequestHandlerClass, "do_GET", get_ok, raising=False)
    src = _Server(_redirect_to(dest.url + "/local"))
    try:
        agent = runtime.Agent(tmp_path / "session")
        assert providers._post(agent, src.url, {}, {"model": "fake"}, None) == {"ok": True}
    finally:
        src.close()
        dest.close()
    assert seen == ["/local"]                              # a keyless local server may legitimately redirect
