#!/usr/bin/env bash

# Author: Evilcat182
# License: MIT
# Source: https://github.com/Evilcat182/download-machine

source /dev/stdin <<<"$FUNCTIONS_FILE_PATH"
color
verb_ip6
catch_errors
setting_up_container
network_check
update_os

DM_REPO="${DM_REPO:-https://github.com/Evilcat182/download-machine.git}"
DM_BRANCH="${DM_BRANCH:-main}"
APP_DIR=/opt/download-machine

setup_deb_based() {
  if [[ ! -c /dev/net/tun ]]; then
    msg_error "/dev/net/tun is missing — enable TUN/TAP for this container (gluetun needs it)"
    exit 1
  fi

  msg_info "Installing Dependencies"
  # rclone + fuse3: SMB shares mounted in userspace (works unprivileged)
  # libmediainfo: resolution and codecs are read from the video files
  # nginx: one port for the dashboard, /firefox/ and /jdownloader/
  # ffmpeg: audio downloads are converted to MP3
  $STD apt install -y git python3 python3-venv rclone fuse3 libmediainfo0v5 nginx ffmpeg
  msg_ok "Installed Dependencies"

  setup_docker

  msg_info "Installing Download Machine (${DM_BRANCH})"
  $STD git clone --branch "$DM_BRANCH" "$DM_REPO" "$APP_DIR"
  $STD python3 -m venv "$APP_DIR/venv"
  $STD "$APP_DIR/venv/bin/pip" install -q --upgrade pip
  $STD "$APP_DIR/venv/bin/pip" install -q -r "$APP_DIR/app/requirements.txt"
  install -m 644 "$APP_DIR/systemd/download-machine.service" "$APP_DIR/systemd/dm-share@.service" /etc/systemd/system/
  systemctl daemon-reload
  install -m 644 "$APP_DIR/nginx/download-machine.conf" /etc/nginx/conf.d/download-machine.conf
  rm -f /etc/nginx/sites-enabled/default
  systemctl enable -q nginx
  systemctl restart nginx
  mkdir -p /data/downloads /data/movies /data/series /data/videos
  chown 1000:1000 /data/downloads   # JDownloader (uid 1000) writes here
  msg_ok "Installed Download Machine"

  msg_info "Pulling container images (Patience)"
  cd "$APP_DIR/app" && $STD "$APP_DIR/venv/bin/python" -c "from dm import stack; import sys; sys.exit(0 if stack.pull_images() else 1)"
  msg_ok "Pulled container images"

  msg_info "Starting Download Machine"
  systemctl enable -q --now download-machine
  msg_ok "Started Download Machine (configure it in the web UI)"
}

run_os_setup
motd_ssh
customize
cleanup_lxc
