/* Copyright (C) 2026 Jürgen Herrmann
 * SPDX-License-Identifier: GPL-2.0-only
 */

/*
 * The frontend is intentionally framework-free, so the main maintainability guardrails are:
 * 1) keep all required DOM nodes in one place, 2) keep mutable UI state in one object, and
 * 3) prefer server-provided defaults over repeating backend constants in the browser.
 */
const CONFIG = {
  KNOWN_BASE_PATH: '/freedi-macros',
  PAGE_RELOAD_DELAY_MS: 350,
  CLEANUP_DEFAULTS: {
    ttl_days: 14,
    max_bytes: 50 * 1024 * 1024,
    scan_max_entries: 20,
    scan_ttl_minutes: 30,
  },
};

const DEFAULT_STATUS = {
  freedi_cfg_exists: false,
  macros_cfg_exists: false,
  temp_dir: 'Unknown',
  backup_dir: 'Unknown',
  scan_cache_entries: 0,
  scan_cache_pruned: 0,
  printer_model: null,
  printer_model_error: null,
};

/**
 * Resolve a required DOM element by ID and fail fast if the contract is broken.
 *
 * @param {string} id - DOM id expected to exist in index.html.
 * @returns {HTMLElement}
 */
function getRequiredElement(id) {
  const element = document.getElementById(id);
  if (!element) {
    throw new Error(`Missing required element: ${id}`);
  }
  return element;
}

const elements = {
  status: getRequiredElement('status'),
  modified: getRequiredElement('modified'),
  additions: getRequiredElement('new'),
  result: getRequiredElement('result'),
  backupSelect: getRequiredElement('backup-select'),
  warnings: getRequiredElement('warnings'),
  backupMeta: getRequiredElement('backup-meta'),
  countModified: getRequiredElement('count-modified'),
  countNew: getRequiredElement('count-new'),
  countWarnings: getRequiredElement('count-warnings'),
  currentScan: getRequiredElement('current-scan'),
  selectedCount: getRequiredElement('selected-count'),
  refreshStatus: getRequiredElement('refresh-status'),
  scan: getRequiredElement('scan'),
  apply: getRequiredElement('apply'),
  cleanupCache: getRequiredElement('cleanup-cache'),
  refreshBackups: getRequiredElement('refresh-backups'),
  restoreBackup: getRequiredElement('restore-backup'),
};

const actionButtons = [
  elements.refreshStatus,
  elements.scan,
  elements.apply,
  elements.cleanupCache,
  elements.refreshBackups,
  elements.restoreBackup,
];

const appState = {
  selected: new Map(),
  backupIndex: [],
  currentScanId: null,
  busyCount: 0,
  backendBlocked: false,
  cleanupDefaults: { ...CONFIG.CLEANUP_DEFAULTS },
};

/**
 * Detect the deployment base path from the current location.
 *
 * @returns {string} Empty string for root deployments or the known prefixed path.
 */
function detectBasePath() {
  // The app can run either at `/` during development or under `/freedi-macros` via nginx.
  const knownPrefix = CONFIG.KNOWN_BASE_PATH;
  const path = (window.location.pathname || '').replace(/\/+$/, '');
  if (path === knownPrefix || path.startsWith(`${knownPrefix}/`)) {
    return knownPrefix;
  }
  return '';
}

const basePath = detectBasePath();

/**
 * Build an API URL path that works for both root and prefixed deployments.
 *
 * @param {string} path - Endpoint suffix such as '/status'.
 * @returns {string}
 */
function buildApiPath(path) {
  return `${basePath}/api${path}`;
}

/**
 * Toggle all action buttons between interactive and disabled states.
 *
 * @param {boolean} isBusy - Whether UI actions should be disabled.
 */
function setBusy(isBusy) {
  const disableButtons = isBusy || appState.backendBlocked;
  for (const button of actionButtons) {
    button.disabled = disableButtons;
  }
}

/**
 * Increment the busy counter and disable actionable controls.
 */
function beginBusy() {
  appState.busyCount += 1;
  setBusy(true);
}

/**
 * Decrement the busy counter and re-enable controls when no actions remain.
 */
function endBusy() {
  appState.busyCount = Math.max(0, appState.busyCount - 1);
  setBusy(appState.busyCount > 0);
}

/**
 * Remove all child content from a container element.
 *
 * @param {Element} element - Target container.
 */
function clearElement(element) {
  element.innerHTML = '';
}

/**
 * Create a DOM element with optional class and text payload.
 *
 * @param {string} tagName - HTML tag name.
 * @param {string} [className] - Optional class name string.
 * @param {string} [textContent] - Optional text content.
 * @returns {HTMLElement}
 */
function createElement(tagName, className, textContent) {
  const element = document.createElement(tagName);
  if (className) {
    element.className = className;
  }
  if (textContent !== undefined) {
    element.textContent = textContent;
  }
  return element;
}

