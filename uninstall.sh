#!/usr/bin/env bash
# Copyright (C) 2026 Jürgen Herrmann
# SPDX-License-Identifier: GPL-2.0-only

set -euo pipefail

APP_NAME="freedi-macro-updater"
SERVICE_NAME="${APP_NAME}.service"
SERVICE_PATH="/etc/systemd/system/${SERVICE_NAME}"
NAV_TITLE="FreeDi Macros"
MOONRAKER_BLOCK_BEGIN="# BEGIN freedi-macro-updater moonraker update manager"
MOONRAKER_BLOCK_END="# END freedi-macro-updater moonraker update manager"

log() {
	echo "[INFO] $*"
}

warn() {
	echo "[WARN] $*" >&2
}

die() {
	echo "[ERROR] $*" >&2
	exit 1
}

require_root() {
	if [ "${EUID}" -ne 0 ]; then
		if command -v sudo >/dev/null 2>&1; then
			log "Elevating with sudo..."
			exec sudo -E bash "$0" "$@"
		fi
		die "Run this uninstaller as root (sudo)."
	fi
}

get_service_user() {
	if [ -f "${SERVICE_PATH}" ]; then
		awk -F= '/^User=/{print $2; exit}' "${SERVICE_PATH}"
		return
	fi
	echo "${SUDO_USER:-${USER}}"
}

get_user_home() {
	local user
	user="$1"
	getent passwd "${user}" | cut -d: -f6
}

detect_moonraker_conf() {
	local invoking_home
	invoking_home="$1"

	if [ -n "${FREEDI_MOONRAKER_CONF:-}" ]; then
		if [ -f "${FREEDI_MOONRAKER_CONF}" ]; then
			echo "${FREEDI_MOONRAKER_CONF}"
		fi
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
}

remove_moonraker_update_manager_entry() {
	local moonraker_conf tmp_file
	moonraker_conf="$1"

	if [ -z "${moonraker_conf}" ] || [ ! -f "${moonraker_conf}" ]; then
		log "No moonraker.conf found; skipping update manager cleanup."
		return
	fi

	tmp_file="$(mktemp)"
	python3 - "${moonraker_conf}" "${MOONRAKER_BLOCK_BEGIN}" "${MOONRAKER_BLOCK_END}" > "${tmp_file}" <<'PYEOF'
import re
import sys
from pathlib import Path

config_path = Path(sys.argv[1])
block_begin = sys.argv[2]
block_end = sys.argv[3]
content = config_path.read_text(encoding="utf-8")
pattern = re.compile(
    rf"\n?{re.escape(block_begin)}\n.*?\n{re.escape(block_end)}\n?",
    re.DOTALL,
)
sys.stdout.write(pattern.sub("\n", content).rstrip() + "\n")
PYEOF

	if cmp -s "${tmp_file}" "${moonraker_conf}"; then
		rm -f "${tmp_file}"
		log "No FreeDi Moonraker update manager block found in ${moonraker_conf}; skipping."
		return
	fi

	cat "${tmp_file}" > "${moonraker_conf}"
	rm -f "${tmp_file}"
	log "Removed FreeDi Moonraker update manager block from ${moonraker_conf}"
}

reload_moonraker_service() {
	local moonraker_service
	moonraker_service="${FREEDI_MOONRAKER_SERVICE:-moonraker.service}"

	if ! systemctl list-unit-files | grep -q "^${moonraker_service}"; then
		warn "Moonraker service ${moonraker_service} not found; skip reload."
		return
	fi

	if systemctl is-active --quiet "${moonraker_service}"; then
		systemctl restart "${moonraker_service}"
		log "Restarted ${moonraker_service}"
	else
		warn "Moonraker service ${moonraker_service} is not active; start it manually if needed."
	fi
}

