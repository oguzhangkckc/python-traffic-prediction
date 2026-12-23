"""deploy/smoke_test.py: gerçek bir yerel HTTP sunucusuna karşı."""

from __future__ import annotations

import importlib.util
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "deploy" / "smoke_test.py"
_spec = importlib.util.spec_from_file_location("smoke_test", SCRIPT)
smoke = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(smoke)


class Stub:
    def __init__(self):
        self.responses: dict[str, list[tuple[int, dict]]] = {}
        self.calls: list[str] = []

    def reply(self, path: str) -> tuple[int, dict]:
        self.calls.append(path)
        queue = self.responses.get(path) or [(404, {"detail": "yok"})]
        return queue.pop(0) if len(queue) > 1 else queue[0]


@pytest.fixture
def server():
    stub = Stub()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            code, body = stub.reply(self.path)
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield stub, f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


def _run(base, **kw):
    params = dict(timeout=30, interval=1, max_data_age=600, skip_data_age=False, require_meta=False,
                  request_timeout=2, sleep=lambda s: None)
    params.update(kw)
    return smoke.run(base, **params)


def test_health_and_fresh_data_pass(server, capsys):
    stub, base = server
    stub.responses[smoke.HEALTH_PATH] = [(200, {"data_age_seconds": 42.0})]
    assert _run(base)
    assert "SMOKE OK (1. deneme): health 200, data_age 42 sn" in capsys.readouterr().out


def test_waits_until_api_comes_up_and_data_is_fresh(server):
    stub, base = server
    stub.responses[smoke.HEALTH_PATH] = [(503, {}), (200, {"data_age_seconds": 900}), (200, {"data_age_seconds": 30})]
    assert _run(base)
    assert stub.calls.count(smoke.HEALTH_PATH) == 3


def test_stale_data_fails_after_timeout(server, capsys):
    stub, base = server
    stub.responses[smoke.HEALTH_PATH] = [(200, {"data_age_seconds": 900})]
    clock = iter(range(0, 1000, 10))
    assert not _run(base, timeout=30, interval=10, clock=lambda: next(clock))
    out = capsys.readouterr().out
    assert out.strip().splitlines()[-1].startswith("SMOKE FAIL")
    assert "data_age_seconds 900 ≥ 600" in out


def test_missing_data_age_fails_unless_skipped(server):
    stub, base = server
    stub.responses[smoke.HEALTH_PATH] = [(200, {"data_age_seconds": None})]
    assert not _run(base, timeout=0)
    assert _run(base, timeout=0, skip_data_age=True)


def test_meta_required_only_when_asked(server, capsys):
    stub, base = server
    stub.responses[smoke.HEALTH_PATH] = [(200, {"data_age_seconds": 10})]
    assert _run(base, timeout=0)
    assert smoke.META_PATH not in stub.calls
    assert not _run(base, timeout=0, require_meta=True)
    assert "segment meta 404" in capsys.readouterr().out
    stub.responses[smoke.META_PATH] = [(200, {"version": "v1"})]
    assert _run(base, timeout=0, require_meta=True)


def test_connection_refused_is_a_failure_not_a_crash(capsys):
    assert not _run("http://127.0.0.1:9", timeout=0)
    assert "health bağlantı yok" in capsys.readouterr().out


def test_main_exit_codes(server):
    stub, base = server
    stub.responses[smoke.HEALTH_PATH] = [(200, {"data_age_seconds": 5})]
    assert smoke.main(["--base", base, "--timeout", "0"]) == 0
    stub.responses[smoke.HEALTH_PATH] = [(200, {"data_age_seconds": 5000})]
    assert smoke.main(["--base", base, "--timeout", "0"]) == 1
