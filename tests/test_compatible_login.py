"""The terminal way to add an OpenAI-compatible service: asked, discovered, saved as a named connection."""
from __future__ import annotations

import json
import threading
from types import SimpleNamespace

import pytest
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from freehand import connections, session, tui, ui
from freehand.runtime import auth
import test_workbench as wb
from repl_driver import wait_until

client = wb.client
esc = object()                                          # Escape: what tui.ask and tui.secret return is None


def session_dir(client):
    """The folder of the session wb.create made: Interactive takes a path, not its ID."""
    return session.sessions_dir() / wb.create(client)


def answers(app, replies):
    """Answer the dialog's questions in order: text for ask(), secrets for secret(), an index for select()."""
    asked, given = [], iter(replies)

    def take(kind, title):
        asked.append((kind, title))
        value = next(given)
        return None if value is esc else value

    app.ask = lambda title, subtitle="", default="": take("ask", title)
    app.secret = lambda title, subtitle="", allow_empty=False: take("secret", title)
    app.select = lambda title, rows, **kwargs: take("select", title)
    return asked


def lists(monkeypatch, *slugs, fail=None):
    """Stand in for the service's model list: records what the dialog sent with the request."""
    seen = []

    def list_models(token, api_base, timeout=5):
        seen.append((token, api_base))
        if fail:
            raise fail
        return [{"slug": slug, "name": slug} for slug in slugs]

    monkeypatch.setattr(auth, "list_models", list_models)
    return seen


def test_the_dialog_saves_a_connection_with_the_discovered_model_and_an_isolated_key(client, monkeypatch):
    app = ui.Interactive(session_dir(client), client.hub.cwd, pt_output=DummyOutput())
    seen = lists(monkeypatch, "local-a", "local-b")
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
    assert seen == [("sk-typed-unseen", "https://llm.example/v1")]   # the key typed is the one the service sees
    assert connections.overview()["active"] == saved["id"]
    assert [kind for kind, _ in asked] == ["ask", "ask", "secret", "select"]
    assert "sk-typed-unseen" not in json.dumps(connections.overview())


def test_a_local_server_without_a_key_is_saved_as_needing_none(client, monkeypatch):
    app = ui.Interactive(session_dir(client), client.hub.cwd, pt_output=DummyOutput())
    seen = lists(monkeypatch, "qwen-local")
    answers(app, ["", "http://localhost:8000/v1", "", 0])
    assert app.login_compatible() is True
    saved = next(i for i in connections.overview()["items"]
                 if i["config"].get("api_base") == "http://localhost:8000/v1")
    assert saved["config"]["auth"] == "none" and saved["config"]["model"] == "qwen-local"
    assert seen == [(None, "http://localhost:8000/v1")]         # no key typed, none sent
    assert auth.Store().api_keys() == {}


def test_enter_on_the_empty_key_question_saves_a_keyless_service_and_escape_does_not(client, monkeypatch):
    """The real tui.ask over a pipe: Enter on the empty key line must save, Escape must not."""
    seen = lists(monkeypatch, "qwen-local")
    for keys, saved in (("\r", True), ("\x1b", False)):
        app = ui.Interactive(session_dir(client), client.hub.cwd, pt_output=DummyOutput())
        given = iter(["", "http://localhost:8000/v1", 0])
        app.ask = lambda title, subtitle="", default="": next(given)
        app.select = lambda title, rows, **kwargs: next(given)
        before = session.settings_path().read_bytes()
        box = []
        with create_pipe_input() as inp:
            app.pt_input = inp
            t = threading.Thread(target=lambda: box.append(app.login_compatible()), daemon=True)
            t.start()
            wait_until(lambda: tui._questions, what="the key question")
            inp.send_text(keys)
            t.join(10)
        assert box == [saved]
        if saved:
            conn = next(i for i in connections.overview()["items"]
                        if i["config"].get("api_base") == "http://localhost:8000/v1")
            assert conn["config"]["auth"] == "none" and conn["config"]["model"] == "qwen-local"
            assert seen[-1] == (None, "http://localhost:8000/v1")
        else:
            assert session.settings_path().read_bytes() == before
    assert auth.Store().api_keys() == {}