/**
 * Create and attach the full-screen modal shown when the backend is unreachable.
 *
 * @returns {{overlay: HTMLElement, message: HTMLElement, retryButton: HTMLButtonElement}}
 */
function createBackendUnavailableModal() {
  const overlay = createElement('div', 'backend-modal-overlay backend-modal-hidden');
  overlay.setAttribute('role', 'dialog');
  overlay.setAttribute('aria-modal', 'true');
  overlay.setAttribute('aria-labelledby', 'backend-modal-title');

  const modal = createElement('div', 'backend-modal');
  const title = createElement('h2', 'backend-modal-title', 'Backend Unreachable');
  title.id = 'backend-modal-title';
  const message = createElement(
    'p',
    'backend-modal-message',
    'Cannot reach the backend service. Check that the updater service and nginx proxy are running.'
  );
  const note = createElement(
    'p',
    'backend-modal-note',
    'The interface is paused until a backend connection is available.'
  );
  const retryButton = createElement('button', 'button button-primary', 'Retry connection');
  retryButton.type = 'button';

  modal.appendChild(title);
  modal.appendChild(message);
  modal.appendChild(note);
  modal.appendChild(retryButton);
  overlay.appendChild(modal);
  document.body.appendChild(overlay);

  return { overlay, message, retryButton };
}

const backendModal = createBackendUnavailableModal();

/**
 * Detect whether an error indicates that the backend cannot be reached.
 *
 * @param {unknown} err
 * @returns {boolean}
 */
function isBackendUnavailableError(err) {
  return err instanceof Error && err.name === 'BackendUnavailableError';
}

/**
 * Show or hide the backend-unreachable modal and gate interactive controls.
 *
 * @param {boolean} blocked
 * @param {string | undefined} message
 */
function setBackendBlocked(blocked, message) {
  appState.backendBlocked = blocked;
  setBusy(appState.busyCount > 0);

  if (!blocked) {
    backendModal.overlay.classList.add('backend-modal-hidden');
    backendModal.message.textContent =
      'Cannot reach the backend service. Check that the updater service and nginx proxy are running.';
    return;
  }

  backendModal.message.textContent = message ||
    'Cannot reach the backend service. Check that the updater service and nginx proxy are running.';
  backendModal.overlay.classList.remove('backend-modal-hidden');
}

/**
 * Format a boolean-like value for status tiles.
 *
 * @param {unknown} value
 * @returns {string}
 */
function formatBool(value) {
  return value ? 'Ready' : 'Missing';
}

/**
 * Format byte counts into human readable units.
 *
 * @param {unknown} value
 * @returns {string}
 */
function formatBytes(value) {
  if (typeof value !== 'number' || Number.isNaN(value)) {
    return 'Unknown';
  }
  if (value < 1024) {
    return `${value} bytes`;
  }
  if (value < 1024 * 1024) {
    return `${(value / 1024).toFixed(1)} KB`;
  }
  return `${(value / (1024 * 1024)).toFixed(1)} MB`;
}

/**
 * Format backend timestamps for display in the current locale.
 *
 * @param {unknown} value
 * @returns {string}
 */
function formatTimestamp(value) {
  if (!value) {
    return 'Unknown';
  }
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return value;
  }
  return date.toLocaleString();
}

/**
 * Recompute and render how many macros are currently selected for apply.
 */
function updateSelectionCount() {
  let count = 0;
  for (const action of appState.selected.values()) {
    if (action) {
      count += 1;
    }
  }
  elements.selectedCount.textContent = String(count);
}

/**
 * Render the currently active scan ID.
 *
 * @param {string | null} scanId
 */
function updateCurrentScan(scanId) {
  elements.currentScan.textContent = scanId || 'None';
}

/**
 * Clear selected update actions and reset the selection counter.
 */
function resetSelectionState() {
  appState.selected.clear();
  updateSelectionCount();
}

/**
 * Persist and render the active scan ID.
 *
 * @param {string | null} scanId
 */
function setActiveScan(scanId) {
  appState.currentScanId = scanId;
  updateCurrentScan(scanId);
}

/**
 * Run an async action while maintaining the shared busy-state lifecycle.
 *
 * @template T
 * @param {() => Promise<T>} action
 * @returns {Promise<T>}
 */
async function withBusyAction(action) {
  beginBusy();
  try {
    return await action();
  } finally {
    endBusy();
  }
}

/**
 * Normalize cleanup defaults from server config into safe integer values.
 *
 * @param {unknown} payload
 * @returns {{ttl_days: number, max_bytes: number, scan_max_entries: number, scan_ttl_minutes: number}}
 */
