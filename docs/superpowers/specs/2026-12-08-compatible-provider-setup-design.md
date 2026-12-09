# Compatible provider setup — design

Date: 2026-12-08. Status: approved by the maintainer of this fork ("сделай всё красиво в терминале и прочем").

## Intent

Freehand already reaches any OpenAI-compatible Chat Completions endpoint, but only through the web/desktop
Settings preset, a hand-written `config.json`, or three CLI flags. In the terminal interface the path dead-ends in a
paragraph of text telling the person to edit `config.json`. This change makes the terminal a first-class way to add
such a service, makes `freehand models` usable against an address that is not configured yet, stops the provider's own
key from being sent to a third-party address, and lets a service that needs extra headers be configured without a
proxy.

## Goals

1. `/login` → "A gateway or a local server" asks for name, address, optional key and model, discovers the models the
   address lists, saves a named connection and switches the fresh session to it.
2. `freehand models --api-base URL [--api-key-env VAR] [--provider P]` lists the models of an address that is not in
   the settings yet.
3. With `--provider openai-chat --api-base <third party>` and no `api_key_env`, no key is sent: neither `OPENAI_API_KEY`
   from the environment nor the one saved in `auth.json`.
4. `request_headers` (an object of string → string) is sent with every Chat Completions request.

## Non-goals

- No change to what the model sees: `prompt.md`, tool descriptions, status line and harness notes stay as they are.
- No new provider, no plugin system, no model catalogue work.
- `reasoning_effort` for an unknown host stays omitted (`_chat_effort` returns `{}`): an unknown server is more likely
  to reject an unknown field than to need it.
- The `stream_options` retry stays as it is (only a 400 whose body names `stream_options`).
- Anthropic Messages and OpenAI Responses keep sending their own default key variable to a custom `api_base`: existing
  gateways and proxies that rely on it must not start answering 401.

## Constraints (from AGENTS.md)

- `src/freehand/runtime/` is standard library only and must import on Python 3.9; no 3.10+ syntax beyond
  `from __future__ import annotations`.
- A change in behaviour comes with a test; no test calls a real model API.
- Lines ≤ 120 characters; comments say why.
- Never write credentials, tokens or `auth.json` contents to a log, transcript or test fixture.
- Do not edit `CHANGELOG.md`.
- The version lives in four places; this change does not touch it.

## Approaches considered

**A. Documentation only.** Rejected: the terminal path stays a dead end and the key leak stays.

**B. Terminal dialog + `models` flags + key guard (chosen core).** Smallest change that removes the reason the feature
looked missing, and closes the one security gap.

**C. B plus `request_headers`.** Chosen as well: a gateway that requires `api-version`, `HTTP-Referer` or a
non-Bearer scheme cannot be configured today without a local proxy. It is additive and validated.

Rejected: a general "provider plugin" abstraction; changing `endpoint()` to allow HTTP on non-loopback hosts;
auto-discovering the protocol (Responses vs Chat) by probing — a wrong guess sends a transcript in the wrong format.

## Design

### Key isolation (security)

Rule: **for `openai-chat`, a key is sent only from a variable the configuration names.** `Chat.api_base` is `""`
(`providers.py:793`), so every Chat Completions address is a third party; the provider default `OPENAI_API_KEY` is
never a fallback there.

Places that fall back to `provider.api_key_env` today and must stop for `openai-chat`:

| Place | Today | After |
| --- | --- | --- |
| `runtime/agent.py` `Agent.credentials()` | `cfg["api_key_env"] or provider.api_key_env` | explicit variable only for `openai-chat` |
| `session.new_config()` | `config["api_key_env"] = prov.api_key_env` | `None` for `openai-chat` unless settings or overrides name one |
| `cli.cmd_models()` | `... or prov.api_key_env` | same rule, plus the new flags |
| `runtime/agent.py` `failure_text()` (401) | names `$OPENAI_API_KEY` | for `openai-chat` without a variable: says no key is sent and names `--api-key-env` |

A variable is "named" when `api_key_env` is present in the CLI overrides, or in the settings while the settings'
provider is the same one. A saved connection names its own (`FREEHAND_CONNECTION_<CID>_API_KEY`,
`connections.py:262-264`), so the web/desktop path is unaffected.

`connections.identity()` and `connections.credential()` keep reporting the provider default: they describe a
connection, they do not decide what is sent.

### `freehand models` flags

`--api-base`, `--api-key-env` (and the existing `--provider`) apply to this one command: no settings are written. With
`--api-base` and no `--api-key-env`, no key is sent (same rule as above). The ChatGPT sign-in branch stays reachable
only for OpenAI's own Responses address.

### Terminal dialog

`/login` → "A gateway or a local server" opens questions instead of printing instructions:

1. Name (default "Custom"), then Address (`https://…/v1`; validated by `workbench.endpoint`, so HTTPS unless
   loopback, no credentials, query or fragment in the URL).
2. API key, optional, typed unseen (`self.secret`); empty means `auth: "none"`.
3. Models: `ui.list_models()` on a probe config `{provider: "openai-chat", api_base, api_key_env, auth}`; on a
   discovery error the message from `connections.discovery_error` is shown and the model ID is typed by hand. The
   list is offered through `self.select` with a typed row (`typed=`) so an ID the service does not list can be used.
4. Save through `connections.mutate({"operation": "save", "name", "config", "key", "default": True})`, which already
   isolates the key variable per connection, then save the discovered list with `operation: "models"`.
5. Switch this session when it can: a session with no items that is not busy is replaced by a new one for the active
   connection (the existing `adopt_credentials` shape). A session that already talked keeps its API, and says so.

Escape at any question leaves nothing saved.

### `request_headers`

`PROVIDER_SETTINGS` gains `request_headers`. `workbench.validate_advanced` requires an object of at most 50 entries
whose names match `[A-Za-z0-9-]+` and whose values are strings of at most 2000 characters without CR, LF or NUL;
`Content-Type` and `Authorization` are refused, because the runtime owns them. `Chat.send` merges them last, so an
explicit header wins over `x-session-id`. Documented as `openai-chat` only.

## Security review points

- Header injection: names and values are validated; CR/LF/NUL are rejected before a value reaches `urllib`.
- Key leakage: no provider default is sent to a Chat Completions address; covered by a test that asserts the fake
  server saw no `authorization` header while `OPENAI_API_KEY` is set in the environment and saved in `auth.json`.
- URL handling: `workbench.endpoint` keeps refusing credentials in the address, so a key cannot be smuggled into a
  URL that is then logged.
- The dialog never prints a key: it goes from the masked buffer to `auth.Store().set_api_key` and is dropped.

## Verification

- `uv run pyflakes src tests .github/scripts` prints nothing.
- Targeted: `tests/test_providers.py`, `tests/test_runtime.py`, `tests/test_connections.py`,
  `tests/test_connection_checks.py`, `tests/test_model_discovery.py`, `tests/test_models_by_connection.py`,
  `tests/test_setup.py`, `tests/test_interactive.py`, `tests/test_tui_fixes.py`, `tests/test_failures.py`.
- Python 3.9 import check of `src/freehand/runtime`.
- Broad: `uv run --no-sync python .github/scripts/ci.py parallel --shards 3 -- uv run --no-sync pytest -q --suite=core`.
- GitHub Actions on the fork: `.github/workflows/ci.yml` on the push and on the pull request.
