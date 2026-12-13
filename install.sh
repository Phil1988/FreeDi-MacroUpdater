#!/usr/bin/env bash
# Copyright (C) 2026 Jürgen Herrmann
# SPDX-License-Identifier: GPL-2.0-only

set -euo pipefail

APP_NAME="freedi-macro-updater"
SERVICE_NAME="${APP_NAME}.service"
SERVICE_PATH="/etc/systemd/system/${SERVICE_NAME}"
DEFAULT_REPO_ORIGIN="https://github.com/Phil1988/FreeDi-MacroUpdater.git"
MOONRAKER_BLOCK_BEGIN="# BEGIN freedi-macro-updater moonraker update manager"
MOONRAKER_BLOCK_END="# END freedi-macro-updater moonraker update manager"
# --no-update-manager: no Moonraker Update Manager entry. FreeDi images ship the updater on a
# fixed commit and update it with FreeDi releases only, so Mainsail must not offer its own update.
UPDATE_MANAGER=1

die() {
	echo "[ERROR] $*" >&2
	exit 1
}

log() {
	echo "[INFO] $*"
}

warn() {
	echo "[WARN] $*" >&2
}

require_root() {
	if [ "${EUID}" -ne 0 ]; then
		if command -v sudo >/dev/null 2>&1; then
			log "Elevating with sudo..."
			exec sudo -E bash "$0" "$@"
		fi
		die "Run this installer as root (sudo)."
	fi
}

detect_repo_root() {
	local script_dir
	script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
	cd "${script_dir}" && pwd
}

get_invoking_user() {
	echo "${SUDO_USER:-${USER}}"
}

get_user_home() {
	local user
	user="$1"
	getent passwd "${user}" | cut -d: -f6
}

detect_repo_origin() {
	local repo_root origin
	repo_root="$1"

	if command -v git >/dev/null 2>&1; then
		origin="$(git -C "${repo_root}" config --get remote.origin.url 2>/dev/null || true)"
		if [ -n "${origin}" ]; then
			echo "${origin}"
			return
		fi
	fi

	echo "${DEFAULT_REPO_ORIGIN}"
}

detect_nginx_conf() {
	if [ -n "${FREEDI_NGINX_CONF:-}" ]; then
		[ -f "${FREEDI_NGINX_CONF}" ] || die "FREEDI_NGINX_CONF not found: ${FREEDI_NGINX_CONF}"
		echo "${FREEDI_NGINX_CONF}"
		return
	fi

	for candidate in \
		/etc/nginx/conf.d/mainsail.conf \
		/etc/nginx/sites-enabled/mainsail \
		/etc/nginx/sites-available/mainsail
	do
		if [ -f "${candidate}" ]; then
			echo "${candidate}"
			return
		fi
	done

	local discovered
	discovered="$(grep -Rsl "location /websocket" /etc/nginx 2>/dev/null | head -n1 || true)"
	if [ -n "${discovered}" ] && [ -f "${discovered}" ]; then
		echo "${discovered}"
		return
	fi

	die "Could not detect mainsail nginx server config. Set FREEDI_NGINX_CONF and re-run."
}

detect_moonraker_conf() {
	local invoking_home
	invoking_home="$1"

	if [ -n "${FREEDI_MOONRAKER_CONF:-}" ]; then
		[ -f "${FREEDI_MOONRAKER_CONF}" ] || die "FREEDI_MOONRAKER_CONF not found: ${FREEDI_MOONRAKER_CONF}"
		echo "${FREEDI_MOONRAKER_CONF}"
		return
	fi

	for candidate in \
		"${invoking_home}/printer_data/config/moonraker.conf" \
		"${invoking_home}/klipper_config/moonraker.conf"
	do
		if [ -f "${candidate}" ]; then
			echo "${candidate}"
			return
		fi
	done

	die "Could not detect moonraker.conf. Set FREEDI_MOONRAKER_CONF and re-run."
}

validate_repo_root() {
	local repo_root
	repo_root="$1"

	[ -f "${repo_root}/run.py" ] || die "run.py not found in repo root: ${repo_root}"
	[ -d "${repo_root}/freedi_updater" ] || die "freedi_updater not found in repo root: ${repo_root}"
	[ -d "${repo_root}/web" ] || die "web directory not found in repo root: ${repo_root}"
}

