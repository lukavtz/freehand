# Compatible provider setup — implementation plan

> **For agentic workers:** implement task by task, TDD (red → green), one commit per task. Every task runs
> `uv run pyflakes src tests .github/scripts` (must print nothing) before its commit.

**Goal:** make the terminal a first-class way to add any OpenAI-compatible service, let `freehand models` query an
address that is not configured yet, stop the provider's own key from reaching a third-party address, and allow extra
request headers.

**Architecture:** four small, independent slices. Runtime (`src/freehand/runtime/`, stdlib-only, Python 3.9) changes
key resolution and adds `request_headers` to Chat Completions. `session.py` stops writing the provider default variable
into a Chat Completions config. `cli.py` gains two flags on `models`. `ui.py` replaces a help paragraph in `/login`
with a dialog that saves a named connection through the existing `connections.mutate`.

**Tech Stack:** Python 3.10+ for `src/freehand/`, stdlib-only 3.9 for `src/freehand/runtime/`, prompt_toolkit, rich,
pytest, pyflakes, uv.

**Spec:** `docs/superpowers/specs/2026-12-08-compatible-provider-setup-design.md`

## Global Constraints

- `src/freehand/runtime/` stays standard library only and imports on Python 3.9. No new dependency, no 3.10+ syntax.
- Lines ≤ 120 characters. Comments say why, not what.
- Never write credentials, tokens or `auth.json` contents to a log, transcript or test fixture.
- Do not edit `CHANGELOG.md`. Do not touch `prompt.md`, tool descriptions, the status line or harness notes.
- A behaviour change comes with a test. No test calls a real model API: use `tests/fake_providers.py`
  (`FakeChat`, `FakeAnthropic`), `tests/fakes.py` (`FakeResponses`, `make_session`, `load_runtime`).
- Tests run with `FREEHAND_HOME` isolated (`tests/conftest.py` `isolated_home`, autouse) and `OPENAI_API_KEY` deleted
  from the environment: set it inside a test with `monkeypatch.setenv` when the test is about it.
- Do not change behaviour for `openai-responses` or `anthropic`: they keep sending their own default key variable to a
  custom `api_base`.

## Review Focus

1. A person who already has `OPENAI_API_KEY` exported and runs `--provider openai-chat --api-base https://x/v1`
   without `--api-key-env` gets no `Authorization` header, and the 401 message must not tell them to check
   `$OPENAI_API_KEY`. Pinned in Task 1.
2. A saved connection from the web UI (`FREEHAND_CONNECTION_<CID>_API_KEY`) still signs its requests. Pinned in Task 1.
3. `freehand models --api-base` must not write anything into `~/.freehand/config.json` or `auth.json`. Pinned in Task 2.
4. Escape at any question in the new dialog leaves no connection, no key and no settings change. Pinned in Task 3.
5. A header value containing CR/LF/NUL or a name containing a colon or space is rejected before it reaches a socket.
   Pinned in Task 4.

---

### Task 1: No provider key for a Chat Completions address

**Files:**
- Modify: `src/freehand/runtime/agent.py` (`credentials()` ~1093-1105, `failure_text()` ~1217)
- Modify: `src/freehand/session.py` (`new_config()` ~545-550)
- Modify: `src/freehand/cli.py` (`cmd_models()` ~393-394)
- Test: `tests/test_runtime.py`, `tests/test_providers.py`, `tests/test_setup.py`

**Interfaces:**
- Produces: rule "a `openai-chat` config sends a key only from a variable it names". `Agent.credentials()` returns
  `(None, "none")` for `openai-chat` when `cfg["api_key_env"]` is absent or empty; a variable named in `cfg` is used
  as before (environment first, then `auth.json`, via `providers.api_key`).
- Produces: `session.new_config()` writes `api_key_env: None` for `openai-chat` unless the settings or the overrides
  name one; `openai-responses`, `anthropic` and `copilot` are unchanged.
- Produces: `Agent.failure_text()` for a 401 with `openai-chat` and no variable says that no key is sent and names
  `--api-key-env`, instead of naming `$OPENAI_API_KEY`.

