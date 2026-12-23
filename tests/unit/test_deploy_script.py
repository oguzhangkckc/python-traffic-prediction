"""deploy/deploy.sh: sahte docker + python3 (smoke) ile akış, geri dönüş ve durum dosyası."""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
REPO = "o/r"
API, FE = f"ghcr.io/{REPO}/traffic-api", f"ghcr.io/{REPO}/traffic-frontend"

FAKE_DOCKER = r"""#!/usr/bin/env bash
F="$FAKE_DIR"
echo "docker $*" >> "$F/calls"
has() { grep -qxF "$1" "$F/images" 2>/dev/null; }
case "$1" in
  ps) [ -f "$F/trainer_running" ] && echo abc123; exit 0 ;;
  pull) img="${@: -1}"; grep -qxF "$img" "$F/pull_fail" 2>/dev/null && exit 1; echo "$img" >> "$F/images"; exit 0 ;;
  tag) echo "$3" >> "$F/images"; exit 0 ;;
  rmi) grep -vxF "$2" "$F/images" > "$F/images.tmp"; mv "$F/images.tmp" "$F/images"; exit 0 ;;
  images) repo="${@: -1}"; sed -n "s|^$repo:||p" "$F/images"; exit 0 ;;
  image)
    [ "$2" = prune ] && exit 0
    has "$3" && exit 0; exit 1 ;;
  inspect)
    case "$3" in
      *Image*) [ -f "$F/running" ] || exit 1; echo "sha256:id-$4"; exit 0 ;;
      *Status*) cat "$F/worker_status" 2>/dev/null || echo running; exit 0 ;;
    esac ;;
  exec)
    shift 2
    if [ "$2" = EXISTS ]; then [ -f "$F/meta_exists" ] && echo 1 || echo 0; exit 0; fi
    if [ "$2" = SET ]; then printf '%s' "$4" > "$F/deploy_last"; echo "$6" > "$F/deploy_last_ttl"; exit 0; fi
    exit 0 ;;
  compose)
    if [[ " $* " == *" up "* ]]; then
      echo "$IMAGE_TAG" > "$F/current_up"; echo "$IMAGE_TAG" >> "$F/ups"
      [ -f "$F/up_fail_$IMAGE_TAG" ] && exit 1
    fi
    exit 0 ;;
esac
exit 0
"""

FAKE_PYTHON = r"""#!/usr/bin/env bash
F="$FAKE_DIR"
echo "python3 $*" >> "$F/smoke_calls"
if [[ " $* " == *" --timeout 0 "* ]]; then [ -f "$F/baseline_fail" ] && exit 1; exit 0; fi
tag=$(cat "$F/current_up" 2>/dev/null)
if [ -f "$F/smoke_sleep" ]; then touch "$F/smoke_started"; sleep "$(cat "$F/smoke_sleep")"; fi
[ -f "$F/smoke_fail_$tag" ] && { echo "SMOKE FAIL"; exit 1; }
echo "SMOKE OK"; exit 0
"""


