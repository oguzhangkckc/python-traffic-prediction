"""model_worker: haftalık yeniden eğitim spawn edilen alt süreçte (sonuç, exit kodu, çökme, iptalde sonlandırma)."""

from __future__ import annotations

import asyncio
import os
import signal
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.services import model_worker as mw

CHILD_ALLOC_MB = 96


def _echo_child(conn, value):
    from src.services.retrain import peak_rss_mb

    blob = bytearray(CHILD_ALLOC_MB * 1024 * 1024)
    blob[::4096] = b"x" * len(blob[::4096])
    conn.send({"value": value, "pid": os.getpid(), "peak_rss_mb": peak_rss_mb()})
    conn.close()


def _crash_child(conn):
    os._exit(3)


def _sleepy_child(conn, pid_file):
    Path(pid_file).write_text(str(os.getpid()))
    time.sleep(120)


async def test_run_in_child_returns_result_and_peak_memory_of_the_child():
    result, exitcode = await mw.run_in_child(_echo_child, "x")
    assert exitcode == 0 and result["value"] == "x" and result["pid"] != os.getpid()
    assert result["peak_rss_mb"] >= CHILD_ALLOC_MB          # tepe bellek alt sürecin kendi ru_maxrss'i


async def test_run_in_child_without_result_reports_exit_code():
    result, exitcode = await mw.run_in_child(_crash_child)
    assert result is None and exitcode == 3


async def test_cancelled_job_terminates_child(tmp_path):
    pid_file = tmp_path / "pid"
    task = asyncio.create_task(mw.run_in_child(_sleepy_child, str(pid_file)))
    for _ in range(400):
        if pid_file.exists() and pid_file.read_text():
            break
        await asyncio.sleep(0.05)
    pid = int(pid_file.read_text())
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    for _ in range(300):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        await asyncio.sleep(0.1)
    else:
        pytest.fail("alt süreç sonlandırılmadı")


def _enabled(monkeypatch):
    settings = SimpleNamespace(retrain=SimpleNamespace(enabled=True))
    monkeypatch.setattr("config.settings.get_settings", lambda: settings)
    return settings


async def test_retrain_job_returns_report_from_child(monkeypatch):
    _enabled(monkeypatch)
    outcomes = [({"failed": False, "summary": "12 lokasyon", "report": {"results": [], "peak_rss_mb": 812.0}}, 0),
                ({"failed": True, "summary": "hepsi hata", "report": {}}, 0)]

    async def fake_run(target, *args, **kwargs):
        assert target is mw._retrain_child
        datetime.fromisoformat(args[0])
        return outcomes.pop(0)

    monkeypatch.setattr(mw, "run_in_child", fake_run)
    assert await mw.retrain_location_models({}) == {"results": [], "peak_rss_mb": 812.0}
    assert await mw.retrain_location_models({}) is False


async def test_retrain_job_warns_when_child_dies_without_report(monkeypatch):
    _enabled(monkeypatch)
    events: list[str] = []
    outcomes = [(None, -signal.SIGKILL), ({"error": "RuntimeError: bağlantı yok"}, 0)]

    async def fake_run(target, *args, **kwargs):
        return outcomes.pop(0)

    async def fake_alert(settings, detail):
        events.append(detail)

    monkeypatch.setattr(mw, "run_in_child", fake_run)
    monkeypatch.setattr(mw, "_alert_child_failure", fake_alert)
    assert await mw.retrain_location_models({}) is False
    assert await mw.retrain_location_models({}) is False
    assert "SIGKILL" in events[0] and "OOM" in events[0] and "worker etkilenmedi" in events[0]
    assert events[1] == "RuntimeError: bağlantı yok"


async def test_retrain_job_skipped_when_disabled(monkeypatch):
    monkeypatch.setattr("config.settings.get_settings",
                        lambda: SimpleNamespace(retrain=SimpleNamespace(enabled=False)))

    async def boom(*args, **kwargs):
        raise AssertionError("alt süreç başlatılmamalı")

    monkeypatch.setattr(mw, "run_in_child", boom)
    assert await mw.retrain_location_models({}) is None


def test_prefer_oom_kill_writes_score_and_tolerates_missing_proc(tmp_path):
    target = tmp_path / "oom_score_adj"
    target.write_text("0")
    assert mw._prefer_oom_kill(target) is True
    assert target.read_text() == "1000"
    assert mw._prefer_oom_kill(tmp_path / "yok" / "oom_score_adj") is False


def test_retrain_child_raises_oom_score_before_the_round(monkeypatch):
    order: list[str] = []
    monkeypatch.setattr("src.infrastructure.logging.setup.setup_logging", lambda: None)
    monkeypatch.setattr(mw, "_prefer_oom_kill", lambda: order.append("oom") or True)

    async def fake_round(now):
        order.append("round")
        return {"failed": False}

    monkeypatch.setattr(mw, "_retrain_in_child", fake_round)
    sent: list = []
    conn = SimpleNamespace(send=sent.append, close=lambda: order.append("close"))
    mw._retrain_child(conn, "2026-12-20T02:00:00+00:00")
    assert order == ["oom", "round", "close"] and sent == [{"failed": False}]