function normalizeCleanupDefaults(payload) {
  const defaults = payload && typeof payload === 'object' ? payload : {};
  return {
    ttl_days: Number.isInteger(defaults.ttl_days) ? defaults.ttl_days : CONFIG.CLEANUP_DEFAULTS.ttl_days,
    max_bytes: Number.isInteger(defaults.max_bytes) ? defaults.max_bytes : CONFIG.CLEANUP_DEFAULTS.max_bytes,
    scan_max_entries: Number.isInteger(defaults.scan_max_entries)
      ? defaults.scan_max_entries
      : CONFIG.CLEANUP_DEFAULTS.scan_max_entries,
    scan_ttl_minutes: Number.isInteger(defaults.scan_ttl_minutes)
      ? defaults.scan_ttl_minutes
      : CONFIG.CLEANUP_DEFAULTS.scan_ttl_minutes,
  };
}

/**
 * Normalize status endpoint data into a stable frontend shape.
 *
 * @param {unknown} payload
 * @returns {{freedi_cfg_exists: boolean, macros_cfg_exists: boolean, temp_dir: string, backup_dir: string, scan_cache_entries: number, scan_cache_pruned: number, printer_model: string | null, printer_model_error: string | null}}
 */
function normalizeStatusData(payload) {
  const data = payload && typeof payload === 'object' ? payload : {};
  return {
    freedi_cfg_exists: Boolean(data.freedi_cfg_exists),
    macros_cfg_exists: Boolean(data.macros_cfg_exists),
    temp_dir: typeof data.temp_dir === 'string' ? data.temp_dir : DEFAULT_STATUS.temp_dir,
    backup_dir: typeof data.backup_dir === 'string' ? data.backup_dir : DEFAULT_STATUS.backup_dir,
    scan_cache_entries: Number.isInteger(data.scan_cache_entries) ? data.scan_cache_entries : DEFAULT_STATUS.scan_cache_entries,
    scan_cache_pruned: Number.isInteger(data.scan_cache_pruned) ? data.scan_cache_pruned : DEFAULT_STATUS.scan_cache_pruned,
    printer_model: typeof data.printer_model === 'string' ? data.printer_model : DEFAULT_STATUS.printer_model,
    printer_model_error: typeof data.printer_model_error === 'string'
      ? data.printer_model_error
      : DEFAULT_STATUS.printer_model_error,
  };
}

/**
 * Normalize backup list payload entries before rendering.
 *
 * @param {unknown} backups
 * @returns {Array<{name: string, modified: unknown, size: number | null}>}
 */
function normalizeBackups(backups) {
  if (!Array.isArray(backups)) {
    return [];
  }

  return backups
    .filter((backup) => backup && typeof backup === 'object')
    .map((backup) => ({
      name: typeof backup.name === 'string' ? backup.name : 'unknown-backup',
      modified: backup.modified,
      size: typeof backup.size === 'number' ? backup.size : null,
    }));
}

/**
 * Build a consistent empty-state card used by multiple UI sections.
 *
 * @param {string} title
 * @param {string} message
 * @returns {HTMLElement}
 */
function createEmptyState(title, message) {
  const box = createElement('div', 'empty-state');
  const heading = createElement('h3', 'empty-title', title);
  const body = createElement('p', '', message);

  box.appendChild(heading);
  box.appendChild(body);
  return box;
}

/**
 * Build a status tile row for the dashboard header area.
 *
 * @param {string} label
 * @param {string} value
 * @param {string} stateClass
 * @param {string} description
 * @returns {HTMLElement}
 */
function createStatusTile(label, value, stateClass, description) {
  const tile = createElement('div', 'status-tile');
  const labelEl = createElement('span', 'status-label', label);
  const valueEl = createElement('strong', `status-value ${stateClass}`.trim(), value);

  tile.appendChild(labelEl);
  tile.appendChild(valueEl);

  if (description) {
    const descriptionEl = createElement('p', 'panel-note', description);
    tile.appendChild(descriptionEl);
  }

  return tile;
}

/**
 * Build a two-column metadata row for status cards.
 *
 * @param {string} label
 * @param {string} value
 * @returns {HTMLElement}
 */
function createMetaRow(label, value) {
  const row = createElement('div', 'status-meta-row');
  const labelEl = createElement('span', 'meta-label', label);
  const valueEl = createElement('span', 'status-path', value);

  row.appendChild(labelEl);
  row.appendChild(valueEl);
  return row;
}

/**
 * Build a two-column metadata row for backup details.
 *
 * @param {string} label
 * @param {string} value
 * @returns {HTMLElement}
 */
function createBackupMetaRow(label, value) {
  const row = createElement('div', 'backup-meta-row');
  const labelEl = createElement('span', 'meta-label', label);
  const valueEl = createElement('span', '', value);

  row.appendChild(labelEl);
  row.appendChild(valueEl);
  return row;
}

