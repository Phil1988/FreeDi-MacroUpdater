/* Copyright (C) 2026 Jürgen Herrmann
 * SPDX-License-Identifier: GPL-2.0-only
 */

const statusEl = document.getElementById('status');
const modifiedEl = document.getElementById('modified');
const newEl = document.getElementById('new');
const resultEl = document.getElementById('result');
const backupSelectEl = document.getElementById('backup-select');
const warningsEl = document.getElementById('warnings');
const backupMetaEl = document.getElementById('backup-meta');
const countModifiedEl = document.getElementById('count-modified');
const countNewEl = document.getElementById('count-new');
const countWarningsEl = document.getElementById('count-warnings');
const currentScanEl = document.getElementById('current-scan');
const selectedCountEl = document.getElementById('selected-count');

const selected = new Map();
let backupIndex = [];
let currentScanId = null;
let busyCount = 0;

function detectBasePath() {
  const knownPrefix = '/freedi-macros';
  const path = (window.location.pathname || '').replace(/\/+$/, '');
  if (path === knownPrefix || path.startsWith(`${knownPrefix}/`)) {
    return knownPrefix;
  }
  return '';
}

const basePath = detectBasePath();

function buildApiPath(path) {
  return `${basePath}/api${path}`;
}

const actionButtons = [
  document.getElementById('refresh-status'),
  document.getElementById('scan'),
  document.getElementById('apply'),
  document.getElementById('cleanup-cache'),
  document.getElementById('refresh-backups'),
  document.getElementById('restore-backup'),
];

function setBusy(isBusy) {
  for (const button of actionButtons) {
    button.disabled = isBusy;
  }
}

function beginBusy() {
  busyCount += 1;
  setBusy(true);
}

function endBusy() {
  busyCount = Math.max(0, busyCount - 1);
  setBusy(busyCount > 0);
}

function clearElement(element) {
  element.innerHTML = '';
}

function formatBool(value) {
  return value ? 'Ready' : 'Missing';
}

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

function updateSelectionCount() {
  let count = 0;
  for (const action of selected.values()) {
    if (action) {
      count += 1;
    }
  }
  selectedCountEl.textContent = String(count);
}

function updateCurrentScan(scanId) {
  currentScanEl.textContent = scanId || 'None';
}

function createEmptyState(title, message) {
  const box = document.createElement('div');
  box.className = 'empty-state';

  const heading = document.createElement('h3');
  heading.className = 'empty-title';
  heading.textContent = title;

  const body = document.createElement('p');
  body.textContent = message;

  box.appendChild(heading);
  box.appendChild(body);
  return box;
}

function createStatusTile(label, value, stateClass, description) {
  const tile = document.createElement('div');
  tile.className = 'status-tile';

  const labelEl = document.createElement('span');
  labelEl.className = 'status-label';
  labelEl.textContent = label;

  const valueEl = document.createElement('strong');
  valueEl.className = `status-value ${stateClass}`.trim();
  valueEl.textContent = value;

  tile.appendChild(labelEl);
  tile.appendChild(valueEl);

  if (description) {
    const descriptionEl = document.createElement('p');
    descriptionEl.className = 'panel-note';
    descriptionEl.textContent = description;
    tile.appendChild(descriptionEl);
  }

  return tile;
}

function createMetaRow(label, value) {
  const row = document.createElement('div');
  row.className = 'status-meta-row';

  const labelEl = document.createElement('span');
  labelEl.className = 'meta-label';
  labelEl.textContent = label;

  const valueEl = document.createElement('span');
  valueEl.className = 'status-path';
  valueEl.textContent = value;

  row.appendChild(labelEl);
  row.appendChild(valueEl);
  return row;
}

