#!/usr/bin/env bash
# Download Machine — JDownloader + Firefox behind a NordVPN tunnel (gluetun),
# with automatic organizing, in a Proxmox LXC. Everything is configured in the
# web UI afterwards. Uses the community-scripts engine
# (https://github.com/community-scripts/core), so it looks and behaves like
# the Proxmox VE helper scripts.
#
# Run on the Proxmox VE host:
#   bash -c "$(curl -fsSL https://raw.githubusercontent.com/Evilcat182/download-machine/main/proxmox/ct/download-machine.sh)"
# From the dev branch:
#   DM_BRANCH=dev bash -c "$(curl -fsSL https://raw.githubusercontent.com/Evilcat182/download-machine/dev/proxmox/ct/download-machine.sh)"

# The branch to install (`update` later follows the branch that was installed).
# Only exported variables reach the install through lxc-attach.
export DM_REPO="${DM_REPO:-https://github.com/Evilcat182/download-machine.git}"
export DM_BRANCH="${DM_BRANCH:-main}"

# Where the engine fetches install/download-machine-install.sh from: the same branch
export COMMUNITY_SCRIPTS_URL="${COMMUNITY_SCRIPTS_URL:-https://raw.githubusercontent.com/Evilcat182/download-machine/${DM_BRANCH}/proxmox}"
_cs_boot="${COMMUNITY_SCRIPTS_CORE_DIR:-$(dirname "${BASH_SOURCE[0]}")/../../core}/core/build.func"
source "$_cs_boot" 2>/dev/null || source <(curl -fsSL "${COMMUNITY_SCRIPTS_CORE_URL:-https://raw.githubusercontent.com/community-scripts/core/main}/core/build.func")
# Author: Evilcat182
# License: MIT
# Source: https://github.com/Evilcat182/download-machine

APP="Download-Machine"
REPO_SLUG="Evilcat182/download-machine"
var_tags="${var_tags:-docker;downloads;vpn}"
var_os="${var_os:-debian}"
var_version="${var_version:-13}"
var_cpu="${var_cpu:-4}"
var_ram="${var_ram:-4096}"
var_disk="${var_disk:-20}"
var_unprivileged="${var_unprivileged:-1}"
var_tun="${var_tun:-yes}"   # gluetun needs /dev/net/tun
# SMB shares are mounted in userspace (rclone/FUSE): NFS/CIFS kernel mounts are
# impossible in an unprivileged LXC, whatever var_mount_fs allows
var_fuse="${var_fuse:-yes}"

# WireGuard runs fastest with the host's kernel module (gluetun falls back to
# its slower userspace implementation without it). Only on the Proxmox host.
if command -v pveversion >/dev/null 2>&1 && modprobe wireguard 2>/dev/null; then
  [[ -f /etc/modules-load.d/wireguard.conf ]] || echo wireguard >/etc/modules-load.d/wireguard.conf
fi

# The engine draws banners from its own repo, which has none for this app
get_header() {
  cat <<'EOF'
    ____                        __                __   __  ___           __    _          
   / __ \____ _      ______  / /___  ____ _____/ /  /  |/  /___ ______/ /_  (_)___  ___ 
  / / / / __ \ | /| / / __ \/ / __ \/ __ `/ __  /  / /|_/ / __ `/ ___/ __ \/ / __ \/ _ \
 / /_/ / /_/ / |/ |/ / / / / / /_/ / /_/ / /_/ /  / /  / / /_/ / /__/ / / / / / / /  __/
/_____/\____/|__/|__/_/ /_/_/\____/\__,_/\__,_/  /_/  /_/\__,_/\___/_/ /_/_/_/ /_/\___/ 
EOF
}

header_info "$APP"
variables
color
catch_errors

update_deb_based() {
  if [[ ! -d /opt/download-machine ]]; then
    msg_error "No ${APP} Installation Found!"
    exit 1
  fi

  msg_info "Updating base system"
  apt_update_safe
  $STD apt upgrade -y
  msg_ok "Base system updated"

  msg_info "Updating ${APP}"
  cd /opt/download-machine || exit 1
  # The branch this LXC was installed from (main or dev); fetch + reset instead
  # of pull also works when the history on GitHub was rewritten
  BRANCH="$(git rev-parse --abbrev-ref HEAD 2>/dev/null)"
  [[ -z "$BRANCH" || "$BRANCH" == "HEAD" ]] && BRANCH=main
  $STD git fetch origin "$BRANCH"
  $STD git reset --hard "origin/$BRANCH"
  $STD apt install -y libmediainfo0v5 nginx ffmpeg   # added in later versions
  $STD /opt/download-machine/venv/bin/pip install -q -r app/requirements.txt
  install -m 644 systemd/download-machine.service systemd/dm-share@.service /etc/systemd/system/
  systemctl daemon-reload
  msg_ok "Updated ${APP} (${BRANCH}) to $(git rev-parse --short HEAD)"

  msg_info "Pulling container images"
  cd /opt/download-machine/app && $STD /opt/download-machine/venv/bin/python -c "from dm import stack; import sys; sys.exit(0 if stack.pull_images() else 1)"
  msg_ok "Pulled container images"

  # The app regenerates the stack on start and recreates what changed
  # (JDownloader and Firefox only start once the VPN is healthy)
  msg_info "Restarting ${APP}"
  systemctl restart download-machine
  # nginx serves the dashboard, /firefox/ and /jdownloader/ on port 80 (the
  # app moved from 8080 to 127.0.0.1:8081 with the restart above)
  install -m 644 /opt/download-machine/nginx/download-machine.conf /etc/nginx/conf.d/download-machine.conf
  rm -f /etc/nginx/sites-enabled/default
  systemctl enable -q nginx
  systemctl restart nginx
  msg_ok "Restarted ${APP}"

  msg_ok "Updated successfully!"
}

function update_script() {
  header_info
  check_container_storage
  check_container_resources
  run_os_update
  exit
}

start
build_container
description

msg_ok "Completed successfully!\n"
echo -e "${CREATING}${GN}${APP} setup has been successfully initialized!${CL}"
echo -e "${INFO}${YW} Open the web UI and enter your VPN login (Settings → VPN):${CL}"
echo -e "${TAB}${GATEWAY}${BGN}http://${IP}/settings#vpn${CL}"
echo -e "${INFO}${YW} Dashboard:${CL}"
echo -e "${TAB}${GATEWAY}${BGN}http://${IP}${CL}"