/**
 * Build a result message card with heading and detail lines.
 *
 * @param {string} cardClass
 * @param {string} title
 * @param {string[] | undefined} details
 * @returns {HTMLElement}
 */
function createMessageCard(cardClass, title, details) {
  const card = createElement('div', cardClass);
  const heading = createElement('h3', 'result-title', title);
  card.appendChild(heading);

  for (const detail of details || []) {
    card.appendChild(createElement('p', '', detail));
  }

  return card;
}

/**
 * Build a warning card for skipped macros from scan results.
 *
 * @param {{name?: string, reason?: string, path?: string}} warning
 * @returns {HTMLElement}
 */
function createWarningNotice(warning) {
  const notice = createElement('div', 'notice notice-warning');
  const title = createElement('h3', 'notice-title', `${warning.name || 'Macro'} was skipped`);
  const reason = warning.reason === 'checksum_mismatch'
    ? 'Downloaded content did not match the manifest checksum.'
    : (warning.reason || 'Unknown warning');
  const message = warning.path ? `${reason} Source: ${warning.path}` : reason;

  notice.appendChild(title);
  notice.appendChild(createElement('p', '', message));
  return notice;
}

/**
 * Render the current backend/runtime status section.
 *
 * @param {{freedi_cfg_exists: boolean, macros_cfg_exists: boolean, temp_dir: string, backup_dir: string, printer_model: string | null, printer_model_error: string | null}} data
 */
function renderStatus(data) {
  clearElement(elements.status);

  const printerModel = data.printer_model || 'Not detected';
  const printerState = data.printer_model_error ? 'is-warning' : (data.printer_model ? 'is-good' : 'is-warning');
  const printerDescription = data.printer_model_error || 'Model is read from freedi.cfg.';

  elements.status.appendChild(createStatusTile('Printer Model', printerModel, printerState, printerDescription));
  elements.status.appendChild(
    createStatusTile(
      'FreeDi Config',
      formatBool(Boolean(data.freedi_cfg_exists)),
      data.freedi_cfg_exists ? 'is-good' : 'is-bad',
      'Needed to discover the printer model.'
    )
  );
  elements.status.appendChild(
    createStatusTile(
      'macros.cfg',
      formatBool(Boolean(data.macros_cfg_exists)),
      data.macros_cfg_exists ? 'is-good' : 'is-bad',
      'Updates and restores write to this file.'
    )
  );

  const meta = document.createElement('div');
  meta.className = 'status-tile status-meta-list';
  meta.appendChild(createMetaRow('Temporary cache', data.temp_dir || 'Unknown'));
  meta.appendChild(createMetaRow('Backup directory', data.backup_dir || 'Unknown'));
  elements.status.appendChild(meta);
}

/**
 * Update summary counters for modified/new/warning macro counts.
 *
 * @param {number} modifiedCount
 * @param {number} newCount
 * @param {number} warningCount
 */
function setCounts(modifiedCount, newCount, warningCount) {
  elements.countModified.textContent = String(modifiedCount || 0);
  elements.countNew.textContent = String(newCount || 0);
  elements.countWarnings.textContent = String(warningCount || 0);
}

/**
 * Render warning cards from scan warnings.
 *
 * @param {unknown} warnings
 */
function renderWarnings(warnings) {
  clearElement(elements.warnings);
  const items = Array.isArray(warnings) ? warnings : [];
  if (!items.length) {
    return;
  }

  for (const warning of items) {
    elements.warnings.appendChild(createWarningNotice(warning));
  }
}

/**
 * Render a single feedback result card for the latest user action.
 *
 * @param {string} kind - success, warning, or error.
 * @param {string} title
 * @param {string[] | undefined} details
 */
function setResult(kind, title, details) {
  clearElement(elements.result);
  if (!title) {
    return;
  }

  elements.result.appendChild(createMessageCard(`result-card result-card-${kind}`, title, details));
}

/**
 * Parse unified-diff text into typed display rows for the viewer.
 *
 * @param {string} diffText
 * @returns {Array<{type: string, marker: string, text: string}>}
 */
function parseDiffLines(diffText) {
  if (!diffText) {
    return [];
  }

  const lines = diffText.replace(/\r\n/g, '\n').split('\n');
  const parsed = [];

  for (const line of lines) {
    if (!line) {
      continue;
    }
    if (line.startsWith('--- ') || line.startsWith('+++ ')) {
      continue;
    }
    if (line.startsWith('@@')) {
      parsed.push({ type: 'hunk', marker: '@@', text: line });
      continue;
    }
    if (line.startsWith('+')) {
      parsed.push({ type: 'added', marker: '+', text: line.slice(1) || ' ' });
      continue;
    }
    if (line.startsWith('-')) {
      parsed.push({ type: 'removed', marker: '-', text: line.slice(1) || ' ' });
      continue;
    }
    parsed.push({ type: 'context', marker: ' ', text: line.startsWith(' ') ? line.slice(1) : line || ' ' });
  }

  return parsed;
}

