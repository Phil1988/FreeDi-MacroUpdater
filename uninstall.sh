#!/usr/bin/env bash
# Copyright (C) 2026 Jürgen Herrmann
# SPDX-License-Identifier: GPL-2.0-only

set -euo pipefail

APP_NAME="freedi-macro-updater"
SERVICE_NAME="${APP_NAME}.service"
SERVICE_PATH="/etc/systemd/system/${SERVICE_NAME}"
NAV_TITLE="FreeDi Macros"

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

remove_nginx_routes_from_file() {
	local nginx_conf backup_file
	nginx_conf="$1"

	if ! grep -q "location = /freedi-macros" "${nginx_conf}"; then
		return
	fi

	backup_file="${nginx_conf}.bak.uninstall.$(date +%Y%m%d%H%M%S)"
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

print_success() {
	log "Uninstall completed."
	log "Removed: systemd service, /freedi-macros nginx routes, Mainsail nav link, and app cache dir."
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

	remove_service
	remove_nginx_routes
	remove_nav_link "${invoking_user}" "${invoking_home}"
	remove_cache_dir "${invoking_user}" "${invoking_home}"

	print_success
}

main "$@"