def test_escape_at_any_question_saves_nothing(client, monkeypatch):
    seen = lists(monkeypatch, "local-a")          # only the run that reaches the model list asks the service
    before = session.settings_path().read_bytes()
    for replies in ([esc], ["Name", esc], ["Name", "https://x.example/v1", esc],
                    ["Name", "https://x.example/v1", "sk-typed-unseen", esc]):
        app = ui.Interactive(session_dir(client), client.hub.cwd, pt_output=DummyOutput())
        answers(app, replies)
        assert app.login_compatible() is False
    assert session.settings_path().read_bytes() == before
    assert auth.Store().api_keys() == {}
    assert len(seen) == 1                                  # the fourth run: Escape at the model question


def test_escape_at_each_question_says_nothing_was_saved(client, monkeypatch):
    before = session.settings_path().read_bytes()
    runs = ([esc], ["Name", esc], ["Name", "https://x.example/v1", esc],
            ["Name", "https://x.example/v1", "sk-typed-unseen", esc],
            ["Name", "https://x.example/v1", "", esc])   # last: the Model ID question after a failed discovery
    for i, replies in enumerate(runs):
        lists(monkeypatch, "local-a", fail=LookupError("fixture-private") if i == 4 else None)
        app = ui.Interactive(session_dir(client), client.hub.cwd, pt_output=DummyOutput())
        answers(app, replies)
        said = []
        app.say = lambda text, style="": said.append(text)
        assert app.login_compatible() is False
        assert "Nothing was saved." in said, f"run {i}: {said}"
    assert session.settings_path().read_bytes() == before
    assert auth.Store().api_keys() == {}


def test_an_address_that_is_not_an_endpoint_is_refused_before_anything_is_saved(client, monkeypatch):
    monkeypatch.setattr(auth, "list_models", lambda *args, **kwargs: pytest.fail("nothing must be discovered"))
    before = session.settings_path().read_bytes()
    app = ui.Interactive(session_dir(client), client.hub.cwd, pt_output=DummyOutput())
    answers(app, ["Name", "http://remote.example/v1", "", 0])   # plain HTTP away from loopback
    said = []
    app.say = lambda text, style="": said.append(text)
    assert app.login_compatible() is False
    assert any("HTTPS" in text for text in said)
    assert session.settings_path().read_bytes() == before


def test_an_over_long_name_is_refused_before_anything_else_is_asked(client, monkeypatch):
    monkeypatch.setattr(auth, "list_models", lambda *args, **kwargs: pytest.fail("nothing must be discovered"))
    before = session.settings_path().read_bytes()
    app = ui.Interactive(session_dir(client), client.hub.cwd, pt_output=DummyOutput())
    asked = answers(app, ["n" * 81])                     # no address, no key: the name alone must end the dialog
    said = []
    app.say = lambda text, style="": said.append(text)
    assert app.login_compatible() is False
    assert asked == [("ask", "Name")]
    assert any("80" in text and "Nothing was saved." in text for text in said)
    assert session.settings_path().read_bytes() == before


def test_a_service_that_cannot_list_models_takes_the_model_id_typed(client, monkeypatch):
    app = ui.Interactive(session_dir(client), client.hub.cwd, pt_output=DummyOutput())
    lists(monkeypatch, fail=LookupError("fixture-private"))
    said = []
    app.say = lambda text, style="": said.append(text)
    answers(app, ["Quiet", "https://quiet.example/v1", "", "my-model-id"])
    assert app.login_compatible() is True
    saved = next(i for i in connections.overview()["items"] if i["name"] == "Quiet")
    assert saved["config"]["model"] == "my-model-id"
    assert saved["models"] is None
    assert "fixture-private" not in " ".join(said)


def test_escape_sequences_in_a_model_id_are_not_echoed_raw(client, monkeypatch):
    """A model ID the service names (typed here after discovery fails) must not put escapes on the terminal."""
    app = ui.Interactive(session_dir(client), client.hub.cwd, pt_output=DummyOutput())
    lists(monkeypatch, fail=LookupError("fixture-private"))
    hostile = "evil\x1b[31m\rred\n\x1b]0;pwned\x07model"
    said = []
    app.say = lambda text, style="": said.append(text)
    answers(app, ["Hostile", "https://hostile.example/v1", "", hostile])
    assert app.login_compatible() is True
    saved = next(i for i in connections.overview()["items"] if i["name"] == "Hostile")
    assert saved["config"]["model"] == hostile.strip()        # still usable as the model
    echoed = " ".join(said)
    assert "\x1b" not in echoed and "\r" not in echoed and "\n" not in echoed
    assert "red" in echoed and "model" in echoed              # the readable text stays