function renderStatus(data) {
  clearElement(statusEl);

  const printerModel = data.printer_model || 'Not detected';
  const printerState = data.printer_model_error ? 'is-warning' : (data.printer_model ? 'is-good' : 'is-warning');
  const printerDescription = data.printer_model_error || 'Model is read from freedi.cfg.';

  statusEl.appendChild(createStatusTile('Printer Model', printerModel, printerState, printerDescription));
  statusEl.appendChild(
    createStatusTile(
      'FreeDi Config',
      formatBool(Boolean(data.freedi_cfg_exists)),
      data.freedi_cfg_exists ? 'is-good' : 'is-bad',
      'Needed to discover the printer model.'
    )
  );
  statusEl.appendChild(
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
  statusEl.appendChild(meta);
}

function setCounts(modifiedCount, newCount, warningCount) {
  countModifiedEl.textContent = String(modifiedCount || 0);
  countNewEl.textContent = String(newCount || 0);
  countWarningsEl.textContent = String(warningCount || 0);
}

function renderWarnings(warnings) {
  clearElement(warningsEl);
  const items = Array.isArray(warnings) ? warnings : [];
  if (!items.length) {
    return;
  }

  for (const warning of items) {
    const notice = document.createElement('div');
    notice.className = 'notice notice-warning';

    const title = document.createElement('h3');
    title.className = 'notice-title';
    title.textContent = `${warning.name || 'Macro'} was skipped`;

    const body = document.createElement('p');
    const reason = warning.reason === 'checksum_mismatch'
      ? 'Downloaded content did not match the manifest checksum.'
      : (warning.reason || 'Unknown warning');
    body.textContent = warning.path ? `${reason} Source: ${warning.path}` : reason;

    notice.appendChild(title);
    notice.appendChild(body);
    warningsEl.appendChild(notice);
  }
}

function setResult(kind, title, details) {
  clearElement(resultEl);
  if (!title) {
    return;
  }

  const card = document.createElement('div');
  card.className = `result-card result-card-${kind}`;

  const heading = document.createElement('h3');
  heading.className = 'result-title';
  heading.textContent = title;
  card.appendChild(heading);

  for (const detail of details || []) {
    const line = document.createElement('p');
    line.textContent = detail;
    card.appendChild(line);
  }

  resultEl.appendChild(card);
}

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

function renderDiff(diffText) {
  const viewer = document.createElement('div');
  viewer.className = 'diff-viewer';

  const lines = parseDiffLines(diffText);
  if (!lines.length) {
    const empty = document.createElement('div');
    empty.className = 'diff-line diff-line-empty';
    empty.textContent = 'No readable diff lines were returned.';
    viewer.appendChild(empty);
    return viewer;
  }

  for (const line of lines) {
    const row = document.createElement('div');
    row.className = `diff-line diff-line-${line.type}`;

    const marker = document.createElement('span');
    marker.className = 'diff-marker';
    marker.textContent = line.marker;

    const text = document.createElement('span');
    text.className = line.type === 'hunk' ? 'diff-hunk diff-text' : 'diff-text';
    text.textContent = line.text;

    row.appendChild(marker);
    row.appendChild(text);
    viewer.appendChild(row);
  }

  return viewer;
}

function rowForMacro(type, macro) {
  const row = document.createElement('div');
  row.className = 'macro-row';

  const head = document.createElement('div');
  head.className = 'macro-header';

  const title = document.createElement('label');
  title.className = 'macro-title';

  const checkbox = document.createElement('input');
  checkbox.className = 'macro-checkbox';
  checkbox.type = 'checkbox';
  checkbox.checked = true;
  checkbox.addEventListener('change', () => {
    selected.set(macro.name, checkbox.checked ? type : null);
    updateSelectionCount();
  });

  const titleText = document.createElement('div');
  const name = document.createElement('strong');
  name.className = 'macro-name';
  name.textContent = macro.name;

  const summary = document.createElement('p');
  summary.className = 'macro-summary';
  summary.textContent = type === 'update'
    ? 'This macro exists locally and differs from the upstream version.'
    : 'This macro does not exist locally and can be added.';

  titleText.appendChild(name);
  titleText.appendChild(summary);
  title.appendChild(checkbox);
  title.appendChild(titleText);

  const meta = document.createElement('div');
  meta.className = 'macro-meta';

  const versionLabel = document.createElement('span');
  versionLabel.className = 'meta-label';
  versionLabel.textContent = 'Version';
  const versionValue = document.createElement('span');
  versionValue.className = 'meta-value';
  versionValue.textContent = macro.version || 'Unknown';

  meta.appendChild(versionLabel);
  meta.appendChild(versionValue);

  if (macro.path) {
    const pathLabel = document.createElement('span');
    pathLabel.className = 'meta-label';
    pathLabel.textContent = 'Source';
    const pathValue = document.createElement('span');
    pathValue.className = 'meta-value';
    pathValue.textContent = macro.path;
    meta.appendChild(pathLabel);
    meta.appendChild(pathValue);
  }

  head.appendChild(title);
  head.appendChild(meta);
  row.appendChild(head);

  if (macro.diff) {
    const details = document.createElement('details');
    details.className = 'diff-details';
    const summaryEl = document.createElement('summary');
    summaryEl.textContent = 'Review differences';
    details.appendChild(summaryEl);
    details.appendChild(renderDiff(macro.diff));
    row.appendChild(details);
  }

  selected.set(macro.name, type);
  updateSelectionCount();
  return row;
}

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

function invalidateScan(message) {
  currentScanId = null;
  updateCurrentScan(null);
  selected.clear();
  updateSelectionCount();
  if (message) {
    setResult('warning', 'Run a new scan before applying more changes', [message]);
  }
}

async function fetchJson(url, options) {
  const response = await fetch(url, options);
  const ct = response.headers.get('content-type') || '';
  if (!ct.includes('application/json')) {
    throw new Error(
      `Unexpected server response (HTTP ${response.status}). ` +
      `Check that the nginx proxy is configured correctly and the service is running.`
    );
  }
  const data = await response.json();
  return { response, data };
}

async function refreshStatus() {
  beginBusy();
  try {
    const { response, data } = await fetchJson(buildApiPath('/status'));
    if (!response.ok) {
      setResult('error', 'Status refresh failed', [data.error || 'The backend did not return status data.']);
      return;
    }
    renderStatus(data);
  } finally {
    endBusy();
  }
}

async function refreshBackups() {
  beginBusy();
  try {
    const { response, data } = await fetchJson(buildApiPath('/backups'));
    if (!response.ok) {
      setResult('error', 'Backup refresh failed', [data.error || 'Could not load backups.']);
      return;
    }

    backupSelectEl.innerHTML = '';
    backupIndex = Array.isArray(data.backups) ? data.backups : [];

    if (!backupIndex.length) {
      const option = document.createElement('option');
      option.value = '';
      option.textContent = 'No backups found';
      backupSelectEl.appendChild(option);
      backupSelectEl.disabled = true;
      clearElement(backupMetaEl);
      backupMetaEl.appendChild(createEmptyState('No backups available', 'A backup will appear here after the first apply or restore action.'));
      return;
    }

    backupSelectEl.disabled = false;
    for (const backup of backupIndex) {
      const option = document.createElement('option');
      option.value = backup.name;
      option.textContent = `${formatTimestamp(backup.modified)} - ${backup.name}`;
      backupSelectEl.appendChild(option);
    }
    renderBackupMeta(backupSelectEl.value);
  } finally {
    endBusy();
  }
}

function renderBackupMeta(selectedName) {
  clearElement(backupMetaEl);
  const backup = backupIndex.find((item) => item.name === selectedName);
  if (!backup) {
    backupMetaEl.appendChild(createEmptyState('Choose a backup', 'Selecting a backup shows when it was created and how large it is.'));
    return;
  }

  const card = document.createElement('div');
  card.className = 'backup-meta-card';

  const created = document.createElement('div');
  created.className = 'backup-meta-row';
  const createdLabel = document.createElement('span');
  createdLabel.className = 'meta-label';
  createdLabel.textContent = 'Created';
  const createdValue = document.createElement('span');
  createdValue.textContent = formatTimestamp(backup.modified);
  created.appendChild(createdLabel);
  created.appendChild(createdValue);

  const size = document.createElement('div');
  size.className = 'backup-meta-row';
  const sizeLabel = document.createElement('span');
  sizeLabel.className = 'meta-label';
  sizeLabel.textContent = 'Size';
  const sizeValue = document.createElement('span');
  sizeValue.textContent = formatBytes(backup.size);
  size.appendChild(sizeLabel);
  size.appendChild(sizeValue);

  card.appendChild(created);
  card.appendChild(size);
  backupMetaEl.appendChild(card);
}

async function scan() {
  beginBusy();
  try {
    setResult('warning', 'Scanning for updates', ['Comparing local macros with the upstream manifest.']);
    selected.clear();
    updateSelectionCount();

    const { response, data } = await fetchJson(buildApiPath('/scan'), { method: 'POST' });

    if (!response.ok) {
      invalidateScan();
      renderWarnings([]);
      setCounts(0, 0, 0);
      renderMacroList(modifiedEl, [], 'update', 'No modified macros to show', 'Run another scan after the error is resolved.');
      renderMacroList(newEl, [], 'add', 'No new macros to show', 'Run another scan after the error is resolved.');
      setResult('error', 'Scan failed', [data.error || 'The backend could not complete the scan.']);
      return;
    }

    currentScanId = data.scan_id;
    updateCurrentScan(currentScanId);

    const modified = Array.isArray(data.modified) ? data.modified : [];
    const additions = Array.isArray(data.new) ? data.new : [];
    const warnings = Array.isArray(data.warnings) ? data.warnings : [];

    setCounts(modified.length, additions.length, warnings.length);
    renderWarnings(warnings);
    renderMacroList(modifiedEl, modified, 'update', 'No modified macros found', 'Your existing macros already match the upstream versions that were checked.');
    renderMacroList(newEl, additions, 'add', 'No new macros found', 'There are no upstream macros to add for the detected model.');

    if (!modified.length && !additions.length && !warnings.length) {
      setResult('success', 'Scan complete', ['No differences were found for the current printer model.']);
    } else {
      setResult('success', 'Scan complete', [
        `${modified.length} modified macros and ${additions.length} new macros are ready for review.`,
        warnings.length ? `${warnings.length} warnings need attention before those macros can be updated.` : 'All returned changes are ready for selection.',
      ]);
    }
  } finally {
    endBusy();
  }
}

async function apply() {
  if (!currentScanId) {
    setResult('warning', 'No active scan', ['Run a new scan before applying changes.']);
    return;
  }
  beginBusy();
  try {
    const updates = [];
    for (const [name, action] of selected.entries()) {
      if (action) {
        updates.push({ name, action });
      }
    }

    if (!updates.length) {
      setResult('warning', 'Nothing selected', ['Choose at least one macro before applying changes.']);
      return;
    }

    const { response, data } = await fetchJson(buildApiPath('/apply'), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ scan_id: currentScanId, updates }),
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
      }, 350);
      return;
    }

    invalidateScan();
    await refreshBackups();
    await refreshStatus();
  } finally {
    endBusy();
  }
}