/**
 * Build one visual row in the diff viewer.
 *
 * @param {{type: string, marker: string, text: string}} line
 * @returns {HTMLElement}
 */
function createDiffLineRow(line) {
  const row = createElement('div', `diff-line diff-line-${line.type}`);
  const marker = createElement('span', 'diff-marker', line.marker);
  const textClass = line.type === 'hunk' ? 'diff-hunk diff-text' : 'diff-text';
  const text = createElement('span', textClass, line.text);

  row.appendChild(marker);
  row.appendChild(text);
  return row;
}

/**
 * Build a collapsible diff section for a macro card.
 *
 * @param {string} diffText
 * @returns {HTMLElement}
 */
function createDiffDetails(diffText) {
  const details = createElement('details', 'diff-details');
  const summary = createElement('summary', '', 'Review differences');
  details.appendChild(summary);
  details.appendChild(renderDiff(diffText));
  return details;
}

/**
 * Render the full diff viewer container from unified-diff text.
 *
 * @param {string} diffText
 * @returns {HTMLElement}
 */
function renderDiff(diffText) {
  const viewer = createElement('div', 'diff-viewer');

  const lines = parseDiffLines(diffText);
  if (!lines.length) {
    viewer.appendChild(createElement('div', 'diff-line diff-line-empty', 'No readable diff lines were returned.'));
    return viewer;
  }

  for (const line of lines) {
    viewer.appendChild(createDiffLineRow(line));
  }

  return viewer;
}

/**
 * Return user-facing description text for macro action type.
 *
 * @param {string} type
 * @returns {string}
 */
function describeMacroChange(type) {
  if (type === 'update') {
    return 'This macro exists locally and differs from the upstream version.';
  }
  return 'This macro does not exist locally and can be added.';
}

/**
 * Build the selection checkbox and wire it to shared selection state.
 *
 * @param {string} type
 * @param {string} macroName
 * @returns {HTMLInputElement}
 */
function createMacroCheckbox(type, macroName) {
  const checkbox = createElement('input', 'macro-checkbox');
  checkbox.type = 'checkbox';
  checkbox.checked = true;
  checkbox.addEventListener('change', () => {
    appState.selected.set(macroName, checkbox.checked ? type : null);
    updateSelectionCount();
  });
  return checkbox;
}

/**
 * Build the left side of a macro row including checkbox and summary text.
 *
 * @param {string} type
 * @param {{name: string}} macro
 * @returns {HTMLElement}
 */
function createMacroTitle(type, macro) {
  const title = createElement('label', 'macro-title');
  const titleText = createElement('div');
  const name = createElement('strong', 'macro-name', macro.name);
  const summary = createElement('p', 'macro-summary', describeMacroChange(type));

  titleText.appendChild(name);
  titleText.appendChild(summary);
  title.appendChild(createMacroCheckbox(type, macro.name));
  title.appendChild(titleText);
  return title;
}

/**
 * Append version and source metadata to a macro metadata container.
 *
 * @param {HTMLElement} meta
 * @param {{version?: string, path?: string}} macro
 */
function appendMacroMeta(meta, macro) {
  meta.appendChild(createElement('span', 'meta-label', 'Version'));
  meta.appendChild(createElement('span', 'meta-value', macro.version || 'Unknown'));

  if (!macro.path) {
    return;
  }

  meta.appendChild(createElement('span', 'meta-label', 'Source'));
  meta.appendChild(createElement('span', 'meta-value', macro.path));
}

/**
 * Build the header block for a macro card.
 *
 * @param {string} type
 * @param {{name: string, version?: string, path?: string}} macro
 * @returns {HTMLElement}
 */
function createMacroHeader(type, macro) {
  const head = createElement('div', 'macro-header');
  const meta = createElement('div', 'macro-meta');

  head.appendChild(createMacroTitle(type, macro));
  appendMacroMeta(meta, macro);
  head.appendChild(meta);
  return head;
}

/**
 * Build one macro card, including diff details when present.
 *
 * @param {string} type
 * @param {{name: string, version?: string, path?: string, diff?: string}} macro
 * @returns {HTMLElement}
 */
function rowForMacro(type, macro) {
  const row = createElement('div', 'macro-row');
  const head = createMacroHeader(type, macro);
  row.appendChild(head);

  if (macro.diff) {
    row.appendChild(createDiffDetails(macro.diff));
  }

  appState.selected.set(macro.name, type);
  updateSelectionCount();
  return row;
}