class World:
    def __init__(self, tmp: Path):
        self.dir = tmp / "deploydir"
        (self.dir / "deploy").mkdir(parents=True)
        shutil.copy(ROOT / "deploy" / "deploy.sh", self.dir / "deploy" / "deploy.sh")
        self.fake = tmp / "fake"
        self.fake.mkdir()
        bin_dir = tmp / "bin"
        bin_dir.mkdir()
        for name, body in (("docker", FAKE_DOCKER), ("python3", FAKE_PYTHON)):
            p = bin_dir / name
            p.write_text(body)
            p.chmod(0o755)
        self.bin = bin_dir
        (self.fake / "images").write_text("")

    def touch(self, name: str, content: str = "") -> None:
        (self.fake / name).write_text(content)

    def images(self) -> set[str]:
        return set((self.fake / "images").read_text().split())

    def add_images(self, *tags: str) -> None:
        with (self.fake / "images").open("a") as f:
            for t in tags:
                f.write(f"{API}:{t}\n{FE}:{t}\n")

    def state(self) -> dict[str, str]:
        p = self.dir / ".deploy_state"
        if not p.exists():
            return {}
        return dict(line.split("=", 1) for line in p.read_text().splitlines())

    def set_state(self, current: str, previous: str = "") -> None:
        (self.dir / ".deploy_state").write_text(f"current={current}\nprevious={previous}\nat=2026-12-20T00:00:00Z\n")

    def last(self) -> dict | None:
        p = self.fake / "deploy_last"
        return json.loads(p.read_text()) if p.exists() else None

    def ups(self) -> list[str]:
        p = self.fake / "ups"
        return p.read_text().split() if p.exists() else []

    def smoke_calls(self) -> list[str]:
        p = self.fake / "smoke_calls"
        return p.read_text().splitlines() if p.exists() else []

    def env(self, **env: str) -> dict[str, str]:
        base_env = {
            "PATH": f"{self.bin}:/usr/bin:/bin", "FAKE_DIR": str(self.fake), "GITHUB_REPOSITORY": REPO,
            "TRAINER_POLL_SECONDS": "0", "HOME": str(self.dir),
        }
        base_env.update(env)
        return base_env

    def popen(self, tag: str, **kw) -> subprocess.Popen:
        return subprocess.Popen(
            ["bash", str(self.dir / "deploy" / "deploy.sh"), tag, "", "push"], env=self.env(), **kw,
        )

    def wait_for(self, name: str, timeout: float = 20) -> None:
        deadline = time.monotonic() + timeout
        while not (self.fake / name).exists():
            assert time.monotonic() < deadline, f"{name} oluşmadı"
            time.sleep(0.05)

    def run(self, tag: str, commit: str = "", trigger: str = "push", **env: str) -> subprocess.CompletedProcess:
        base_env = {
            "PATH": f"{self.bin}:/usr/bin:/bin", "FAKE_DIR": str(self.fake), "GITHUB_REPOSITORY": REPO,
            "TRAINER_POLL_SECONDS": "0", "HOME": str(self.dir),
        }
        base_env.update(env)
        return subprocess.run(
            ["bash", str(self.dir / "deploy" / "deploy.sh"), tag, commit, trigger],
            env=base_env, capture_output=True, text=True, timeout=60,
        )


def _summary(proc: subprocess.CompletedProcess) -> str:
    return "\n".join(line for line in proc.stdout.splitlines() if line.startswith("SUMMARY| "))


@pytest.fixture
def world(tmp_path):
    if shutil.which("bash") is None:
        pytest.skip("bash yok")
    return World(tmp_path)


def test_success_advances_state_retags_latest_and_records_ok(world):
    world.set_state("sha-1111111", "sha-0000000")
    world.add_images("sha-1111111", "sha-0000000", "sha-9999999")
    proc = world.run("sha-2222222", "2222222abcdef", "push")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert world.ups() == ["sha-2222222"]
    state = world.state()
    assert (state["current"], state["previous"]) == ("sha-2222222", "sha-1111111")
    last = world.last()
    assert last["status"] == "ok" and last["tag"] == "sha-2222222" and last["sha"] == "2222222abcdef"
    assert last["rollback"] is None and last["trigger"] == "push"
    assert (world.fake / "deploy_last_ttl").read_text().strip() == "7776000"
    imgs = world.images()
    assert {f"{API}:sha-2222222", f"{API}:sha-1111111", f"{API}:latest", f"{FE}:latest"} <= imgs
    # yalnız canlı + geri dönüş hedefi kalır
    assert f"{API}:sha-0000000" not in imgs and f"{API}:sha-9999999" not in imgs
    assert "✅ sha-2222222 canlıda (geri dönüş hedefi: sha-1111111)" in _summary(proc)
    assert "docker compose -f docker-compose.prod.yml down" not in (world.fake / "calls").read_text()