remove_service() {
	if systemctl list-unit-files | grep -q "^${SERVICE_NAME}"; then
		log "Stopping and disabling ${SERVICE_NAME}"
		systemctl disable --now "${SERVICE_NAME}" || true
	else
		log "Service ${SERVICE_NAME} is not installed."
	fi

	if [ -f "${SERVICE_PATH}" ]; then
		rm -f "${SERVICE_PATH}"
		log "Removed ${SERVICE_PATH}"
	fi

	systemctl daemon-reload
	systemctl reset-failed || true
}

remove_nav_link() {
	local invoking_user invoking_home config_dir navi_json
	invoking_user="$1"
	invoking_home="$2"
	config_dir="${invoking_home}/printer_data/config"
	navi_json="${config_dir}/.theme/navi.json"

	if [ ! -f "${navi_json}" ]; then
		log "No Mainsail nav file found at ${navi_json}; skipping nav link cleanup."
		return
	fi

	sudo -u "${invoking_user}" python3 - "${navi_json}" "${NAV_TITLE}" <<'PYEOF'
import json
import sys

path = sys.argv[1]
nav_title = sys.argv[2]

try:
	with open(path) as f:
		data = json.load(f)
except (FileNotFoundError, json.JSONDecodeError):
	raise SystemExit(0)

if not isinstance(data, list):
    raise SystemExit(0)

filtered = []
for item in data:
    if not isinstance(item, dict):
        filtered.append(item)
        continue

    if item.get("title") == nav_title and item.get("href") == "/freedi-macros/":
        continue

    filtered.append(item)

with open(path, "w") as f:
    json.dump(filtered, f, indent=2)
    f.write("\n")
PYEOF

	log "Removed FreeDi nav link from ${navi_json}"
}

remove_cache_dir() {
	local invoking_user invoking_home cache_dir
	invoking_user="$1"
	invoking_home="$2"
	cache_dir="${invoking_home}/.cache/freedi-macro-updater"

	if [ -d "${cache_dir}" ]; then
		rm -rf "${cache_dir}"
		log "Removed cache directory ${cache_dir}"
	else
		log "Cache directory not present: ${cache_dir}"
	fi
}

# Backups of the nginx config go here, not next to it: nginx includes every file in
# sites-enabled/, so a copy there is a second server block and "nginx -t" fails with
# "duplicate default server" on KIAUH installs (sites-enabled/mainsail, listen 80 default_server).
NGINX_BACKUP_DIR="/var/backups/freedi-macro-updater"

nginx_backup_path() {
	mkdir -p "${NGINX_BACKUP_DIR}"
	echo "${NGINX_BACKUP_DIR}/$(basename "$1").$2.$(date +%Y%m%d%H%M%S)"
}

remove_nginx_routes_from_file() {
	local nginx_conf backup_file
	nginx_conf="$1"

	if ! grep -q "location = /freedi-macros" "${nginx_conf}"; then
		return
	fi

	backup_file="$(nginx_backup_path "${nginx_conf}" bak.uninstall)"
	cp "${nginx_conf}" "${backup_file}"

	local edit_result
	set +e
	edit_result="$(python3 - "${nginx_conf}" <<'PYEOF'
import re
import sys

path = sys.argv[1]
with open(path, encoding="utf-8") as f:
    content = f.read()

pattern = re.compile(
    r"\n\s*location\s*=\s*/freedi-macros\s*\{\s*"
    r"return\s+301\s+/freedi-macros/;\s*\}\s*"
    r"location\s+\^~\s+/freedi-macros/api/\s*\{\s*"
    r"proxy_pass\s+http://127\.0\.0\.1:8000/api/;\s*"
    r"proxy_http_version\s+1\.1;\s*"
    r"proxy_set_header\s+Host\s+\$host;\s*"
    r"proxy_set_header\s+X-Real-IP\s+\$remote_addr;\s*"
    r"proxy_set_header\s+X-Forwarded-For\s+\$proxy_add_x_forwarded_for;\s*"
    r"proxy_set_header\s+X-Forwarded-Proto\s+\$scheme;\s*\}\s*"
    r"location\s+\^~\s+/freedi-macros/\s*\{\s*"
    r"proxy_pass\s+http://127\.0\.0\.1:8000/;\s*"
    r"proxy_http_version\s+1\.1;\s*"
    r"proxy_set_header\s+Host\s+\$host;\s*"
    r"proxy_set_header\s+X-Real-IP\s+\$remote_addr;\s*"
    r"proxy_set_header\s+X-Forwarded-For\s+\$proxy_add_x_forwarded_for;\s*"
    r"proxy_set_header\s+X-Forwarded-Proto\s+\$scheme;\s*\}\s*",
    re.MULTILINE,
)

new_content, count = pattern.subn("\n", content, count=1)
if count:
    with open(path, "w", encoding="utf-8") as f:
        f.write(new_content)
    print("changed")
else:
    print("unchanged")
PYEOF
 )"
	local edit_status=$?
	set -e

	if [ "${edit_status}" -ne 0 ]; then
		die "Failed to edit nginx config ${nginx_conf}"
	fi

	if [ "${edit_result}" = "unchanged" ]; then
		log "No matching /freedi-macros route block found in ${nginx_conf}; skipping."
		return
	fi

	if ! nginx -t; then
		cp "${backup_file}" "${nginx_conf}"
		die "nginx -t failed after editing ${nginx_conf}; restored from ${backup_file}"
	fi

	log "Removed /freedi-macros nginx routes from ${nginx_conf}"
}

