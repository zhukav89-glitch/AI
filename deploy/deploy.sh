#!/usr/bin/env bash
# Idempotent production deployment for the PreOpCheck app on the Reg.ru VPS.
# Runs on the VPS as root; invoked by .github/workflows/deploy.yml.
set -euo pipefail

APP_DIR="${PREOP_APP_DIR:-/opt/preop-check}"
DOMAIN="${PREOP_DOMAIN:-89-108-113-189.sslip.io}"
APP_USER="preop"
APP_GROUP="preop"
DATA_DIR="/var/lib/preop-check"
AUTH_DIR="/etc/preop-check"
SERVICE="preop-check"
PRUNE_TIMER="preop-prune-uploads.timer"

if [[ "$(id -u)" -ne 0 ]]; then
  echo "deploy.sh must be run as root" >&2
  exit 1
fi
if [[ ! -d "$APP_DIR/.git" ]]; then
  echo "Repository not found in $APP_DIR" >&2
  exit 1
fi
if [[ ! -s "$AUTH_DIR/auth.env" || ! -s "$DATA_DIR/auth/users.json" ]]; then
  echo "Authentication is not configured: expected $AUTH_DIR/auth.env and $DATA_DIR/auth/users.json" >&2
  exit 1
fi

cd "$APP_DIR"

# Ops diagnostics: show the previous PaddleOCR worker errors from journald.
# Temporary block; remove after the runtime cause is fixed.
echo "=== PaddleOCR runtime diagnostics (previous service run) ==="
journalctl -u "$SERVICE" -n 500 --no-pager \
  | grep -Ei 'paddle|worker|out of memory|killed|traceback' \
  | tail -80 || true
echo "=== end PaddleOCR runtime diagnostics ==="

for cmd in python3 tesseract curl systemctl; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "Required command is missing: $cmd" >&2
    exit 1
  fi
done

if ! id -u "$APP_USER" >/dev/null 2>&1; then
  useradd --system --home-dir "$DATA_DIR" --shell /usr/sbin/nologin "$APP_USER"
fi

if [[ ! -x .venv/bin/python ]]; then
  python3 -m venv .venv
fi
.venv/bin/python -m pip install --quiet --disable-pip-version-check -r requirements.txt

# PaddlePaddle не имеет wheels для Python 3.14, поэтому PaddleOCR живёт в
# отдельном окружении Python 3.13 и запускается как worker из paddle_reader.py.
echo "Python runtime: $(.venv/bin/python --version 2>&1)"
PADDLE_VENV="/opt/paddleocr-venv"
paddle_ready() {
  [[ -x "$PADDLE_VENV/bin/python" ]] && "$PADDLE_VENV/bin/python" -c \
    'import sys; assert sys.version_info[:2] == (3, 13); import paddleocr, paddle' >/dev/null 2>&1
}
PADDLE_OCR_READY=0
if paddle_ready; then
  echo "PaddleOCR already installed in $PADDLE_VENV: $("$PADDLE_VENV/bin/python" -m pip show paddleocr | awk '/^Version:/{print $2}')"
  PADDLE_OCR_READY=1
