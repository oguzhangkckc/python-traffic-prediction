#!/usr/bin/env bash
# Pi'de deploy (Faz 7.6). deploy.yml bu dosyayı deploy dizinine kopyalar ve ssh ile çağırır; GitHub'a
# ulaşılamazsa Pi'de elle de çalışır (docs/ops.md "Deploy ve geri dönüş"):
#   bash deploy/deploy.sh <sha-etiketi> [commit-sha] [tetikleyen]
# Akış: trainer bekle → imajları çek → IMAGE_TAG=<etiket> up -d → smoke test → başarılıysa .deploy_state'i ilerlet,
# değilse önceki etikete dön. Sonuç Redis deploy:last'e (monitor deploy_rollback) ve "SUMMARY|" satırlarına yazılır.
set -euo pipefail
# SSH koparsa betik yarıda kalmasın (up bitmiş, smoke / geri dönüş / state yazılmamış). pty'li oturum SIGHUP gönderir;
# pty'siz oturumda (deploy.yml) öldüren, kapanan stdout'a ilk yazıştaki SIGPIPE'tır. Yok sayma çocuklara da geçer.
trap '' HUP PIPE

TAG=${1:?kullanım: deploy.sh <sha-etiketi> [commit-sha] [tetikleyen]}
COMMIT=${2:-}
TRIGGER=${3:-manual}
REPO=${GITHUB_REPOSITORY:-oguzhangkckc/python-traffic-prediction}