remove_nginx_routes() {
	if ! command -v nginx >/dev/null 2>&1; then
		warn "nginx is not installed; skipping nginx cleanup."
		return
	fi

	local files
	files="$(grep -Rsl "location = /freedi-macros" /etc/nginx 2>/dev/null || true)"
	if [ -z "${files}" ]; then
		log "No nginx files contain /freedi-macros routes."
		return
	fi

	while IFS= read -r file; do
		[ -n "${file}" ] || continue
		remove_nginx_routes_from_file "${file}"
	done <<EOF
${files}
EOF

	if systemctl is-active --quiet nginx; then
		systemctl reload nginx
		log "Reloaded nginx"
	fi
}

remove_moonraker_asvc_entry() {
	local invoking_home asvc_file tmp_file
	invoking_home="$1"
	asvc_file="${invoking_home}/printer_data/moonraker.asvc"

	if [ ! -f "${asvc_file}" ]; then
		log "moonraker.asvc not found at ${asvc_file}; skipping."
		return
	fi

	if ! grep -qxF "${APP_NAME}" "${asvc_file}"; then
		log "${APP_NAME} not found in ${asvc_file}; skipping."
		return
	fi

	tmp_file="$(mktemp)"
	grep -vxF "${APP_NAME}" "${asvc_file}" > "${tmp_file}" || true
	cat "${tmp_file}" > "${asvc_file}"
	rm -f "${tmp_file}"
	log "Removed ${APP_NAME} from ${asvc_file}"
}

print_success() {
	log "Uninstall completed."
	log "Removed: systemd service, Moonraker update manager entry, /freedi-macros nginx routes, Mainsail nav link, and app cache dir."
}

main() {
	require_root "$@"

	command -v systemctl >/dev/null 2>&1 || die "systemctl is required"
	command -v python3 >/dev/null 2>&1 || die "python3 is required"

	local invoking_user invoking_home
	invoking_user="$(get_service_user)"
	invoking_home="$(get_user_home "${invoking_user}")"
	if [ -z "${invoking_home}" ]; then
		die "Could not determine home directory for ${invoking_user}"
	fi

	local moonraker_conf
	moonraker_conf="$(detect_moonraker_conf "${invoking_home}")"

	remove_service
	remove_moonraker_update_manager_entry "${moonraker_conf}"
	remove_moonraker_asvc_entry "${invoking_home}"
	remove_nginx_routes
	reload_moonraker_service
	remove_nav_link "${invoking_user}" "${invoking_home}"
	remove_cache_dir "${invoking_user}" "${invoking_home}"

	print_success
}

main "$@"
