<!-- Copyright (C) 2026 Jürgen Herrmann -->
<!-- SPDX-License-Identifier: GPL-2.0-only -->

# FreeDi-MacroUpdater

Lightweight macro updater for FreeDi printers, with a web UI that integrates into Mainsail.

Written by Jürgen Herrmann ([Shadowrom2020](https://github.com/Shadowrom2020)), now maintained in the FreeDi project.

## Features

- Detects `printer_model` from `~/printer_data/config/freedi.cfg`
- Fetches matching model-specific macro updates from the configured GitHub repository (default: `Phil1988/FreeDi-Macro-Updates`)
- Compares local `macros.cfg` against remote macros
- Lets you apply only selected macro updates
- Offers an opt-in, reviewed Combine option for eligible local macro changes
- Supports skipping individual macro versions and persists those skip decisions
- Provides a "Reset State & Full Update" action to clear local install/skip state and re-list all available updates
- Shows current printer state via Moonraker (proxied by backend)
- Creates backups before every apply and supports restore from UI
- Triggers a best-effort Klipper restart after apply, then re-polls printer state and refreshes the UI
- Provides cache cleanup from UI
- Lets you collapse the macro changes and modified/new sections while retaining selections and viewing selected counts
- Clears the reviewed macro lists and counts after a successful apply; scan again to review remaining changes
- Runs as a systemd service and mounts in nginx at `/freedi-macros/`

## Requirements

- Linux system with `systemd`
- `nginx`
- `python3`
- `curl`
- A Mainsail-style nginx config (or set `FREEDI_NGINX_CONF` explicitly)

## Installation

The FreeDi v3.00 image already contains the updater. On your own system:

```bash
git clone https://github.com/Phil1988/FreeDi-MacroUpdater.git ~/FreeDi-MacroUpdater
cd ~/FreeDi-MacroUpdater
bash install.sh
```

Optional nginx config override:

```bash
FREEDI_NGINX_CONF=/etc/nginx/conf.d/mainsail.conf bash install.sh
```

### What install.sh does

- Creates `/etc/systemd/system/freedi-macro-updater.service`
- Runs the app from this repository directory
- Runs the service as the invoking user (not root)
- Creates `~/.cache/freedi-macro-updater` for that user
- Adds a Moonraker Update Manager entry for `freedi-macro-updater`
- Adds nginx routes for `/freedi-macros/` and `/freedi-macros/api/`
- Validates nginx config and reloads nginx
- Restarts Moonraker so the Update Manager entry appears in the printer UI
- Waits for API health check at `http://127.0.0.1:8000/api/status`
- Adds a Mainsail sidebar link named **FreeDi Macros** that opens in a new tab

Without a Moonraker Update Manager entry (FreeDi images use this, the updater then comes
with FreeDi releases):

```bash
bash install.sh --no-update-manager
```

Optional Moonraker config override:

```bash
FREEDI_MOONRAKER_CONF=~/printer_data/config/moonraker.conf bash install.sh
```

After install, open:

- `http://<printer-ip>/freedi-macros/`

## Uninstall

Run:

```bash
bash uninstall.sh
```

The uninstaller safely reverts installer changes:

- Stops/disables and removes `freedi-macro-updater.service`
- Removes the installer-managed Moonraker Update Manager block
- Removes injected `/freedi-macros` nginx route block(s)
- Validates and reloads nginx
- Restarts Moonraker
- Removes the **FreeDi Macros** Mainsail nav link from `.theme/navi.json`
- Removes `~/.cache/freedi-macro-updater`

## Run Manually (Development)

```bash
python3 run.py
```

Server listens on `127.0.0.1:8000` only, because the API has no login. nginx forwards `/freedi-macros/` to it.

- UI on the same machine: `http://127.0.0.1:8000/`
- API status: `http://127.0.0.1:8000/api/status`

### Combining local changes

Combine uses a verified upstream base for the same model, repository and macro path
to merge non-overlapping, unambiguous local and incoming text changes, including
executable macro lines. The general merge rejects overlapping or adjacent edits,
ambiguous repeated lines, lines added by both sides, changes to template control directives,
duplicate options, and changed macro headers. Appended description comments can still be
preserved when the upstream body changes, provided the upstream description is unchanged.
The complete candidate and its changes are shown before selection. Combined local changes
remain marked as locally modified when a later version is offered.
Existing installations acquire a base when an exact upstream match is checked or a
version is installed; older versions cannot be reconstructed from their checksums.
Resetting state or restoring a backup removes stored bases. A scan that verifies an exact
upstream match, or an installation, can establish a new base.

**Textual compatibility does not guarantee valid or safe printer behavior.** Review
the entire combined macro before applying it. The updater rejects changed snapshots
before writing and coordinates writes within its service process, but cannot lock out
external editors that do not cooperate. Avoid editing `macros.cfg` while applying an update.

## API Endpoints

- `GET /api/status`
- `GET /api/config`
- `GET /api/settings`
- `PUT /api/settings`
- `POST /api/scan`
- `POST /api/scan/reset-state`
- `POST /api/apply`
- `GET /api/printer-status`
- `POST /api/klipper-restart`
- `POST /api/cache/cleanup`
- `GET /api/backups`
- `POST /api/backups/restore`

## Frontend Contract

- `web/app.js` expects the IDs defined in `web/index.html` to remain stable. The frontend boot sequence will now fail fast if required elements are removed or renamed.
- `GET /api/config` provides the cleanup defaults used by the browser UI, so server-side defaults stay authoritative instead of being duplicated in the client.
- `POST /api/scan` must continue returning `scan_id`, `modified`, `new`, and `warnings`. The frontend normalizes missing arrays to empty arrays, but it still depends on those top-level keys.
- `POST /api/scan/reset-state` should return the same scan payload shape plus `state_reset: true`.
- `POST /api/apply`, `POST /api/cache/cleanup`, and `POST /api/backups/restore` are expected to return JSON for both success and error paths.

## Project Structure

- `freedi_updater/config.py`: runtime paths and `printer_model` extraction
- `freedi_updater/macro_parser.py`: Klipper macro section parsing
- `freedi_updater/git_source.py`: manifest and macro fetch logic
- `freedi_updater/updater.py`: scan, compare, apply, backup/restore behavior
- `freedi_updater/server.py`: WSGI API and static UI serving
- `web/`: frontend (`index.html`, `style.css`, `app.js`)
- `tests/`: unit tests
- `install.sh`: installer
- `uninstall.sh`: uninstaller

## Tests

```bash
python3 -m unittest -v
```

## Type Checking

```bash
python3 -m mypy --config-file mypy.ini .
```

## Linting

```bash
python3 -m ruff check .
```

## Translation Workflow

Keep development English-first by treating `web/locales/en.json` as the source of truth.

Sync locale structure from English (adds missing keys, removes stale keys, and fills new keys with `TODO: ` placeholders):

```bash
python3 -m freedi_updater.i18n_tools sync
```

Preview sync changes without writing files:

```bash
python3 -m freedi_updater.i18n_tools sync --dry-run
```

Show missing/stale/placeholder translation keys per language:

```bash
python3 -m freedi_updater.i18n_tools report
```

CI-style check (fails if locale files are out of sync with English):

```bash
python3 -m freedi_updater.i18n_tools sync --dry-run --fail-on-change
```

## Notes

- `printer_model` in `freedi.cfg` must match the remote repository folder name exactly.
- The default update repository is `https://github.com/Phil1988/FreeDi-Macro-Updates`.
- `makro_updates_repo` and `backup_dir` are persisted in the updater config file, not appended to `freedi.cfg`.
- `makro_updates_repo` must be a GitHub repository URL (`https://github.com/<owner>/<repo>`). Update fetch paths are derived from this setting.
- Only modified/new macros are applied; delete/removal workflow is intentionally not implemented.
- Diff/compare logic ignores comment lines starting with `#`.
