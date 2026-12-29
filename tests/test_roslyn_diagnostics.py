"""Pull diagnostics and replies to server requests (no server needed)."""

import pytest

from thor.csharp import roslyn

PATH = "/tmp/Program.cs"
URI = roslyn.file_uri(PATH)


class _Transport:
    def __init__(self):
        self.sent = []
        self._id = 0

    def next_id(self):
        self._id += 1
        return self._id

    def send(self, message):
        self.sent.append(message)
        return True

    def send_notification(self, method, params):
        self.send({"method": method, "params": params})


@pytest.fixture
def server(monkeypatch):
    shown = {}
    manager = roslyn.RoslynManager(on_diagnostics=shown.__setitem__)
    manager.transport = _Transport()
    manager.shown = shown
    # Pull when the test says so instead of on a timer thread.
    monkeypatch.setattr(roslyn.threading.Timer, "start", lambda self: None)
    return manager


def _register(manager, *sources):
    manager._on_message({"id": 9, "method": "client/registerCapability", "params": {
        "registrations": [{"id": s, "method": "textDocument/diagnostic",
                           "registerOptions": {"identifier": s}} for s in sources]}})


def _pulls(manager):
    manager.transport.sent.clear()
    manager._pull_now()
    return {m["params"].get("identifier"): m for m in manager.transport.sent}


def _reply(manager, request, *messages, kind="full"):
    items = [{"message": m, "severity": 1, "range": {"start": {"line": 0, "character": 0}}}
             for m in messages]
    result = {"kind": kind, "resultId": "r1", "items": items}
    manager._on_message({"id": request["id"], "result": result})


def test_sources_are_asked_and_merged(server):
    _register(server, "syntax", "semantic")
    server.did_open(PATH, "csharp", 1, "x")
    asked = _pulls(server)
    assert set(asked) == {"syntax", "semantic"}
    _reply(server, asked["syntax"], "a", "shared")
    _reply(server, asked["semantic"], "b", "shared")
    assert [d["message"] for d in server.shown[URI]] == ["a", "shared", "b"]


def test_fixed_error_clears_and_unchanged_keeps(server):
    _register(server, "syntax")
    server.did_open(PATH, "csharp", 1, "x")
    _reply(server, _pulls(server)["syntax"], "error")
    server.did_change(PATH, 2, "y")
    again = _pulls(server)["syntax"]
    assert again["params"]["previousResultId"] == "r1"
    _reply(server, again, kind="unchanged")
    assert len(server.shown[URI]) == 1
    server.did_change(PATH, 3, "z")
    _reply(server, _pulls(server)["syntax"])
    assert server.shown[URI] == []


def test_answer_for_an_older_version_is_ignored(server):
    _register(server, "syntax")
    server.did_open(PATH, "csharp", 1, "x")
    asked = _pulls(server)["syntax"]
    server.did_change(PATH, 2, "y")
    _reply(server, asked, "stale")
    assert server.shown == {}


def test_nothing_is_pulled_from_a_server_that_publishes(server):
    server.did_open(PATH, "csharp", 1, "x")
    assert server._pull_timer is None


def test_server_requests_get_an_answer(server):
    server._on_message({"id": "a", "method": "workspace/configuration",
                        "params": {"items": [{}, {}]}})
    server._on_message({"id": "b", "method": "workspace/applySomething"})
    config, unknown = server.transport.sent
    assert (config["id"], config["result"]) == ("a", [None, None])
    assert unknown["error"]["code"] == -32601 and "result" not in unknown
