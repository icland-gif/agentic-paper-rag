const CARD_TONES = [
  { bg: '#fff6f2', border: '#f3ddd2' },
  { bg: '#f4f9ff', border: '#d8e8f8' },
  { bg: '#f6fff4', border: '#dcede2' },
  { bg: '#fffdf2', border: '#efe8c8' },
  { bg: '#f9f5ff', border: '#e4d9f7' },
  { bg: '#f2fffe', border: '#d2ecea' }
];
const ENGINE_OPTIONS = [
  { value: 'default', label: '默认引擎' },
  { value: 'engine1', label: 'MDPI Spider' },
  { value: 'engine2', label: 'IEEE Open Access' },
  { value: 'engine3', label: 'EuropePMC OA' },
  { value: 'engine4', label: 'Nature PDF' },
  { value: 'engine5', label: 'RSC PDF' }
];
const extractorGrid = document.getElementById('extractorGrid');
const taskList = document.getElementById('taskList');
const extractorModalEl = document.getElementById('extractorModal');
let extractorModal = null;
const extractorDetailModalEl = document.getElementById('extractorDetailModal');
let extractorDetailModal = null;
const extractorDetailModalContent = extractorDetailModalEl ? extractorDetailModalEl.querySelector('.modal-content') : null;
const keywordHistoryModalEl = document.getElementById('keywordHistoryModal');
let keywordHistoryModal = null;
const extractorForm = document.getElementById('extractorForm');
const extractorModalTitle = document.getElementById('extractorModalTitle');
const editingExtractorIdInput = document.getElementById('editingExtractorId');
const extractorNameInput = document.getElementById('extractorName');
const domainInput = document.getElementById('domain');
const keywordsInput = document.getElementById('keywordsInput');
const btnOpenKeywordHistory = document.getElementById('btnOpenKeywordHistory');
const downloadCountInput = document.getElementById('downloadCount');
const downloadDirInput = document.getElementById('downloadDir');
const engineOptionsWrap = document.getElementById('engineOptions');
const keywordHistoryListEl = document.getElementById('keywordHistoryList');
const extractorDetailTitle = document.getElementById('extractorDetailTitle');
const detailExtractorIdInput = document.getElementById('detailExtractorId');
const detailNameInput = document.getElementById('detailName');
const detailDomainInput = document.getElementById('detailDomainInput');
const detailDownloadCountInput = document.getElementById('detailDownloadCountInput');
const detailOutputDirInput = document.getElementById('detailOutputDirInput');
const detailEngineOptionsWrap = document.getElementById('detailEngineOptions');
const detailKeywordsInput = document.getElementById('detailKeywordsInput');
const detailUseProxyPoolInput = document.getElementById('detailUseProxyPool');
const detailEnableDataCleaningInput = document.getElementById('detailEnableDataCleaning');
const btnSaveDetailExtractor = document.getElementById('btnSaveDetailExtractor');
const taskEventSources = new Map();
const taskSseRetryTimers = new Map();
const taskMotionMeta = new Map();
const taskMetaById = new Map();
const activeTaskByExtractor = new Map();
let taskLayerCounter = 10;
let selectedDownloadBaseDir = '';
let keywordHistoryRecords = [];
let currentFormOutputDir = '';
let extractorRecords = [];
const EXTRACTOR_CACHE_KEY = 'ragcrawler_extractors_cache_v1';
const ACTIVE_TASK_CACHE_KEY = 'ragcrawler_active_tasks_v1';

function buildExtractorContextMeta(source) {
  const detailGrid = document.querySelector('#extractorDetailModal .detail-form-grid');
  return {
    source: source || 'extractor',
    page_path: window.location.pathname || '',
    page_title: document.title || '',
    page_url: window.location.href || '',
    container_tag: detailGrid?.tagName?.toLowerCase?.() || 'div',
    container_id: detailGrid?.id || '',
    container_class: detailGrid?.className || '',
    container_selector: '#extractorDetailModal .detail-form-grid',
    updated_at: new Date().toISOString()
  };
}

function buildExtractorRecord(baseRecord, fields) {
  const useProxyPool = Boolean(fields.use_proxy_pool);
  const enableDataCleaning = Boolean(fields.enable_data_cleaning);
  return {
    ...(baseRecord || {}),
    ...fields,
    extractor_schema_version: 2,
    crawl_options: {
      use_proxy_pool: useProxyPool,
      enable_data_cleaning: enableDataCleaning
    },
    ui_context: buildExtractorContextMeta(fields.id || baseRecord?.id || '')
  };
}

function getExtractorApiBases() {
  const path = window.location.pathname || '';
  const match = path.match(/^(.*?)(\/crawl(?:-v2)?)(?:\/.*)?$/);
  const prefix = match ? match[1] : '';
  const currentBase = match ? `${prefix}${match[2]}` : `${prefix}/crawl`;
  const fallbackBase = currentBase.endsWith('/crawl-v2')
    ? `${prefix}/crawl`
    : `${prefix}/crawl-v2`;
  const withApiPrefix = (base) => {
    if (!base || base === '/') return '/api';
    if (base.startsWith('/api')) return base;
    return `/api${base}`;
  };
  return [
    currentBase,
    fallbackBase,
    prefix,
    withApiPrefix(currentBase),
    withApiPrefix(fallbackBase),
    withApiPrefix(prefix)
  ].filter((item, index, arr) => item != null && arr.indexOf(item) === index);
}

async function requestExtractorApi(pathSuffix, options = {}) {
  let lastError = '请求失败';
  const attempted = [];
  for (const base of getExtractorApiBases()) {
    const requestUrl = `${base}${pathSuffix}`;
    attempted.push(requestUrl);
    try {
      const resp = await fetch(requestUrl, options);
      const text = await resp.text();
      let payload = {};
      try {
        payload = text ? JSON.parse(text) : {};
      } catch (e) {
        payload = {};
      }
      if (resp.ok && payload && payload.ok) {
        return payload;
      }
      lastError = payload.msg || payload.message || `HTTP ${resp.status}`;
    } catch (err) {
      lastError = String(err.message || err || '请求失败');
    }
  }
  throw new Error(`${lastError || '请求失败'} (${attempted.join(' | ')})`);
}

function escapeHTML(text) {
  const value = text == null ? '' : String(text);
  return value
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;');
}

function makeId() {
  return `ext_${Date.now()}_${Math.random().toString(16).slice(2, 8)}`;
}

function getExtractors() {
  return Array.isArray(extractorRecords) ? extractorRecords : [];
}

function readExtractorCache() {
  try {
    const raw = window.localStorage.getItem(EXTRACTOR_CACHE_KEY);
    const parsed = raw ? JSON.parse(raw) : [];
    return Array.isArray(parsed) ? parsed : [];
  } catch (e) {
    return [];
  }
}

function writeExtractorCache(list) {
  try {
    const safeList = Array.isArray(list) ? list : [];
    window.localStorage.setItem(EXTRACTOR_CACHE_KEY, JSON.stringify(safeList));
  } catch (e) {}
}

function readActiveTaskCache() {
  try {
    const raw = window.localStorage.getItem(ACTIVE_TASK_CACHE_KEY);
    const parsed = raw ? JSON.parse(raw) : {};
    if (!parsed || typeof parsed !== 'object') return {};
    return parsed;
  } catch (e) {
    return {};
  }
}

function writeActiveTaskCache(payload) {
  try {
    const safePayload = payload && typeof payload === 'object' ? payload : {};
    window.localStorage.setItem(ACTIVE_TASK_CACHE_KEY, JSON.stringify(safePayload));
  } catch (e) {}
}

