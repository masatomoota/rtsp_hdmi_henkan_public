#!/usr/bin/env bash
set -euo pipefail

APP_DIR=${APP_DIR:-/opt/rtsp-hdmi}
PYTHON_BIN=${PYTHON_BIN:-python3}
SUDO=""

if [[ ${EUID} -ne 0 ]]; then
  SUDO="sudo"
fi

if [[ ! -d "$APP_DIR" ]]; then
  echo "App directory not found: $APP_DIR"
  echo "Clone or copy the repo to $APP_DIR before running this script."
  exit 1
fi

cd "$APP_DIR"

"$PYTHON_BIN" -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements/rpi.txt

$SUDO install -d -m 0755 /etc/rtsp-hdmi
$SUDO cp deploy/systemd/rtsp-hdmi@.service /etc/systemd/system/
$SUDO cp deploy/systemd/rtsp-hdmi-restart@.service /etc/systemd/system/
$SUDO cp deploy/systemd/rtsp-hdmi-restart@.timer /etc/systemd/system/
$SUDO systemctl daemon-reload

echo "Create /etc/rtsp-hdmi/<instance>.env and enable rtsp-hdmi@<instance>.service."