else
  echo "Preparing $PADDLE_VENV (Python 3.13 + PaddleOCR)..."
  # OpenCV/PaddlePaddle требуют системные libGL/libgomp/libglib, которых нет
  # в минимальном образе VPS. Ставим их до проверки импорта.
  if command -v apt-get >/dev/null 2>&1; then
    echo "Installing system libraries required by PaddleOCR (libGL, libgomp)..."
    apt-get update -qq || true
    DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
      libgl1 libgomp1 || echo "WARNING: libgl1/libgomp1 install failed" >&2
    DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
      libglib2.0-0t64 || DEBIAN_FRONTEND=noninteractive apt-get install -y -qq \
      --no-install-recommends libglib2.0-0 || true
  fi
  if [[ -x "$PADDLE_VENV/bin/python" ]] && "$PADDLE_VENV/bin/python" -c \
       'import sys; assert sys.version_info[:2] == (3, 13)' >/dev/null 2>&1; then
    echo "Reusing existing Python 3.13 venv $PADDLE_VENV"
  else
    PY313="$(command -v python3.13 2>/dev/null || true)"
    if [[ -z "$PY313" || ! -x "$PY313" ]]; then
      echo "python3.13 not found; installing uv-managed Python 3.13..."
      if .venv/bin/python -m pip install --quiet --disable-pip-version-check uv; then
        UV="$PWD/.venv/bin/uv"
        if [[ -x "$UV" ]]; then
          install -d -m 0755 /opt/paddleocr-python
          if UV_PYTHON_INSTALL_DIR=/opt/paddleocr-python "$UV" python install 3.13; then
            PY313="$(UV_PYTHON_INSTALL_DIR=/opt/paddleocr-python "$UV" python find 3.13 2>/dev/null | tail -n 1)"
          fi
        fi
      fi
    fi
    if [[ -n "$PY313" && -x "$PY313" ]]; then
      echo "PaddleOCR interpreter: $("$PY313" --version 2>&1)"
      if [[ -d "$PADDLE_VENV" ]]; then
        rm -rf -- "$PADDLE_VENV"
      fi
      "$PY313" -m venv "$PADDLE_VENV" || echo "WARNING: could not create $PADDLE_VENV" >&2
    else
      echo "WARNING: Python 3.13 unavailable; PaddleOCR not installed" >&2
    fi
  fi
  if [[ -x "$PADDLE_VENV/bin/python" ]] && ! "$PADDLE_VENV/bin/python" -c \
       'import paddleocr, paddle' >/dev/null 2>&1; then
    echo "Installing PaddleOCR packages into $PADDLE_VENV..."
    "$PADDLE_VENV/bin/python" -m pip install --disable-pip-version-check --upgrade pip || true
    "$PADDLE_VENV/bin/python" -m pip install --disable-pip-version-check \
      paddlepaddle==3.3.1 paddleocr==3.8.0 || \
      echo "WARNING: PaddleOCR pip install failed" >&2
  fi
  if paddle_ready; then
    chmod -R a+rX "$PADDLE_VENV"
    echo "PaddleOCR import OK in $PADDLE_VENV: $("$PADDLE_VENV/bin/python" -m pip show paddleocr | awk '/^Version:/{print $2}')"
    PADDLE_OCR_READY=1
  else
    echo "WARNING: PaddleOCR import check failed; continuing without the optional reader" >&2
  fi
fi
free -h || true

install -d -m 0755 -o root -g root "$DATA_DIR"
install -d -m 0700 -o "$APP_USER" -g "$APP_GROUP" "$DATA_DIR/storage"
install -d -m 0700 -o "$APP_USER" -g "$APP_GROUP" "$DATA_DIR/storage/.ocr-cache"
install -d -m 0700 -o "$APP_USER" -g "$APP_GROUP" "$DATA_DIR/history"
install -d -m 0700 -o "$APP_USER" -g "$APP_GROUP" "$DATA_DIR/auth"
chown root:"$APP_GROUP" "$DATA_DIR/auth/users.json"
chmod 0660 "$DATA_DIR/auth/users.json"
chown root:root "$AUTH_DIR"
chmod 0750 "$AUTH_DIR"
chown root:root "$AUTH_DIR/auth.env"
chmod 0600 "$AUTH_DIR/auth.env"
install -m 0644 -o root -g root deploy/preop-check.service "/etc/systemd/system/$SERVICE.service"
install -d -m 0755 -o root -g root /usr/local/libexec
install -m 0755 -o root -g root deploy/preop-prune-uploads /usr/local/libexec/preop-prune-uploads
install -m 0644 -o root -g root deploy/preop-prune-uploads.service "/etc/systemd/system/preop-prune-uploads.service"
install -m 0644 -o root -g root deploy/preop-prune-uploads.timer "/etc/systemd/system/$PRUNE_TIMER"