def test_smoke_failure_rolls_back_to_previous_tag(world):
    world.set_state("sha-1111111", "sha-0000000")
    world.add_images("sha-1111111")
    world.touch("smoke_fail_sha-2222222")
    proc = world.run("sha-2222222", "2222222", "push")
    assert proc.returncode == 1
    assert world.ups() == ["sha-2222222", "sha-1111111"]
    state = world.state()
    assert (state["current"], state["previous"]) == ("sha-1111111", "sha-0000000")
    last = world.last()
    assert (last["status"], last["rollback"], last["reason"]) == ("rolled_back", "sha-1111111", "smoke")
    assert f"{API}:latest" in world.images()
    s = _summary(proc)
    assert "❌ sha-2222222: smoke test 300 sn içinde geçmedi." in s
    assert "↩️ sha-1111111 etiketine dönüldü" in s


def test_compose_up_failure_rolls_back(world):
    world.set_state("sha-1111111")
    world.add_images("sha-1111111")
    world.touch("up_fail_sha-2222222")
    proc = world.run("sha-2222222")
    assert proc.returncode == 1
    assert world.last()["reason"] == "up" and world.last()["status"] == "rolled_back"


def test_worker_not_running_rolls_back(world):
    world.set_state("sha-1111111")
    world.add_images("sha-1111111")
    world.touch("worker_status", "restarting")
    proc = world.run("sha-2222222")
    assert proc.returncode == 1
    assert world.last()["reason"] == "worker"
    # dönüşte de worker çalışmıyor → geri dönüş başarısız
    assert world.last()["status"] == "rollback_failed"


def test_failed_rollback_is_recorded(world):
    world.set_state("sha-1111111")
    world.add_images("sha-1111111")
    world.touch("smoke_fail_sha-2222222")
    world.touch("smoke_fail_sha-1111111")
    proc = world.run("sha-2222222")
    assert proc.returncode == 1
    assert world.last()["status"] == "rollback_failed"
    assert world.state()["current"] == "sha-1111111"
    assert "‼️" in _summary(proc)


def test_first_tagged_deploy_tags_running_images_as_predeploy(world):
    world.touch("running")
    world.touch("smoke_fail_sha-2222222")
    proc = world.run("sha-2222222")
    assert proc.returncode == 1
    assert {f"{API}:predeploy", f"{FE}:predeploy"} <= world.images()
    assert world.ups() == ["sha-2222222", "predeploy"]
    assert world.state()["current"] == "predeploy"
    assert world.last()["rollback"] == "predeploy"


def test_no_rollback_target_records_failed(world):
    world.touch("smoke_fail_sha-2222222")
    proc = world.run("sha-2222222")
    assert proc.returncode == 1
    assert world.ups() == ["sha-2222222"]
    assert world.last()["status"] == "failed"
    assert "Dönülecek önceki etiket yok" in _summary(proc)


def test_pull_failure_changes_nothing(world):
    world.set_state("sha-1111111")
    world.touch("pull_fail", f"{API}:sha-2222222\n")
    proc = world.run("sha-2222222")
    assert proc.returncode == 1
    assert world.ups() == [] and world.last() is None
    assert world.state()["current"] == "sha-1111111"
    assert "imajları çekilemedi" in _summary(proc)


def test_running_trainer_blocks_deploy_after_wait(world):
    world.set_state("sha-1111111")
    world.touch("trainer_running")
    proc = world.run("sha-2222222", TRAINER_WAIT_MINUTES="0")
    assert proc.returncode == 1
    assert world.ups() == [] and world.last() is None
    assert "trainer 0 dk sonra hâlâ çalışıyor; deploy yapılmadı" in _summary(proc)
    calls = (world.fake / "calls").read_text()
    assert "label=com.docker.compose.service=trainer" in calls


def test_redeploying_current_tag_keeps_previous_as_rollback_target(world):
    world.set_state("sha-2222222", "sha-1111111")
    world.add_images("sha-2222222", "sha-1111111")
    proc = world.run("sha-2222222", trigger="workflow_dispatch")
    assert proc.returncode == 0
    assert world.state() | {"at": ""} == {"current": "sha-2222222", "previous": "sha-1111111", "at": ""}
    assert world.last()["trigger"] == "workflow_dispatch"