function syncActiveTaskCache() {
  const payload = {};
  activeTaskByExtractor.forEach((taskId, extractorId) => {
    const extId = String(extractorId || '').trim();
    const tid = String(taskId || '').trim();
    if (!extId || !tid) return;
    payload[extId] = tid;
  });
  writeActiveTaskCache(payload);
}

async function loadExtractors() {
  const cached = readExtractorCache();
  if (cached.length && !getExtractors().length) {
    extractorRecords = cached;
  }
  try {
    const payload = await requestExtractorApi('/extractors', { method: 'GET' });
    if (Array.isArray(payload.data)) {
      extractorRecords = payload.data;
      writeExtractorCache(extractorRecords);
      return extractorRecords;
    }
  } catch (e) {
    if (window.AppUtils?.showToast) window.AppUtils.showToast(String(e.message || e), 'warning');
  }
  if (cached.length) {
    extractorRecords = cached;
    if (window.AppUtils?.showToast) window.AppUtils.showToast('已使用本地缓存恢复提取器列表', 'warning');
    return extractorRecords;
  }
  extractorRecords = [];
  writeExtractorCache(extractorRecords);
  return extractorRecords;
}

async function upsertExtractorToServer(payload) {
  await requestExtractorApi('/extractors/upsert', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload)
  });
}

async function deleteExtractorFromServer(extractorId) {
  await requestExtractorApi('/extractors/delete', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ id: extractorId })
  });
}

function nextDefaultExtractorName(list) {
  const reg = /^论文提取器(\d+)$/;
  let maxNo = 0;
  list.forEach(item => {
    const m = reg.exec(String(item.name || '').trim());
    if (m) {
      const n = Number(m[1]);
      if (Number.isFinite(n)) maxNo = Math.max(maxNo, n);
    }
  });
  return `论文提取器${maxNo + 1}`;
}

function renderEngineOptions(selectedValues = []) {
  const selected = new Set((selectedValues || []).map(String));
  engineOptionsWrap.innerHTML = ENGINE_OPTIONS.map(engine => {
    const active = selected.has(engine.value) ? 'active' : '';
    return `<button type="button" class="engine-option ${active}" data-engine="${engine.value}">${escapeHTML(engine.label)}</button>`;
  }).join('');
}

function getSelectedEnginesFromUI() {
  return Array.from(engineOptionsWrap.querySelectorAll('.engine-option.active')).map(btn => btn.getAttribute('data-engine'));
}

function renderEngineOptionsForDetail(selectedValues = []) {
  const selected = new Set((selectedValues || []).map(String));
  detailEngineOptionsWrap.innerHTML = ENGINE_OPTIONS.map(engine => {
    const active = selected.has(engine.value) ? 'active' : '';
    return `<button type="button" class="engine-option ${active}" data-engine="${engine.value}">${escapeHTML(engine.label)}</button>`;
  }).join('');
}

function getSelectedDetailEnginesFromUI() {
  return Array.from(detailEngineOptionsWrap.querySelectorAll('.engine-option.active')).map(btn => btn.getAttribute('data-engine'));
}

function setDownloadDirDisplay(pathValue) {
  const normalized = String(pathValue || '').trim();
  currentFormOutputDir = normalized;
  downloadDirInput.value = '';
  downloadDirInput.placeholder = normalized ? '已选择存储位置' : '默认目录';
}

function renderKeywordHistoryRecords(records) {
  if (!Array.isArray(records) || !records.length) {
    keywordHistoryListEl.innerHTML = '<div class="keyword-history-empty">暂无可用关键词记录</div>';
    return;
  }
  keywordHistoryListEl.innerHTML = records.map((item, idx) => {
    const keywords = Array.isArray(item.keywords) ? item.keywords.filter(Boolean) : [];
    const domain = String(item.domain || item.source || '未命名主题');
    const time = String(item.time || item.ts || '');
    const chips = keywords.slice(0, 8).map(k => `<span class="keyword-history-chip">${escapeHTML(String(k))}</span>`).join('');
    return `
      <div class="keyword-history-item">
        <div class="keyword-history-top">
          <div class="keyword-history-domain">${escapeHTML(domain)}</div>
          <div class="keyword-history-time">${escapeHTML(time)}</div>
        </div>
        <div class="keyword-history-chips">${chips || '<span class="text-muted small">无关键词</span>'}</div>
        <button type="button" class="btn btn-sm btn-primary btn-use-keyword-record" data-index="${idx}">选用该记录</button>
      </div>
    `;
  }).join('');
}

async function loadKeywordHistoryRecords() {
  let records = [];
  try {
    const resp = await fetch('/keywords-manage/sessions?page=1&page_size=30');
    const payload = await resp.json();
    if (resp.ok && payload.ok && Array.isArray(payload.data)) {
      records = payload.data;
    }
  } catch (e) {}
  keywordHistoryRecords = Array.isArray(records) ? records : [];
  renderKeywordHistoryRecords(keywordHistoryRecords);
}

function renderExtractors() {
  const list = getExtractors();
  const cardsHtml = list.map(item => {
    const tone = getExtractorTone(item.id || item.name || '');
    return `
      <div class="extractor-card" data-id="${item.id}" style="background:${tone.bg};border-color:${tone.border};">
        <div class="extractor-card-top">
          <div class="extractor-name">${escapeHTML(item.name || '论文提取器')}</div>
          <div class="extractor-menu">
            <button type="button" class="extractor-menu-trigger btn-card-menu" data-id="${item.id}" aria-label="更多操作">
              <i class="fas fa-ellipsis-h"></i>
            </button>
            <div class="extractor-menu-panel">
              <button type="button" class="extractor-menu-item btn-rename-extractor" data-id="${item.id}">编辑名字</button>
              <button type="button" class="extractor-menu-item danger btn-delete-extractor" data-id="${item.id}">删除</button>
            </div>
          </div>
        </div>
        <div class="extractor-actions">
          <button type="button" class="btn btn-outline-primary btn-sm w-100 btn-run-extractor" data-id="${item.id}" title="立即抓取" aria-label="立即抓取"><i class="fas fa-play"></i></button>
        </div>
      </div>
    `;
  }).join('');
  const emptyHtml = list.length ? '' : '<div class="extractor-empty">暂无提取器，点击右侧 + 新建</div>';
  const addHtml = `
    <button type="button" class="extractor-add-card btn-add-extractor-card" aria-label="添加论文提取器">+</button>
  `;
  extractorGrid.innerHTML = `${cardsHtml}${emptyHtml}${addHtml}`;
}

function hashText(value) {
  const text = String(value || '');
  let hash = 0;
  for (let i = 0; i < text.length; i += 1) {
    hash = ((hash << 5) - hash + text.charCodeAt(i)) | 0;
  }
  return hash;
}

function getExtractorTone(key) {
  const idx = Math.abs(hashText(key)) % CARD_TONES.length;
  return CARD_TONES[idx];
}

function darkenHexColor(color, ratio = 0.78) {
  const hex = String(color || '').trim().replace('#', '');
  if (!/^[0-9a-fA-F]{6}$/.test(hex)) {
    return 'rgba(15, 23, 42, 0.24)';
  }
  const next = [0, 2, 4]
    .map(i => Math.round(parseInt(hex.slice(i, i + 2), 16) * Math.max(0.3, Math.min(1, ratio))))
    .map(v => Math.max(0, Math.min(255, v)).toString(16).padStart(2, '0'))
    .join('');
  return `#${next}`;
}