# RapidOCR установлен отдельно от приложения (собственный venv на VPS).
# При его наличии обновляем обёртку с ограничением размера изображения для 1 ГБ RAM.
if [[ -x /opt/rapidocr-venv/bin/python ]]; then
  install -m 0755 -o root -g root deploy/rapidocr-ru /opt/rapidocr-venv/bin/rapidocr-ru
  ln -sfn /opt/rapidocr-venv/bin/rapidocr-ru /usr/local/bin/rapidocr-ru
fi

if [[ "$PADDLE_OCR_READY" == "1" ]]; then
  echo "Running PaddleOCR runtime smoke test..."
  PADDLE_SMOKE_DIR="$(mktemp -d /tmp/preop-paddleocr-smoke.XXXXXX)"
  chown "$APP_USER:$APP_GROUP" "$PADDLE_SMOKE_DIR"
  PADDLE_CACHE_HOME="$DATA_DIR/storage/.ocr-cache/paddleocr-home"
  install -d -m 0700 -o "$APP_USER" -g "$APP_GROUP" "$PADDLE_CACHE_HOME"
  install -d -m 0700 -o "$APP_USER" -g "$APP_GROUP" "$PADDLE_CACHE_HOME/cache"
  if runuser -u "$APP_USER" -- env HOME="$PADDLE_CACHE_HOME" \
       XDG_CACHE_HOME="$PADDLE_CACHE_HOME/cache" FLAGS_use_mkldnn=0 \
       /opt/paddleocr-venv/bin/python "$APP_DIR/deploy/paddleocr-smoke.py" \
       "$PADDLE_SMOKE_DIR/smoke.png" >"$PADDLE_SMOKE_DIR/out.txt" 2>"$PADDLE_SMOKE_DIR/err.txt"; then
    cat "$PADDLE_SMOKE_DIR/out.txt"
    echo "PaddleOCR runtime smoke test OK"
  else
    smoke_rc=$?
    echo "WARNING: PaddleOCR runtime smoke test failed (rc=$smoke_rc)" >&2
    tail -n 50 "$PADDLE_SMOKE_DIR/err.txt" >&2 || true
  fi
  rm -rf -- "$PADDLE_SMOKE_DIR"
fi

# Once a certificate exists, install the HTTPS reverse proxy configuration.
# Initial issuance is done separately (see DEPLOYMENT.md).
if command -v nginx >/dev/null 2>&1 && [[ -s "/etc/letsencrypt/live/$DOMAIN/fullchain.pem" ]]; then
  install -d /var/www/html
  sed "s|__DOMAIN__|$DOMAIN|g" deploy/nginx-preop.conf > /etc/nginx/sites-available/preop-check
  ln -sfn /etc/nginx/sites-available/preop-check /etc/nginx/sites-enabled/preop-check
  rm -f /etc/nginx/sites-enabled/default
  nginx -t
fi

systemctl daemon-reload
systemctl enable "$SERVICE" >/dev/null
systemctl enable "$PRUNE_TIMER" >/dev/null
systemctl restart "$PRUNE_TIMER"
systemctl restart "$SERVICE"

health_file="$(mktemp)"
trap 'rm -f "$health_file"' EXIT
for _ in $(seq 1 30); do
  if curl -fsS --max-time 20 http://127.0.0.1:8080/api/health -o "$health_file" 2>/dev/null; then
    break
  fi
  sleep 1
done
if [[ ! -s "$health_file" ]]; then
  echo "Application health endpoint is unavailable" >&2
  systemctl status "$SERVICE" --no-pager >&2 || true
  journalctl -u "$SERVICE" -n 50 --no-pager >&2 || true
  exit 1
fi

.venv/bin/python - "$health_file" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as fh:
    data = json.load(fh)
print("health:", {k: data.get(k) for k in (
    "success", "service", "version", "tesseract_available", "hint", "install_check"
)})
if not data.get("success"):
    raise SystemExit("health: success is not true")
if not data.get("install_check", {}).get("ok"):
    raise SystemExit("install_check failed: %r" % data.get("install_check"))
if not data.get("tesseract_available"):
    raise SystemExit("OCR self-test failed: %r" % data.get("hint"))
PY

if systemctl is-active --quiet nginx; then
  nginx -t
  systemctl reload nginx
fi
echo "Deployment completed successfully."
