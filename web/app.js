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
  PRINTER_STATE_REPOLL_DELAY_MS: 5000,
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
  app_version: 'Unknown',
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

/**
 * Resolve an optional DOM element by ID.
 *
 * @param {string} id - DOM id that may or may not exist in index.html.
 * @returns {HTMLElement | null}
 */
function getOptionalElement(id) {
  const element = document.getElementById(id);
  return element || null;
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
  currentScan: getOptionalElement('current-scan'),
  selectedCount: getRequiredElement('selected-count'),
  changesSelectedCount: getRequiredElement('changes-selected-count'),
  modifiedSelectedCount: getRequiredElement('modified-selected-count'),
  newSelectedCount: getRequiredElement('new-selected-count'),
  refreshStatus: getRequiredElement('refresh-status'),
  scan: getRequiredElement('scan'),
  resetStateFullScan: getRequiredElement('reset-state-full-scan'),
  apply: getRequiredElement('apply'),
  cleanupCache: getRequiredElement('cleanup-cache'),
  openSettings: getRequiredElement('open-settings'),
  refreshBackups: getRequiredElement('refresh-backups'),
  restoreBackup: getRequiredElement('restore-backup'),
  appVersion: getRequiredElement('app-version'),
};

const actionButtons = [
  elements.refreshStatus,
  elements.scan,
  elements.resetStateFullScan,
  elements.apply,
  elements.cleanupCache,
  elements.openSettings,
  elements.refreshBackups,
  elements.restoreBackup,
];

const appState = {
  selected: new Map(),
  macroSections: new Map(),
  backupIndex: [],
  currentScanId: null,
  busyCount: 0,
  backendBlocked: false,
  cleanupDefaults: { ...CONFIG.CLEANUP_DEFAULTS },
  makroUpdatesRepo: '',
  backupDir: '',
  hasAutoScannedOnLoad: false,
  pendingReloadAfterRestartWarning: false,
  printerRepollTimeoutId: null,
};

/**
 * Detect the deployment base path from the current location.
 *
 * @returns {string} Empty string for root deployments or the known prefixed path.
 */
function detectBasePath() {
  const knownSegment = CONFIG.KNOWN_BASE_PATH.replace(/^\/+|\/+$/g, '');

  // Prefer script source path because embedded UIs may hide mount prefixes in
  // window.location.pathname.
  const scripts = Array.from(document.getElementsByTagName('script'));
  for (const script of scripts) {
    const src = script.getAttribute('src') || '';
    if (!src) {
      continue;
    }
    const pathname = new window.URL(src, window.location.href).pathname;
    const scriptSegments = pathname.split('/').filter((segment) => segment.length > 0);
    const scriptKnownIndex = scriptSegments.indexOf(knownSegment);
    if (scriptKnownIndex !== -1) {
      return `/${scriptSegments.slice(0, scriptKnownIndex + 1).join('/')}`;
    }
  }

  // The app can run either at `/` during development or under `/freedi-macros` via nginx.
  // Some printer UIs may prepend an additional path segment, so derive the full prefix
  // up to and including the known mount segment when present.
  const segments = (window.location.pathname || '')
    .split('/')
    .filter((segment) => segment.length > 0);
  const knownIndex = segments.indexOf(knownSegment);
  if (knownIndex !== -1) {
    return `/${segments.slice(0, knownIndex + 1).join('/')}`;
  }
  return '';
}

let basePath = detectBasePath();

/**
 * Normalize a mount prefix into either '' or '/segment/...'.
 *
 * @param {string} prefix
 * @returns {string}
 */
function normalizeBasePrefix(prefix) {
  if (prefix === '.') {
    return '.';
  }
  if (!prefix) {
    return '';
  }
  const trimmed = String(prefix).trim().replace(/\/+$/, '');
  if (!trimmed || trimmed === '/') {
    return '';
  }
  return trimmed.startsWith('/') ? trimmed : `/${trimmed}`;
}

/**
 * Return unique candidate mount prefixes in priority order.
 *
 * @returns {string[]}
 */
function getApiBaseCandidates() {
  const candidates = [
    '.',
    basePath,
    detectBasePath(),
    CONFIG.KNOWN_BASE_PATH,
    '',
  ];

  const unique = [];
  for (const candidate of candidates) {
    const normalized = normalizeBasePrefix(candidate);
    if (!unique.includes(normalized)) {
      unique.push(normalized);
    }
  }
  return unique;
}

/**
 * Build an API URL path that works for both root and prefixed deployments.
 *
 * @param {string} path - Endpoint suffix such as '/status'.
 * @returns {string}
 */
function buildApiPath(path) {
  if (basePath === '.') {
    return `api${path}`;
  }
  return `${basePath}/api${path}`;
}

/**
 * Extract a readable API error message from common backend payload shapes.
 *
 * @param {any} data
 * @param {number} status
 * @returns {string}
 */