function closeAllCardMenus() {
  extractorGrid.querySelectorAll('.extractor-card.menu-open').forEach(card => card.classList.remove('menu-open'));
}

function openAddExtractorModal() {
  const list = getExtractors();
  editingExtractorIdInput.value = '';
  extractorModalTitle.textContent = '添加论文提取器';
  extractorNameInput.value = nextDefaultExtractorName(list);
  domainInput.value = '';
  keywordsInput.value = '';
  downloadCountInput.value = 100;
  setDownloadDirDisplay(selectedDownloadBaseDir || '');
  renderEngineOptions(['default']);
  extractorModal.show();
}

function openEditExtractorModal(extractorId) {
  const list = getExtractors();
  const target = list.find(item => item.id === extractorId);
  if (!target) return;
  editingExtractorIdInput.value = target.id;
  extractorModalTitle.textContent = '编辑论文提取器';
  extractorNameInput.value = target.name || '';
  domainInput.value = target.domain || '';
  keywordsInput.value = (target.keywords || []).join(', ');
  downloadCountInput.value = Number(target.download_count || 100);
  setDownloadDirDisplay(target.output_dir || selectedDownloadBaseDir || '');
  renderEngineOptions(target.engines || ['default']);
  extractorModal.show();
}

function openExtractorDetailModal(extractorId) {
  const list = getExtractors();
  const target = list.find(item => item.id === extractorId);
  if (!target) return;
  const engines = Array.isArray(target.engines) && target.engines.length ? target.engines : ['default'];
  const keywords = Array.isArray(target.keywords) ? target.keywords.filter(Boolean) : [];
  const tone = getExtractorTone(target.id || target.name || '');
  extractorDetailModalContent.style.background = tone.bg;
  extractorDetailModalContent.style.borderColor = tone.border;
  extractorDetailTitle.textContent = `编辑：${target.name || '提取器'}`;
  detailExtractorIdInput.value = target.id;
  detailNameInput.value = target.name || '';
  detailDomainInput.value = target.domain || '';
  detailDownloadCountInput.value = Number(target.download_count || 100);
  detailOutputDirInput.value = target.output_dir || '';
  detailOutputDirInput.placeholder = target.output_dir ? '' : '默认目录';
  detailKeywordsInput.value = keywords.join(', ');
  detailUseProxyPoolInput.checked = Boolean(target.use_proxy_pool ?? target.crawl_options?.use_proxy_pool);
  detailEnableDataCleaningInput.checked = Boolean(target.enable_data_cleaning ?? target.crawl_options?.enable_data_cleaning);
  renderEngineOptionsForDetail(engines);
  extractorDetailModal.show();
}

async function saveExtractorFromDetail() {
  const extractorId = detailExtractorIdInput.value.trim();
  if (!extractorId) return;
  const list = getExtractors();
  const idx = list.findIndex(item => item.id === extractorId);
  if (idx < 0) return;
  const name = detailNameInput.value.trim();
  const domain = detailDomainInput.value.trim();
  const downloadCount = Math.max(1, Number(detailDownloadCountInput.value) || 100);
  const outputDir = detailOutputDirInput.value.trim();
  const engines = getSelectedDetailEnginesFromUI();
  const keywords = detailKeywordsInput.value.split(/[，,]+/).map(s => s.trim()).filter(Boolean);
  const useProxyPool = Boolean(detailUseProxyPoolInput.checked);
  const enableDataCleaning = Boolean(detailEnableDataCleaningInput.checked);
  if (!name || !domain || !keywords.length || !engines.length) {
    if (window.AppUtils?.showToast) window.AppUtils.showToast('请完整填写详情中的参数', 'warning');
    return;
  }
  const payload = buildExtractorRecord(list[idx], {
    id: extractorId,
    name,
    domain,
    download_count: downloadCount,
    output_dir: outputDir,
    engines,
    keywords,
    use_proxy_pool: useProxyPool,
    enable_data_cleaning: enableDataCleaning
  });
  try {
    await upsertExtractorToServer(payload);
    await loadExtractors();
  } catch (err) {
    if (window.AppUtils?.showToast) window.AppUtils.showToast(String(err.message || err), 'error');
    return;
  }
  renderExtractors();
  extractorDetailModal.hide();
  if (window.AppUtils?.showToast) window.AppUtils.showToast('提取器详情已保存', 'success');
}

async function upsertExtractorFromForm() {
  const name = extractorNameInput.value.trim();
  const domain = domainInput.value.trim();
  const keywords = keywordsInput.value.split(/[，,]+/).map(s => s.trim()).filter(Boolean);
  const engines = getSelectedEnginesFromUI();
  const downloadCount = Math.max(1, Number(downloadCountInput.value) || 100);
  const outputDir = String(currentFormOutputDir || '').trim();
  if (!name || !domain || !keywords.length || !engines.length) {
    if (window.AppUtils?.showToast) window.AppUtils.showToast('请完整填写提取器参数', 'warning');
    return false;
  }
  const list = getExtractors();
  const editId = editingExtractorIdInput.value.trim();
  const baseRecord = editId ? (list.find(item => item.id === editId) || {}) : {};
  const payload = buildExtractorRecord(baseRecord, {
    id: editId || makeId(),
    name,
    domain,
    keywords,
    engines,
    download_count: downloadCount,
    output_dir: outputDir,
    use_proxy_pool: editId ? Boolean(baseRecord.use_proxy_pool ?? baseRecord?.crawl_options?.use_proxy_pool) : false,
    enable_data_cleaning: editId ? Boolean(baseRecord.enable_data_cleaning ?? baseRecord?.crawl_options?.enable_data_cleaning) : false
  });
  try {
    await upsertExtractorToServer(payload);
    await loadExtractors();
  } catch (err) {
    if (window.AppUtils?.showToast) window.AppUtils.showToast(String(err.message || err), 'error');
    return false;
  }
  renderExtractors();
  return true;
}

async function removeExtractor(extractorId) {
  const list = getExtractors();
  const target = list.find(item => item.id === extractorId);
  if (!target) return;
  const ok = await AppUtils.showConfirm(`确定删除“${target.name}”吗？`, '删除提取器', '删除', '取消');
  if (!ok) return;
  try {
    await deleteExtractorFromServer(extractorId);
    await loadExtractors();
  } catch (err) {
    if (window.AppUtils?.showToast) window.AppUtils.showToast(String(err.message || err), 'error');
    return;
  }
  renderExtractors();
}

async function renameExtractor(extractorId) {
  const list = getExtractors();
  const idx = list.findIndex(item => item.id === extractorId);
  if (idx < 0) return;
  const target = list[idx];
  const nextName = window.prompt('请输入新的提取器名称', target.name || '');
  if (nextName == null) return;
  const trimmed = String(nextName).trim();
  if (!trimmed) {
    if (window.AppUtils?.showToast) window.AppUtils.showToast('名称不能为空', 'warning');
    return;
  }
  try {
    await upsertExtractorToServer({ ...target, name: trimmed });
    await loadExtractors();
  } catch (err) {
    if (window.AppUtils?.showToast) window.AppUtils.showToast(String(err.message || err), 'error');
    return;
  }
  renderExtractors();
  if (window.AppUtils?.showToast) window.AppUtils.showToast('名称已更新', 'success');
}