write_service_file() {
	local repo_root invoking_user invoking_group invoking_home config_dir cache_dir config_updater_dir
	repo_root="$1"

	invoking_user="$(get_invoking_user)"
	invoking_group="$(id -gn "${invoking_user}")"
	invoking_home="$(get_user_home "${invoking_user}")"

	if [ -z "${invoking_home}" ]; then
		die "Could not determine home directory for ${invoking_user}"
	fi

	config_dir="${invoking_home}/printer_data/config"
	cache_dir="${invoking_home}/.cache/freedi-macro-updater"
	config_updater_dir="${invoking_home}/.config/macro_updater"

	sudo -u "${invoking_user}" mkdir -p "${cache_dir}"
	sudo -u "${invoking_user}" mkdir -p "${config_updater_dir}"

	cat > "${SERVICE_PATH}" <<EOF
[Unit]
Description=FreeDi Macro Updater API
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=${repo_root}
# Recreate the writable directories before every start: ~/.cache is often deleted (image
# clean-up before packing, users clearing caches), and systemd refuses to start a unit whose
# ReadWritePaths entry is missing (status 226/NAMESPACE) - even for a "+" step. Hence the
# "-" on the two home paths below: the namespace is built without them, this step ("+", no
# sandbox) creates them owned by the user, and ExecStart's namespace then includes them.
ExecStartPre=+/usr/sbin/runuser -u ${invoking_user} -- mkdir -p ${cache_dir} ${config_updater_dir}
ExecStart=/usr/bin/python3 ${repo_root}/run.py
Restart=on-failure
RestartSec=2
User=${invoking_user}
Group=${invoking_group}
Environment=HOME=${invoking_home}
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=full
ProtectHome=read-only
ReadWritePaths=${config_dir} -${cache_dir} -${config_updater_dir}
MemoryMax=128M
TasksMax=32
Nice=10

[Install]
WantedBy=multi-user.target
EOF
}

write_moonraker_update_manager_entry() {
	local repo_root moonraker_conf repo_origin tmp_file
	repo_root="$1"
	moonraker_conf="$2"
	repo_origin="$(detect_repo_origin "${repo_root}")"
	tmp_file="$(mktemp)"

	python3 - "${moonraker_conf}" "${repo_root}" "${repo_origin}" "${APP_NAME}" "${MOONRAKER_BLOCK_BEGIN}" "${MOONRAKER_BLOCK_END}" > "${tmp_file}" <<'PYEOF'
import re
import sys
from pathlib import Path

config_path = Path(sys.argv[1])
repo_root = sys.argv[2]
repo_origin = sys.argv[3]
app_name = sys.argv[4]
block_begin = sys.argv[5]
block_end = sys.argv[6]

content = config_path.read_text(encoding="utf-8")
pattern = re.compile(
	rf"\n?{re.escape(block_begin)}\n.*?\n{re.escape(block_end)}\n?",
	re.DOTALL,
)
content = pattern.sub("\n", content).rstrip() + "\n"

block = "\n".join(
	[
		block_begin,
		f"[update_manager {app_name}]",
		"type: git_repo",
		"channel: dev",
		f"path: {repo_root}",
		f"origin: {repo_origin}",
		"primary_branch: main",
		"managed_services: freedi-macro-updater",
		"install_script: install.sh",
		block_end,
		"",
	]
)

sys.stdout.write(content.rstrip() + "\n\n" + block)
PYEOF

	cat "${tmp_file}" > "${moonraker_conf}"
	rm -f "${tmp_file}"
	log "Moonraker update manager entry written to: ${moonraker_conf}"
}

# Backups of the nginx config go here, not next to it: nginx includes every file in
# sites-enabled/, so a copy there is a second server block and "nginx -t" fails with
# "duplicate default server" on KIAUH installs (sites-enabled/mainsail, listen 80 default_server).
NGINX_BACKUP_DIR="/var/backups/freedi-macro-updater"