function getApiErrorMessage(data, status) {
  if (data && typeof data === 'object') {
    if (typeof data.error === 'string' && data.error.trim()) {
      return data.error;
    }
    if (data.error && typeof data.error === 'object') {
      if (typeof data.error.message === 'string' && data.error.message.trim()) {
        return data.error.message;
      }
      if (typeof data.error.error === 'string' && data.error.error.trim()) {
        return data.error.error;
      }
    }
  }
  return `${status}`;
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
  const title = createElement('h2', 'backend-modal-title');
  title.setAttribute('data-i18n', 'modal.title');
  title.id = 'backend-modal-title';
  const message = createElement(
    'p',
    'backend-modal-message'
  );
  message.setAttribute('data-i18n', 'modal.message');
  const note = createElement(
    'p',
    'backend-modal-note'
  );
  note.setAttribute('data-i18n', 'modal.note');
  const retryButton = createElement('button', 'button button-primary');
  retryButton.setAttribute('data-i18n', 'modal.retry');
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
 * Create and attach the settings modal used to edit the repo URL.
 *
 * @returns {{overlay: HTMLElement, repoInput: HTMLInputElement, backupDirInput: HTMLInputElement, saveButton: HTMLButtonElement, cancelButton: HTMLButtonElement}}
 */
function createSettingsModal() {
  const overlay = createElement('div', 'backend-modal-overlay backend-modal-hidden');
  overlay.setAttribute('role', 'dialog');
  overlay.setAttribute('aria-modal', 'true');
  overlay.setAttribute('aria-labelledby', 'settings-modal-title');

  const modal = createElement('div', 'backend-modal settings-modal');
  const title = createElement('h2', 'backend-modal-title');
  title.id = 'settings-modal-title';
  title.setAttribute('data-i18n', 'settings.title');

  const description = createElement('p', 'backend-modal-message');
  description.setAttribute('data-i18n', 'settings.description');

  const fieldWrap = createElement('div', 'settings-field');
  const label = createElement('label', 'field-label');
  label.setAttribute('for', 'settings-repo-input');
  label.setAttribute('data-i18n', 'settings.repoLabel');
  const repoInput = createElement('input', 'settings-input');
  repoInput.id = 'settings-repo-input';
  repoInput.type = 'url';
  repoInput.placeholder = 'https://github.com/owner/repo';
  repoInput.autocomplete = 'off';
  repoInput.spellcheck = false;

  fieldWrap.appendChild(label);
  fieldWrap.appendChild(repoInput);

  const backupDirWrap = createElement('div', 'settings-field');
  const backupDirLabel = createElement('label', 'field-label');
  backupDirLabel.setAttribute('for', 'settings-backup-dir-input');
  backupDirLabel.setAttribute('data-i18n', 'settings.backupDirLabel');
  const backupDirInput = createElement('input', 'settings-input');
  backupDirInput.id = 'settings-backup-dir-input';
  backupDirInput.type = 'text';
  backupDirInput.placeholder = '~/.config/macro_updater/backups';
  backupDirInput.autocomplete = 'off';
  backupDirInput.spellcheck = false;

  backupDirWrap.appendChild(backupDirLabel);
  backupDirWrap.appendChild(backupDirInput);

  const buttonRow = createElement('div', 'button-row settings-buttons');
  const cancelButton = createElement('button', 'button button-secondary');
  cancelButton.type = 'button';
  cancelButton.setAttribute('data-i18n', 'settings.cancel');
  const saveButton = createElement('button', 'button button-primary');
  saveButton.type = 'button';
  saveButton.setAttribute('data-i18n', 'settings.save');

  buttonRow.appendChild(cancelButton);
  buttonRow.appendChild(saveButton);

  modal.appendChild(title);
  modal.appendChild(description);
  modal.appendChild(fieldWrap);
  modal.appendChild(backupDirWrap);
  modal.appendChild(buttonRow);
  overlay.appendChild(modal);
  document.body.appendChild(overlay);

  return { overlay, repoInput, backupDirInput, saveButton, cancelButton };
}

const settingsModal = createSettingsModal();

/**
 * Create and attach a non-interactive modal shown while macros are being saved.
 *
 * @returns {{overlay: HTMLElement}}
 */
function createSavingMacrosModal() {
  const overlay = createElement('div', 'backend-modal-overlay backend-modal-hidden');
  overlay.setAttribute('role', 'dialog');
  overlay.setAttribute('aria-modal', 'true');
  overlay.setAttribute('aria-labelledby', 'saving-macros-modal-title');

  const modal = createElement('div', 'backend-modal');
  const title = createElement('h2', 'backend-modal-title', 'Saving macros...');
  title.id = 'saving-macros-modal-title';
  const message = createElement('p', 'backend-modal-message', 'Applying selected changes to macros.cfg');

  modal.appendChild(title);
  modal.appendChild(message);
  overlay.appendChild(modal);
  document.body.appendChild(overlay);

  return { overlay };
}

const savingMacrosModal = createSavingMacrosModal();

/**
 * Show or hide the saving-macros modal.
 *
 * @param {boolean} visible
 */
function setSavingMacrosVisible(visible) {
  if (visible) {
    savingMacrosModal.overlay.classList.remove('backend-modal-hidden');
    return;
  }
  savingMacrosModal.overlay.classList.add('backend-modal-hidden');
}

/**
 * Create and attach a warning modal shown when restart cannot be triggered safely.
 *
 * @returns {{overlay: HTMLElement, message: HTMLElement, dismissButton: HTMLButtonElement}}
 */
function createRestartWarningModal() {
  const overlay = createElement('div', 'backend-modal-overlay backend-modal-hidden');
  overlay.setAttribute('role', 'dialog');
  overlay.setAttribute('aria-modal', 'true');
  overlay.setAttribute('aria-labelledby', 'restart-warning-modal-title');

  const modal = createElement('div', 'backend-modal');
  const title = createElement('h2', 'backend-modal-title');
  title.id = 'restart-warning-modal-title';
  title.setAttribute('data-i18n', 'restartModal.title');
  const message = createElement('p', 'backend-modal-message');
  const dismissButton = createElement('button', 'button button-primary');
  dismissButton.type = 'button';
  dismissButton.setAttribute('data-i18n', 'restartModal.dismiss');

  modal.appendChild(title);
  modal.appendChild(message);
  modal.appendChild(dismissButton);
  overlay.appendChild(modal);
  document.body.appendChild(overlay);

  return { overlay, message, dismissButton };
}

const restartWarningModal = createRestartWarningModal();

/**
 * Show or hide the restart warning modal.
 *
 * @param {boolean} visible
 * @param {string | undefined} message
 */
function setRestartWarningVisible(visible, message) {
  if (visible) {
    restartWarningModal.message.textContent = message || i18n.t('result.applyRestartManual.detail');
    restartWarningModal.overlay.classList.remove('backend-modal-hidden');
    restartWarningModal.dismissButton.focus();
    return;
  }

  restartWarningModal.overlay.classList.add('backend-modal-hidden');
}

/**
 * Reload page after apply to keep behavior consistent and clear stale scan data.
 */
function schedulePageReload() {
  window.setTimeout(() => {
    window.location.reload();
  }, CONFIG.PAGE_RELOAD_DELAY_MS);
}

/**
 * Refresh the UI after Klipper restarts without running another scan.
 */
function schedulePrinterStateRepollAndRefreshGui() {
  if (appState.printerRepollTimeoutId !== null) {
    window.clearTimeout(appState.printerRepollTimeoutId);
  }

  appState.printerRepollTimeoutId = window.setTimeout(() => {
    appState.printerRepollTimeoutId = null;
    void runUiAction(refreshRuntimeConfig, 'warning', i18n.t('result.usingBuiltinDefaults.title'));
    void runUiAction(refreshSettings, 'error', i18n.t('result.settingsLoadFailed.title'));
    void runUiAction(refreshStatus, 'error', i18n.t('result.statusRefreshFailed.title'));
    void runUiAction(refreshBackups, 'error', i18n.t('result.backupRefreshFailed.title'));
  }, CONFIG.PRINTER_STATE_REPOLL_DELAY_MS);
}

/**
 * Trigger Klipper restart after apply in a best-effort way.
 *
 * @returns {Promise<void>}
 */
async function triggerKlipperRestartBestEffort() {
  try {
    await fetchJson(buildApiPath('/klipper-restart'), { method: 'POST' });
  } catch {
    // Ignore restart errors here; the UI still follows the delayed repoll+refresh path.
  }
}

/**
 * Show or hide the settings dialog.
 *
 * @param {boolean} visible
 */
function setSettingsVisible(visible) {
  if (visible) {
    settingsModal.overlay.classList.remove('backend-modal-hidden');
    settingsModal.repoInput.focus();
    settingsModal.repoInput.select();
    return;
  }

  settingsModal.overlay.classList.add('backend-modal-hidden');
}

/**
 * Fetch settings payload from backend and sync local state.
 *
 * @returns {Promise<{makro_updates_repo: string, backup_dir: string}>}
 */
async function refreshSettings() {
  const { response, data } = await fetchJson(buildApiPath('/settings'));
  if (!response.ok) {
    throw new Error(data.error || i18n.t('result.settingsLoadFailed.default'));
  }

  const repo = typeof data.makro_updates_repo === 'string' ? data.makro_updates_repo : '';
  const backupDir = typeof data.backup_dir === 'string' ? data.backup_dir : '';
  appState.makroUpdatesRepo = repo;
  appState.backupDir = backupDir;
  return {
    makro_updates_repo: repo,
    backup_dir: backupDir,
  };
}

/**
 * Open the settings modal and preload the current repository URL.
 *
 * @returns {Promise<void>}
 */
async function openSettingsDialog() {
  return withBusyAction(async () => {
    const settings = await refreshSettings();
    settingsModal.repoInput.value = settings.makro_updates_repo;
    settingsModal.backupDirInput.value = settings.backup_dir;
    setSettingsVisible(true);
  });
}

/**
 * Persist the repo URL setting and apply it immediately.
 *
 * @returns {Promise<void>}
 */
async function saveSettingsDialog() {
  const repo = settingsModal.repoInput.value.trim();
  const backupDir = settingsModal.backupDirInput.value.trim();
  if (!repo) {
    setResult('warning', i18n.t('result.settingsValidation.title'), [i18n.t('result.settingsValidation.repoRequired')]);
    return;
  }
  if (!backupDir) {
    setResult('warning', i18n.t('result.settingsValidation.title'), [i18n.t('result.settingsValidation.backupDirRequired')]);
    return;
  }

  return withBusyAction(async () => {
    const { response, data } = await fetchJson(buildApiPath('/settings'), {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        makro_updates_repo: repo,
        backup_dir: backupDir,
      }),
    });

    if (!response.ok) {
      setResult('error', i18n.t('result.settingsSaveFailed.title'), [data.error || i18n.t('result.settingsSaveFailed.default')]);
      return;
    }

    appState.makroUpdatesRepo = data.makro_updates_repo;
    appState.backupDir = data.backup_dir;
    setSettingsVisible(false);
    setResult('success', i18n.t('result.settingsSaved.title'), [i18n.t('result.settingsSaved.detail')]);
    await refreshStatus();
  });
}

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
    backendModal.message.textContent = i18n.t('modal.message');
    return;
  }

  backendModal.message.textContent = message || i18n.t('modal.message');
  backendModal.overlay.classList.remove('backend-modal-hidden');
}