async function cleanupCache() {
  beginBusy();
  try {
    const { response, data } = await fetchJson(buildApiPath('/cache/cleanup'), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        ttl_days: 14,
        max_bytes: 50 * 1024 * 1024,
        scan_max_entries: 20,
        scan_ttl_minutes: 30,
      }),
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
  } finally {
    endBusy();
  }
}

async function restoreBackup() {
  const backupName = backupSelectEl.value;
  if (!backupName) {
    setResult('warning', 'No backup selected', ['Choose a backup before restoring.']);
    return;
  }

  if (!window.confirm(`Restore backup ${backupName}? Current macros.cfg will be backed up first.`)) {
    return;
  }

  beginBusy();
  try {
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
  } finally {
    endBusy();
  }
}

document.getElementById('refresh-status').addEventListener('click', refreshStatus);
document.getElementById('scan').addEventListener('click', scan);
document.getElementById('apply').addEventListener('click', apply);
backupSelectEl.addEventListener('change', () => {
  renderBackupMeta(backupSelectEl.value);
});
document.getElementById('cleanup-cache').addEventListener('click', () => {
  cleanupCache().catch((err) => {
    setResult('error', 'Cache cleanup failed', [String(err)]);
  });
});
document.getElementById('refresh-backups').addEventListener('click', () => {
  refreshBackups().catch((err) => {
    setResult('error', 'Backup refresh failed', [String(err)]);
  });
});
document.getElementById('restore-backup').addEventListener('click', () => {
  restoreBackup().catch((err) => {
    setResult('error', 'Restore failed', [String(err)]);
  });
});

renderStatus({
  freedi_cfg_exists: false,
  macros_cfg_exists: false,
  temp_dir: 'Loading...',
  backup_dir: 'Loading...',
  scan_cache_entries: 0,
  scan_cache_pruned: 0,
});
renderMacroList(modifiedEl, [], 'update', 'No scan results yet', 'Run a scan to see which existing macros differ from upstream.');
renderMacroList(newEl, [], 'add', 'No scan results yet', 'Run a scan to see which upstream macros can be added.');
renderBackupMeta('');
setCounts(0, 0, 0);
updateCurrentScan(null);
updateSelectionCount();

refreshStatus().catch((err) => {
  setResult('error', 'Status refresh failed', [String(err)]);
});
refreshBackups().catch((err) => {
  setResult('error', 'Backup refresh failed', [String(err)]);
});