nginx_backup_path() {
	mkdir -p "${NGINX_BACKUP_DIR}"
	echo "${NGINX_BACKUP_DIR}/$(basename "$1").$2.$(date +%Y%m%d%H%M%S)"
}

patch_nginx_config() {
	local nginx_conf backup_file tmp_file
	nginx_conf="$1"

	if grep -q "location = /freedi-macros" "${nginx_conf}"; then
		log "Nginx config already contains /freedi-macros routes."
		return
	fi

	backup_file="$(nginx_backup_path "${nginx_conf}" bak)"
	cp "${nginx_conf}" "${backup_file}"

	tmp_file="$(mktemp)"
	awk '
		{ lines[NR] = $0 }
		END {
			block = "\n    location = /freedi-macros {\n        return 301 /freedi-macros/;\n    }\n\n    location ^~ /freedi-macros/api/ {\n        proxy_pass http://127.0.0.1:8000/api/;\n        proxy_http_version 1.1;\n        proxy_set_header Host $host;\n        proxy_set_header X-Real-IP $remote_addr;\n        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;\n        proxy_set_header X-Forwarded-Proto $scheme;\n    }\n\n    location ^~ /freedi-macros/ {\n        proxy_pass http://127.0.0.1:8000/;\n        proxy_http_version 1.1;\n        proxy_set_header Host $host;\n        proxy_set_header X-Real-IP $remote_addr;\n        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;\n        proxy_set_header X-Forwarded-Proto $scheme;\n    }\n"

			insert_idx = 0
			for (i = NR; i >= 1; i--) {
				if (lines[i] ~ /^[[:space:]]*}[[:space:]]*$/) {
					insert_idx = i
					break
				}
			}

			if (insert_idx == 0) {
				for (i = 1; i <= NR; i++) print lines[i]
				print block
				exit
			}

			for (i = 1; i < insert_idx; i++) print lines[i]
			print block
			for (i = insert_idx; i <= NR; i++) print lines[i]
		}
	' "${nginx_conf}" > "${tmp_file}"

	cat "${tmp_file}" > "${nginx_conf}"
	rm -f "${tmp_file}"

	if ! nginx -t; then
		cp "${backup_file}" "${nginx_conf}"
		die "nginx -t failed. Restored ${nginx_conf} from backup ${backup_file}."
	fi

	log "Patched nginx config: ${nginx_conf}"
	log "Backup saved at: ${backup_file}"
}

enable_and_start_services() {
	systemctl daemon-reload
	systemctl enable --now "${SERVICE_NAME}"

	if systemctl is-active --quiet nginx; then
		systemctl reload nginx
	else
		systemctl enable --now nginx
	fi
}

reload_moonraker_service() {
	local moonraker_service
	moonraker_service="${FREEDI_MOONRAKER_SERVICE:-moonraker.service}"

	if ! systemctl list-unit-files | grep -q "^${moonraker_service}"; then
		warn "Moonraker service ${moonraker_service} not found; reload it manually after updating moonraker.conf."
		return
	fi

	if systemctl is-active --quiet "${moonraker_service}"; then
		systemctl restart "${moonraker_service}"
		log "Restarted ${moonraker_service}"
	else
		warn "Moonraker service ${moonraker_service} is not active; start or restart it manually to pick up the update manager entry."
	fi
}

wait_for_api() {
	local url attempt max_attempts
	url="http://127.0.0.1:8000/api/status"
	max_attempts=20

	# Service startup can take a moment; retry silently before declaring failure.
	for attempt in $(seq 1 "${max_attempts}"); do
		if curl --silent --fail "${url}" >/dev/null 2>&1; then
			return
		fi
		sleep 1
	done

	die "Updater service started but API health check failed after ${max_attempts} retries. Inspect: systemctl status ${SERVICE_NAME} and journalctl -u ${SERVICE_NAME} -n 100"
}

