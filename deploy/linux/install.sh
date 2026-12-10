#!/usr/bin/env bash
# Install (or update) the DoujinVault engine as the systemd service sphere-vault. Safe to run again.
#
#   sudo deploy/linux/install.sh [--start] [--with-video] [--no-apt]
#
#   --start       enable and (re)start the service afterwards (default: install only)
#   --with-video  also install yt-dlp into the venv and ffmpeg + nodejs from apt (video saving and shrinking)
#   --no-apt      do not run apt-get (packages already there)
#
# Never touches an existing /etc/sphere/vault.env, device key or data folder.
set -euo pipefail

APP=vault
SVC=sphere-vault
USER_NAME=sphere-vault
OPT=/opt/sphere/$APP
DATA=/var/lib/sphere/$APP
ETC=/etc/sphere
SRC=$(cd "$(dirname "$0")/../.." && pwd)

start=0 video=0 apt=1
for a in "$@"; do
  case $a in
    --start) start=1 ;;
    --with-video) video=1 ;;
    --no-apt) apt=0 ;;
    -h|--help) sed -n '2,10p' "$0"; exit 0 ;;
    *) echo "unknown option: $a" >&2; exit 2 ;;
  esac
done
[ "$(id -u)" = 0 ] || { echo "run as root (sudo)" >&2; exit 1; }

if [ $apt = 1 ]; then
  pkgs="python3 python3-venv"
  [ $video = 1 ] && pkgs="$pkgs ffmpeg nodejs"
  # nodejs: only when no node is on PATH already (e.g. one from NodeSource)
  if [ $video = 1 ] && command -v node >/dev/null; then pkgs=${pkgs% nodejs}; fi
  # shellcheck disable=SC2086
  DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=600 install -y --no-install-recommends $pkgs
fi

id -u $USER_NAME >/dev/null 2>&1 || useradd --system --home-dir "$DATA" --no-create-home --shell /usr/sbin/nologin $USER_NAME

install -d -m 755 /opt/sphere "$OPT"
install -d -m 755 /var/lib/sphere
install -d -m 700 -o $USER_NAME -g $USER_NAME "$DATA"
install -d -m 755 "$ETC"

# Code: replace server/ as a whole so deleted files go too. web/ is served from there.
rm -rf "$OPT/server.new"
mkdir "$OPT/server.new"
(cd "$SRC/server" && tar --exclude=__pycache__ -cf - .) | tar -C "$OPT/server.new" -xf -
rm -rf "$OPT/server.old"
[ -d "$OPT/server" ] && mv "$OPT/server" "$OPT/server.old"
mv "$OPT/server.new" "$OPT/server"
rm -rf "$OPT/server.old"
install -m 644 "$SRC/requirements.txt" "$OPT/requirements.txt"
chown -R root:root "$OPT/server"
chmod -R u=rwX,go=rX "$OPT/server"

[ -x "$OPT/venv/bin/python" ] || python3 -m venv "$OPT/venv"
"$OPT/venv/bin/pip" install --quiet --disable-pip-version-check -r "$OPT/requirements.txt"
[ $video = 1 ] && "$OPT/venv/bin/pip" install --quiet --disable-pip-version-check -U "yt-dlp[default]"

if [ ! -f "$ETC/$APP.env" ]; then
  install -m 600 "$SRC/deploy/linux/$APP.env.example" "$ETC/$APP.env"
  echo "created $ETC/$APP.env (edit it)"
fi
# Device key for GitHub unlock: made once, root only; the unit hands it to the service as a credential.
if [ ! -f "$ETC/vault-device.key" ]; then
  (umask 077; "$OPT/venv/bin/python" -c 'import secrets; print(secrets.token_hex(32))' > "$ETC/vault-device.key")
  echo "created $ETC/vault-device.key"
fi
chmod 600 "$ETC/$APP.env" "$ETC/vault-device.key"

install -m 644 "$SRC/deploy/linux/$SVC.service" /etc/systemd/system/$SVC.service
systemctl daemon-reload

if [ $start = 1 ]; then
  systemctl enable $SVC
  systemctl restart $SVC
  sleep 2
  systemctl --no-pager status $SVC | head -n 12
else
  echo "installed; start with: systemctl enable --now $SVC"
fi
