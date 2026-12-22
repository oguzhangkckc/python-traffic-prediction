"""docker-compose.prod.yml ve deploy.yml'nin Faz 7b sözleşmeleri (sürüm sabitleme, etiket, loopback port)."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = yaml.safe_load((ROOT / "docker-compose.prod.yml").read_text(encoding="utf-8"))
SERVICES = COMPOSE["services"]
WORKFLOW_TEXT = (ROOT / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")

TIMESCALE = "timescale/timescaledb:2.29.1-pg16@sha256:252a443e2936039b83dd8da1373d01e59e932d1054fa6adf1bc061f1d56ae60a"
REDIS = "redis:7.4.10-alpine@sha256:e7723ff73d963f5cc6d9c4643ea3d989527a402a319239054e9472a7fb9219a2"


def test_third_party_images_pinned_to_tag_and_digest():
    assert SERVICES["timescaledb"]["image"] == TIMESCALE
    assert SERVICES["redis"]["image"] == REDIS
    for name, svc in SERVICES.items():
        image = svc["image"]
        if not image.startswith("ghcr.io/"):
            assert re.fullmatch(r"[\w./-]+:[\w.-]+@sha256:[0-9a-f]{64}", image), name
            assert "latest" not in image, name


def test_own_images_follow_image_tag_with_latest_default():
    own = {n: s["image"] for n, s in SERVICES.items() if s["image"].startswith("ghcr.io/")}
    assert set(own) == {"migrate", "api", "worker", "trainer", "frontend"}
    for name, image in own.items():
        assert image.endswith(":${IMAGE_TAG:-latest}"), name


def test_published_ports_bind_loopback_only():
    published = {n: s.get("ports") for n, s in SERVICES.items() if s.get("ports")}
    assert published == {"api": ["127.0.0.1:8001:8000"], "frontend": ["127.0.0.1:8002:80"]}


def test_trainer_stays_behind_profile():
    assert SERVICES["trainer"]["profiles"] == ["train"]


def test_workflow_has_no_registry_login_on_pi_and_no_compose_down():
    assert "GHCR_PAT" not in WORKFLOW_TEXT and "GHCR_USERNAME" not in WORKFLOW_TEXT
    assert "compose -f docker-compose.prod.yml down" not in WORKFLOW_TEXT
    assert "deploy/deploy.sh" in WORKFLOW_TEXT and "deploy/smoke_test.py" in WORKFLOW_TEXT


def test_workflow_tag_input_and_short_sha_match_metadata_action():
    wf = yaml.safe_load(WORKFLOW_TEXT)
    on = wf.get("on", wf.get(True))
    assert on["workflow_dispatch"]["inputs"]["tag"]["type"] == "string"
    assert "type=sha,prefix=sha-" in WORKFLOW_TEXT
    assert "sha-${GITHUB_SHA::7}" in WORKFLOW_TEXT
    assert wf["jobs"]["deploy"]["concurrency"]["cancel-in-progress"] is False