TRAINER_WAIT_MINUTES=${TRAINER_WAIT_MINUTES:-90}
TRAINER_POLL_SECONDS=${TRAINER_POLL_SECONDS:-60}
SMOKE_TIMEOUT=${SMOKE_TIMEOUT:-300}
SMOKE_INTERVAL=${SMOKE_INTERVAL:-10}
API_URL=${API_URL:-http://127.0.0.1:8001}
DEPLOY_RECORD_TTL=${DEPLOY_RECORD_TTL:-7776000}
COMPOSE_PROJECT=traffic-prediction

# Değerler JSON'a ve docker argümanlarına ham girer; biçim burada sınırlanır
if [[ ! "$TAG" =~ ^(sha-[0-9a-f]{7,40}|predeploy)$ ]]; then
  echo "SUMMARY| Geçersiz etiket: '$TAG' (sha-<hex> ya da predeploy beklenir)"; exit 2
fi
if [[ -n "$COMMIT" && ! "$COMMIT" =~ ^[0-9a-f]{7,40}$ ]]; then echo "SUMMARY| Geçersiz commit: '$COMMIT'"; exit 2; fi
if [[ ! "$TRIGGER" =~ ^[a-z_]{1,32}$ ]]; then echo "SUMMARY| Geçersiz tetikleyen: '$TRIGGER'"; exit 2; fi
if [[ ! "$REPO" =~ ^[a-z0-9._/-]+$ ]]; then echo "SUMMARY| Geçersiz depo adı: '$REPO'"; exit 2; fi

cd "$(dirname "$0")/.."
export GITHUB_REPOSITORY=$REPO
API=ghcr.io/$REPO/traffic-api
FE=ghcr.io/$REPO/traffic-frontend
STATE=.deploy_state

log() { echo "[deploy $(date -u +%H:%M:%S)] $*"; }
summary() { echo "SUMMARY| $*"; }
compose() { docker compose -f docker-compose.prod.yml "$@"; }

if command -v flock >/dev/null 2>&1; then
  exec 9>.deploy.lock
  flock -n 9 || { summary "Başka bir deploy sürüyor; hiçbir şey değişmedi."; exit 1; }
fi

# Çıktı .deploy.log'a da yazılır. Bağlantı kopunca GNU tee (warn-nopipe) yalnız dosyaya yazmaya devam eder; betik ve
# docker compose kapalı bir boruya hiç yazmaz
LOG=.deploy.log
if tee --output-error=warn-nopipe </dev/null >/dev/null 2>&1; then
  exec > >(tee --output-error=warn-nopipe "$LOG") 2>&1
else
  exec > >(tee "$LOG") 2>&1
fi

state_get() {
  [ -f "$STATE" ] || return 0
  sed -n "s/^$1=//p" "$STATE" | tail -1
}

state_write() {
  printf 'current=%s\nprevious=%s\nat=%s\n' "$1" "$2" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$STATE.tmp"
  mv "$STATE.tmp" "$STATE"
}

jstr() { if [ -n "$1" ]; then printf '"%s"' "$1"; else printf 'null'; fi; }

record() {
  local json
  json=$(printf '{"tag":"%s","sha":%s,"status":"%s","rollback":%s,"reason":%s,"at":"%s","trigger":"%s"}' \
    "$TAG" "$(jstr "$COMMIT")" "$1" "$(jstr "$2")" "$(jstr "$3")" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$TRIGGER")
  docker exec traffic_redis redis-cli SET deploy:last "$json" EX "$DEPLOY_RECORD_TTL" >/dev/null \
    || log "uyarı: deploy:last Redis'e yazılamadı"
}

trainer_running() {
  [ -n "$(docker ps -q --filter "label=com.docker.compose.project=$COMPOSE_PROJECT" \
    --filter label=com.docker.compose.service=trainer)" ]
}

ensure_images() {
  docker image inspect "$API:$1" >/dev/null 2>&1 || docker pull -q "$API:$1" >/dev/null || return 1
  docker image inspect "$FE:$1" >/dev/null 2>&1 || docker pull -q "$FE:$1" >/dev/null || return 1
}

up_tag() { IMAGE_TAG="$1" compose up -d --remove-orphans; }

worker_running() { [ "$(docker inspect -f '{{.State.Status}}' traffic_worker 2>/dev/null)" = running ]; }

run_python() {
  local script=$1
  shift
  if command -v python3 >/dev/null 2>&1; then
    python3 "$script" "$@"
  else
    docker run --rm --network host -v "$PWD/deploy:/deploy:ro" --entrypoint python "$API:$TAG" \
      "/deploy/$(basename "$script")" "$@"
  fi
}

smoke() {
  local args=(--base "$API_URL" --interval "$SMOKE_INTERVAL")
  [ "$STRICT_AGE" = 1 ] || args+=(--skip-data-age)
  [ "$REQUIRE_META" = 1 ] && args+=(--require-meta)
  run_python deploy/smoke_test.py "${args[@]}" "$@"
}

retag_latest() {
  # Etiketsiz compose komutları (systemd trainer, elle up) ${IMAGE_TAG:-latest} ile canlıdaki imajı alsın
  docker tag "$API:$1" "$API:latest"
  docker tag "$FE:$1" "$FE:latest"
}

prune_images() {
  local repo t
  for repo in "$API" "$FE"; do
    for t in $(docker images --format '{{.Tag}}' "$repo"); do
      case " latest $* " in *" $t "*) continue ;; esac
      docker rmi "$repo:$t" >/dev/null 2>&1 || true
    done
  done
  docker image prune -f >/dev/null 2>&1 || true
}

diagnostics() {
  compose ps || true
  compose logs migrate --tail=40 || true
  compose logs api --tail=60 || true
  compose logs worker --tail=60 || true
}

reason_text() {
  case "$1" in
    up) echo "konteynerler başlamadı (migrate ya da compose up)" ;;
    smoke) echo "smoke test ${SMOKE_TIMEOUT} sn içinde geçmedi" ;;
    worker) echo "worker çalışmıyor" ;;
    *) echo "$1" ;;
  esac
}