async function stopTask(taskId) {
  const btn = document.getElementById(`btn-stop-${taskId}`);
  if (btn) {
    btn.disabled = true;
    btn.innerHTML = '<span class="spinner-border spinner-border-sm" role="status" aria-hidden="true"></span>';
  }
  try {
    const resp = await fetch(`/crawl/stop/${taskId}`, { method: 'POST' });
    const j = await resp.json();
    if (j.ok) {
      const source = taskEventSources.get(taskId);
      if (source) {
        source.close();
        taskEventSources.delete(taskId);
      }
      removeTaskCard(taskId, 1000);
    } else {
      if (btn) {
        btn.disabled = false;
        btn.innerHTML = '<i class="fas fa-stop"></i>';
      }
    }
  } catch (e) {
    if (btn) {
      btn.disabled = false;
      btn.innerHTML = '<i class="fas fa-stop"></i>';
    }
  }
}

function removeTaskCard(taskId, delayMs = 1000) {
  const taskCard = document.getElementById(`task-${taskId}`);
  if (!taskCard) return;
  const taskMeta = taskMetaById.get(taskId);
  const extractorId = String(taskMeta?.extractorId || '').trim();
  if (extractorId && activeTaskByExtractor.get(extractorId) === taskId) {
    activeTaskByExtractor.delete(extractorId);
    syncActiveTaskCache();
  }
  taskMetaById.delete(taskId);
  taskMotionMeta.delete(taskId);
  const retryTimer = taskSseRetryTimers.get(taskId);
  if (retryTimer) {
    window.clearTimeout(retryTimer);
    taskSseRetryTimers.delete(taskId);
  }
  window.setTimeout(() => {
    const latestCard = document.getElementById(`task-${taskId}`);
    if (latestCard) latestCard.remove();
  }, Math.max(0, Number(delayMs || 0)));
}

function releaseTaskOwner(taskId) {
  const taskMeta = taskMetaById.get(taskId);
  const extractorId = String(taskMeta?.extractorId || '').trim();
  if (extractorId && activeTaskByExtractor.get(extractorId) === taskId) {
    activeTaskByExtractor.delete(extractorId);
    syncActiveTaskCache();
  }
}

function focusTaskCard(taskId) {
  const item = document.getElementById(`task-${taskId}`);
  if (!item) return;
  item.style.zIndex = String(taskLayerCounter++);
}

function getLowerViewportTopRange(dropStage, cardHeight = 128) {
  const stageRect = dropStage?.getBoundingClientRect?.();
  const viewportHeight = Math.max(
    320,
    Number(window.innerHeight || document.documentElement?.clientHeight || 0)
  );
  const safeCardHeight = Math.max(80, Number(cardHeight || 128));
  const viewportMinY = Math.floor(viewportHeight * 0.5);
  const viewportMaxY = Math.max(viewportMinY, viewportHeight - safeCardHeight - 12);
  const stageTop = Number(stageRect?.top || 0);
  const minTop = viewportMinY - stageTop;
  const maxTop = Math.max(minTop, viewportMaxY - stageTop);
  return { minTop, maxTop };
}

function applyTaskCrawlPosition(taskId, pct = 0) {
  const item = document.getElementById(`task-${taskId}`);
  if (!item || !taskList) return;
  const dropStage = document.querySelector('main.main-content') || taskList.closest('main') || taskList.parentElement;
  if (!dropStage) return;
  const clampedPct = Math.max(0, Math.min(100, Number(pct || 0)));
  const stageWidth = Math.max(260, Number(dropStage.clientWidth || 0));
  const cardWidth = Math.max(200, Number(item.offsetWidth || 240));
  const cardHeight = Math.max(100, Number(item.offsetHeight || 128));
  const maxLeft = Math.max(0, stageWidth - cardWidth);
  const { minTop, maxTop } = getLowerViewportTopRange(dropStage, cardHeight);
  let meta = taskMotionMeta.get(taskId);
  if (!meta) {
    const randomTop = Math.floor(minTop + Math.random() * Math.max(1, maxTop - minTop + 1));
    meta = { top: randomTop };
    taskMotionMeta.set(taskId, meta);
  }
  const anchoredTop = Math.max(minTop, Math.min(maxTop, Number(meta.top ?? minTop)));
  const leftPx = (clampedPct / 100) * maxLeft;
  item.style.marginTop = '0px';
  item.style.top = `${anchoredTop}px`;
  item.style.left = `${leftPx}px`;
}

function enableTaskCardDragging(taskId) {
  const item = document.getElementById(`task-${taskId}`);
  if (!item) return;
  const content = item.querySelector('.crawl-task-content');
  if (!content) return;
  const stopBtn = item.querySelector('.crawl-task-stop');
  let dragging = false;
  let pointerId = null;
  let startY = 0;
  let startTop = 0;

  const onPointerMove = event => {
    if (!dragging || pointerId === null || event.pointerId !== pointerId) return;
    const dropStage = document.querySelector('main.main-content') || taskList.closest('main') || taskList.parentElement;
    if (!dropStage) return;
    const cardHeight = Math.max(100, Number(item.offsetHeight || 128));
    const { minTop, maxTop } = getLowerViewportTopRange(dropStage, cardHeight);
    const nextTop = Math.max(minTop, Math.min(maxTop, startTop + (event.clientY - startY)));
    item.style.top = `${nextTop}px`;
    const meta = taskMotionMeta.get(taskId) || {};
    meta.top = nextTop;
    taskMotionMeta.set(taskId, meta);
  };

  const endDrag = event => {
    if (!dragging) return;
    if (event && pointerId !== null && event.pointerId !== pointerId) return;
    dragging = false;
    item.classList.remove('dragging');
    if (pointerId !== null && content.hasPointerCapture(pointerId)) {
      content.releasePointerCapture(pointerId);
    }
    pointerId = null;
    document.removeEventListener('pointermove', onPointerMove);
    document.removeEventListener('pointerup', endDrag);
    document.removeEventListener('pointercancel', endDrag);
  };

  content.addEventListener('pointerdown', event => {
    if (event.button !== 0) return;
    if (stopBtn && (event.target === stopBtn || stopBtn.contains(event.target))) return;
    dragging = true;
    pointerId = event.pointerId;
    startY = event.clientY;
    const fallbackTop = Number.parseFloat(item.style.top || '0') || 0;
    startTop = Number(taskMotionMeta.get(taskId)?.top ?? fallbackTop);
    item.style.zIndex = String(taskLayerCounter++);
    item.classList.add('dragging');
    content.setPointerCapture(pointerId);
    document.addEventListener('pointermove', onPointerMove);
    document.addEventListener('pointerup', endDrag);
    document.addEventListener('pointercancel', endDrag);
    event.preventDefault();
  });
}