/**
 * Format byte counts into human readable units.
 *
 * @param {unknown} value
 * @returns {string}
 */
function formatBytes(value) {
  if (typeof value !== 'number' || Number.isNaN(value)) {
    return i18n.t('fmt.unknown');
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
    return i18n.t('fmt.unknown');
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
  let modifiedCount = 0;
  let newCount = 0;
  for (const [name, action] of appState.selected) {
    if (action && action !== 'skip') {
      count += 1;
      if (appState.macroSections.get(name) === 'modified') {
        modifiedCount += 1;
      } else if (appState.macroSections.get(name) === 'new') {
        newCount += 1;
      }
    }
  }
  elements.selectedCount.textContent = String(count);
  elements.changesSelectedCount.textContent = i18n.t('summary.selectedCount', { count });
  elements.modifiedSelectedCount.textContent = i18n.t('summary.selectedCount', { count: modifiedCount });
  elements.newSelectedCount.textContent = i18n.t('summary.selectedCount', { count: newCount });
}

/**
 * Render the currently active scan ID.
 *
 * @param {string | null} scanId
 */
function updateCurrentScan(scanId) {
  if (elements.currentScan) {
    elements.currentScan.textContent = scanId || i18n.t('header.chip.none');
  }
}

/**
 * Clear selected update actions and reset the selection counter.
 */
function resetSelectionState() {
  appState.selected.clear();
  appState.macroSections.clear();
  for (const container of [elements.modified, elements.additions]) {
    for (const input of container.querySelectorAll('input')) {
      if (input.type === 'checkbox') {
        input.checked = false;
      }
    }
  }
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
 * @returns {{freedi_cfg_exists: boolean, macros_cfg_exists: boolean, temp_dir: string, backup_dir: string, app_version: string, scan_cache_entries: number, scan_cache_pruned: number, printer_model: string | null, printer_model_error: string | null}}
 */
function normalizeStatusData(payload) {
  const data = payload && typeof payload === 'object' ? payload : {};
  return {
    freedi_cfg_exists: Boolean(data.freedi_cfg_exists),
    macros_cfg_exists: Boolean(data.macros_cfg_exists),
    temp_dir: typeof data.temp_dir === 'string' ? data.temp_dir : DEFAULT_STATUS.temp_dir,
    backup_dir: typeof data.backup_dir === 'string' ? data.backup_dir : DEFAULT_STATUS.backup_dir,
    app_version: typeof data.app_version === 'string' ? data.app_version : DEFAULT_STATUS.app_version,
    scan_cache_entries: Number.isInteger(data.scan_cache_entries) ? data.scan_cache_entries : DEFAULT_STATUS.scan_cache_entries,
    scan_cache_pruned: Number.isInteger(data.scan_cache_pruned) ? data.scan_cache_pruned : DEFAULT_STATUS.scan_cache_pruned,
    printer_model: typeof data.printer_model === 'string' ? data.printer_model : DEFAULT_STATUS.printer_model,
    printer_model_error: typeof data.printer_model_error === 'string'
      ? data.printer_model_error
      : DEFAULT_STATUS.printer_model_error,
  };
}

/**
 * Normalize printer status payload from the backend proxy.
 *
 * @param {unknown} payload
 * @returns {{state: string, error: string | null}}
 */
function normalizePrinterStatus(payload) {
  const data = payload && typeof payload === 'object' ? payload : {};
  return {
    state: typeof data.state === 'string' ? data.state : 'unknown',
    error: typeof data.error === 'string' ? data.error : null,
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
 * @param {{name?: string, reason?: string, path?: string, min_freedi?: string}} warning
 * @returns {HTMLElement}
 */
function createWarningNotice(warning) {
  const notice = createElement('div', 'notice notice-warning');
  const title = createElement('h3', 'notice-title', i18n.t('warning.skipped', { name: warning.name || 'Macro' }));
  let reason = warning.reason || i18n.t('warning.unknownReason');
  if (warning.reason === 'checksum_mismatch') {
    reason = i18n.t('warning.checksumMismatch');
  } else if (warning.reason === 'needs_freedi') {
    reason = i18n.t('warning.needsFreedi', { version: warning.min_freedi || '?' });
  }
  const message = warning.path ? `${reason} ${i18n.t('warning.sourcePrefix', { path: warning.path })}` : reason;

  notice.appendChild(title);
  notice.appendChild(createElement('p', '', message));
  return notice;
}

/**
 * Render the current backend/runtime status section.
 *
 * @param {{freedi_cfg_exists: boolean, macros_cfg_exists: boolean, temp_dir: string, backup_dir: string, app_version: string, printer_model: string | null, printer_model_error: string | null}} data
 */
function renderStatus(data) {
  clearElement(elements.status);

  const printerModel = data.printer_model || i18n.t('status.printerNotDetected');
  const printerState = data.printer_model_error ? 'is-warning' : (data.printer_model ? 'is-good' : 'is-warning');
  const printerDescription = data.printer_model_error || i18n.t('status.printerModelNote');

  elements.status.appendChild(createStatusTile(i18n.t('status.printerModel'), printerModel, printerState, printerDescription));
  const configBothExist = data.freedi_cfg_exists && data.macros_cfg_exists;
  const configValue = configBothExist
    ? i18n.t('status.configBothReady')
    : (!data.freedi_cfg_exists && data.macros_cfg_exists)
      ? i18n.t('status.configFreediMissing')
      : (data.freedi_cfg_exists && !data.macros_cfg_exists)
        ? i18n.t('status.configMacrosMissing')
        : i18n.t('status.configBothMissing');
  elements.status.appendChild(
    createStatusTile(
      i18n.t('status.configFiles'),
      configValue,
      configBothExist ? 'is-good' : 'is-bad',
      i18n.t('status.configFilesNote')
    )
  );
  const versionValue = data.app_version || i18n.t('fmt.unknown');
  elements.appVersion.textContent = `${i18n.t('status.appVersion')}: ${versionValue}`;
  elements.appVersion.title = i18n.t('status.appVersionNote');

  const meta = document.createElement('div');
  meta.className = 'status-tile status-meta-list';
  meta.appendChild(createMetaRow(i18n.t('status.tempCache'), data.temp_dir || i18n.t('fmt.unknown')));
  meta.appendChild(createMetaRow(i18n.t('status.backupDir'), data.backup_dir || i18n.t('fmt.unknown')));
  elements.status.appendChild(meta);
}

/**
 * Insert a printer-state tile into the status grid, before the meta row.
 *
 * @param {{state: string, error: string | null}} data
 */
function renderPrinterStatusTile(data) {
  const stateLabels = {
    ready: i18n.t('status.stateReady'),
    startup: i18n.t('status.stateStartup'),
    shutdown: i18n.t('status.stateShutdown'),
    error: i18n.t('status.stateError'),
  };
  const valueText = data.error
    ? i18n.t('status.printerStateUnreachable')
    : (stateLabels[data.state] || i18n.t('status.stateUnknown'));
  const cssClass = data.state === 'ready'
    ? 'is-good'
    : (data.state === 'startup' || data.state === 'shutdown')
      ? 'is-warning'
      : 'is-bad';
  const note = data.error || i18n.t('status.printerStateNote');
  const tile = createStatusTile(i18n.t('status.printerState'), valueText, cssClass, note);
  const metaRow = elements.status.querySelector('.status-meta-list');
  if (metaRow) {
    elements.status.insertBefore(tile, metaRow);
  } else {
    elements.status.appendChild(tile);
  }
}

/**
 * Fetch Moonraker printer state from the backend proxy and render it.
 *
 * @returns {Promise<void>}
 */
async function loadPrinterStatus() {
  try {
    const { response, data } = await fetchJson(buildApiPath('/printer-status'));
    if (response.ok) {
      renderPrinterStatusTile(normalizePrinterStatus(data));
    } else {
      renderPrinterStatusTile({ state: 'unknown', error: i18n.t('status.printerStateUnreachable') });
    }
  } catch {
    renderPrinterStatusTile({ state: 'unknown', error: i18n.t('status.printerStateUnreachable') });
  }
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
 * @param {string} [labelKey]
 * @returns {HTMLElement}
 */
function createDiffDetails(diffText, labelKey = 'diff.reviewLink') {
  const details = createElement('details', 'diff-details');
  const summary = createElement('summary', '', i18n.t(labelKey));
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
    viewer.appendChild(createElement('div', 'diff-line diff-line-empty', i18n.t('diff.noLines')));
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
    return i18n.t('macro.modifiedDesc');
  }
  return i18n.t('macro.newDesc');
}

/**
 * Build the selection checkbox and wire it to shared selection state.
 *
 * A macro the user changed starts unticked and, left that way, is not sent at all: it stays
 * as it is and is offered again. Unticking an official change skips that version.
 *
 * @param {string} type
 * @param {{name: string, local_modified?: boolean}} macro
 * @returns {HTMLInputElement}
 */
function createMacroCheckbox(type, macro) {
  const checkbox = createElement('input', 'macro-checkbox');
  checkbox.type = 'checkbox';
  checkbox.checked = !macro.local_modified;
  checkbox.addEventListener('change', () => {
    if (checkbox.checked) {
      appState.selected.set(macro.name, type);
    } else if (macro.local_modified) {
      appState.selected.delete(macro.name);
    } else {
      appState.selected.set(macro.name, 'skip');
    }
    updateSelectionCount();
  });
  return checkbox;
}

/**
 * Build the option that hides this version of a macro the user changed.
 *
 * @param {string} macroName
 * @param {HTMLInputElement} replaceCheckbox
 * @param {HTMLInputElement | null} mergeCheckbox
 * @returns {HTMLElement}
 */
function createKeepMineOption(macroName, replaceCheckbox, mergeCheckbox) {
  const option = createElement('label', 'macro-title macro-keep');
  const keep = createElement('input', 'macro-checkbox');
  keep.type = 'checkbox';
  keep.checked = false;
  keep.addEventListener('change', () => {
    if (keep.checked) {
      replaceCheckbox.checked = false;
      if (mergeCheckbox) {
        mergeCheckbox.checked = false;
      }
      appState.selected.set(macroName, 'skip');
    } else {
      appState.selected.delete(macroName);
    }
    updateSelectionCount();
  });
  replaceCheckbox.addEventListener('change', () => {
    if (replaceCheckbox.checked) {
      keep.checked = false;
      if (mergeCheckbox) {
        mergeCheckbox.checked = false;
      }
    }
  });
  if (mergeCheckbox) {
    mergeCheckbox.addEventListener('change', () => {
      if (mergeCheckbox.checked) {
        replaceCheckbox.checked = false;
        keep.checked = false;
        appState.selected.set(macroName, 'merge');
      } else {
        appState.selected.delete(macroName);
      }
      updateSelectionCount();
    });
  }
  option.appendChild(keep);
  option.appendChild(createElement('span', '', i18n.t('macro.keepMine')));
  return option;
}

/**
 * Build the left side of a macro row including checkbox and summary text.
 *
 * @param {string} type
 * @param {{name: string, local_modified?: boolean}} macro
 * @param {HTMLInputElement} checkbox
 * @returns {HTMLElement}
 */
function createMacroTitle(type, macro, checkbox) {
  const title = createElement('label', 'macro-title');
  const titleText = createElement('div');
  const name = createElement('strong', 'macro-name', macro.name);
  const summary = createElement('p', 'macro-summary', describeMacroChange(type));
  const officialHintKey = type === 'add' ? 'macro.addHint' : 'macro.selectionHint';
  const hintKey = macro.local_modified ? 'macro.ownEditHint' : officialHintKey;
  const hint = createElement('p', 'macro-summary', i18n.t(hintKey));

  titleText.appendChild(name);
  titleText.appendChild(summary);
  if (macro.local_modified) {
    titleText.appendChild(createElement('span', 'macro-badge macro-badge-local', i18n.t('macro.localModifiedBadge')));
  }
  titleText.appendChild(hint);
  title.appendChild(checkbox);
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
  meta.appendChild(createElement('span', 'meta-label', i18n.t('macro.version')));
  meta.appendChild(createElement('span', 'meta-value', macro.version || i18n.t('fmt.unknown')));

  if (!macro.path) {
    return;
  }

  meta.appendChild(createElement('span', 'meta-label', i18n.t('macro.source')));
  meta.appendChild(createElement('span', 'meta-value', macro.path));
}

/**
 * Build the header block for a macro card.
 *
 * @param {string} type
 * @param {{name: string, version?: string, path?: string, local_modified?: boolean}} macro
 * @param {HTMLInputElement} checkbox
 * @returns {HTMLElement}
 */
function createMacroHeader(type, macro, checkbox) {
  const head = createElement('div', 'macro-header');
  const meta = createElement('div', 'macro-meta');

  head.appendChild(createMacroTitle(type, macro, checkbox));
  appendMacroMeta(meta, macro);
  head.appendChild(meta);
  return head;
}

/**
 * Build one macro card, including diff details when present.
 *
 * @param {string} type
 * @param {{name: string, version?: string, path?: string, diff?: string, local_modified?: boolean, merge_preview?: string, merge_diff?: string}} macro
 * @returns {HTMLElement}
 */
function rowForMacro(type, macro) {
  const row = createElement('div', 'macro-row');
  const checkbox = createMacroCheckbox(type, macro);
  const head = createMacroHeader(type, macro, checkbox);
  row.appendChild(head);
  if (macro.local_modified) {
    const merge = macro.merge_preview ? createElement('input', 'macro-checkbox') : null;
    if (merge) {
      merge.type = 'checkbox';
      merge.checked = false;
    }
    row.appendChild(createKeepMineOption(macro.name, checkbox, merge));
    if (merge) {
      const option = createElement('label', 'macro-title macro-keep');
      option.appendChild(merge);
      option.appendChild(createElement('span', '', i18n.t('macro.mergeOption')));
      row.appendChild(option);
      row.appendChild(createElement('p', 'macro-summary', i18n.t('macro.mergeHint')));
      const preview = createElement('details', 'diff-details');
      preview.open = true;
      preview.appendChild(createElement('summary', '', i18n.t('macro.mergePreview')));
      preview.appendChild(createElement('pre', 'merge-preview', macro.merge_preview));
      row.appendChild(preview);
      const mergeDiff = createDiffDetails(macro.merge_diff || '', 'macro.mergeDiff');
      mergeDiff.setAttribute('open', '');
      row.appendChild(mergeDiff);
    }
  }

  // Always expose review details for updates, including version-only updates
  // where the textual macro body is unchanged.
  if (type === 'update') {
    row.appendChild(createDiffDetails(macro.diff || ''));
  } else if (macro.diff) {
    row.appendChild(createDiffDetails(macro.diff));
  }

  // The user's own edit is only replaced when the user ticks it.
  if (macro.local_modified) {
    appState.selected.delete(macro.name);
  } else {
    appState.selected.set(macro.name, type);
  }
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
    setResult('warning', i18n.t('result.scanInvalidated.title'), [message]);
  }
}

/**
 * Clear a completed scan and its visible results.
 */
function clearScanResults() {
  invalidateScan();
  renderWarnings([]);
  setCounts(0, 0, 0);
  renderMacroList(elements.modified, [], 'update', i18n.t('scan.initialEmpty.title'), i18n.t('scan.initialEmpty.modifiedMessage'));
  renderMacroList(elements.additions, [], 'add', i18n.t('scan.initialEmpty.title'), i18n.t('scan.initialEmpty.newMessage'));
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
    i18n.t('scan.errorEmpty.modifiedTitle'),
    i18n.t('scan.errorEmpty.message')
  );
  renderMacroList(
    elements.additions,
    [],
    'add',
    i18n.t('scan.errorEmpty.newTitle'),
    i18n.t('scan.errorEmpty.message')
  );
  setResult('error', i18n.t('result.scanFailed.title'), [message || i18n.t('result.scanFailed.default')]);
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
  resetSelectionState();
  for (const macro of scanData.modified) {
    appState.macroSections.set(macro.name, 'modified');
  }
  for (const macro of scanData.additions) {
    appState.macroSections.set(macro.name, 'new');
  }
  setActiveScan(scanData.scanId);
  setCounts(scanData.modified.length, scanData.additions.length, scanData.warnings.length);
  renderWarnings(scanData.warnings);
  renderMacroList(
    elements.modified,
    scanData.modified,
    'update',
    i18n.t('scan.noModified.title'),
    i18n.t('scan.noModified.message')
  );
  renderMacroList(
    elements.additions,
    scanData.additions,
    'add',
    i18n.t('scan.noNew.title'),
    i18n.t('scan.noNew.message')
  );
  updateSelectionCount();

  if (!scanData.modified.length && !scanData.additions.length && !scanData.warnings.length) {
    setResult('success', i18n.t('result.scanComplete.title'), [i18n.t('result.scanComplete.noDiff')]);
    return;
  }

  setResult('success', i18n.t('result.scanComplete.title'), [
    i18n.t('result.scanComplete.diffSummary', { modifiedCount: scanData.modified.length, newCount: scanData.additions.length }),
    scanData.warnings.length
      ? i18n.t('result.scanComplete.warningsPending', { warningCount: scanData.warnings.length })
      : i18n.t('result.scanComplete.allReady'),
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
    option.textContent = i18n.t('backups.noBackupsOption');
    elements.backupSelect.appendChild(option);
    elements.backupSelect.disabled = true;
    clearElement(elements.backupMeta);
    elements.backupMeta.appendChild(
      createEmptyState(
        i18n.t('backups.noBackupsTitle'),
        i18n.t('backups.noBackupsMessage')
      )
    );
    return;
  }

  elements.backupSelect.disabled = false;
  for (const backup of backups) {
    const option = document.createElement('option');
    option.value = backup.name;
    option.textContent = i18n.t('backups.optionFormat', { timestamp: formatTimestamp(backup.modified), name: backup.name });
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
  const errors = [];
  let sawOnlyNotFound = true;

  for (const candidate of getApiBaseCandidates()) {
    const configPath = candidate === '.' ? 'api/config' : `${candidate}/api/config`;
    try {
      const { response, data } = await fetchJson(configPath);
      if (!response.ok) {
        const errorMessage = getApiErrorMessage(data, response.status);
        errors.push(`${configPath}: ${errorMessage}`);
        if (!/not found/i.test(errorMessage)) {
          sawOnlyNotFound = false;
        }
        continue;
      }

      basePath = candidate;
      appState.cleanupDefaults = normalizeCleanupDefaults(data.cleanup_defaults);
      return;
    } catch (err) {
      const errorMessage = String(err);
      errors.push(`${configPath}: ${errorMessage}`);
      if (!/not found/i.test(errorMessage)) {
        sawOnlyNotFound = false;
      }
    }
  }

  // Older backend versions may not expose /api/config. Keep built-in defaults
  // without blocking the UI in that compatibility case.
  if (errors.length > 0 && sawOnlyNotFound) {
    return;
  }

  throw new Error(errors.join(' | ') || i18n.t('result.configError.default'));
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
    const err = new Error(i18n.t('result.backendUnavailableFetch.message'));
    err.name = 'BackendUnavailableError';
    throw err;
  }

  setBackendBlocked(false);

  const ct = response.headers.get('content-type') || '';
  if (!ct.includes('application/json')) {
    if ([502, 503, 504].includes(response.status)) {
      const err = new Error(i18n.t('result.backendGateway.message'));
      err.name = 'BackendUnavailableError';
      throw err;
    }
    throw new Error(i18n.t('result.backendBadResponse', { status: response.status }));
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
      setResult('error', i18n.t('result.backendUnreachable.title'), [message]);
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
  setResult('warning', i18n.t('result.retrying.title'), [i18n.t('result.retrying.detail')]);
  await runUiAction(async () => {
    await refreshRuntimeConfig();
    await refreshStatus();
    await refreshBackups();
    setResult('success', i18n.t('result.backendRestored.title'), [i18n.t('result.backendRestored.detail')]);
  }, 'error', i18n.t('result.backendUnreachable.title'));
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
      setResult('error', i18n.t('result.statusRefreshFailed.title'), [data.error || i18n.t('result.statusRefreshFailed.default')]);
      return;
    }
    renderStatus(normalizeStatusData(data));
    await loadPrinterStatus();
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
      setResult('error', i18n.t('result.backupRefreshFailed.title'), [data.error || i18n.t('result.backupRefreshFailed.default')]);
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
    elements.backupMeta.appendChild(createEmptyState(i18n.t('backups.chooseTitle'), i18n.t('backups.chooseMessage')));
    return;
  }

  const card = document.createElement('div');
  card.className = 'backup-meta-card';

  card.appendChild(createBackupMetaRow(i18n.t('backups.created'), formatTimestamp(backup.modified)));
  card.appendChild(createBackupMetaRow(i18n.t('backups.size'), formatBytes(backup.size)));
  elements.backupMeta.appendChild(card);
}

/**
 * Trigger a backend scan and render macro differences.
 *
 * @returns {Promise<void>}
 */
async function scan() {
  return withBusyAction(async () => {
    setResult('warning', i18n.t('result.scanStarted.title'), [i18n.t('result.scanStarted.detail')]);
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
 * Reset local macro state and run a full scan that ignores previous state.
 *
 * @returns {Promise<void>}
 */
async function resetStateAndFullScan() {
  if (!window.confirm(i18n.t('result.resetFull.confirm'))) {
    return;
  }

  return withBusyAction(async () => {
    setResult('warning', i18n.t('result.scanStarted.title'), [i18n.t('result.resetFull.started')]);
    resetSelectionState();

    const { response, data } = await fetchJson(buildApiPath('/scan/reset-state'), { method: 'POST' });

    if (!response.ok) {
      resetScanResults(data.error || i18n.t('result.resetFull.failedDefault'));
      return;
    }

    renderScanResults(normalizeScanData(data));
    setResult('success', i18n.t('result.resetFull.title'), [i18n.t('result.resetFull.detail')]);
  });
}

/**
 * Trigger a one-time automatic scan when the UI is first opened.
 *
 * @returns {Promise<void>}
 */
async function autoScanOnFirstOpen() {
  if (appState.hasAutoScannedOnLoad) {
    return;
  }

  appState.hasAutoScannedOnLoad = true;
  await scan();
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
      setResult('warning', i18n.t('result.applyNoScan.title'), [i18n.t('result.applyNoScan.detail')]);
      return;
    }

    const updates = getSelectedUpdates();

    if (!updates.length) {
      setResult('warning', i18n.t('result.applyNothingSelected.title'), [i18n.t('result.applyNothingSelected.detail')]);
      return;
    }

    setSavingMacrosVisible(true);
    try {
      const { response, data } = await fetchJson(buildApiPath('/apply'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ scan_id: appState.currentScanId, updates }),
      });

      if (!response.ok) {
        setResult('error', i18n.t('result.applyFailed.title'), [data.error || i18n.t('result.applyFailed.default')]);
        return;
      }

      clearScanResults();
      const details = [i18n.t('result.applySuccess.macros', { count: data.applied || 0 })];
      if (data.skipped) {
        details.push(i18n.t('result.applySuccess.skipped', { count: data.skipped }));
      }
      if (data.backup) {
        details.push(i18n.t('result.applySuccess.backup', { path: data.backup }));
      }

      const appliedCount = data.applied || 0;
      if (!appliedCount) {
        setResult('success', i18n.t('result.applySuccess.title'), details);
        await refreshBackups();
        await refreshStatus();
        return;
      }

      await triggerKlipperRestartBestEffort();
      setResult('success', i18n.t('result.applySuccess.title'), details);
      schedulePrinterStateRepollAndRefreshGui();
    } finally {
      setSavingMacrosVisible(false);
    }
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
      setResult('error', i18n.t('result.cacheCleanupFailed.title'), [data.error || i18n.t('result.cacheCleanupFailed.default')]);
      return;
    }

    setResult('success', i18n.t('result.cacheCleanupSuccess.title'), [
      i18n.t('result.cacheCleanupSuccess.files', { files: data.removed_files || 0, dirs: data.removed_dirs || 0 }),
      i18n.t('result.cacheCleanupSuccess.bytes', { freed: formatBytes(data.freed_bytes || 0), remaining: formatBytes(data.remaining_bytes || 0) }),
      i18n.t('result.cacheCleanupSuccess.scans', { removed: data.scan_removed || 0, remainingScans: data.scan_remaining || 0 }),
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
    setResult('warning', i18n.t('result.restoreNoBackup.title'), [i18n.t('result.restoreNoBackup.detail')]);
    return;
  }

  if (!window.confirm(i18n.t('result.restoreConfirm', { name: backupName }))) {
    return;
  }

  return withBusyAction(async () => {
    const { response, data } = await fetchJson(buildApiPath('/backups/restore'), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ backup_name: backupName }),
    });

    if (!response.ok) {
      setResult('error', i18n.t('result.restoreFailed.title'), [data.error || i18n.t('result.restoreFailed.default')]);
      return;
    }

    setResult('success', i18n.t('result.restoreSuccess.title'), [
      i18n.t('result.restoreSuccess.restored', { name: data.restored }),
      data.safety_backup
        ? i18n.t('result.restoreSuccess.safety', { path: data.safety_backup })
        : i18n.t('result.restoreSuccess.noSafety'),
    ]);
    invalidateScan();
    await refreshBackups();
    await refreshStatus();
  });
}