/**
 * Render a list of macro cards or an empty state when list is empty.
 *
 * @param {Element} container
 * @param {Array<{name: string}>} items
 * @param {string} type
 * @param {string} emptyTitle
 * @param {string} emptyMessage
 */
function renderMacroList(container, items, type, emptyTitle, emptyMessage) {
  clearElement(container);
  if (!items.length) {
    container.appendChild(createEmptyState(emptyTitle, emptyMessage));
    return;
  }

  for (const macro of items) {
    container.appendChild(rowForMacro(type, macro));
  }
}

/**
 * Clear active scan state after apply/restore or when stale results are invalid.
 *
 * @param {string | undefined} message
 */
function invalidateScan(message) {
  setActiveScan(null);
  resetSelectionState();
  if (message) {
    setResult('warning', 'Run a new scan before applying more changes', [message]);
  }
}

/**
 * Reset all scan-derived UI regions after a scan failure.
 *
 * @param {string | undefined} message
 */
function resetScanResults(message) {
  invalidateScan();
  renderWarnings([]);
  setCounts(0, 0, 0);
  renderMacroList(
    elements.modified,
    [],
    'update',
    'No modified macros to show',
    'Run another scan after the error is resolved.'
  );
  renderMacroList(
    elements.additions,
    [],
    'add',
    'No new macros to show',
    'Run another scan after the error is resolved.'
  );
  setResult('error', 'Scan failed', [message || 'The backend could not complete the scan.']);
}

/**
 * Normalize scan endpoint payload into stable frontend structure.
 *
 * @param {any} data
 * @returns {{scanId: string | null, modified: any[], additions: any[], warnings: any[]}}
 */
function normalizeScanData(data) {
  return {
    scanId: typeof data.scan_id === 'string' ? data.scan_id : null,
    modified: Array.isArray(data.modified) ? data.modified : [],
    additions: Array.isArray(data.new) ? data.new : [],
    warnings: Array.isArray(data.warnings) ? data.warnings : [],
  };
}

/**
 * Render all scan-related UI from normalized scan data.
 *
 * @param {{scanId: string | null, modified: any[], additions: any[], warnings: any[]}} scanData
 */
function renderScanResults(scanData) {
  setActiveScan(scanData.scanId);
  setCounts(scanData.modified.length, scanData.additions.length, scanData.warnings.length);
  renderWarnings(scanData.warnings);
  renderMacroList(
    elements.modified,
    scanData.modified,
    'update',
    'No modified macros found',
    'Your existing macros already match the upstream versions that were checked.'
  );
  renderMacroList(
    elements.additions,
    scanData.additions,
    'add',
    'No new macros found',
    'There are no upstream macros to add for the detected model.'
  );

  if (!scanData.modified.length && !scanData.additions.length && !scanData.warnings.length) {
    setResult('success', 'Scan complete', ['No differences were found for the current printer model.']);
    return;
  }

  setResult('success', 'Scan complete', [
    `${scanData.modified.length} modified macros and ${scanData.additions.length} new macros are ready for review.`,
    scanData.warnings.length
      ? `${scanData.warnings.length} warnings need attention before those macros can be updated.`
      : 'All returned changes are ready for selection.',
  ]);
}

/**
 * Convert current selection state into the backend update payload.
 *
 * @returns {Array<{name: string, action: string}>}
 */
function getSelectedUpdates() {
  const updates = [];
  for (const [name, action] of appState.selected.entries()) {
    if (action) {
      updates.push({ name, action });
    }
  }
  return updates;
}

/**
 * Populate backup selector options and initial backup details view.
 *
 * @param {Array<{name: string, modified: unknown, size: number | null}>} backups
 */
function setBackupOptions(backups) {
  elements.backupSelect.innerHTML = '';
  appState.backupIndex = backups;

  if (!backups.length) {
    const option = document.createElement('option');
    option.value = '';
    option.textContent = 'No backups found';
    elements.backupSelect.appendChild(option);
    elements.backupSelect.disabled = true;
    clearElement(elements.backupMeta);
    elements.backupMeta.appendChild(
      createEmptyState(
        'No backups available',
        'A backup will appear here after the first apply or restore action.'
      )
    );
    return;
  }

  elements.backupSelect.disabled = false;
  for (const backup of backups) {
    const option = document.createElement('option');
    option.value = backup.name;
    option.textContent = `${formatTimestamp(backup.modified)} - ${backup.name}`;
    elements.backupSelect.appendChild(option);
  }
  renderBackupMeta(elements.backupSelect.value);
}

/**
 * Load server-owned runtime defaults used by cache-cleanup operations.
 *
 * @returns {Promise<void>}
 */
async function refreshRuntimeConfig() {
  const { response, data } = await fetchJson(buildApiPath('/config'));
  if (!response.ok) {
    throw new Error(data.error || 'The backend could not provide app configuration.');
  }
  appState.cleanupDefaults = normalizeCleanupDefaults(data.cleanup_defaults);
}