function createTaskCard(taskId, options = {}) {
  const existing = document.getElementById(`task-${taskId}`);
  if (existing) {
    const existingExtractorId = String(options.extractorId || '').trim();
    if (existingExtractorId) {
      taskMetaById.set(taskId, { extractorId: existingExtractorId });
      activeTaskByExtractor.set(existingExtractorId, taskId);
    }
    focusTaskCard(taskId);
    return;
  }
  const toneBg = String(options.toneBg || '#f4f9ff');
  const toneBorder = String(options.toneBorder || '#d8e8f8');
  const overlayColor = darkenHexColor(toneBg, 0.72);
  const dropStage = document.querySelector('main.main-content') || taskList.closest('main') || taskList.parentElement;
  const { minTop, maxTop } = getLowerViewportTopRange(dropStage, 128);
  const randomDropHeight = Math.floor(minTop + Math.random() * Math.max(1, maxTop - minTop + 1));
  const item = document.createElement('div');
  item.className = 'card mb-3 shadow-sm crawl-task-card';
  item.id = `task-${taskId}`;
  item.setAttribute('draggable', 'false');
  const extractorId = String(options.extractorId || '').trim();
  if (extractorId) {
    item.setAttribute('data-extractor-id', extractorId);
    taskMetaById.set(taskId, { extractorId });
    activeTaskByExtractor.set(extractorId, taskId);
  }
  item.style.background = toneBg;
  item.style.borderColor = toneBorder;
  item.style.setProperty('--task-bg', toneBg);
  item.style.setProperty('--task-overlay', overlayColor);
  item.style.top = `${randomDropHeight}px`;
  item.style.left = '0px';
  item.style.zIndex = String(taskLayerCounter++);
  taskMotionMeta.set(taskId, { top: randomDropHeight });
  item.innerHTML = `
    <div class="crawl-task-overlay" id="overlay-${taskId}" style="width: 0%;"></div>
    <div class="crawl-task-content">
      <button class="btn btn-danger btn-sm crawl-task-stop" id="btn-stop-${taskId}" onclick="stopTask('${taskId}')" title="停止任务" aria-label="停止任务">
        <i class="fas fa-stop"></i>
      </button>
      <span class="crawl-task-percent" id="percent-${taskId}">0%</span>
    </div>
  `;
  taskList.prepend(item);
  enableTaskCardDragging(taskId);
  applyTaskCrawlPosition(taskId, 0);
}

function formatWaitSeconds(seconds) {
  const safeSeconds = Math.max(0, Number(seconds || 0));
  if (safeSeconds < 60) {
    return `${Math.round(safeSeconds)}秒`;
  }
  const minutes = Math.floor(safeSeconds / 60);
  const remainSeconds = Math.round(safeSeconds % 60);
  if (minutes < 60) {
    return remainSeconds > 0 ? `${minutes}分${remainSeconds}秒` : `${minutes}分钟`;
  }
  const hours = Math.floor(minutes / 60);
  const remainMinutes = minutes % 60;
  return remainMinutes > 0 ? `${hours}小时${remainMinutes}分钟` : `${hours}小时`;
}

function bindTaskSSE(taskId) {
  const existingSource = taskEventSources.get(taskId);
  if (existingSource) {
    existingSource.close();
    taskEventSources.delete(taskId);
  }
  const retryTimer = taskSseRetryTimers.get(taskId);
  if (retryTimer) {
    window.clearTimeout(retryTimer);
    taskSseRetryTimers.delete(taskId);
  }
  const evtSource = new EventSource(`/crawl/status/${taskId}`);
  taskEventSources.set(taskId, evtSource);
  evtSource.onmessage = function(e) {
    const data = JSON.parse(e.data);
    const stopBtn = document.getElementById(`btn-stop-${taskId}`);
    const queueWaiting = Boolean(data.progress && data.progress.queue_waiting);
    if (data.status === 'completed') {
      if (stopBtn) stopBtn.style.display = 'none';
      releaseTaskOwner(taskId);
    } else if (data.status === 'failed') {
      if (stopBtn) stopBtn.style.display = 'none';
      releaseTaskOwner(taskId);
    } else if (data.status === 'stopped') {
      releaseTaskOwner(taskId);
      if (stopBtn) stopBtn.style.display = 'none';
    }
    if (data.progress) {
      const totalPapers = Math.max(1, Number(data.progress.real_target || data.progress.total_expected_papers || data.progress.per_keyword_expected || 0));
      const taskDownloaded = Math.max(0, Number(data.progress.task_total_papers_downloaded || data.progress.total_papers_downloaded || 0));
      const groupLimit = Number(data.progress.group_limit || 0);
      const groupDownloaded = Math.max(0, Number(data.progress.group_downloaded_disk || 0));
      const actualDownloaded = Math.max(0, Number(data.progress.real_saved || 0), groupDownloaded, taskDownloaded);
      const visualPct = Math.min(100, (actualDownloaded / totalPapers) * 100);
      const progBar = document.getElementById(`progress-${taskId}`);
      if (progBar) {
        progBar.style.width = `${visualPct}%`;
        progBar.setAttribute('aria-valuenow', String(visualPct));
      }
      const overlayEl = document.getElementById(`overlay-${taskId}`);
      if (overlayEl) {
        overlayEl.style.width = `${visualPct}%`;
      }
      const percentEl = document.getElementById(`percent-${taskId}`);
      if (percentEl) {
        const percentText = visualPct >= 1
          ? `${Math.round(visualPct)}%`
          : (visualPct > 0 ? `${visualPct.toFixed(1)}%` : '0%');
        percentEl.textContent = percentText;
      }
      applyTaskCrawlPosition(taskId, visualPct);
      const papersEl = document.getElementById(`papers-${taskId}`);
      if (papersEl) {
        const mainStats = [`已保存(磁盘净增) ${actualDownloaded} / ${totalPapers}`];
        if (groupLimit > 0) {
          mainStats.push(`分组总量(磁盘净增) ${actualDownloaded} / ${groupLimit}`);
        }
        papersEl.textContent = mainStats.join(' · ');
      }
    }
    if (['completed', 'failed', 'stopped'].includes(data.status)) {
      evtSource.close();
      taskEventSources.delete(taskId);
      const finalTimer = taskSseRetryTimers.get(taskId);
      if (finalTimer) {
        window.clearTimeout(finalTimer);
        taskSseRetryTimers.delete(taskId);
      }
      const progBar = document.getElementById(`progress-${taskId}`);
      if (progBar) progBar.classList.remove('progress-bar-animated');
    }
  };
  evtSource.onerror = function() {
    evtSource.close();
    taskEventSources.delete(taskId);
    const taskCard = document.getElementById(`task-${taskId}`);
    if (!taskCard) return;
    const existingTimer = taskSseRetryTimers.get(taskId);
    if (existingTimer) {
      window.clearTimeout(existingTimer);
    }
    const timer = window.setTimeout(() => {
      taskSseRetryTimers.delete(taskId);
      if (document.getElementById(`task-${taskId}`)) {
        bindTaskSSE(taskId);
      }
    }, 1200);
    taskSseRetryTimers.set(taskId, timer);
  };
}

function clearStaleTaskCards() {
  if (!taskList) return;
  taskList.innerHTML = '';
  taskMotionMeta.clear();
  taskMetaById.clear();
  activeTaskByExtractor.clear();
}

async function restoreActiveTaskCards() {
  const cached = readActiveTaskCache();
  const entries = Object.entries(cached || {});
  if (!entries.length) return;
  const extractorMap = new Map(getExtractors().map(item => [String(item.id || ''), item]));
  for (const [extractorIdRaw, taskIdRaw] of entries) {
    const extractorId = String(extractorIdRaw || '').trim();
    const taskId = String(taskIdRaw || '').trim();
    if (!extractorId || !taskId) continue;
    const extractor = extractorMap.get(extractorId);
    if (!extractor) continue;
    try {
      const resp = await fetch(`/crawl/task/${taskId}`);
      const payload = await resp.json();
      if (!resp.ok || !payload?.ok || !payload?.data) {
        continue;
      }
      const status = String(payload.data.status || '').toLowerCase();
      if (['completed', 'failed', 'stopped', 'unknown'].includes(status)) {
        continue;
      }
      const engines = payload?.data?.progress?.selected_engines;
      const selectedEngine = Array.isArray(engines) && engines.length ? engines[0] : (extractor.engines?.[0] || 'default');
      const tone = getExtractorTone(extractor.id || extractor.name || '');
      createTaskCard(taskId, {
        title: `${extractor.name} · ${selectedEngine}`,
        toneBg: tone.bg,
        toneBorder: tone.border,
        extractorId: extractor.id || ''
      });
      bindTaskSSE(taskId);
    } catch (e) {}
  }
  syncActiveTaskCache();
}