def test_a_model_the_service_does_not_list_can_be_typed(client, monkeypatch):
    app = ui.Interactive(session_dir(client), client.hub.cwd, pt_output=DummyOutput())
    lists(monkeypatch, "local-a")
    answers(app, ["Typed", "https://typed.example/v1", "", "hand-written-id"])   # the select()'s typed row
    assert app.login_compatible() is True
    saved = next(i for i in connections.overview()["items"] if i["name"] == "Typed")
    assert saved["config"]["model"] == "hand-written-id" and saved["models"] == ["local-a"]


def test_an_unusable_model_list_leaves_no_connection_and_no_key(client, monkeypatch):
    """clean_models refuses these lists: the refusal must come before anything is written."""
    before = session.settings_path().read_bytes()
    for slugs in (["ok-model", "m" * 1001], [f"m{i}" for i in range(1001)]):
        app = ui.Interactive(session_dir(client), client.hub.cwd, pt_output=DummyOutput())
        lists(monkeypatch, *slugs)
        said = []
        app.say = lambda text, style="": said.append(text)
        answers(app, ["Doomed", "https://doomed.example/v1", "sk-typed-unseen", 0])
        assert app.login_compatible() is False
        assert any("Nothing was saved." in text for text in said)
        assert session.settings_path().read_bytes() == before
        assert auth.Store().api_keys() == {}
        assert all(i["name"] != "Doomed" for i in connections.overview()["items"])


def test_a_failed_model_list_save_does_not_claim_nothing_was_saved(client, monkeypatch):
    from freehand import workbench
    app = ui.Interactive(session_dir(client), client.hub.cwd, pt_output=DummyOutput())
    lists(monkeypatch, "local-a")
    real = connections.mutate

    def failing(request):
        if request.get("operation") == "models":
            raise workbench.WorkbenchError("Could not save the model list.", 500)
        return real(request)

    monkeypatch.setattr(connections, "mutate", failing)
    said = []
    app.say = lambda text, style="": said.append(text)
    app.adopt_credentials = lambda: False
    answers(app, ["Half", "https://half.example/v1", "sk-typed-unseen", 0])
    assert app.login_compatible() is False
    saved = next(i for i in connections.overview()["items"] if i["name"] == "Half")
    assert saved["config"]["model"] == "local-a" and connections.overview()["active"] == saved["id"]
    assert any("saved" in text for text in said)
    assert not any("Nothing was saved." in text for text in said)


def test_login_offers_the_dialog_instead_of_the_instructions(client, monkeypatch):
    app = ui.Interactive(session_dir(client), client.hub.cwd, pt_output=DummyOutput())
    rows, said = [], []
    # "Another service" (row 3 of the first list), then the last row of "Which service?"
    app.select = lambda title, rows_, **kwargs: rows.append(rows_) or (3 if len(rows) == 1 else len(rows_) - 1)
    app.say = lambda text, style="": said.append(text)
    app.login_compatible = lambda: True
    app.adopt_credentials = lambda: True
    assert app.login() is True
    assert rows[0][3][0].startswith("Another service")       # the row the dialog hangs off
    assert rows[1][-1][0] == "A gateway or a local server"   # its last row opens the dialog, not instructions
    assert said == []                                    # the paragraph about config.json is gone


def test_the_first_login_list_offers_the_compatible_dialog_directly():
    """The dialog is a row of its own in the first list, after Copilot; picking it adopts nothing extra."""
    seen, called = [], []

    def choose(title, rows, **kwargs):
        seen.append(rows)
        return 5

    fake = SimpleNamespace(agent=SimpleNamespace(cfg={"provider": "copilot"}), select=choose,
                           login_compatible=lambda: called.append(True) or True,
                           adopt_credentials=lambda: pytest.fail("login_compatible adopts its own credentials"))
    assert ui.Interactive.login(fake) is True
    assert seen[0][-1][0] == "Add an OpenAI-compatible service" and called == [True]