/**
 * Fetch JSON from backend endpoints and enforce JSON-only responses.
 *
 * @param {string} url
 * @param {RequestInit | undefined} options
 * @returns {Promise<{response: Response, data: any}>}
 */
async function fetchJson(url, options) {
  let response;
  try {
    response = await fetch(url, options);
  } catch {
    const err = new Error(
      'Cannot reach the backend service. Check that the updater service and nginx proxy are running.'
    );
    err.name = 'BackendUnavailableError';
    throw err;
  }

  setBackendBlocked(false);

  const ct = response.headers.get('content-type') || '';
  if (!ct.includes('application/json')) {
    if ([502, 503, 504].includes(response.status)) {
      const err = new Error(
        'Backend service is unreachable. Check that the updater service is running and reachable by nginx.'
      );
      err.name = 'BackendUnavailableError';
      throw err;
    }
    throw new Error(
      `Unexpected server response (HTTP ${response.status}). ` +
      `Check that the nginx proxy is configured correctly and the service is running.`
    );
  }
  const data = await response.json();
  return { response, data };
}

/**
 * Execute an async UI action and map thrown errors into a result card.
 *
 * @param {() => Promise<void>} action
 * @param {string} fallbackKind
 * @param {string} fallbackTitle
 * @returns {Promise<void>}
 */
async function runUiAction(action, fallbackKind, fallbackTitle) {
  try {
    await action();
  } catch (err) {
    if (isBackendUnavailableError(err)) {
      const message = err instanceof Error ? err.message : String(err);
      setBackendBlocked(true, message);
      setResult('error', 'Backend unreachable', [message]);
      return;
    }
    setResult(fallbackKind, fallbackTitle, [String(err)]);
  }
}

/**
 * Perform a lightweight backend reachability probe.
 *
 * @returns {Promise<void>}
 */
async function ensureBackendReachable() {
  await fetchJson(buildApiPath('/status'));
}

/**
 * Attempt to re-establish backend connectivity from the blocking modal.
 *
 * @returns {Promise<void>}
 */
async function retryBackendConnection() {
  setResult('warning', 'Retrying backend connection', ['Checking service availability...']);
  await runUiAction(async () => {
    await refreshRuntimeConfig();
    await refreshStatus();
    await refreshBackups();
    setResult('success', 'Backend connection restored', ['The interface is active again.']);
  }, 'error', 'Backend unreachable');
}

/**
 * Refresh and render backend runtime status.
 *
 * @returns {Promise<void>}
 */
async function refreshStatus() {
  return withBusyAction(async () => {
    const { response, data } = await fetchJson(buildApiPath('/status'));
    if (!response.ok) {
      setResult('error', 'Status refresh failed', [data.error || 'The backend did not return status data.']);
      return;
    }
    renderStatus(normalizeStatusData(data));
  });
}

/**
 * Refresh backups list and update backup picker UI.
 *
 * @returns {Promise<void>}
 */
async function refreshBackups() {
  return withBusyAction(async () => {
    const { response, data } = await fetchJson(buildApiPath('/backups'));
    if (!response.ok) {
      setResult('error', 'Backup refresh failed', [data.error || 'Could not load backups.']);
      return;
    }

    setBackupOptions(normalizeBackups(data.backups));
  });
}

/**
 * Render metadata card for the currently selected backup.
 *
 * @param {string} selectedName
 */
function renderBackupMeta(selectedName) {
  clearElement(elements.backupMeta);
  const backup = appState.backupIndex.find((item) => item.name === selectedName);
  if (!backup) {
    elements.backupMeta.appendChild(createEmptyState('Choose a backup', 'Selecting a backup shows when it was created and how large it is.'));
    return;
  }

  const card = document.createElement('div');
  card.className = 'backup-meta-card';

  card.appendChild(createBackupMetaRow('Created', formatTimestamp(backup.modified)));
  card.appendChild(createBackupMetaRow('Size', formatBytes(backup.size)));
  elements.backupMeta.appendChild(card);
}

/**
 * Trigger a backend scan and render macro differences.
 *
 * @returns {Promise<void>}
 */
async function scan() {
  return withBusyAction(async () => {
    setResult('warning', 'Scanning for updates', ['Comparing local macros with the upstream manifest.']);
    resetSelectionState();

    const { response, data } = await fetchJson(buildApiPath('/scan'), { method: 'POST' });

    if (!response.ok) {
      resetScanResults(data.error || 'The backend could not complete the scan.');
      return;
    }

    renderScanResults(normalizeScanData(data));
  });
}

/**
 * Apply selected macro changes from the active scan.
 *
 * @returns {Promise<void>}
 */