async function submitCrawlTask(extractor, engines, groupConfig = {}, taskOptions = {}) {
  const selectedEngines = Array.isArray(engines) && engines.length
    ? Array.from(new Set(engines.map(item => String(item || '').trim()).filter(Boolean)))
    : ['default'];
  const selectedEngine = selectedEngines[0] || 'default';
  const allowParallel = Boolean(taskOptions?.allowParallel);
  const parallelSlotKey = String(taskOptions?.parallelSlotKey || '').trim();
  const bindExtractorTask = !Boolean(taskOptions?.skipExtractorBinding);
  const useProxyPool = Boolean(extractor?.use_proxy_pool ?? extractor?.crawl_options?.use_proxy_pool);
  const enableDataCleaning = Boolean(extractor?.enable_data_cleaning ?? extractor?.crawl_options?.enable_data_cleaning);
  const schedulerRequestHeaders = extractor?.request_headers || extractor?.crawl_options?.request_headers || {};
  const schedulerIpPool = extractor?.ip_pool || extractor?.ip_addresses || extractor?.crawl_options?.ip_pool || extractor?.crawl_options?.ip_addresses || [];
  const schedulerConfig = {
    output_dir: extractor.output_dir || '',
    use_proxy_pool: useProxyPool,
    request_headers: schedulerRequestHeaders,
    ip_pool: schedulerIpPool,
    crawl_options: {
      output_dir: extractor.output_dir || '',
      use_proxy_pool: useProxyPool,
      request_headers: schedulerRequestHeaders,
      ip_pool: schedulerIpPool
    }
  };
  const payload = {
    extractor_id: extractor.id || '',
    domain: extractor.domain,
    keywords: extractor.keywords,
    download_count: Number(extractor.download_count || 100),
    crawler_engine: selectedEngine,
    crawler_engines: selectedEngines,
    output_dir: extractor.output_dir || '',
    record_name: extractor.name,
    crawl_group_id: groupConfig.groupId || '',
    crawl_group_limit: Number(groupConfig.groupLimit || extractor.download_count || 100),
    allow_parallel_extractor_tasks: allowParallel,
    parallel_slot_key: parallelSlotKey,
    enable_data_cleaning: enableDataCleaning,
    enable_realtime_crawler: false,
    realtime_settings: { update_only: true, daily_limit: 10 },
    use_proxy_pool: useProxyPool,
    scheduler: schedulerConfig,
    extractor_profile: {
      ...(extractor || {}),
      crawl_options: {
        ...(extractor?.crawl_options || {}),
        use_proxy_pool: useProxyPool,
        request_headers: schedulerRequestHeaders,
        ip_pool: schedulerIpPool,
        output_dir: extractor.output_dir || ''
      }
    }
  };
  const resp = await fetch('/crawl', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload)
  });
  const result = await resp.json();
  if (!(result.ok === true || result.code === 200)) {
    if ((result.code === 409 || result.status === 'duplicate') && result.existing_task_id) {
      const existingTaskId = String(result.existing_task_id || result.task_id || '').trim();
      if (existingTaskId) {
        if (bindExtractorTask && extractor?.id) {
          taskMetaById.set(existingTaskId, { extractorId: String(extractor.id) });
          activeTaskByExtractor.set(String(extractor.id), existingTaskId);
          syncActiveTaskCache();
        }
        if (!document.getElementById(`task-${existingTaskId}`)) {
          const tone = getExtractorTone(extractor.id || extractor.name || '');
          createTaskCard(existingTaskId, {
            title: `${extractor.name} · ${selectedEngine}`,
            toneBg: tone.bg,
            toneBorder: tone.border,
            extractorId: extractor.id || ''
          });
        }
        focusTaskCard(existingTaskId);
        bindTaskSSE(existingTaskId);
        return { ...result, task_id: existingTaskId, reused: true };
      }
    }
    throw new Error(result.msg || result.message || '提交失败');
  }
  const engineLabels = selectedEngines
    .map(value => ENGINE_OPTIONS.find(e => e.value === value)?.label || value)
    .filter(Boolean);
  const titleSuffix = engineLabels.length <= 1
    ? (engineLabels[0] || selectedEngine)
    : `多引擎(${engineLabels.length})`;
  const tone = getExtractorTone(extractor.id || extractor.name || '');
  createTaskCard(result.task_id, {
    title: `${extractor.name} · ${titleSuffix}`,
    toneBg: tone.bg,
    toneBorder: tone.border,
    extractorId: extractor.id || ''
  });
  bindTaskSSE(result.task_id);
  if (bindExtractorTask && extractor?.id) {
    activeTaskByExtractor.set(String(extractor.id), String(result.task_id));
    syncActiveTaskCache();
  }
  return result;
}

async function runExtractor(extractorId) {
  const list = getExtractors();
  const target = list.find(item => item.id === extractorId);
  if (!target) return;
  const engines = Array.isArray(target.engines) && target.engines.length ? target.engines : ['default'];
  const isParallelMultiEngine = engines.length > 1;
  const activeTaskId = activeTaskByExtractor.get(extractorId);
  if (!isParallelMultiEngine && activeTaskId && document.getElementById(`task-${activeTaskId}`)) {
    focusTaskCard(activeTaskId);
    bindTaskSSE(activeTaskId);
    if (window.AppUtils?.showToast) {
      window.AppUtils.showToast('该提取器已有运行中的任务，已复用统一进度', 'warning');
    }
    return;
  }
  try {
    const groupId = (window.crypto?.randomUUID ? window.crypto.randomUUID() : `crawl-group-${Date.now()}`);
    const groupLimit = Number(target.download_count || 100);
    let submitRes = null;
    if (isParallelMultiEngine) {
      const settled = await Promise.allSettled(
        engines.map((engineName) => submitCrawlTask(
          target,
          [engineName],
          { groupId, groupLimit },
          {
            allowParallel: true,
            parallelSlotKey: engineName,
            skipExtractorBinding: true
          }
        ))
      );
      const failedItems = settled.filter(item => item.status === 'rejected');
      if (failedItems.length > 0) {
        throw failedItems[0].reason || new Error('部分引擎提交失败');
      }
      submitRes = settled[0]?.value || null;
    } else {
      submitRes = await submitCrawlTask(target, engines, { groupId, groupLimit });
    }
    if (window.AppUtils?.showToast) {
      const msg = submitRes?.reused
        ? '复用已有任务进度'
        : (isParallelMultiEngine ? `已并发提交${engines.length}个引擎任务` : '已提交抓取任务');
      window.AppUtils.showToast(msg, 'success');
    }
  } catch (err) {
    if (window.AppUtils?.showToast) window.AppUtils.showToast(String(err.message || err), 'error');
  }
}

btnOpenKeywordHistory.addEventListener('click', async () => {
  await loadKeywordHistoryRecords();
  keywordHistoryModal.show();
});

engineOptionsWrap.addEventListener('click', (event) => {
  const btn = event.target.closest('.engine-option');
  if (!btn) return;
  btn.classList.toggle('active');
});

detailEngineOptionsWrap.addEventListener('click', (event) => {
  const btn = event.target.closest('.engine-option');
  if (!btn) return;
  btn.classList.toggle('active');
});

