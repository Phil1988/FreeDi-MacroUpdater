/* Copyright (C) 2026 Jürgen Herrmann
 * SPDX-License-Identifier: GPL-2.0-only
 */

/*
 * Lightweight i18n module for the FreeDi Macro Updater UI.
 *
 * Usage:
 *   await window.i18n.init();           // call once at app startup
 *   i18n.t('some.nested.key', {vars});  // translate a key
 *   i18n.setLanguage('de');             // switch language (reloads page)
 *
 * Language selection order: localStorage → navigator.language prefix → 'en'.
 * All locale JSON files live under /locales/{lang}.json (relative to the app).
 */
(function () {
  'use strict';

  const STORAGE_KEY = 'freedi_lang';
  const SUPPORTED = ['en', 'de', 'fr', 'es', 'it', 'pt', 'ru'];
  const FALLBACK = 'en';

  let _locale = {};    // strings for the active language
  let _fallback = {};  // English strings used when a key is missing in _locale
  let _lang = FALLBACK;

  // ---------------------------------------------------------------------------
  // Internal helpers
  // ---------------------------------------------------------------------------

  /**
   * Mirror the basePath logic from app.js without creating a dependency on it.
   *
   * @returns {string}
   */
  function _basePath() {
    const prefix = '/freedi-macros';
    const path = (window.location.pathname || '').replace(/\/+$/, '');
    return (path === prefix || path.startsWith(prefix + '/')) ? prefix : '';
  }

  /**
   * Resolve a dot-separated key path inside a locale object.
   *
   * @param {object} obj
   * @param {string} key
   * @returns {string | undefined}
   */
  function _get(obj, key) {
    const parts = key.split('.');
    let cur = obj;
    for (const part of parts) {
      if (cur == null || typeof cur !== 'object') {
        return undefined;
      }
      cur = cur[part];
    }
    return typeof cur === 'string' ? cur : undefined;
  }

  /**
   * Fetch and parse a locale JSON file.
   *
   * @param {string} lang
   * @returns {Promise<object>}
   */
  async function _loadLocale(lang) {
    const url = `${_basePath()}/locales/${lang}.json`;
    const response = await fetch(url);
    if (!response.ok) {
      throw new Error(`i18n: failed to load locale "${lang}" (HTTP ${response.status})`);
    }
    return response.json();
  }

  /**
   * Detect the preferred language from storage, then browser, then fallback.
   *
   * @returns {string}
   */
  function _detectLang() {
    const stored = localStorage.getItem(STORAGE_KEY);
    if (stored && SUPPORTED.includes(stored)) {
      return stored;
    }
    const browser = (navigator.language || '').split('-')[0].toLowerCase();
    if (SUPPORTED.includes(browser)) {
      return browser;
    }
    return FALLBACK;
  }

  // ---------------------------------------------------------------------------
  // Public API
  // ---------------------------------------------------------------------------

  /**
   * Translate a dot-path key, substituting {varName} placeholders.
   * Falls back to English when the key is missing from the active locale.
   * Logs a warning and returns the raw key when not found in either locale.
   *
   * @param {string} key
   * @param {Record<string, string | number>} [vars]
   * @returns {string}
   */
  function t(key, vars) {
    let str = _get(_locale, key);
    if (str === undefined) {
      str = _get(_fallback, key);
    }
    if (str === undefined) {
      console.warn(`[i18n] Missing translation key: "${key}"`);
      return key;
    }
    if (vars) {
      for (const [k, v] of Object.entries(vars)) {
        str = str.replaceAll(`{${k}}`, String(v));
      }
    }
    return str;
  }

  /**
   * Translate all DOM nodes that carry a [data-i18n] attribute.
   * The optional [data-i18n-attr] attribute targets a specific HTML attribute
   * instead of textContent (e.g. data-i18n-attr="placeholder").
   */
  function translateDOM() {
    for (const el of document.querySelectorAll('[data-i18n]')) {
      const key = el.dataset.i18n;
      const attr = el.dataset.i18nAttr;
      const text = t(key);
      if (attr) {
        el.setAttribute(attr, text);
      } else {
        el.textContent = text;
      }
    }
    // Keep the <html lang> attribute in sync.
    document.documentElement.lang = _lang;
  }

  /**
   * Switch the active language, persist the choice, and reload the page so
   * every dynamic string is re-rendered in the new language.
   *
   * @param {string} lang
   */
  function setLanguage(lang) {
    if (!SUPPORTED.includes(lang)) {
      lang = FALLBACK;
    }
    localStorage.setItem(STORAGE_KEY, lang);
    window.location.reload();
  }

  /**
   * Initialise the i18n module.  Must be awaited before calling t() or
   * accessing any translated UI strings.
   *
   * @returns {Promise<void>}
   */
  async function init() {
    _lang = _detectLang();

    // Always load English as the fallback dictionary.
    _fallback = await _loadLocale(FALLBACK);

    if (_lang === FALLBACK) {
      _locale = _fallback;
    } else {
      try {
        _locale = await _loadLocale(_lang);
      } catch (err) {
        console.warn(`[i18n] Could not load locale "${_lang}", falling back to English.`, err);
        _locale = _fallback;
        _lang = FALLBACK;
      }
    }

    translateDOM();

    // Set the correct option in the language select if it is already in the DOM.
    const select = document.getElementById('lang-select');
    if (select) {
      select.value = _lang;
    }
  }

  // Wire the language select element.
  document.addEventListener('change', (event) => {
    if (event.target && event.target.id === 'lang-select') {
      setLanguage(event.target.value);
    }
  });

  window.i18n = {
    init,
    t,
    setLanguage,
    get currentLang() { return _lang; },
  };
}());