async function apply() {
  return withBusyAction(async () => {
    await ensureBackendReachable();

    if (!appState.currentScanId) {
      setResult('warning', 'No active scan', ['Run a new scan before applying changes.']);
      return;
    }

    const updates = getSelectedUpdates();

    if (!updates.length) {
      setResult('warning', 'Nothing selected', ['Choose at least one macro before applying changes.']);
      return;
    }

    const { response, data } = await fetchJson(buildApiPath('/apply'), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ scan_id: appState.currentScanId, updates }),
    });

    if (!response.ok) {
      setResult('error', 'Apply failed', [data.error || 'The backend rejected the selected updates.']);
      return;
    }

    const details = [`${data.applied || 0} macro changes were written to macros.cfg.`];
    if (data.backup) {
      details.push(`Backup created at ${data.backup}.`);
    }
    setResult('success', 'Selected changes applied', details);
    // Reload the page so stale scan content disappears immediately.
    if ((data.applied || 0) > 0) {
      window.setTimeout(() => {
        window.location.reload();
      }, CONFIG.PAGE_RELOAD_DELAY_MS);
      return;
    }

    invalidateScan();
    await refreshBackups();
    await refreshStatus();
  });
}

/**
 * Run backend cache cleanup using current runtime defaults.
 *
 * @returns {Promise<void>}
 */
async function cleanupCache() {
  return withBusyAction(async () => {
    const cleanupDefaults = appState.cleanupDefaults;
    const { response, data } = await fetchJson(buildApiPath('/cache/cleanup'), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(cleanupDefaults),
    });

    if (!response.ok) {
      setResult('error', 'Cache cleanup failed', [data.error || 'The backend could not finish cache cleanup.']);
      return;
    }

    setResult('success', 'Temporary cache cleaned', [
      `${data.removed_files || 0} files and ${data.removed_dirs || 0} directories were removed.`,
      `${formatBytes(data.freed_bytes || 0)} reclaimed, ${formatBytes(data.remaining_bytes || 0)} still cached.`,
      `${data.scan_removed || 0} stale scan sessions removed, ${data.scan_remaining || 0} remain active.`,
    ]);
    await refreshStatus();
  });
}

/**
 * Restore selected backup after user confirmation.
 *
 * @returns {Promise<void>}
 */
async function restoreBackup() {
  const backupName = elements.backupSelect.value;
  if (!backupName) {
    setResult('warning', 'No backup selected', ['Choose a backup before restoring.']);
    return;
  }

  if (!window.confirm(`Restore backup ${backupName}? Current macros.cfg will be backed up first.`)) {
    return;
  }

  return withBusyAction(async () => {
    const { response, data } = await fetchJson(buildApiPath('/backups/restore'), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ backup_name: backupName }),
    });

    if (!response.ok) {
      setResult('error', 'Restore failed', [data.error || 'The backup could not be restored.']);
      return;
    }

    setResult('success', 'Backup restored', [
      `${data.restored} was restored into macros.cfg.`,
      data.safety_backup ? `Current macros.cfg was preserved as ${data.safety_backup}.` : 'A safety backup path was not returned.',
    ]);
    invalidateScan();
    await refreshBackups();
    await refreshStatus();
  });
}

elements.refreshStatus.addEventListener('click', () => runUiAction(refreshStatus, 'error', 'Status refresh failed'));
elements.scan.addEventListener('click', () => runUiAction(scan, 'error', 'Scan failed'));
elements.apply.addEventListener('click', () => runUiAction(apply, 'error', 'Apply failed'));
elements.backupSelect.addEventListener('change', () => {
  renderBackupMeta(elements.backupSelect.value);
});
elements.cleanupCache.addEventListener('click', () => runUiAction(cleanupCache, 'error', 'Cache cleanup failed'));
elements.refreshBackups.addEventListener('click', () => runUiAction(refreshBackups, 'error', 'Backup refresh failed'));
elements.restoreBackup.addEventListener('click', () => runUiAction(restoreBackup, 'error', 'Restore failed'));
backendModal.retryButton.addEventListener('click', () => {
  void retryBackendConnection();
});

renderStatus({
  ...DEFAULT_STATUS,
  temp_dir: 'Loading...',
  backup_dir: 'Loading...',
});
renderMacroList(elements.modified, [], 'update', 'No scan results yet', 'Run a scan to see which existing macros differ from upstream.');
renderMacroList(elements.additions, [], 'add', 'No scan results yet', 'Run a scan to see which upstream macros can be added.');
renderBackupMeta('');
setCounts(0, 0, 0);
updateCurrentScan(null);
updateSelectionCount();

runUiAction(refreshRuntimeConfig, 'warning', 'Using built-in cleanup defaults');
runUiAction(refreshStatus, 'error', 'Status refresh failed');
runUiAction(refreshBackups, 'error', 'Backup refresh failed');