keywordHistoryListEl.addEventListener('click', (event) => {
  const useBtn = event.target.closest('.btn-use-keyword-record');
  if (!useBtn) return;
  const idx = Number(useBtn.getAttribute('data-index'));
  if (!Number.isInteger(idx) || idx < 0 || idx >= keywordHistoryRecords.length) return;
  const item = keywordHistoryRecords[idx] || {};
  const selectedKeywords = Array.isArray(item.keywords) ? item.keywords.filter(Boolean) : [];
  if (!selectedKeywords.length) {
    if (window.AppUtils?.showToast) window.AppUtils.showToast('该记录没有可用关键词', 'warning');
    return;
  }
  keywordsInput.value = selectedKeywords.join(', ');
  if (!domainInput.value.trim()) {
    domainInput.value = String(item.domain || item.source || '').trim();
  }
  keywordHistoryModal.hide();
  if (window.AppUtils?.showToast) window.AppUtils.showToast('已填充关键词记录', 'success');
});

extractorGrid.addEventListener('click', async (event) => {
  const addBtn = event.target.closest('.btn-add-extractor-card');
  if (addBtn) {
    event.stopPropagation();
    openAddExtractorModal();
    return;
  }
  const menuBtn = event.target.closest('.btn-card-menu');
  if (menuBtn) {
    event.stopPropagation();
    const card = menuBtn.closest('.extractor-card');
    if (!card) return;
    const wasOpen = card.classList.contains('menu-open');
    closeAllCardMenus();
    if (!wasOpen) card.classList.add('menu-open');
    return;
  }
  const renameBtn = event.target.closest('.btn-rename-extractor');
  if (renameBtn) {
    event.stopPropagation();
    await renameExtractor(renameBtn.getAttribute('data-id') || '');
    closeAllCardMenus();
    return;
  }
  const runBtn = event.target.closest('.btn-run-extractor');
  if (runBtn) {
    event.stopPropagation();
    runExtractor(runBtn.getAttribute('data-id') || '');
    closeAllCardMenus();
    return;
  }
  const deleteBtn = event.target.closest('.btn-delete-extractor');
  if (deleteBtn) {
    event.stopPropagation();
    await removeExtractor(deleteBtn.getAttribute('data-id') || '');
    closeAllCardMenus();
    return;
  }
  const card = event.target.closest('.extractor-card[data-id]');
  if (card) {
    closeAllCardMenus();
    openExtractorDetailModal(card.getAttribute('data-id') || '');
  }
});

document.addEventListener('click', (event) => {
  if (!event.target.closest('.extractor-menu')) closeAllCardMenus();
});

extractorForm.addEventListener('submit', async (event) => {
  event.preventDefault();
  const ok = await upsertExtractorFromForm();
  if (!ok) return;
  extractorModal.hide();
  if (window.AppUtils?.showToast) window.AppUtils.showToast('提取器已保存', 'success');
});

btnSaveDetailExtractor.addEventListener('click', async () => {
  await saveExtractorFromDetail();
});

document.getElementById('btnSelectFolder').addEventListener('click', async () => {
  try {
    const resp = await fetch('/select_folder');
    const j = await resp.json();
    if (j.ok && j.path) {
      selectedDownloadBaseDir = j.path;
      setDownloadDirDisplay(j.path);
    } else if (j.message && window.AppUtils?.showToast) {
      window.AppUtils.showToast(j.message, 'warning');
    }
  } catch (e) {}
});

const spiderGeneratorModalEl = document.getElementById('spiderGeneratorModal');
let spiderGeneratorModal = null;
const sgSiteUrlInput = document.getElementById('sgSiteUrl');
const btnAnalyzeSite = document.getElementById('btnAnalyzeSite');
const sgAnalysisResult = document.getElementById('sgAnalysisResult');
const sgEngineNameInput = document.getElementById('sgEngineNameInput');
const btnGenerateCode = document.getElementById('btnGenerateCode');
const sgCodePreview = document.getElementById('sgCodePreview');
const btnSaveGeneratedEngine = document.getElementById('btnSaveGeneratedEngine');
const sgStatus = document.getElementById('sgStatus');

let sgCurrentAnalysis = null;
let sgCurrentCode = null;
let sgCurrentSavedEngine = null;

document.getElementById('btnOpenSpiderGenerator').addEventListener('click', () => {
  sgSiteUrlInput.value = '';
  sgEngineNameInput.value = '';
  sgCodePreview.value = '';
  sgAnalysisResult.classList.add('d-none');
  btnGenerateCode.disabled = true;
  btnSaveGeneratedEngine.disabled = true;
  sgCurrentAnalysis = null;
  sgCurrentCode = null;
  sgStatus.textContent = '';
  document.getElementById('sgTestKeyword').value = '';
  document.getElementById('sgTestResult').classList.add('d-none');
  const btnTestCrawl = document.getElementById('btnTestCrawl');
  if (btnTestCrawl) btnTestCrawl.disabled = true;
  spiderGeneratorModal.show();
});

btnAnalyzeSite.addEventListener('click', async () => {
  const url = sgSiteUrlInput.value.trim();
  if (!url) {
    sgStatus.textContent = '请输入网站URL';
    sgStatus.className = 'mt-2 small text-danger';
    return;
  }
  btnAnalyzeSite.disabled = true;
  sgStatus.textContent = '正在分析网站...';
  sgStatus.className = 'mt-2 small text-muted';
  try {
    const resp = await fetch('/spider-generator/analyze', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({url})
    });
    const j = await resp.json();
    if (!j.ok) {
      sgStatus.textContent = j.message || '分析失败';
      sgStatus.className = 'mt-2 small text-danger';
      return;
    }
    sgCurrentAnalysis = j.data;
    document.getElementById('sgSiteName').textContent = j.data.site_name || '-';
    document.getElementById('sgHost').textContent = j.data.host || '-';
    document.getElementById('sgEngineName').textContent = j.data.suggested_name || '-';
    document.getElementById('sgUsesApi').textContent = j.data.uses_api ? '是' : '否';
    document.getElementById('sgRequiresJs').textContent = j.data.requires_javascript ? '是' : '否';
    document.getElementById('sgFeatures').textContent = (j.data.detected_features || []).join(', ') || '-';
    sgEngineNameInput.placeholder = j.data.suggested_name || '输入引擎名称';
    sgAnalysisResult.classList.remove('d-none');
    btnGenerateCode.disabled = false;
    sgStatus.textContent = '分析完成，可以生成代码了';
    sgStatus.className = 'mt-2 small text-success';
  } catch (e) {
    sgStatus.textContent = '网络错误: ' + e.message;
    sgStatus.className = 'mt-2 small text-danger';
  } finally {
    btnAnalyzeSite.disabled = false;
  }
});

btnGenerateCode.addEventListener('click', async () => {
  const url = sgSiteUrlInput.value.trim();
  const engineName = sgEngineNameInput.value.trim() || undefined;
  if (!url) {
    sgStatus.textContent = '请输入网站URL';
    sgStatus.className = 'mt-2 small text-danger';
    return;
  }
  btnGenerateCode.disabled = true;
  sgStatus.textContent = '正在生成代码...';
  sgStatus.className = 'mt-2 small text-muted';
  sgCodePreview.value = '';
  try {
    const resp = await fetch('/spider-generator/preview', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({url, engine_name: engineName})
    });
    const j = await resp.json();
    if (!j.ok) {
      sgStatus.textContent = j.message || '生成失败';
      sgStatus.className = 'mt-2 small text-danger';
      return;
    }
    sgCurrentCode = j.data.code;
    sgCodePreview.value = j.data.code;
    if (!sgEngineNameInput.value.trim() && j.data.analysis_summary?.suggested_name) {
      sgEngineNameInput.value = j.data.analysis_summary.suggested_name;
    }
    btnSaveGeneratedEngine.disabled = false;
    sgStatus.textContent = '代码生成完成，可以保存了';
    sgStatus.className = 'mt-2 small text-success';
  } catch (e) {
    sgStatus.textContent = '网络错误: ' + e.message;
    sgStatus.className = 'mt-2 small text-danger';
  } finally {
    btnGenerateCode.disabled = false;
  }
});