add_mainsail_nav_link() {
	# Mainsail loads custom nav links from .theme/navi.json in the Klipper config dir.
	# We add a "FreeDi Macros" entry that opens /freedi-macros/ in a new tab.
	local invoking_user invoking_home config_dir theme_dir navi_json

	invoking_user="$(get_invoking_user)"
	invoking_home="$(get_user_home "${invoking_user}")"
	config_dir="${invoking_home}/printer_data/config"
	theme_dir="${config_dir}/.theme"
	navi_json="${theme_dir}/navi.json"

	sudo -u "${invoking_user}" mkdir -p "${theme_dir}"

	# Use python3 to safely create or merge the JSON entry.
	sudo -u "${invoking_user}" python3 - "${navi_json}" <<'PYEOF'
import json, sys

path = sys.argv[1]
entry = {
    "title": "FreeDi Macros",
    "href": "/freedi-macros/",
    "target": "_blank",
    "position": 100,
}

try:
    with open(path) as f:
        links = json.load(f)
    if not isinstance(links, list):
        links = []
except (FileNotFoundError, json.JSONDecodeError):
    links = []

# Replace existing entry with same href (more reliable than title, which may have badge).
idx = next((i for i, e in enumerate(links) if e.get("href") == entry["href"]), None)
if idx is not None:
    links[idx] = entry
else:
    links.append(entry)

with open(path, "w") as f:
    json.dump(links, f, indent=2)
    f.write("\n")
PYEOF

	log "Mainsail nav link written to: ${navi_json}"
}

add_moonraker_asvc_entry() {
	local invoking_home asvc_file
	invoking_home="$1"
	asvc_file="${invoking_home}/printer_data/moonraker.asvc"

	if [ ! -f "${asvc_file}" ]; then
		log "moonraker.asvc not found at ${asvc_file}; skipping."
		return
	fi

	if grep -qxF "${APP_NAME}" "${asvc_file}"; then
		log "${APP_NAME} already present in ${asvc_file}; skipping."
		return
	fi

	echo "${APP_NAME}" >> "${asvc_file}"
	log "Added ${APP_NAME} to ${asvc_file}"
}

print_success() {
	local ip repo_root
	repo_root="$1"
	ip="$(hostname -I 2>/dev/null | awk '{print $1}')"

	log "Installation completed."
	log "Repository path: ${repo_root}"
	log "Service: ${SERVICE_NAME}"
	log "UI URL: http://${ip:-<printer-ip>}/freedi-macros/"
	log "Local API check: curl http://127.0.0.1:8000/api/status"
	if [ "${UPDATE_MANAGER}" = 1 ]; then
		log "Moonraker update manager entry installed for: ${APP_NAME}"
	else
		log "No Moonraker update manager entry (--no-update-manager)."
	fi
}

parse_args() {
	local arg
	for arg in "$@"; do
		case "${arg}" in
			--no-update-manager) UPDATE_MANAGER=0 ;;
			*) die "Unknown option: ${arg}" ;;
		esac
	done
}

main() {
	require_root "$@"
	parse_args "$@"

	command -v systemctl >/dev/null 2>&1 || die "systemctl is required"
	command -v nginx >/dev/null 2>&1 || die "nginx is required"
	command -v curl >/dev/null 2>&1 || die "curl is required"
	command -v python3 >/dev/null 2>&1 || die "python3 is required"

	local repo_root invoking_user invoking_home
	repo_root="$(detect_repo_root)"
	validate_repo_root "${repo_root}"
	invoking_user="$(get_invoking_user)"
	invoking_home="$(get_user_home "${invoking_user}")"
	[ -n "${invoking_home}" ] || die "Could not determine home directory for ${invoking_user}"

	local nginx_conf moonraker_conf
	nginx_conf="$(detect_nginx_conf)"
	moonraker_conf="$(detect_moonraker_conf "${invoking_home}")"

	log "Using repository: ${repo_root}"
	log "Using nginx config: ${nginx_conf}"
	log "Using moonraker config: ${moonraker_conf}"

	write_service_file "${repo_root}"
	patch_nginx_config "${nginx_conf}"
	if [ "${UPDATE_MANAGER}" = 1 ]; then
		write_moonraker_update_manager_entry "${repo_root}" "${moonraker_conf}"
	fi
	add_moonraker_asvc_entry "${invoking_home}"
	enable_and_start_services
	wait_for_api
	if [ "${UPDATE_MANAGER}" = 1 ]; then
		reload_moonraker_service
	fi
	add_mainsail_nav_link

	print_success "${repo_root}"
}

main "$@"