- [ ] **Step 1: Write the failing tests**

In `tests/test_runtime.py`, next to `test_api_key_is_sent_only_from_the_configured_variable`:

```python
def test_a_chat_completions_address_is_never_sent_the_providers_own_key(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-must-not-leave")
    auth.Store().set_api_key("OPENAI_API_KEY", "sk-openai-saved-must-not-leave")
    srv = FakeChat([{"content": "ok"}])
    try:
        h = make_session(tmp_path, srv.url + "/v1", provider="openai-chat", model="some/model",
                         pricing_per_token=None)                 # no api_key_env: the provider default must not apply
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert "authorization" not in srv.headers[0]
    assert "sk-openai" not in (h / "config.json").read_text()


def test_a_chat_completions_address_is_sent_the_key_its_config_names(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-must-not-leave")
    monkeypatch.setenv("FREEHAND_CONNECTION_ABC_API_KEY", "sk-connection-key")
    srv = FakeChat([{"content": "ok"}])
    try:
        h = make_session(tmp_path, srv.url + "/v1", provider="openai-chat", model="some/model",
                         api_key_env="FREEHAND_CONNECTION_ABC_API_KEY", pricing_per_token=None)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert srv.headers[0]["authorization"] == "Bearer sk-connection-key"
```

(import `FakeChat` from `fake_providers` and `auth` from `freehand.runtime` if the file does not already).

In `tests/test_providers.py`, next to `test_service_presets_configure_chat_sessions`:

```python
def test_a_chat_completions_session_names_no_key_variable_of_the_providers_own(tmp_path):
    session.save_setting("api_base", "https://third-party.example/v1")   # a hand-written config.json
    cfg = json.loads((session.create(tmp_path, interactive=True,
                                     overrides={"provider": "openai-chat", "model": "m"}) / "config.json").read_text())
    assert cfg["api_key_env"] is None and cfg["api_base"] == "https://third-party.example/v1"
```

In `tests/test_setup.py`, next to `test_a_gateway_or_a_local_server_needs_no_credentials`:

```python
def test_a_401_from_a_chat_completions_address_without_a_key_names_the_flag(tmp_path):
    from fakes import make_session
    from freehand.runtime.agent import Agent, ModelError
    h = make_session(tmp_path, "http://127.0.0.1:9/v1", provider="openai-chat", model="m", pricing_per_token=None)
    text = Agent(h).failure_text(ModelError(401, '{"error": {"message": "bad key"}}'))
    assert "--api-key-env" in text and "$OPENAI_API_KEY" not in text
```