def test_stale_data_before_deploy_relaxes_data_age_and_meta_follows_redis(world):
    world.set_state("sha-1111111")
    world.add_images("sha-1111111")
    world.touch("baseline_fail")
    world.touch("meta_exists")
    proc = world.run("sha-2222222")
    assert proc.returncode == 0
    final = world.smoke_calls()[-1]
    assert "--skip-data-age" in final and "--require-meta" in final and "--timeout 300" in final
    assert "veri tazeliği zaten bozuktu" in _summary(proc)


def test_strict_smoke_without_meta_by_default(world):
    world.set_state("sha-1111111")
    world.add_images("sha-1111111")
    assert world.run("sha-2222222").returncode == 0
    final = world.smoke_calls()[-1]
    assert "--skip-data-age" not in final and "--require-meta" not in final


@pytest.mark.parametrize("args", [
    ("latest",), ("sha-XYZ",), ("sha-1234567; rm -rf /",),
    ("sha-1234567", "not-hex"), ("sha-1234567", "", "Push!"),
])
def test_rejects_malformed_arguments(world, args):
    proc = subprocess.run(
        ["bash", str(world.dir / "deploy" / "deploy.sh"), *args],
        env={"PATH": f"{world.bin}:/usr/bin:/bin", "FAKE_DIR": str(world.fake)},
        capture_output=True, text=True, timeout=30,
    )
    assert proc.returncode == 2
    assert not (world.fake / "calls").exists()


def test_script_is_valid_bash():
    assert subprocess.run(["bash", "-n", str(ROOT / "deploy" / "deploy.sh")]).returncode == 0
    assert os.access(ROOT / "deploy" / "deploy.sh", os.R_OK)


def _assert_finished_ok(world: World, proc: subprocess.Popen) -> None:
    assert proc.wait(timeout=30) == 0
    assert world.state()["current"] == "sha-2222222"
    assert world.last()["status"] == "ok"
    log = (world.dir / ".deploy.log").read_text()
    assert "SUMMARY| ✅ sha-2222222 canlıda" in log


def test_survives_sighup_to_process_group_mid_smoke(world):
    """pty'li SSH oturumu koparsa oturumun tüm süreç grubu SIGHUP alır: betik ve çocukları devam etmeli."""
    world.set_state("sha-1111111")
    world.add_images("sha-1111111")
    world.touch("smoke_sleep", "1")
    proc = world.popen("sha-2222222", stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    world.wait_for("smoke_started")
    os.killpg(proc.pid, signal.SIGHUP)
    _assert_finished_ok(world, proc)


def test_survives_closed_stdout_mid_smoke(world):
    """pty'siz SSH (deploy.yml) koparsa okuyan taraf kapanır; sonraki yazışlar SIGPIPE/EPIPE almamalı, sonuç
    .deploy_state, deploy:last ve .deploy.log'a yine yazılmalı."""
    world.set_state("sha-1111111")
    world.add_images("sha-1111111")
    world.touch("smoke_sleep", "1")
    proc = world.popen("sha-2222222", stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    world.wait_for("smoke_started")
    proc.stdout.close()
    _assert_finished_ok(world, proc)


def test_without_traps_closed_stdout_kills_the_script(world, tmp_path):
    """Koruma olmadan aynı senaryoda betik ölür: testin gerçekten koparmayı canlandırdığının kanıtı."""
    script = tmp_path / "bare.sh"
    script.write_text('set -euo pipefail\nfor i in 1 2 3 4 5 6; do echo "satır $i"; sleep 0.2; done\n'
                      f'touch {tmp_path / "bitti"}\n')
    proc = subprocess.Popen(["bash", str(script)], stdout=subprocess.PIPE)
    proc.stdout.readline()
    proc.stdout.close()
    proc.wait(timeout=10)
    assert not (tmp_path / "bitti").exists()