fail() {
  local reason=$1
  summary "❌ $TAG: $(reason_text "$reason")."
  diagnostics
  if [ -z "$ROLLBACK_TO" ]; then
    record failed "" "$reason"
    summary "Dönülecek önceki etiket yok (.deploy_state boş); Pi'de durum elle incelenmeli."
    exit 1
  fi
  log "geri dönüş: IMAGE_TAG=$ROLLBACK_TO"
  if ensure_images "$ROLLBACK_TO" && up_tag "$ROLLBACK_TO" && smoke --timeout "$SMOKE_TIMEOUT" && worker_running; then
    retag_latest "$ROLLBACK_TO"
    state_write "$ROLLBACK_TO" "$ROLLBACK_PREVIOUS"
    record rolled_back "$ROLLBACK_TO" "$reason"
    summary "↩️ $ROLLBACK_TO etiketine dönüldü, smoke test geçti. Monitor deploy_rollback warning verecek."
  else
    record rollback_failed "$ROLLBACK_TO" "$reason"
    summary "‼️ $ROLLBACK_TO etiketine dönüş de smoke test'i geçmedi; Pi'de elle müdahale gerekli."
    diagnostics
  fi
  exit 1
}

waited=0
while trainer_running; do
  if [ "$waited" -ge $((TRAINER_WAIT_MINUTES * 60)) ]; then
    summary "Aylık trainer $TRAINER_WAIT_MINUTES dk sonra hâlâ çalışıyor; deploy yapılmadı, hiçbir şey değişmedi. Trainer bitince yeniden çalıştır."
    exit 1
  fi
  [ "$waited" -eq 0 ] && log "trainer çalışıyor; bitmesi bekleniyor (en çok $TRAINER_WAIT_MINUTES dk)"
  sleep "$TRAINER_POLL_SECONDS"
  waited=$((waited + TRAINER_POLL_SECONDS))
done

log "imajlar: $TAG"
if ! ensure_images "$TAG"; then
  summary "❌ $TAG imajları çekilemedi (etiket yok ya da GHCR erişimi yok); hiçbir şey değişmedi."
  exit 1
fi

CURRENT=$(state_get current)
PREVIOUS=$(state_get previous)
if [ -z "$CURRENT" ]; then
  # İlk etiketli deploy: çalışan imajlar 'predeploy' olarak etiketlenir ki geri dönülecek bir hedef olsun
  if api_id=$(docker inspect -f '{{.Image}}' traffic_api 2>/dev/null) \
    && fe_id=$(docker inspect -f '{{.Image}}' traffic_frontend 2>/dev/null); then
    docker tag "$api_id" "$API:predeploy"
    docker tag "$fe_id" "$FE:predeploy"
    CURRENT=predeploy
    log "çalışan imajlar predeploy olarak etiketlendi"
  fi
fi
if [ "$CURRENT" != "$TAG" ]; then
  ROLLBACK_TO=$CURRENT
  ROLLBACK_PREVIOUS=$PREVIOUS
else
  ROLLBACK_TO=$PREVIOUS
  ROLLBACK_PREVIOUS=""
fi

REQUIRE_META=0
if [ "$(docker exec traffic_redis redis-cli EXISTS segfc:meta 2>/dev/null)" = 1 ]; then REQUIRE_META=1; fi
STRICT_AGE=1
if ! smoke --timeout 0 >/dev/null; then
  # Deploy öncesi de bayatsa (TKM kesintisi gibi) veri yaşı bu deploy'u ölçmez; health 200 (+ meta) yeterli
  STRICT_AGE=0
  summary "⚠️ Deploy öncesi health ya da veri tazeliği zaten bozuktu; smoke test data_age koşulunu aramayacak."
fi

log "IMAGE_TAG=$TAG up -d (geri dönüş hedefi: ${ROLLBACK_TO:-yok})"
up_tag "$TAG" || fail up
compose logs migrate --tail=20 || true
smoke --timeout "$SMOKE_TIMEOUT" || fail smoke
worker_running || fail worker

state_write "$TAG" "$ROLLBACK_TO"
retag_latest "$TAG"
record ok "" ""
prune_images "$TAG" "$ROLLBACK_TO"
compose ps
summary "✅ $TAG canlıda (geri dönüş hedefi: ${ROLLBACK_TO:-yok}); smoke test geçti."