(`Agent.start()` reads the session's `config.json` and `prompt.md`; `make_session` writes both.)

- [ ] **Step 2: Run the tests and confirm they fail**

Run: `uv run pytest -q tests/test_runtime.py -k chat_completions_address tests/test_providers.py -k names_no_key_variable tests/test_setup.py -k names_the_flag`
Expected: FAIL — the first two assert an `authorization` header or `api_key_env == "OPENAI_API_KEY"`, the third finds `$OPENAI_API_KEY` in the text.

- [ ] **Step 3: Implement**

`src/freehand/runtime/agent.py`, `credentials()`: for `self.provider.name == _providers.CHAT` use only
`self.cfg.get("api_key_env")` (no fallback to `self.provider.api_key_env`); every other provider keeps
`self.cfg.get("api_key_env") or self.provider.api_key_env`. One comment line saying why: every Chat Completions
address is a third party, so the provider's own key is never a fallback.

`src/freehand/runtime/agent.py`, `failure_text()`: replace
`env = self.cfg.get("api_key_env") or self.provider.api_key_env` with the same rule, and when the provider is
`CHAT` and no variable is named, make the 401 fix text say that no API key is sent to this address and that
`--api-key-env NAME` names one.

`src/freehand/session.py`, `new_config()`: `"api_key_env": prov.api_key_env` becomes `None` when
`name == providers.CHAT`; the later `config.update({k: v for k, v in settings.items() ...})` and
`config.update(overrides or {})` still apply, so an explicitly named variable survives.

`src/freehand/cli.py`, `cmd_models()`: `env = str((gw or {}).get("api_key_env") or (mine and settings.get("api_key_env")) or prov.api_key_env)`
→ for `openai-chat` the last fallback is `""`.

- [ ] **Step 4: Run the tests and confirm they pass**

Run: `uv run pytest -q tests/test_runtime.py tests/test_providers.py tests/test_setup.py tests/test_failures.py tests/test_bedrock.py tests/test_azure.py tests/test_transport.py tests/test_service_tier.py`
Expected: PASS. `tests/test_transport.py::test_chatgpt_sign_in_forces_streaming_and_drops_rejected_fields`,
`test_service_tier.py` and `test_failures.py` (all `openai-responses`) must be unchanged and green.

- [ ] **Step 5: Lint and commit**

```bash
uv run pyflakes src tests .github/scripts
uv run --no-project --python 3.9 python -I -c "import sys; sys.path.insert(0, 'src/freehand/runtime'); import agent, providers, auth, shellenv, wsclient, calltrace"
git add src/freehand/runtime/agent.py src/freehand/session.py src/freehand/cli.py tests/test_runtime.py tests/test_providers.py tests/test_setup.py
git commit -m "fix(runtime): never send a provider's own key to a Chat Completions address"
```

---

### Task 2: `freehand models --api-base` / `--api-key-env`

**Files:**
- Modify: `src/freehand/cli.py` (`models` parser ~1241-1248, `cmd_models()` ~364-420)
- Test: `tests/test_model_discovery.py`

**Interfaces:**
- Consumes: Task 1's rule (no provider default key for `openai-chat`).
- Produces: `freehand models --provider P --api-base URL --api-key-env VAR`. Flags apply to this command only; nothing
  is written to `config.json` or `auth.json`. Without `--api-key-env` no key is sent. `--api-base` without `--provider`
  lists the current provider at that address.

- [ ] **Step 1: Write the failing tests**

In `tests/test_model_discovery.py`:

```python
def test_models_command_lists_an_address_that_is_not_configured_yet(client, monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(auth, "list_models", lambda token, base, timeout=5: seen.append((token, base)) or
                        [{"slug": "remote-a", "name": "remote-a"}])
    before = session.settings_path().read_bytes()
    rc = cli.cmd_models(argparse.Namespace(provider="openai-chat", api_base="https://remote.example/v1",
                                           api_key_env=None, sync=False))
    assert rc == 0 and seen == [(None, "https://remote.example/v1")]
    assert capsys.readouterr().out == "remote-a\n"
    assert session.settings_path().read_bytes() == before


def test_models_command_sends_only_the_key_variable_it_is_given(client, monkeypatch, capsys):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-must-not-leave")
    monkeypatch.setenv("REMOTE_KEY", "sk-remote")
    seen = []
    monkeypatch.setattr(auth, "list_models", lambda token, base, timeout=5: seen.append(token) or [])
    assert cli.cmd_models(argparse.Namespace(provider="openai-chat", api_base="https://remote.example/v1",
                                             api_key_env=None, sync=False)) == 0
    assert cli.cmd_models(argparse.Namespace(provider="openai-chat", api_base="https://remote.example/v1",
                                             api_key_env="REMOTE_KEY", sync=False)) == 0
    assert seen == [None, "sk-remote"]
```

The existing `cli.cmd_models(argparse.Namespace(provider=None, sync=False))` calls in that file must keep working:
use `getattr(args, "api_base", None)` and `getattr(args, "api_key_env", None)` in the implementation.

- [ ] **Step 2: Run the tests and confirm they fail**

Run: `uv run pytest -q tests/test_model_discovery.py -k models_command`
Expected: FAIL — `AttributeError`/`TypeError` on the unknown flags or `Namespace` fields, or the settings' address is
used instead of the flag.

- [ ] **Step 3: Implement**

`src/freehand/cli.py`: add `--api-base` and `--api-key-env` to the `models` subparser, with help text saying the
address is used for this command only and that a key is sent only from the variable named. In `cmd_models()`:

```python
    given_base = getattr(args, "api_base", None)
    given_env = getattr(args, "api_key_env", None)
    ...
    base = str(given_base or (gw or {}).get("api_base") or (mine and settings.get("api_base")) or prov.api_base)
    env = str(given_env or (gw or {}).get("api_key_env") or (mine and settings.get("api_key_env"))
              or ("" if name == providers.CHAT else prov.api_key_env))
```

A flag overrides the gateway and the settings. The "This provider has no address of its own" message must mention
`--api-base` when the address is missing.

- [ ] **Step 4: Run the tests and confirm they pass**

Run: `uv run pytest -q tests/test_model_discovery.py tests/test_setup.py tests/test_providers.py`
Expected: PASS.

- [ ] **Step 5: Lint and commit**

```bash
uv run pyflakes src tests .github/scripts
git add src/freehand/cli.py tests/test_model_discovery.py
git commit -m "feat(cli): let models list an address and key variable given on the command line"
```

---

### Task 3: The terminal dialog for a compatible service

**Files:**
- Modify: `src/freehand/ui.py` (`login()` ~2535-2575; new method next to `login_key`)
- Test: `tests/test_compatible_login.py` (new file)

**Interfaces:**
- Consumes: `connections.mutate(request)` (`operation: "save"` with `name`, `config`, `key`, `default`; then
  `operation: "models"` with `id`, `models`), `connections.discovery_error(exc)`, `workbench.endpoint(value)`,
  `ui.list_models(cfg)`, `self.ask`, `self.secret`, `self.select`, `self.say`, `self.adopt_credentials`.
- Produces: `Interactive.login_compatible()` — asks name, address, optional key, model; saves a named connection
  (`provider: "openai-chat"`, `auth: "api_key"` when a key was typed else `"none"`) and makes it the default for new
  sessions; Escape at any question returns without saving anything.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_compatible_login.py`:

```python
"""The terminal way to add an OpenAI-compatible service: asked, discovered, saved as a named connection."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from freehand import connections, session, ui
from freehand.runtime import auth
import test_workbench as wb

client = wb.client


def answers(app, replies):
    """Answer the dialog's questions in order: text for ask(), secrets for secret(), an index for select()."""
    asked, given = [], iter(replies)

    def take(kind, title):
        asked.append((kind, title))
        value = next(given)
        return None if value is "esc" else value

    app.ask = lambda title, subtitle="", default="": take("ask", title)
    app.secret = lambda title, subtitle="": take("secret", title)
    app.select = lambda title, rows, **kwargs: take("select", title)
    return asked


def test_the_dialog_saves_a_connection_with_the_discovered_model_and_an_isolated_key(client, monkeypatch):
    app = ui.Interactive(wb.create(client), client.hub.cwd, pt_output=DummyOutput())
    seen = []
    monkeypatch.setattr(ui, "list_models", lambda cfg: seen.append(cfg.copy()) or ["local-a", "local-b"])
    asked = answers(app, ["Work vLLM", "https://llm.example/v1", "sk-typed-unseen", 1])
    assert app.login_compatible() is True
    items = connections.overview()["items"]
    assert len(items) == 2                                     # the original "current" one and the new one
    saved = next(i for i in items if i["name"] == "Work vLLM")
    cfg = saved["config"]
    assert cfg["provider"] == "openai-chat" and cfg["api_base"] == "https://llm.example/v1"
    assert cfg["model"] == "local-b" and cfg["auth"] == "api_key"
    assert cfg["api_key_env"].startswith("FREEHAND_CONNECTION_") and cfg["api_key_env"] != "OPENAI_API_KEY"
    assert auth.Store().api_keys()[cfg["api_key_env"]] == "sk-typed-unseen"
    assert saved["models"] == ["local-a", "local-b"]
    assert seen[0]["api_key_env"] is None                       # discovery before a key is known sends none
    assert connections.overview()["active"] == saved["id"]
    assert [kind for kind, _ in asked] == ["ask", "ask", "secret", "select"]
    assert "sk-typed-unseen" not in json.dumps(connections.overview())


def test_a_local_server_without_a_key_is_saved_as_needing_none(client, monkeypatch):
    app = ui.Interactive(wb.create(client), client.hub.cwd, pt_output=DummyOutput())
    monkeypatch.setattr(ui, "list_models", lambda cfg: ["qwen-local"])
    answers(app, ["", "http://localhost:8000/v1", "", 0])
    assert app.login_compatible() is True
    saved = next(i for i in connections.overview()["items"] if i["config"]["api_base"] == "http://localhost:8000/v1")
    assert saved["config"]["auth"] == "none" and saved["config"]["model"] == "qwen-local"


def test_escape_at_any_question_saves_nothing(client, monkeypatch):
    monkeypatch.setattr(ui, "list_models", lambda cfg: pytest.fail("nothing must be discovered"))
    before = session.settings_path().read_bytes()
    for replies in (["esc"], ["Name", "esc"], ["Name", "https://x.example/v1", "esc"],
                    ["Name", "https://x.example/v1", "sk-typed-unseen", "esc"]):
        app = ui.Interactive(wb.create(client), client.hub.cwd, pt_output=DummyOutput())
        answers(app, replies)
        assert app.login_compatible() is False
    assert session.settings_path().read_bytes() == before
    assert auth.Store().api_keys() == {}


def test_an_address_that_is_not_an_endpoint_is_refused_before_anything_is_saved(client, monkeypatch):
    monkeypatch.setattr(ui, "list_models", lambda cfg: pytest.fail("nothing must be discovered"))
    before = session.settings_path().read_bytes()
    app = ui.Interactive(wb.create(client), client.hub.cwd, pt_output=DummyOutput())
    answers(app, ["Name", "http://remote.example/v1", "", 0])   # plain HTTP away from loopback
    said = []
    app.say = lambda text, style="": said.append(text)
    assert app.login_compatible() is False
    assert any("HTTPS" in text for text in said)
    assert session.settings_path().read_bytes() == before


def test_a_service_that_cannot_list_models_takes_the_model_id_typed(client, monkeypatch):
    app = ui.Interactive(wb.create(client), client.hub.cwd, pt_output=DummyOutput())

    def fail(cfg):
        raise LookupError("fixture-private")

    monkeypatch.setattr(ui, "list_models", fail)
    said = []
    app.say = lambda text, style="": said.append(text)
    answers(app, ["Quiet", "https://quiet.example/v1", "", "my-model-id"])
    assert app.login_compatible() is True
    saved = next(i for i in connections.overview()["items"] if i["name"] == "Quiet")
    assert saved["config"]["model"] == "my-model-id"
    assert "fixture-private" not in " ".join(said)


def test_login_offers_the_dialog_instead_of_the_instructions(client, monkeypatch):
    app = ui.Interactive(wb.create(client), client.hub.cwd, pt_output=DummyOutput())
    rows = []
    app.select = lambda title, rows_, **kwargs: rows.append(rows_) or len(rows_) - 1
    app.login_compatible = lambda: True
    app.adopt_credentials = lambda: True
    app.login()
    assert rows[0][-1][0] == "A gateway or a local server" and rows[1][-1][0] == "A gateway or a local server"
```

Notes for the implementer: import `DummyOutput` from `prompt_toolkit.output`. `connections.overview()` reads
`session.read_settings()`, which is the isolated home of the `client` fixture. `test_snapshot_repository_terminal.py`
and `test_meter.py` show how an `Interactive` is built outside a terminal. `app.select` is stubbed with a lambda that
takes `title, rows, **kwargs`, so the implementation must pass `typed=` through `self.select`, not through a
positional argument.

- [ ] **Step 2: Run the tests and confirm they fail**

Run: `uv run pytest -q tests/test_compatible_login.py`
Expected: FAIL — `AttributeError: 'Interactive' object has no attribute 'login_compatible'`.

- [ ] **Step 3: Implement**

`src/freehand/ui.py`:

1. New method `login_compatible(self) -> bool` next to `login_key`:
   - `name = self.ask("Name", "How it is listed under Settings and /model.", default="Custom")`; `None` → return `False`.
   - `base = self.ask("Address", "The service's API address, usually ending in /v1.")`; `None` → return `False`.
     Validate with `workbench.endpoint(base)` inside `try/except WorkbenchError`; on error `self.say(str(exc), "err")`
     and return `False`.
   - `key = self.secret("API key (optional)", "Leave empty for a local server that needs none. It is not shown and is "
     "saved in <auth.json path>.")`; `None` → return `False`.
   - `env = f"FREEHAND_CONNECTION_{uuid.uuid4().hex[:12].upper()}_API_KEY"` only when a key was typed; otherwise no
     variable and `auth: "none"`. Build the probe config `{"provider": providers.CHAT, "api_base": base,
     "api_key_env": env or None, "auth": "api_key" if key else "none"}` and call `ui.list_models(probe)` inside
     `try/except Exception`, using `connections.discovery_error(exc)[1]` as the message; on failure say the message
     and ask for the model ID with `self.ask`.
   - When the list is not empty: `self.select("Which model?", [(m, "") for m in models], typed=("Use “{}”", "a model "
     "the service does not list"))`; an index picks a row, a string is the typed ID, `None` → return `False`.
   - Save: `connections.mutate({"operation": "save", "name": name.strip() or "Custom", "config": {...probe,
     "model": model}, "key": key.strip() or None, "default": True})`; then
     `connections.mutate({"operation": "models", "id": saved["id"], "models": models})`. Wrap in
     `try/except WorkbenchError` → `self.say(str(exc), "err")`, return `False`.
   - `self.say(...)` what was saved (name, address, model) without the key; then return `self.adopt_credentials()`.
2. In `login()`: the last row of the "Which service?" list stays "A gateway or a local server"; replace the
   `self.say("A gateway (LiteLLM, OpenRouter) ...")` paragraph with `return self.login_compatible()`.

`self.select` forwards `**more` to `tui.select`, so `typed=` works. `connections.mutate` and `workbench` are already
imported in `ui.py` (`workbench` is not: import it inside the method with `from freehand import workbench`).

- [ ] **Step 4: Run the tests and confirm they pass**

Run: `uv run pytest -q tests/test_compatible_login.py tests/test_copilot.py tests/test_setup.py tests/test_interactive.py`
Expected: PASS. `tests/test_copilot.py::test_tui_copilot_login_is_offered_without_changing_other_choices` must stay
green (it stubs `select` and `adopt_credentials`).

- [ ] **Step 5: Lint and commit**

```bash
uv run pyflakes src tests .github/scripts
git add src/freehand/ui.py tests/test_compatible_login.py
git commit -m "feat(tui): add a compatible service from /login instead of pointing at config.json"
```

---

### Task 4: `request_headers` for Chat Completions

**Files:**
- Modify: `src/freehand/session.py` (`PROVIDER_SETTINGS` ~52, `USER_SETTINGS` ~46)
- Modify: `src/freehand/workbench.py` (`validate_advanced` ~218-272)
- Modify: `src/freehand/runtime/providers.py` (`Chat.send` ~951-960)
- Modify: `src/freehand/runtime/agent.py` (`DEFAULT_CONFIG` `_doc`)
- Modify: `docs/config.md` (settings table)
- Test: `tests/test_providers.py`, `tests/test_web_model_settings.py` or `tests/test_connections.py`

**Interfaces:**
- Produces: config key `request_headers` — an object of at most 50 entries, names matching `[A-Za-z0-9-]+`, values
  strings of at most 2000 characters without CR, LF or NUL; `content-type` and `authorization` are refused
  (case-insensitively). `Chat.send` sends them on every request, merged last.

- [ ] **Step 1: Write the failing tests**

In `tests/test_providers.py`:

```python
def test_request_headers_are_sent_with_every_chat_completions_request(tmp_path):
    srv = FakeChat([{"content": "one"}, {"content": "two"}])
    try:
        h = chat_session(tmp_path, srv.url, request_headers={"api-version": "2026-01-01", "X-Trace": "abc"})
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert all(r["api-version"] == "2026-01-01" and r["x-trace"] == "abc" for r in srv.headers)


@pytest.mark.parametrize("headers", [
    {"Content-Type": "text/plain"}, {"Authorization": "Bearer x"}, {"Bad Name": "v"}, {"Bad:Name": "v"},
    {"X-Newline": "a\r\nX-Injected: b"}, {"X-Nul": "a\x00b"}, {"X": 1}, {"X": "v" * 2001}, {"X-" * 40: "v"},
    "not-an-object", ["X", "v"]])
def test_invalid_request_headers_are_refused_before_a_request_is_made(tmp_path, headers):
    from freehand import workbench
    with pytest.raises(workbench.WorkbenchError):
        workbench.validate_advanced({"request_headers": headers})
```

- [ ] **Step 2: Run the tests and confirm they fail**

Run: `uv run pytest -q tests/test_providers.py -k request_headers`
Expected: FAIL — the headers are absent from `srv.headers`; `validate_advanced` accepts the invalid objects (it falls
through to the `isinstance(value, str)` branch, so an object raises `WorkbenchError` only by accident — assert the
message names `request_headers` in the implementer's own extra assertion if needed).

- [ ] **Step 3: Implement**

`src/freehand/session.py`: add `"request_headers"` to `PROVIDER_SETTINGS` and `USER_SETTINGS`.

`src/freehand/workbench.py`, `validate_advanced`: a branch for `request_headers` with the rule from Interfaces;
reuse `require(...)` so the message is a `WorkbenchError` like the others.

`src/freehand/runtime/providers.py`, `Chat.send`: after the `x-session-id` line,
`headers.update({str(k): str(v) for k, v in (cfg.get("request_headers") or {}).items()})` — only when the config has
them; keep `Content-Type` and `Authorization` owned by the runtime (the validator refuses them, and here skip any
name that lowercases to either).

`src/freehand/runtime/agent.py`: add a `_doc` entry for `request_headers`.

`docs/config.md`: one table row for `request_headers`.

- [ ] **Step 4: Run the tests and confirm they pass**

Run: `uv run pytest -q tests/test_providers.py tests/test_web_model_settings.py tests/test_connections.py tests/test_connection_checks.py`
Expected: PASS.

- [ ] **Step 5: Lint and commit**

```bash
uv run pyflakes src tests .github/scripts
uv run --no-project --python 3.9 python -I -c "import sys; sys.path.insert(0, 'src/freehand/runtime'); import agent, providers, auth, shellenv, wsclient, calltrace"
git add src/freehand/session.py src/freehand/workbench.py src/freehand/runtime/providers.py src/freehand/runtime/agent.py docs/config.md tests/test_providers.py
git commit -m "feat(runtime): send validated request_headers with Chat Completions requests"
```

---

### Task 5: Docs and the whole-branch check

**Files:**
- Modify: `docs/usage.md`, `docs/gateway.md`, `README.md` (the compatible-API row)

**Interfaces:**
- Consumes: Tasks 1-4.

- [ ] **Step 1: Update the docs**

`docs/usage.md`: in the credentials table, the `openai-chat` row says the key is sent only from the variable named
(no fallback to `OPENAI_API_KEY`); add `freehand models --api-base <url> [--api-key-env <VAR>]` and the `/login` →
"A gateway or a local server" dialog to the commands. `docs/gateway.md`: one paragraph on `request_headers` and on
`freehand models --api-base`. `README.md`: the "Any OpenAI-compatible Chat Completions API" row gains `/login` as the
terminal way.

- [ ] **Step 2: Run the broad core suite**

Run: `uv run --no-sync python .github/scripts/ci.py parallel --shards 3 -- uv run --no-sync pytest -q --suite=core`
Expected: all green (this is the command `docs/ci.md` names for a broad local check).

- [ ] **Step 3: Commit**

```bash
git add docs/usage.md docs/gateway.md README.md
git commit -m "docs: describe the terminal setup of a compatible service"
```
