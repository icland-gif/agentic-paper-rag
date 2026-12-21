// 全局通用脚本
(function(){
  function normalizeNoticeType(type = 'info') {
    const raw = String(type || '').toLowerCase();
    if (raw === 'error') return 'danger';
    if (raw === 'ok') return 'success';
    return raw;
  }
  function getNoticeMeta(type = 'info') {
    const normalized = normalizeNoticeType(type);
    const metaMap = {
      info: { color: '#0d6efd', icon: 'fa-circle-info' },
      success: { color: '#198754', icon: 'fa-circle-check' },
      warning: { color: '#ffc107', icon: 'fa-triangle-exclamation' },
      danger: { color: '#dc3545', icon: 'fa-circle-xmark' },
      light: { color: '#ffffff', icon: 'fa-bell' }
    };
    return metaMap[normalized] || metaMap.info;
  }
  function normalizeMessage(message, fallback = '操作失败，请稍后重试') {
    if (typeof message === 'string' && message.trim()) return message.trim();
    if (message && typeof message === 'object') {
      const keyList = ['message', 'msg', 'detail', 'error', 'reason'];
      for (const key of keyList) {
        const val = message[key];
        if (typeof val === 'string' && val.trim()) return val.trim();
      }
    }
    return fallback;
  }
  function showError(message, fallback = '操作失败，请稍后重试') {
    showToast(normalizeMessage(message, fallback), 'danger');
  }
  function showToast(message, type = 'info') {
    const normalized = normalizeNoticeType(type);
    const meta = getNoticeMeta(normalized);
    const color = meta.color;
    const textColor = normalized === 'warning' ? '#6b4f00' : (normalized === 'light' ? '#1d1d1f' : '#fff');
    const icon = meta.icon;
    const bg = normalized === 'light' ? 'rgba(255,255,255,0.92)' : (normalized === 'warning' ? 'rgba(255, 244, 214, 0.96)' : (color + 'E6'));
    const toast = document.createElement('div');
    toast.setAttribute('role', 'status');
    toast.setAttribute('aria-live', 'polite');
    toast.innerHTML = `<i class="fas ${icon}" style="font-size:14px;"></i><span>${normalizeMessage(message, '操作完成')}</span>`;
    // Apple-style toast
    toast.style.cssText = `
        position: fixed; 
        left: 50%; 
        top: 24px; 
        transform: translateX(-50%); 
        background: ${bg}; 
        color: ${textColor}; 
        padding: 10px 18px; 
        border-radius: 20px; 
        box-shadow: 0 4px 12px rgba(0,0,0,0.15); 
        z-index: 9999; 
        font-size: 0.95rem; 
        font-weight: 500;
        display: inline-flex;
        align-items: center;
        gap: 8px;
        max-width: min(90vw, 560px);
        white-space: pre-wrap;
        word-break: break-word;
        backdrop-filter: blur(20px);
        -webkit-backdrop-filter: blur(20px);
        transition: all 0.3s cubic-bezier(0.25, 0.8, 0.25, 1);
        border: 1px solid ${normalized === 'warning' ? 'rgba(255,193,7,0.45)' : 'rgba(255,255,255,0.2)'};
        opacity: 0;
    `;
    document.body.appendChild(toast);
    
    // Animation in
    requestAnimationFrame(() => {
        toast.style.transform = 'translateX(-50%) translateY(0)';
        toast.style.opacity = '1';
    });

    setTimeout(() => {
      toast.style.opacity = '0';
      toast.style.transform = 'translateX(-50%) translateY(-8px)';
      setTimeout(() => toast.remove(), 220);
    }, 2200);
  }
  function ensureDialogHost() {
    let host = document.getElementById('appDialogHost');
    if (host) return host;
    host = document.createElement('div');
    host.id = 'appDialogHost';
    host.style.cssText = 'position:fixed;inset:0;display:none;align-items:center;justify-content:center;background:rgba(15,23,42,0.55);backdrop-filter:blur(4px);-webkit-backdrop-filter:blur(4px);z-index:20000;padding:16px;';
    host.innerHTML = `
      <div id="appDialogCard" style="width:100%;max-width:420px;background:var(--bg-primary,#fff);border:1px solid var(--border-color,#e5e7eb);border-radius:14px;box-shadow:var(--shadow-sm,0 10px 24px rgba(15,23,42,.18));color:var(--text-primary,#111827);overflow:hidden;">
        <div style="padding:14px 16px;border-bottom:1px solid var(--border-color,#e5e7eb);font-size:16px;font-weight:700;" id="appDialogTitle">提示</div>
        <div style="padding:16px;line-height:1.7;white-space:pre-wrap;word-break:break-word;color:var(--text-primary,#111827);" id="appDialogMessage"></div>
        <div style="padding:12px 16px;border-top:1px solid var(--border-color,#e5e7eb);display:flex;justify-content:flex-end;gap:8px;">
          <button type="button" id="appDialogCancel" class="btn btn-outline-secondary btn-sm" style="display:none;">取消</button>
          <button type="button" id="appDialogOk" class="btn btn-primary btn-sm">确定</button>
        </div>
      </div>
    `;
    document.body.appendChild(host);
    return host;
  }
  function openDialog(options = {}) {
    const host = ensureDialogHost();
    const titleEl = document.getElementById('appDialogTitle');
    const msgEl = document.getElementById('appDialogMessage');
    const okBtn = document.getElementById('appDialogOk');
    const cancelBtn = document.getElementById('appDialogCancel');
    const title = options.title || '提示';
    const message = options.message || '';
    const okText = options.okText || '确定';
    const cancelText = options.cancelText || '取消';
    const mode = options.mode || 'alert';
    titleEl.textContent = title;
    msgEl.textContent = message;
    okBtn.textContent = okText;
    cancelBtn.textContent = cancelText;
    cancelBtn.style.display = mode === 'confirm' ? 'inline-flex' : 'none';
    host.style.display = 'flex';
    return new Promise(resolve => {
      const cleanup = (result) => {
        okBtn.removeEventListener('click', onOk);
        cancelBtn.removeEventListener('click', onCancel);
        host.removeEventListener('click', onBackdrop);
        document.removeEventListener('keydown', onEsc);
        host.style.display = 'none';
        resolve(result);
      };
      const onOk = () => cleanup(mode === 'confirm' ? true : undefined);
      const onCancel = () => cleanup(false);
      const onBackdrop = (e) => {
        if (e.target === host) cleanup(false);
      };
      const onEsc = (e) => {
        if (e.key === 'Escape') cleanup(false);
      };
      okBtn.addEventListener('click', onOk);
      cancelBtn.addEventListener('click', onCancel);
      host.addEventListener('click', onBackdrop);
      document.addEventListener('keydown', onEsc);
      okBtn.focus();
    });
  }
  function showAlert(message, title = '提示', okText = '确定') {
    return openDialog({ mode: 'alert', title, message, okText });
  }
  function showConfirm(message, title = '请确认', okText = '确定', cancelText = '取消') {
    return openDialog({ mode: 'confirm', title, message, okText, cancelText });
  }
  function generateFallback(key){
    const arr=[`${key}基础`,`${key}应用`,`${key}技术`,`${key}算法`,`${key}模型`,`${key}系统`,`${key}平台`,`${key}工具`,`${key}框架`,`${key}发展趋势`];
    return arr.join(', ');
  }
  async function postForm(url, formEl){
    const formData=new FormData(formEl);
    const resp=await fetch(url,{method:'POST',body:formData});
    const text=await resp.text();
    const key=formEl?.key?.value?.trim?.()||'';
    if(!resp.ok||/<[^>]+>/.test(text)){ showToast('后端异常，已使用本地降级生成','warning'); return generateFallback(key); }
    return text;
  }
  const CACHE_PREFIX = 'app_cache_v1:';
  const CACHE_DEBUG_KEY = 'app_cache_debug';
  const memoryCacheStore = new Map();
  const cacheRuntimeStats = {
    freshHits: 0,
    staleHits: 0,
    misses: 0,
    networkFetches: 0,
    inflightJoined: 0,
    writes: 0,
    invalidations: 0
  };
  function isCacheDebugEnabled() {
    try {
      const raw = String(window.localStorage?.getItem(CACHE_DEBUG_KEY) || '').trim().toLowerCase();
      if (['1', 'true', 'on', 'yes'].includes(raw)) return true;
    } catch (_) {}
    try {
      const searchVal = String(new URLSearchParams(window.location.search).get('cacheDebug') || '').trim().toLowerCase();
      return ['1', 'true', 'on', 'yes'].includes(searchVal);
    } catch (_) {
      return false;
    }
  }
  function setCacheDebugEnabled(enabled) {
    try {
      if (!window.localStorage) return;
      if (enabled) {
        window.localStorage.setItem(CACHE_DEBUG_KEY, '1');
      } else {
        window.localStorage.removeItem(CACHE_DEBUG_KEY);
      }
    } catch (_) {}
  }
  function cacheDebug(eventName, payload = {}) {
    if (!isCacheDebugEnabled()) return;
    try {
      console.info('[AppCache]', eventName, payload);
    } catch (_) {}
  }
  function getCacheStats() {
    return {
      ...cacheRuntimeStats,
      memoryItems: memoryCacheStore.size,
      debugEnabled: isCacheDebugEnabled()
    };
  }
  function normalizeCacheUrl(url) {
    try {
      const u = new URL(url, window.location.origin);
      const params = Array.from(u.searchParams.entries()).sort((a, b) => {
        if (a[0] === b[0]) return String(a[1]).localeCompare(String(b[1]));
        return String(a[0]).localeCompare(String(b[0]));
      });
      u.search = '';
      params.forEach(([k, v]) => u.searchParams.append(k, v));
      return `${u.pathname}${u.search}`;
    } catch (_) {
      return String(url || '');
    }
  }
  function buildCacheKey(url) {
    return `${CACHE_PREFIX}${normalizeCacheUrl(url)}`;
  }
  function getStorageList() {
    const list = [];
    try { if (window.sessionStorage) list.push(window.sessionStorage); } catch (_) {}
    try { if (window.localStorage) list.push(window.localStorage); } catch (_) {}
    return list;
  }
  function readCacheRecord(url) {
    const now = Date.now();
    const key = buildCacheKey(url);
    const memoryRecord = memoryCacheStore.get(key);
    if (memoryRecord && (memoryRecord.staleAt || 0) > now) {
      return {
        fresh: (memoryRecord.expireAt || 0) > now,
        stale: (memoryRecord.staleAt || 0) > now,
        data: memoryRecord.data
      };
    }
    if (memoryRecord) memoryCacheStore.delete(key);
    for (const storage of getStorageList()) {
      try {
        const raw = storage.getItem(key);
        if (!raw) continue;
        const record = JSON.parse(raw);
        if (!record || typeof record !== 'object') continue;
        if ((record.staleAt || 0) <= now) {
          storage.removeItem(key);
          continue;
        }
        memoryCacheStore.set(key, record);
        return {
          fresh: (record.expireAt || 0) > now,
          stale: (record.staleAt || 0) > now,
          data: record.data
        };
      } catch (_) {}
    }
    return null;
  }
  function writeCache(url, data, ttlMs, staleTtlMs) {
    const ttl = Math.max(1000, Number(ttlMs) || 0);
    const staleTtl = Math.max(ttl, Number(staleTtlMs) || ttl * 3);
    const key = buildCacheKey(url);
    const record = {
      expireAt: Date.now() + ttl,
      staleAt: Date.now() + staleTtl,
      data
    };
    memoryCacheStore.set(key, record);
    cacheRuntimeStats.writes += 1;
    cacheDebug('write', { url: normalizeCacheUrl(url), ttlMs: ttl, staleTtlMs: staleTtl });
    try {
      getStorageList().forEach(storage => {
        try { storage.setItem(key, JSON.stringify(record)); } catch (_) {}
      });
    } catch (_) {}
  }
  function invalidateCache(prefix = '') {
    const cachePrefix = prefix ? buildCacheKey(prefix) : CACHE_PREFIX;
    cacheRuntimeStats.invalidations += 1;
    cacheDebug('invalidate', { prefix: prefix || '*' });
    const removeByPrefix = (storage) => {
      const keys = [];
      for (let i = 0; i < storage.length; i += 1) {
        const key = storage.key(i);
        if (key && key.startsWith(cachePrefix)) keys.push(key);
      }
      keys.forEach(k => storage.removeItem(k));
    };
    Array.from(memoryCacheStore.keys()).forEach(k => {
      if (k.startsWith(cachePrefix)) memoryCacheStore.delete(k);
    });
    getStorageList().forEach(storage => {
      try {
        removeByPrefix(storage);
      } catch (_) {}
    });
    inflightCacheFetch.forEach((_, key) => {
      if (key.startsWith(cachePrefix)) {
        inflightCacheFetch.delete(key);
      }
    });
  }
  async function fetchJSON(url, options = {}) {
    const resp = await fetch(url, options);
    const data = await resp.json();
    return { resp, data };
  }
  const inflightCacheFetch = new Map();
  async function fetchJSONCached(url, ttlMs = 20000, options = {}) {
    const method = String(options.method || 'GET').toUpperCase();
    if (method !== 'GET') return fetchJSON(url, options);
    const normalizedUrl = options.cacheKey || url;
    const cacheKey = buildCacheKey(normalizedUrl);
    const forceRefresh = Boolean(options.forceRefresh);
    const allowStale = options.allowStale !== false;
    const staleTtlMs = Math.max(Number(ttlMs) || 0, Number(options.staleTtlMs) || (Number(ttlMs) || 0) * 3);
    if (!forceRefresh) {
      const cached = readCacheRecord(normalizedUrl);
      if (cached?.fresh) {
        cacheRuntimeStats.freshHits += 1;
        cacheDebug('hit_fresh', { url: normalizeCacheUrl(normalizedUrl) });
        return { resp: null, data: cached.data, cached: true, stale: false };
      }
      if (cached?.stale && allowStale) {
        cacheRuntimeStats.staleHits += 1;
        cacheDebug('hit_stale', { url: normalizeCacheUrl(normalizedUrl) });
        if (!inflightCacheFetch.has(cacheKey)) {
          const refreshTask = (async () => {
            cacheRuntimeStats.networkFetches += 1;
            const { resp, data } = await fetchJSON(url, options);
            cacheDebug('refresh', {
              url: normalizeCacheUrl(normalizedUrl),
              status: resp?.status || 0,
              serverCache: resp?.headers?.get?.('X-Server-Cache') || ''
            });
            if (resp && resp.ok) writeCache(normalizedUrl, data, ttlMs, staleTtlMs);
            return { resp, data, cached: false, stale: false };
          })();
          inflightCacheFetch.set(cacheKey, refreshTask);
          refreshTask.finally(() => inflightCacheFetch.delete(cacheKey));
        }
        return { resp: null, data: cached.data, cached: true, stale: true };
      }
    }
    cacheRuntimeStats.misses += 1;
    if (inflightCacheFetch.has(cacheKey)) {
      cacheRuntimeStats.inflightJoined += 1;
      cacheDebug('join_inflight', { url: normalizeCacheUrl(normalizedUrl) });
      return inflightCacheFetch.get(cacheKey);
    }
    const task = (async () => {
      cacheRuntimeStats.networkFetches += 1;
      const { resp, data } = await fetchJSON(url, options);
      cacheDebug('network', {
        url: normalizeCacheUrl(normalizedUrl),
        status: resp?.status || 0,
        serverCache: resp?.headers?.get?.('X-Server-Cache') || ''
      });
      if (resp && resp.ok) writeCache(normalizedUrl, data, ttlMs, staleTtlMs);
      return { resp, data, cached: false, stale: false };
    })();
    inflightCacheFetch.set(cacheKey, task);
    try {
      return await task;
    } finally {
      inflightCacheFetch.delete(cacheKey);
    }
  }
  const pagePrefetchMap = {
    '/index': [
      { url: '/api/knowledge-base/list', ttl: 30000 },
      { url: '/api/chat/list', ttl: 20000 },
      { url: '/api/statistics/overview', ttl: 20000 }
    ],
    '/knowledge-base': [
      { url: '/api/knowledge-base/list', ttl: 30000 },
      { url: '/api/knowledge-base/crawled-files', ttl: 180000 }
    ],
    '/file-manage': [
      { url: '/api/files/list', ttl: 20000 },
      { url: '/api/knowledge-base/list', ttl: 30000 }
    ],
    '/chat': [
      { url: '/api/chat/list', ttl: 20000 },
      { url: '/api/knowledge-base/list', ttl: 30000 }
    ],
    '/statistics': [
      { url: '/api/statistics/overview', ttl: 20000 }
    ],
    '/crawl': [
      { url: '/crawl/default-output-dir', ttl: 120000 },
      { url: '/keywords-manage/sessions?page=1&page_size=1000', ttl: 120000 }
    ],
    '/crawl-v2': [
      { url: '/crawl/default-output-dir', ttl: 120000 },
      { url: '/keywords-manage/sessions?page=1&page_size=1000', ttl: 120000 }
    ],
    '/settings': [
      { url: '/api/knowledge-base/list', ttl: 30000 }
    ]
  };
  function warmPageData(pathname) {
    const list = pagePrefetchMap[pathname] || [];
    list.forEach(item => {
      fetchJSONCached(item.url, item.ttl).catch(() => {});
    });
  }
  function initNavPrefetch() {
    const links = document.querySelectorAll('.sidebar-link[href]');
    links.forEach(link => {
      const href = link.getAttribute('href');
      if (!href || !pagePrefetchMap[href]) return;
      const warm = () => warmPageData(href);
      link.addEventListener('mouseenter', warm, { passive: true });
      link.addEventListener('focus', warm, { passive: true });
      link.addEventListener('touchstart', warm, { passive: true });
    });
  }
  // 自动保存/恢复输入框内容
  const AUTO_SAVE_SELECTOR = 'input:not([type="password"]):not([type="hidden"]):not(#comboExpression), textarea, select';
  function getAutoSaveKey(input, path) {
    if (!input || (!input.id && !input.name)) return '';
    return `autosave_${path}_${input.id || input.name}`;
  }
  function restoreAutoSaveInput(input, path) {
    const key = getAutoSaveKey(input, path);
    if (!key) return;
    try {
      const saved = sessionStorage.getItem(key);
      if (saved === null) return;
      if (input.type === 'checkbox' || input.type === 'radio') {
        input.checked = (saved === 'true');
      } else {
        input.value = saved;
      }
    } catch (e) {
      console.error('AutoSave restore error:', e);
    }
  }
  function saveAutoSaveInput(input, path) {
    const key = getAutoSaveKey(input, path);
    if (!key) return;
    try {
      const val = (input.type === 'checkbox' || input.type === 'radio') ? input.checked : input.value;
      sessionStorage.setItem(key, val);
    } catch (e) {
      console.error('AutoSave save error:', e);
    }
  }
  function initAutoSave() {
    const path = window.location.pathname;
    const inputs = document.querySelectorAll(AUTO_SAVE_SELECTOR);
    inputs.forEach(input => restoreAutoSaveInput(input, path));
    const handler = (event) => {
      const target = event.target;
      if (!target || typeof target.matches !== 'function' || !target.matches(AUTO_SAVE_SELECTOR)) return;
      saveAutoSaveInput(target, path);
    };
    document.addEventListener('input', handler, { passive: true });
    document.addEventListener('change', handler, { passive: true });
  }

  function initLazyMedia() {
    const fold = window.innerHeight * 1.2;
    document.querySelectorAll('img').forEach(img => {
      if (!img.getAttribute('loading')) {
        const top = img.getBoundingClientRect().top;
        img.setAttribute('loading', top <= fold ? 'eager' : 'lazy');
      }
      if (!img.getAttribute('decoding')) {
        img.setAttribute('decoding', 'async');
      }
    });
    document.querySelectorAll('iframe').forEach(frame => {
      if (!frame.getAttribute('loading')) {
        frame.setAttribute('loading', 'lazy');
      }
    });
  }

  function isEditableTarget(target) {
    if (!target) return false;
    const tag = String(target.tagName || '').toLowerCase();
    if (tag === 'textarea') return true;
    if (tag === 'input') {
      const type = String(target.type || '').toLowerCase();
      return !['checkbox', 'radio', 'button', 'submit', 'reset', 'file'].includes(type);
    }
    return Boolean(target.isContentEditable);
  }

  function setFormSubmittingState(form, submitting) {
    if (!form) return;
    const submitters = Array.from(form.querySelectorAll('[type="submit"], button:not([type]), .btn[type="submit"]'));
    submitters.forEach(btn => {
      if (!(btn instanceof HTMLElement)) return;
      if (submitting) {
        if (!btn.dataset.originalText) btn.dataset.originalText = btn.textContent || '';
        btn.disabled = true;
        btn.classList.add('is-loading');
        btn.textContent = btn.dataset.loadingText || '提交中...';
      } else {
        btn.disabled = false;
        btn.classList.remove('is-loading');
        if (btn.dataset.originalText) btn.textContent = btn.dataset.originalText;
      }
    });
  }

  function bindPasswordConfirmValidation(form) {
    if (!form) return;
    const password = form.querySelector('input[type="password"][name="password"], input[type="password"]#password, input[type="password"]#newPassword');
    const confirm = form.querySelector('input[type="password"][name="confirm_password"], input[type="password"]#confirmPassword, input[type="password"]#confirm_password');
    if (!password || !confirm) return;
    const sync = () => {
      if (!confirm.value) {
        confirm.setCustomValidity('');
        return;
      }
      if (password.value !== confirm.value) {
        confirm.setCustomValidity('两次输入的密码不一致');
      } else {
        confirm.setCustomValidity('');
      }
    };
    password.addEventListener('input', sync, { passive: true });
    confirm.addEventListener('input', sync, { passive: true });
  }

  function initEnhancedForms() {
    const forms = document.querySelectorAll('form');
    forms.forEach(form => {
      if (form.dataset.enhanced === 'off') return;
      bindPasswordConfirmValidation(form);
      form.addEventListener('input', (event) => {
        const target = event.target;
        if (!target || typeof target.setCustomValidity !== 'function') return;
        target.setCustomValidity('');
      });
      form.addEventListener('submit', (event) => {
        if (!form.checkValidity()) {
          event.preventDefault();
          form.classList.add('was-validated');
          const invalidField = form.querySelector(':invalid');
          invalidField?.focus();
          showToast(invalidField?.validationMessage || '请先完善表单内容', 'warning');
          return;
        }
        setFormSubmittingState(form, true);
        setTimeout(() => setFormSubmittingState(form, false), 10000);
      });
    });
  }

  function initKeyboardShortcuts() {
    document.addEventListener('keydown', (event) => {
      const key = String(event.key || '').toLowerCase();
      const ctrlOrMeta = event.ctrlKey || event.metaKey;
      if (ctrlOrMeta && key === 'k') {
        event.preventDefault();
        const input = document.querySelector('#kbSearchInput, #chatSearchInput, input[type="search"], input[placeholder*="搜索"]');
        if (input && typeof input.focus === 'function') {
          input.focus();
          if (typeof input.select === 'function') input.select();
          showToast('已聚焦搜索框', 'info');
        }
        return;
      }
      if (ctrlOrMeta && key === 'enter') {
        const active = document.activeElement;
        const form = active?.closest?.('form');
        if (!form) return;
        event.preventDefault();
        if (typeof form.requestSubmit === 'function') {
          form.requestSubmit();
        } else {
          form.submit();
        }
        return;
      }
      if (event.altKey && !ctrlOrMeta && /^[1-9]$/.test(key) && !isEditableTarget(event.target)) {
        const links = Array.from(document.querySelectorAll('.sidebar .sidebar-link[href]'));
        const index = Number(key) - 1;
        if (links[index]) {
          event.preventDefault();
          window.location.href = links[index].getAttribute('href');
        }
        return;
      }
      if (event.shiftKey && key === '?' && !isEditableTarget(event.target)) {
        event.preventDefault();
        showAlert('快捷键\nCtrl/Cmd + K：聚焦搜索\nCtrl/Cmd + Enter：提交当前表单\nAlt + 1~9：快速切换侧边栏菜单', '键盘快捷键');
      }
    });
  }

  function initLogoutFlow() {
    const logoutLinks = document.querySelectorAll('a.js-logout-link[href]');
    if (!logoutLinks.length) return;
    const clearUiCache = () => {
      try {
        const localKeys = [];
        for (let i = 0; i < localStorage.length; i += 1) {
          const key = String(localStorage.key(i) || '');
          if (key.startsWith('movable_avatar_') || key.startsWith('ragcrawler_') || key.startsWith('app:recent:')) {
            localKeys.push(key);
          }
        }
        localKeys.forEach((key) => localStorage.removeItem(key));
      } catch (error) {}
      try {
        const sessionKeys = [];
        for (let i = 0; i < sessionStorage.length; i += 1) {
          const key = String(sessionStorage.key(i) || '');
          if (key.startsWith('autosave_') || key.startsWith('autosave_content_') || key.startsWith('combo_draft_')) {
            sessionKeys.push(key);
          }
        }
        sessionKeys.forEach((key) => sessionStorage.removeItem(key));
      } catch (error) {}
    };
    logoutLinks.forEach((link) => {
      link.addEventListener('click', (event) => {
        event.preventDefault();
        clearUiCache();
        const href = link.getAttribute('href') || '/logout';
        const separator = href.includes('?') ? '&' : '?';
        window.location.replace(`${href}${separator}t=${Date.now()}`);
      });
    });
  }

  const RECENT_ACCESS_KEY_MAP = {
    kb: 'app:recent:kb',
    chat: 'app:recent:chat'
  };

  function escapeInlineText(value) {
    return String(value || '')
      .replaceAll('&', '&amp;')
      .replaceAll('<', '&lt;')
      .replaceAll('>', '&gt;')
      .replaceAll('"', '&quot;')
      .replaceAll("'", '&#39;');
  }

  function getPathLabel(pathname) {
    const map = {
      '/index': '首页',
      '/gen': '关键词生成',
      '/crawl': '论文抓取',
      '/crawl-v2': '论文抓取',
      '/chat': '智能对话',
      '/knowledge-base': '知识库',
      '/file-manage': '文件管理',
      '/statistics': '统计分析',
      '/settings': '系统设置',
      '/keywords-manage': '关键词管理',
      '/profile': '个人资料'
    };
    if (map[pathname]) return map[pathname];
    for (const [prefix, label] of Object.entries(map)) {
      if (pathname.startsWith(`${prefix}/`)) return label;
    }
    return '当前位置';
  }

  function initBreadcrumb() {
    const container = document.getElementById('appBreadcrumb');
    if (!container) return;
    const path = window.location.pathname;
    const currentLabel = getPathLabel(path);
    const parts = [];
    if (path === '/index') {
      parts.push('<span class="current">首页</span>');
    } else {
      parts.push('<a href="/index">首页</a>');
      parts.push('<span class="sep">/</span>');
      parts.push(`<span class="current">${escapeInlineText(currentLabel)}</span>`);
    }
    container.innerHTML = parts.join('');
  }

  function readRecentAccess(type) {
    const storageKey = RECENT_ACCESS_KEY_MAP[type];
    if (!storageKey) return [];
    try {
      const raw = localStorage.getItem(storageKey);
      if (!raw) return [];
      const parsed = JSON.parse(raw);
      if (!Array.isArray(parsed)) return [];
      return parsed.filter(item => item && item.id && item.title && item.href);
    } catch (error) {
      return [];
    }
  }

  function saveRecentAccess(type, item) {
    const storageKey = RECENT_ACCESS_KEY_MAP[type];
    if (!storageKey || !item || !item.id) return;
    const normalized = {
      id: String(item.id),
      title: String(item.title || ''),
      href: String(item.href || '#'),
      ts: Date.now()
    };
    if (!normalized.title) return;
    const current = readRecentAccess(type).filter(entry => String(entry.id) !== normalized.id);
    const next = [normalized, ...current].slice(0, 6);
    try {
      localStorage.setItem(storageKey, JSON.stringify(next));
    } catch (error) {}
  }

  function renderQuickAccessList(container, list, emptyText) {
    if (!container) return;
    if (!Array.isArray(list) || list.length === 0) {
      container.innerHTML = `<a class="sidebar-quick-item disabled" href="javascript:void(0)">${escapeInlineText(emptyText)}</a>`;
      return;
    }
    container.innerHTML = list.slice(0, 4).map(item => {
      const href = escapeInlineText(item.href || '#');
      const title = escapeInlineText(item.title || '');
      return `<a class="sidebar-quick-item" href="${href}" title="${title}">${title}</a>`;
    }).join('');
  }

  async function initSidebarQuickAccess() {
    const kbContainer = document.getElementById('recentKbList');
    const chatContainer = document.getElementById('recentChatList');
    if (!kbContainer || !chatContainer) return;
    let kbList = readRecentAccess('kb');
    let chatList = readRecentAccess('chat');
    renderQuickAccessList(kbContainer, kbList, '暂无记录');
    renderQuickAccessList(chatContainer, chatList, '暂无记录');
    try {
      if (kbList.length === 0) {
        const { data: kbResult } = await fetchJSONCached('/api/knowledge-base/list', 30000);
        if (kbResult?.status === 'success' && Array.isArray(kbResult.data)) {
          kbList = kbResult.data.slice(0, 4).map(item => ({
            id: String(item.id || ''),
            title: String(item.name || item.title || '未命名知识库'),
            href: `/knowledge-base?kb_id=${encodeURIComponent(item.id || '')}`,
            ts: Date.now()
          })).filter(item => item.id);
          kbList.forEach(item => saveRecentAccess('kb', item));
        }
      }
      if (chatList.length === 0) {
        const { data: chatResult } = await fetchJSONCached('/api/chat/list', 20000);
        if (chatResult?.status === 'success' && Array.isArray(chatResult.data)) {
          chatList = chatResult.data.slice(0, 4).map(item => ({
            id: String(item.id || ''),
            title: String(item.name || item.title || '未命名对话'),
            href: `/chat?chat_id=${encodeURIComponent(item.id || '')}`,
            ts: Date.now()
          })).filter(item => item.id);
          chatList.forEach(item => saveRecentAccess('chat', item));
        }
      }
    } catch (error) {}
    renderQuickAccessList(kbContainer, kbList, '暂无记录');
    renderQuickAccessList(chatContainer, chatList, '暂无记录');
  }

  function initPageVisualState() {
    const markReady = () => {
      document.body.classList.add('page-ready');
    };
    window.requestAnimationFrame(() => {
      window.requestAnimationFrame(markReady);
    });
    window.addEventListener('pageshow', markReady, { passive: true });
  }

  // 自动保存/恢复指定容器的内容
  function initAutoSaveContent() {
      const path = window.location.pathname;
      const elements = document.querySelectorAll('[data-autosave-content]');
      
      elements.forEach(el => {
          const suffix = el.getAttribute('data-autosave-content');
          if (!suffix) return;
          const key = `autosave_content_${path}_${suffix}`;
          
          // 恢复
          try {
              const saved = sessionStorage.getItem(key);
              if (saved) {
                  const data = JSON.parse(saved);
                  if (data.html) el.innerHTML = data.html;
                  if (data.display) el.style.display = data.display;
              }
          } catch(e) { console.error('AutoSaveContent restore error:', e); }
          
          // 监听变化
          const observer = new MutationObserver(() => {
              try {
                sessionStorage.setItem(key, JSON.stringify({
                    html: el.innerHTML,
                    display: el.style.display
                }));
              } catch(e) {}
          });
          observer.observe(el, { childList: true, subtree: true, attributes: true, attributeFilter: ['style'] });
      });
  }

  function initMovableAvatarIcon() {
    const fab = document.querySelector('.user-fab');
    const avatar = document.querySelector('.movable-avatar-icon');
    if (!fab || !avatar) return;
    const triggerBtn = fab.querySelector('.user-fab-btn');
    const positionKey = 'movable_avatar_fab_position_v1';
    const clampPosition = (left, top) => {
      const minGap = 8;
      const maxLeft = Math.max(minGap, window.innerWidth - fab.offsetWidth - minGap);
      const maxTop = Math.max(minGap, window.innerHeight - fab.offsetHeight - minGap);
      return {
        left: Math.min(maxLeft, Math.max(minGap, left)),
        top: Math.min(maxTop, Math.max(minGap, top)),
      };
    };
    const applyPosition = (left, top) => {
      const bounded = clampPosition(left, top);
      fab.style.left = `${bounded.left}px`;
      fab.style.top = `${bounded.top}px`;
    };
    const savePosition = (left, top) => {
      try {
        localStorage.setItem(positionKey, JSON.stringify({ left, top }));
      } catch (error) {}
    };
    const restorePosition = () => {
      try {
        const raw = localStorage.getItem(positionKey);
        if (!raw) return false;
        const parsed = JSON.parse(raw);
        if (!parsed || !Number.isFinite(parsed.left) || !Number.isFinite(parsed.top)) return false;
        applyPosition(parsed.left, parsed.top);
        return true;
      } catch (error) {
        return false;
      }
    };
    let dragActive = false;
    let pointerDown = false;
    let moved = false;
    let startX = 0;
    let startY = 0;
    let startLeft = 0;
    let startTop = 0;
    const hasRestored = restorePosition();
    if (!hasRestored) {
      const rect = fab.getBoundingClientRect();
      applyPosition(rect.left, rect.top);
    }
    fab.style.right = 'auto';
    fab.style.cursor = 'grab';
    fab.style.touchAction = 'none';
    avatar.setAttribute('draggable', 'false');
    avatar.style.userSelect = 'none';
    avatar.addEventListener('dragstart', (event) => {
      event.preventDefault();
    });
    const onPointerMove = (event) => {
      if (!pointerDown) return;
      const deltaX = event.clientX - startX;
      const deltaY = event.clientY - startY;
      if (!dragActive) {
        if (Math.abs(deltaX) <= 6 && Math.abs(deltaY) <= 6) return;
        dragActive = true;
        moved = true;
        fab.style.cursor = 'grabbing';
      }
      const bounded = clampPosition(startLeft + deltaX, startTop + deltaY);
      fab.style.left = `${bounded.left}px`;
      fab.style.top = `${bounded.top}px`;
    };
    const stopDrag = () => {
      if (!pointerDown) return;
      pointerDown = false;
      const wasDragging = dragActive;
      dragActive = false;
      fab.style.cursor = 'grab';
      if (wasDragging) {
        savePosition(fab.offsetLeft, fab.offsetTop);
      }
      document.removeEventListener('pointermove', onPointerMove);
      document.removeEventListener('pointerup', stopDrag);
      document.removeEventListener('pointercancel', stopDrag);
    };
    const dragTarget = triggerBtn || fab;
    dragTarget.addEventListener('pointerdown', (event) => {
      if (event.pointerType === 'mouse' && event.button !== 0) return;
      if (event.target && event.target.closest && event.target.closest('.dropdown-menu')) return;
      pointerDown = true;
      dragActive = false;
      moved = false;
      startX = event.clientX;
      startY = event.clientY;
      startLeft = fab.offsetLeft;
      startTop = fab.offsetTop;
      document.addEventListener('pointermove', onPointerMove);
      document.addEventListener('pointerup', stopDrag);
      document.addEventListener('pointercancel', stopDrag);
    });
    fab.addEventListener('click', (event) => {
      if (moved) {
        event.preventDefault();
        event.stopPropagation();
      }
    }, true);
    window.addEventListener('resize', () => {
      applyPosition(fab.offsetLeft, fab.offsetTop);
      savePosition(fab.offsetLeft, fab.offsetTop);
    });
  }

  document.addEventListener('DOMContentLoaded', function(){
    initPageVisualState();
    initBreadcrumb();
    initLazyMedia();
    initAutoSave();
    initAutoSaveContent();
    initEnhancedForms();
    initKeyboardShortcuts();
    initLogoutFlow();
    initMovableAvatarIcon();
    initNavPrefetch();
    setTimeout(() => warmPageData(window.location.pathname), 60);
    const v2Form=document.getElementById('keywordExtractionForm');
    if(v2Form){
      v2Form.addEventListener('submit', function(e){
        e.preventDefault();
        const domain=v2Form.querySelector('[name="key"]').value.trim();
        const countEl=document.getElementById('keywordCount');
        const n=parseInt(countEl?.value||'10',10);
        if(!domain){ showToast('请输入研究领域或主题','warning'); return; }
        const resultsContainer=document.getElementById('resultsContainer');
        const keywordList=document.getElementById('keywordList');
        keywordList.innerHTML='';
        const fallback=generateFallback(domain).split(', ').slice(0, n);
        fallback.forEach(keyword=>{
          const keywordElement=document.createElement('div');
          keywordElement.className='keyword-item';
          keywordElement.innerHTML=`<i class="fas fa-tag"></i><span class="keyword-text">${keyword}</span>`;
          keywordList.appendChild(keywordElement);
        });
        resultsContainer.style.display='block';
        showToast('关键词提取完成','success');
      });
    }
  });
  window.AppUtils={showToast,showError,showAlert,showConfirm,postForm,fetchJSON,fetchJSONCached,invalidateCache,getCacheStats,setCacheDebugEnabled,saveRecentAccess,readRecentAccess,escapeHtml,formatDateTime};
  
  // 自定义组合按钮组件
  class ComboButton {
    constructor(element, options = {}) {
      this.element = element;
      this.options = {
        defaultExpanded: false,
        closeOnClick: true,
        closeOnBlur: true,
        ...options
      };
      
      this.mainButton = this.element.querySelector('.combo-button-main');
      this.dropdown = this.element.querySelector('.combo-button-dropdown');
      this.items = this.element.querySelectorAll('.combo-button-item');
      this.isExpanded = false;
      
      this.init();
    }
    
    init() {
      // 绑定事件
      this.mainButton.addEventListener('click', this.toggle.bind(this));
      
      // 子按钮点击事件
      this.items.forEach(item => {
        item.addEventListener('click', (e) => {
          const action = item.getAttribute('data-action');
          const event = new CustomEvent('itemClick', {
            detail: {
              action,
              item,
              text: item.textContent.trim()
            }
          });
          this.element.dispatchEvent(event);
          
          if (this.options.closeOnClick) {
            this.close();
          }
        });
      });
      
      // 点击外部关闭
      if (this.options.closeOnBlur) {
        document.addEventListener('click', this.handleOutsideClick.bind(this));
      }
      
      // 初始化状态
      if (this.options.defaultExpanded) {
        this.open();
      }
    }
    
    toggle() {
      if (this.isExpanded) {
        this.close();
      } else {
        this.open();
      }
    }
    
    open() {
      if (this.element.classList.contains('disabled')) return;
      
      this.mainButton.classList.add('expanded');
      this.dropdown.classList.add('open');
      this.isExpanded = true;
      
      const event = new CustomEvent('expandedChange', {
        detail: { expanded: true }
      });
      this.element.dispatchEvent(event);
    }
    
    close() {
      this.mainButton.classList.remove('expanded');
      this.dropdown.classList.remove('open');
      this.isExpanded = false;
      
      const event = new CustomEvent('expandedChange', {
        detail: { expanded: false }
      });
      this.element.dispatchEvent(event);
    }
    
    handleOutsideClick(event) {
      if (!this.element.contains(event.target)) {
        this.close();
      }
    }
    
    // 添加子按钮
    addItem(text, action, icon = '') {
      const item = document.createElement('button');
      item.className = 'combo-button-item';
      item.setAttribute('data-action', action);
      
      let content = '';
      if (icon) {
        content += `<i class="combo-button-icon ${icon}"></i>`;
      }
      content += `<span>${text}</span>`;
      item.innerHTML = content;
      
      // 添加点击事件
      item.addEventListener('click', (e) => {
        const event = new CustomEvent('itemClick', {
          detail: {
            action,
            item,
            text: text
          }
        });
        this.element.dispatchEvent(event);
        
        if (this.options.closeOnClick) {
          this.close();
        }
      });
      
      this.dropdown.appendChild(item);
      this.items = this.element.querySelectorAll('.combo-button-item');
      return item;
    }
    
    // 移除子按钮
    removeItem(index) {
      if (this.items[index]) {
        this.dropdown.removeChild(this.items[index]);
        this.items = this.element.querySelectorAll('.combo-button-item');
        return true;
      }
      return false;
    }
    
    // 清空子按钮
    clearItems() {
      this.dropdown.innerHTML = '';
      this.items = [];
    }
    
    // 设置禁用状态
    setDisabled(disabled) {
      if (disabled) {
        this.element.classList.add('disabled');
        this.close();
      } else {
        this.element.classList.remove('disabled');
      }
    }
    
    // 设置主按钮文本
    setText(text) {
      const textElement = this.mainButton.querySelector('.combo-button-text');
      if (textElement) {
        textElement.textContent = text;
      }
    }
    
    // 设置主按钮图标
    setIcon(iconClass) {
      const iconElement = this.mainButton.querySelector('.combo-button-icon');
      if (iconElement) {
        // 移除所有现有的图标类
        const oldClasses = Array.from(iconElement.classList).filter(cls => cls !== 'combo-button-icon');
        oldClasses.forEach(cls => iconElement.classList.remove(cls));
        // 添加新的图标类
        iconElement.classList.add(...iconClass.split(' '));
      }
    }
    
    // 获取当前状态
    getState() {
      return {
        isExpanded: this.isExpanded,
        isDisabled: this.element.classList.contains('disabled'),
        itemCount: this.items.length
      };
    }
  }
  
  // 初始化所有组合按钮组件
  function initComboButtons() {
    document.querySelectorAll('.combo-button').forEach(element => {
      const comboButton = new ComboButton(element);
      element._comboButtonInstance = comboButton;
    });
  }
  
  // 注册为全局工具
  window.ComboButton = ComboButton;
  window.initComboButtons = initComboButtons;
  
  // 页面加载完成后初始化组件
  document.addEventListener('DOMContentLoaded', function() {
    initComboButtons();
    
    // 其他初始化代码...
  });
})();