elements.refreshStatus.addEventListener('click', () => runUiAction(refreshStatus, 'error', i18n.t('result.statusRefreshFailed.title')));
elements.scan.addEventListener('click', () => runUiAction(scan, 'error', i18n.t('result.scanFailed.title')));
elements.resetStateFullScan.addEventListener('click', () => runUiAction(resetStateAndFullScan, 'error', i18n.t('result.resetFull.title')));
elements.apply.addEventListener('click', () => runUiAction(apply, 'error', i18n.t('result.applyFailed.title')));
elements.backupSelect.addEventListener('change', () => {
  renderBackupMeta(elements.backupSelect.value);
});
elements.cleanupCache.addEventListener('click', () => runUiAction(cleanupCache, 'error', i18n.t('result.cacheCleanupFailed.title')));
elements.openSettings.addEventListener('click', () => runUiAction(openSettingsDialog, 'error', i18n.t('result.settingsLoadFailed.title')));
elements.refreshBackups.addEventListener('click', () => runUiAction(refreshBackups, 'error', i18n.t('result.backupRefreshFailed.title')));
elements.restoreBackup.addEventListener('click', () => runUiAction(restoreBackup, 'error', i18n.t('result.restoreFailed.title')));
backendModal.retryButton.addEventListener('click', () => {
  void retryBackendConnection();
});
settingsModal.cancelButton.addEventListener('click', () => {
  setSettingsVisible(false);
});
settingsModal.saveButton.addEventListener('click', () => {
  void runUiAction(saveSettingsDialog, 'error', i18n.t('result.settingsSaveFailed.title'));
});
settingsModal.overlay.addEventListener('click', (event) => {
  if (event.target === settingsModal.overlay) {
    setSettingsVisible(false);
  }
});
restartWarningModal.dismissButton.addEventListener('click', () => {
  setRestartWarningVisible(false);
  if (appState.pendingReloadAfterRestartWarning) {
    appState.pendingReloadAfterRestartWarning = false;
    schedulePageReload();
  }
});
restartWarningModal.overlay.addEventListener('click', (event) => {
  if (event.target !== restartWarningModal.overlay) {
    return;
  }
  setRestartWarningVisible(false);
  if (appState.pendingReloadAfterRestartWarning) {
    appState.pendingReloadAfterRestartWarning = false;
    schedulePageReload();
  }
});
document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape') {
    if (!restartWarningModal.overlay.classList.contains('backend-modal-hidden')) {
      setRestartWarningVisible(false);
      if (appState.pendingReloadAfterRestartWarning) {
        appState.pendingReloadAfterRestartWarning = false;
        schedulePageReload();
      }
      return;
    }
    setSettingsVisible(false);
  }
});

(async () => {
  await window.i18n.init();

  renderStatus({
    ...DEFAULT_STATUS,
    temp_dir: i18n.t('status.loading'),
    backup_dir: i18n.t('status.loading'),
  });
  renderMacroList(elements.modified, [], 'update', i18n.t('scan.initialEmpty.title'), i18n.t('scan.initialEmpty.modifiedMessage'));
  renderMacroList(elements.additions, [], 'add', i18n.t('scan.initialEmpty.title'), i18n.t('scan.initialEmpty.newMessage'));
  renderBackupMeta('');
  setCounts(0, 0, 0);
  updateCurrentScan(null);
  updateSelectionCount();

  runUiAction(refreshRuntimeConfig, 'warning', i18n.t('result.usingBuiltinDefaults.title'));
  runUiAction(refreshSettings, 'error', i18n.t('result.settingsLoadFailed.title'));
  runUiAction(refreshStatus, 'error', i18n.t('result.statusRefreshFailed.title'));
  runUiAction(refreshBackups, 'error', i18n.t('result.backupRefreshFailed.title'));
  runUiAction(autoScanOnFirstOpen, 'error', i18n.t('result.scanFailed.title'));
})();