btnSaveGeneratedEngine.addEventListener('click', async () => {
  const engineName = sgEngineNameInput.value.trim();
  if (!engineName) {
    sgStatus.textContent = '请输入引擎名称';
    sgStatus.className = 'mt-2 small text-danger';
    return;
  }
  if (!sgCurrentCode) {
    sgStatus.textContent = '没有可保存的代码';
    sgStatus.className = 'mt-2 small text-danger';
    return;
  }
  btnSaveGeneratedEngine.disabled = true;
  sgStatus.textContent = '正在保存引擎...';
  sgStatus.className = 'mt-2 small text-muted';
  try {
    const resp = await fetch('/spider-generator/save', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({code: sgCurrentCode, engine_name: engineName, auto_register: true})
    });
    const j = await resp.json();
    if (!j.ok) {
      sgStatus.textContent = j.message || '保存失败';
      sgStatus.className = 'mt-2 small text-danger';
      return;
    }
    sgStatus.textContent = j.message || '保存成功';
    sgStatus.className = 'mt-2 small text-success';
    const btnTestCrawl = document.getElementById('btnTestCrawl');
    if (btnTestCrawl) {
      btnTestCrawl.disabled = false;
      sgCurrentSavedEngine = engineName;
    }
    if (window.AppUtils?.showToast) window.AppUtils.showToast('引擎已保存并注册: ' + engineName, 'success');
    setTimeout(() => spiderGeneratorModal.hide(), 1500);
  } catch (e) {
    sgStatus.textContent = '网络错误: ' + e.message;
    sgStatus.className = 'mt-2 small text-danger';
  } finally {
    btnSaveGeneratedEngine.disabled = false;
  }
});

document.getElementById('btnTestCrawl').addEventListener('click', async () => {
  const keyword = document.getElementById('sgTestKeyword').value.trim();
  if (!keyword) {
    sgStatus.textContent = '请输入测试关键词';
    sgStatus.className = 'mt-2 small text-danger';
    return;
  }
  if (!sgCurrentSavedEngine) {
    sgStatus.textContent = '请先保存引擎';
    sgStatus.className = 'mt-2 small text-danger';
    return;
  }
  const btnTestCrawl = document.getElementById('btnTestCrawl');
  const sgTestProgress = document.getElementById('sgTestProgress');
  const sgTestProgressText = document.getElementById('sgTestProgressText');
  const sgTestProgressBar = document.getElementById('sgTestProgressBar');
  const testResult = document.getElementById('sgTestResult');
  const sgTestPapersList = document.getElementById('sgTestPapersList');

  btnTestCrawl.disabled = true;
  testResult.classList.add('d-none');
  sgTestProgress.classList.remove('d-none');
  sgTestProgressText.textContent = '正在连接目标网站...';
  sgTestProgressBar.style.width = '10%';
  sgStatus.textContent = '';
  sgStatus.className = 'mt-2 small text-muted';
  sgTestPapersList.innerHTML = '';

  const updateProgress = (percent, text) => {
    sgTestProgressBar.style.width = percent + '%';
    if (text) sgTestProgressText.textContent = text;
  };

  try {
    updateProgress(20, '正在分析网站结构...');
    const resp = await fetch('/spider-generator/test-crawl', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({engine_name: sgCurrentSavedEngine, keyword: keyword, max_results: 5})
    });

    updateProgress(60, '正在抓取论文...');

    const j = await resp.json();
    if (!j.ok) {
      updateProgress(0, '抓取失败');
      sgTestProgress.classList.add('d-none');
      sgStatus.textContent = j.message || '测试抓取失败';
      sgStatus.className = 'mt-2 small text-danger';
      return;
    }

    updateProgress(90, '正在处理结果...');
    const data = j.data || {};
    const statusEl = document.getElementById('sgTestStatus');
    statusEl.textContent = data.status === 'success' ? '✅ 成功' : '❌ 失败';
    statusEl.className = data.status === 'success' ? 'col-8 text-success' : 'col-8 text-danger';
    document.getElementById('sgTestKeywordResult').textContent = data.keyword || '-';
    document.getElementById('sgTestCount').textContent = data.downloaded || 0;
    document.getElementById('sgTestTotal').textContent = data.count || 0;

    updateProgress(100, '完成！');

    const details = data.details || {};
    const results = details.results || [];
    if (results.length > 0) {
      let papersHtml = '<div class="mt-2"><strong>已下载论文：</strong><ul class="mb-0">';
      results.slice(0, 5).forEach((r, i) => {
        const title = r.title || r.url || `论文 ${i + 1}`;
        const shortTitle = title.length > 50 ? title.substring(0, 50) + '...' : title;
        const statusIcon = r.status === 'success' ? '✅' : (r.status === 'skipped' ? '⏭️' : '❌');
        papersHtml += `<li class="text-muted">${statusIcon} ${shortTitle}</li>`;
      });
      if (results.length > 5) {
        papersHtml += `<li class="text-muted">... 还有 ${results.length - 5} 篇</li>`;
      }
      papersHtml += '</ul></div>';
      sgTestPapersList.innerHTML = papersHtml;
    } else {
      sgTestPapersList.innerHTML = '<div class="text-muted">未发现可下载的论文</div>';
    }

    testResult.classList.remove('d-none');
    const successCount = results.filter(r => r.status === 'success').length;
    const failCount = results.filter(r => r.status === 'failed').length;
    sgStatus.textContent = `测试完成：成功 ${successCount} 篇` + (failCount > 0 ? `，失败 ${failCount} 篇` : '');
    sgStatus.className = successCount > 0 ? 'mt-2 small text-success' : 'mt-2 small text-danger';

    setTimeout(() => {
      sgTestProgress.classList.add('d-none');
      sgTestProgressBar.style.width = '0%';
    }, 2000);

  } catch (e) {
    updateProgress(0, '网络错误');
    sgTestProgress.classList.add('d-none');
    sgStatus.textContent = '网络错误: ' + e.message;
    sgStatus.className = 'mt-2 small text-danger';
  } finally {
    btnTestCrawl.disabled = false;
  }
});

document.addEventListener('DOMContentLoaded', async () => {
  // 初始化 Bootstrap Modals (Bootstrap JS 使用 defer 加载，需等 DOMContentLoaded)
  if (extractorModalEl) extractorModal = new bootstrap.Modal(extractorModalEl);
  if (extractorDetailModalEl) extractorDetailModal = new bootstrap.Modal(extractorDetailModalEl);
  if (keywordHistoryModalEl) keywordHistoryModal = new bootstrap.Modal(keywordHistoryModalEl);
  if (spiderGeneratorModalEl) spiderGeneratorModal = new bootstrap.Modal(spiderGeneratorModalEl);

  try {
    const { data: jDir } = await AppUtils.fetchJSONCached('/crawl/default-output-dir', 120000);
    if (jDir && jDir.ok && jDir.path) selectedDownloadBaseDir = jDir.path;
  } catch (e) {}
  clearStaleTaskCards();
  renderEngineOptions(['default']);
  await loadExtractors();
  renderExtractors();
  await restoreActiveTaskCards();
});