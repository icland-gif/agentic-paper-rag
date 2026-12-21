let currentKbId = null;
let currentKbName = '';
let currentKbDocs = [];
let allKnowledgeBases = [];
let renameTargetKbId = null;
let renameCurrentKbName = '';
let currentParseTask = null;
let parsePollTimer = null;
let currentDocPage = 1;
const DOCS_PAGE_SIZE = 10;
let currentDocTotal = 0;
let parsePollTick = 0;
let parseRequestPending = false;
const KB_RENDER_STEP = 24;
let filteredKnowledgeBases = [];
let renderedKbCount = 0;
let kbRenderObserver = null;
let kbSearchTimer = null;
let selectedKbIds = new Set();
let historyTargetKbId = '';
let historyTargetKbName = '';
let versionTargetKbId = '';
let versionTargetKbName = '';
let parseScheduleRefreshTimer = null;

function getBadgeChar(name) {
    if (!name) return '?';
    return name.trim().charAt(0).toUpperCase();
}

function getBadgeColor(name) {
    const colors = [
        '#4f7cff',
        '#37c8ab',
        '#8b5cf6',
        '#f97316',
        '#10b981',
        '#f43f5e',
        '#0ea5e9'
    ];
    let hash = 0;
    for (let i = 0; i < name.length; i += 1) {
        hash = (hash * 31 + name.charCodeAt(i)) % 100000;
    }
    return colors[hash % colors.length];
}

function appToast(message, type = 'info') {
    if (window.AppUtils && typeof AppUtils.showToast === 'function') {
        AppUtils.showToast(message, type);
        return;
    }
    if (type === 'error') {
        console.error(message);
    } else {
        console.log(message);
    }
}

async function appAlert(message, title = '提示') {
    if (window.AppUtils && typeof AppUtils.showAlert === 'function') {
        await AppUtils.showAlert(message, title);
        return;
    }
    alert(message);
}

async function appConfirm(message, title = '确认') {
    if (window.AppUtils && typeof AppUtils.showConfirm === 'function') {
        return await AppUtils.showConfirm(message, title);
    }
    return confirm(message);
}

async function getJson(url, useCache = false, ttl = 15000, cacheOptions = {}) {
    if (useCache && window.AppUtils && typeof AppUtils.fetchJSONCached === 'function') {
        const { data } = await AppUtils.fetchJSONCached(url, ttl, cacheOptions);
        return data;
    }
    const response = await fetch(url);
    return await response.json();
}

async function postJson(url, payload = {}) {
    const response = await fetch(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
    });
    return await response.json();
}

function formatFileSize(size) {
    const value = Number(size || 0);
    if (value <= 0) return '0 B';
    const units = ['B', 'KB', 'MB', 'GB'];
    let idx = 0;
    let num = value;
    while (num >= 1024 && idx < units.length - 1) {
        num /= 1024;
        idx += 1;
    }
    return `${num.toFixed(num >= 10 || idx === 0 ? 0 : 1)} ${units[idx]}`;
}

function parseDocState(doc) {
    const run = String(doc?.run || doc?.run_status || '').toUpperCase();
    const progress = Number(doc?.progress || doc?.parse_percent || 0);
    if (run === 'FAILED') return { text: '失败', cls: 'bg-danger' };
    if (run === 'RUNNING' || run === 'PROCESSING') return { text: '解析中', cls: 'bg-warning text-dark' };
    if (run === 'DONE') return { text: '已完成', cls: 'bg-success' };
    if (progress > 0) return { text: `处理中 ${progress}%`, cls: 'bg-warning text-dark' };
    return { text: '待处理', cls: 'bg-secondary' };
}

function parseChunkState(doc) {
    const run = String(doc?.run || doc?.run_status || '').toUpperCase();
    const chunkTotal = Number(doc?.chunk_total || doc?.chunk_count || 0);
    let chunkDone = Number(doc?.chunk_done || 0);
    if (run === 'DONE' && chunkTotal > 0 && chunkDone <= 0) {
        chunkDone = chunkTotal;
    }
    const doneCount = Math.max(0, Math.min(chunkDone, chunkTotal));
    if (run === 'FAILED') return { text: '分块失败', cls: 'text-danger' };
    if (chunkTotal <= 0) {
        if (run === 'RUNNING' || run === 'PROCESSING') return { text: '准备分块', cls: 'text-warning' };
        return { text: '未分块', cls: 'text-muted' };
    }
    if (doneCount >= chunkTotal) return { text: `已分块 ${chunkTotal} 块`, cls: 'text-success' };
    const currentChunk = Math.min(doneCount + 1, chunkTotal);
    return { text: `分块中 ${doneCount}/${chunkTotal} · 第 ${currentChunk} 块`, cls: 'text-warning' };
}

function parseVectorState(doc) {
    const status = String(doc?.vector_status || '').toUpperCase();
    const percent = Math.max(0, Math.min(100, Number(doc?.vector_progress_percent || 0)));
    if (status === 'INDEXED' || status === 'DONE') return { text: '向量已建立', cls: 'text-success' };
    if (status === 'INDEXING') return { text: `向量化中 ${percent}%`, cls: 'text-warning' };
    if (status === 'FAILED') return { text: '向量失败', cls: 'text-danger' };
    if (status === 'UNAVAILABLE') return { text: '向量不可用', cls: 'text-danger' };
    if (status === 'PENDING') return { text: '待向量化', cls: 'text-muted' };
    if (percent > 0) return { text: `向量化中 ${percent}%`, cls: 'text-warning' };
    return { text: '向量状态未知', cls: 'text-muted' };
}

function getFilteredKnowledgeBases() {
    const keyword = (document.getElementById('kbSearchInput')?.value || '').trim().toLowerCase();
    return keyword
        ? allKnowledgeBases.filter(item => String(item.name || '').toLowerCase().includes(keyword))
        : allKnowledgeBases.slice();
}

function getSelectedKbIds() {
    return Array.from(selectedKbIds);
}

function toggleKbSelection(kbId, checked) {
    if (!kbId) return;
    if (checked) {
        selectedKbIds.add(String(kbId));
    } else {
        selectedKbIds.delete(String(kbId));
    }
    updateKbSelectionUi();
}

function toggleSelectAllKbs() {
    const checked = !!document.getElementById('selectAllKbs')?.checked;
    const ids = filteredKnowledgeBases.map(item => String(item.id || '')).filter(Boolean);
    if (checked) {
        ids.forEach(id => selectedKbIds.add(id));
    } else {
        ids.forEach(id => selectedKbIds.delete(id));
    }
    renderKbCards(true);
}

function updateKbSelectionUi() {
    const selected = getSelectedKbIds();
    const exportBtn = document.getElementById('exportSelectedKbsBtn');
    const deleteBtn = document.getElementById('deleteSelectedKbsBtn');
    if (exportBtn) exportBtn.disabled = selected.length === 0;
    if (deleteBtn) deleteBtn.disabled = selected.length === 0;
    const allIds = filteredKnowledgeBases.map(item => String(item.id || '')).filter(Boolean);
    const allSelected = allIds.length > 0 && allIds.every(id => selectedKbIds.has(id));
    const checkAll = document.getElementById('selectAllKbs');
    if (checkAll) checkAll.checked = allSelected;
}

function appendKbCardsBatch() {
    const grid = document.getElementById('knowledgeCardGrid');
    const sentinel = document.getElementById('kbLoadMoreSentinel');
    if (!filteredKnowledgeBases.length) {
        grid.innerHTML = '<div class="text-center text-muted py-5 w-100"><i class="fas fa-inbox fa-2x mb-3"></i><p>暂无知识库</p></div>';
        if (sentinel) sentinel.style.display = 'none';
        return;
    }
    const chunk = filteredKnowledgeBases.slice(renderedKbCount, renderedKbCount + KB_RENDER_STEP);
    if (!chunk.length) {
        if (sentinel) sentinel.style.display = 'none';
        return;
    }
    const html = chunk.map(item => {
        const kbId = String(item.id || '');
        const name = item.name || '未命名知识库';
        const count = Number(item.document_count || 0);
        const parsed = Number(item.parsed_doc_count || 0);
        const failed = Number(item.failed_doc_count || 0);
        const running = Number(item.running_doc_count || 0);
        const chunkDone = Number(item.chunk_done_count || 0);
        const chunkTotal = Number(item.chunk_total_count || 0);
        const countParts = [`文档 ${count}`, `已解析 ${parsed}`];
        if (running > 0) countParts.push(`解析中 ${running}`);
        if (failed > 0) countParts.push(`失败 ${failed}`);
        if (chunkTotal > 0) countParts.push(`分块 ${chunkDone}/${chunkTotal}`);
        const countText = countParts.join(' · ');
        const badgeColor = getBadgeColor(name);
        const checked = selectedKbIds.has(kbId);
        return `
        <div class="kb-card ${checked ? 'selected' : ''}" data-kb-id="${escapeHtml(kbId)}" role="button" tabindex="0" onclick="openKnowledgeDetails('${encodeURIComponent(kbId)}','${encodeURIComponent(name)}')" onkeydown="if(event.key==='Enter' || event.key===' '){event.preventDefault();openKnowledgeDetails('${encodeURIComponent(kbId)}','${encodeURIComponent(name)}');}">
            <div class="kb-select-wrap" onclick="event.stopPropagation()">
                <input type="checkbox" class="form-check-input" ${checked ? 'checked' : ''} onchange="toggleKbSelection('${escapeHtml(kbId)}', this.checked)">
            </div>
            <div class="kb-menu-wrap" data-kb-id="${escapeHtml(kbId)}">
                <button type="button" class="kb-menu-trigger" onclick="toggleKbMenu(event,'${escapeHtml(kbId)}')"><i class="fas fa-ellipsis-h"></i></button>
                <div class="kb-menu-dropdown" id="kbMenu_${escapeHtml(kbId)}">
                    <button type="button" class="kb-menu-item" onclick="openRenameModal(event,'${encodeURIComponent(kbId)}','${encodeURIComponent(name)}')"><span>重命名</span><i class="fas fa-pen"></i></button>
                    <button type="button" class="kb-menu-item" onclick="exportOneKb(event,'${encodeURIComponent(kbId)}')"><span>导出</span><i class="fas fa-file-export"></i></button>
                    <button type="button" class="kb-menu-item" onclick="openKbHistoryModalByTarget(event,'${encodeURIComponent(kbId)}','${encodeURIComponent(name)}')"><span>历史</span><i class="fas fa-history"></i></button>
                    <button type="button" class="kb-menu-item kb-menu-item-danger" onclick="deleteKnowledgeBase(event,'${encodeURIComponent(kbId)}','${encodeURIComponent(name)}')"><span>删除</span><i class="fas fa-trash"></i></button>
                </div>
            </div>
            <div class="kb-card-title">
                <span class="kb-badge" style="background:${badgeColor}">${escapeHtml(getBadgeChar(name))}</span>
                <div class="min-w-0">
                    <div class="kb-name" title="${escapeHtml(name)}">${escapeHtml(name)}</div>
                    <div class="kb-count">${countText}</div>
                    <div class="kb-time">${escapeHtml(formatDateTime(item.create_time))}</div>
                </div>
            </div>
        </div>`;
    }).join('');
    grid.insertAdjacentHTML('beforeend', html);
    renderedKbCount += chunk.length;
    updateKbSelectionUi();
    if (sentinel) sentinel.style.display = renderedKbCount < filteredKnowledgeBases.length ? 'block' : 'none';
}

function renderKbCards(reset = true) {
    const grid = document.getElementById('knowledgeCardGrid');
    if (reset) {
        filteredKnowledgeBases = getFilteredKnowledgeBases();
        renderedKbCount = 0;
        grid.innerHTML = '';
    }
    appendKbCardsBatch();
}

function scheduleRenderKbCards() {
    if (kbSearchTimer) {
        clearTimeout(kbSearchTimer);
    }
    kbSearchTimer = setTimeout(() => {
        window.requestAnimationFrame(() => renderKbCards(true));
    }, 120);
}

function initKbRenderObserver() {
    if (kbRenderObserver) {
        kbRenderObserver.disconnect();
        kbRenderObserver = null;
    }
    const sentinel = document.getElementById('kbLoadMoreSentinel');
    if (!sentinel || typeof IntersectionObserver !== 'function') return;
    kbRenderObserver = new IntersectionObserver((entries) => {
        entries.forEach(entry => {
            if (entry.isIntersecting) {
                appendKbCardsBatch();
            }
        });
    }, { root: null, rootMargin: '200px 0px', threshold: 0.01 });
    kbRenderObserver.observe(sentinel);
}

function closeKbMenus() {
    document.querySelectorAll('.kb-menu-dropdown.show').forEach(el => el.classList.remove('show'));
    document.querySelectorAll('.kb-menu-wrap.menu-open').forEach(el => el.classList.remove('menu-open'));
}

function toggleKbMenu(event, kbId) {
    event.stopPropagation();
    const menu = document.getElementById(`kbMenu_${kbId}`);
    if (!menu) return;
    const wrap = menu.closest('.kb-menu-wrap');
    const shouldOpen = !menu.classList.contains('show');
    closeKbMenus();
    if (shouldOpen) {
        menu.classList.add('show');
        wrap?.classList.add('menu-open');
    }
}

async function loadKnowledgeBases() {
    const grid = document.getElementById('knowledgeCardGrid');
    const sentinel = document.getElementById('kbLoadMoreSentinel');
    grid.innerHTML = '<div class="text-center text-muted py-5 w-100"><i class="fas fa-spinner fa-spin fa-2x mb-3 text-secondary"></i><p>加载中...</p></div>';
    if (sentinel) sentinel.style.display = 'none';
    try {
        const result = await KnowledgeBaseService.listKnowledgeBases();
        if (result.status !== 'success') {
            throw new Error(result.message || '获取知识库失败');
        }
        allKnowledgeBases = Array.isArray(result.data) ? result.data : [];
        const validIds = new Set(allKnowledgeBases.map(item => String(item.id || '')).filter(Boolean));
        selectedKbIds = new Set(Array.from(selectedKbIds).filter(id => validIds.has(id)));
        renderKbCards(true);
        const queryKbId = new URLSearchParams(window.location.search).get('kb_id');
        if (queryKbId) {
            const matched = allKnowledgeBases.find(item => String(item.id) === String(queryKbId));
            if (matched) {
                openKnowledgeDetails(encodeURIComponent(matched.id), encodeURIComponent(matched.name || matched.kb_name || '知识库'));
                const url = new URL(window.location.href);
                url.searchParams.delete('kb_id');
                window.history.replaceState(null, '', `${url.pathname}${url.search}${url.hash}`);
            }
        }
    } catch (error) {
        grid.innerHTML = `<div class="text-center text-danger py-5 w-100"><i class="fas fa-exclamation-circle fa-2x mb-3"></i><p>${escapeHtml(error.message || '加载失败')}</p></div>`;
        if (sentinel) sentinel.style.display = 'none';
    }
}

function syncRecentKbAccess(kbId, kbName) {
    if (!window.AppUtils || typeof AppUtils.saveRecentAccess !== 'function') return;
    AppUtils.saveRecentAccess('kb', {
        id: kbId,
        title: kbName || '未命名知识库',
        href: `/knowledge-base?kb_id=${encodeURIComponent(kbId)}`
    });
}

async function loadCrawledDirs(selectId = 'crawledFiles') {
    const select = document.getElementById(selectId);
    if (!select) return;
    select.innerHTML = '<option value="">加载中...</option>';
    try {
        const result = await KnowledgeBaseService.listCrawledFiles();
        const list = result.status === 'success' ? (result.data || []) : [];
        if (!list.length) {
            select.innerHTML = '<option value="">暂无可选目录</option>';
            return;
        }
        select.innerHTML = list.map(item => {
            const display = item.parent_dir ? `${item.parent_dir} / ${item.name} (${item.file_count})` : `${item.name} (${item.file_count})`;
            return `<option value="${escapeHtml(item.path)}">${escapeHtml(display)}</option>`;
        }).join('');
    } catch (_) {
        select.innerHTML = '<option value="">加载目录失败</option>';
    }
}

function openKbCreateModal() {
    const modalEl = document.getElementById('kbCreateModal');
    const modal = bootstrap.Modal.getOrCreateInstance(modalEl);
    document.getElementById('kbName').value = '';
    document.getElementById('knowledgeFile').value = '';
    loadCrawledDirs('crawledFiles');
    modal.show();
}

function triggerKbImport() {
    const input = document.getElementById('kbImportFileInput');
    if (!input) return;
    input.value = '';
    input.click();
}

async function importKnowledgeBaseFromFile(inputEl) {
    const file = inputEl?.files?.[0];
    if (!file) return;
    const formData = new FormData();
    formData.append('file', file);
    try {
        const result = await KnowledgeBaseService.importKnowledgeBase(formData);
        if (result.status !== 'success') {
            throw new Error(result.message || '导入失败');
        }
        if (window.AppUtils && typeof AppUtils.invalidateCache === 'function') {
            AppUtils.invalidateCache(KnowledgeBaseService.routes.list);
        }
        await loadKnowledgeBases();
        appToast(result.message || '导入成功', 'success');
    } catch (error) {
        await appAlert(error.message || '导入失败', '导入失败');
    }
}

async function openBatchUploadModal() {
    const selected = getSelectedKbIds();
    if (!selected.length) {
        await appAlert('请先选择至少一个知识库');
        return;
    }
    document.getElementById('batchUploadTargetText').textContent = `已选择 ${selected.length} 个知识库`;
    const fileInput = document.getElementById('batchKnowledgeFile');
    if (fileInput) fileInput.value = '';
    await loadCrawledDirs('batchCrawledFiles');
    bootstrap.Modal.getOrCreateInstance(document.getElementById('kbBatchUploadModal')).show();
}

async function submitBatchUpload() {
    const selected = getSelectedKbIds();
    if (!selected.length) {
        await appAlert('请先选择知识库');
        return;
    }
    const fileInput = document.getElementById('batchKnowledgeFile');
    const select = document.getElementById('batchCrawledFiles');
    const selectedDirs = Array.from(select?.selectedOptions || []).map(opt => opt.value).filter(Boolean);
    if ((!fileInput?.files || fileInput.files.length === 0) && selectedDirs.length === 0) {
        await appAlert('请至少选择一个目录或上传一个文件');
        return;
    }
    const formData = new FormData();
    selected.forEach(id => formData.append('kb_ids', id));
    selectedDirs.forEach(dir => formData.append('crawled_dirs', dir));
    Array.from(fileInput.files || []).forEach(file => formData.append('files', file));
    try {
        const result = await KnowledgeBaseService.batchUpload(formData);
        if (result.status !== 'success') {
            throw new Error(result.message || '批量上传失败');
        }
        bootstrap.Modal.getOrCreateInstance(document.getElementById('kbBatchUploadModal')).hide();
        if (window.AppUtils && typeof AppUtils.invalidateCache === 'function') {
            AppUtils.invalidateCache(KnowledgeBaseService.routes.list);
            AppUtils.invalidateCache(KnowledgeBaseService.routes.crawledFiles);
        }
        await loadKnowledgeBases();
        appToast(result.message || '批量上传成功', 'success');
    } catch (error) {
        await appAlert(error.message || '批量上传失败', '批量上传失败');
    }
}

async function deleteSelectedKbs() {
    const selected = getSelectedKbIds();
    if (!selected.length) {
        await appAlert('请先选择知识库');
        return;
    }
    const ok = await appConfirm(`确定删除选中的 ${selected.length} 个知识库吗？此操作不可恢复。`, '批量删除确认');
    if (!ok) return;
    try {
        const result = await KnowledgeBaseService.batchDelete(selected);
        if (result.status !== 'success') {
            throw new Error(result.message || '批量删除失败');
        }
        selectedKbIds = new Set();
        if (window.AppUtils && typeof AppUtils.invalidateCache === 'function') {
            AppUtils.invalidateCache(KnowledgeBaseService.routes.list);
        }
        await loadKnowledgeBases();
        appToast(result.message || '批量删除成功', 'success');
    } catch (error) {
        await appAlert(error.message || '批量删除失败', '批量删除失败');
    }
}

async function exportSelectedKbs() {
    const selected = getSelectedKbIds();
    if (!selected.length) {
        await appAlert('请先选择知识库');
        return;
    }
    try {
        const response = await KnowledgeBaseService.batchExport(selected);
        if (!response.ok) {
            let message = '导出失败';
            try {
                const payload = await response.json();
                message = payload.message || message;
            } catch (_) {}
            throw new Error(message);
        }
        const blob = await response.blob();
        const url = URL.createObjectURL(blob);
        const anchor = document.createElement('a');
        anchor.href = url;
        anchor.download = `knowledge_bases_export_${Date.now()}.zip`;
        document.body.appendChild(anchor);
        anchor.click();
        anchor.remove();
        URL.revokeObjectURL(url);
        appToast('导出任务已完成', 'success');
    } catch (error) {
        await appAlert(error.message || '导出失败', '导出失败');
    }
}

function exportOneKb(event, encodedKbId) {
    event.stopPropagation();
    const kbId = decodeURIComponent(encodedKbId || '');
    closeKbMenus();
    if (!kbId) return;
    const anchor = document.createElement('a');
    anchor.href = KnowledgeBaseService.exportUrl(kbId);
    anchor.style.display = 'none';
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
}

async function uploadKnowledgeFiles() {
    const kbName = (document.getElementById('kbName').value || '').trim();
    if (!kbName) {
        await appAlert('请输入知识库名称');
        return;
    }
    const fileInput = document.getElementById('knowledgeFile');
    const select = document.getElementById('crawledFiles');
    const selectedDirs = Array.from(select.selectedOptions || []).map(opt => opt.value).filter(Boolean);
    if ((!fileInput.files || fileInput.files.length === 0) && selectedDirs.length === 0) {
        await appAlert('请至少选择一个目录或上传一个文件');
        return;
    }
    const formData = new FormData();
    formData.append('kb_name', kbName);
    selectedDirs.forEach(dir => formData.append('crawled_dirs', dir));
    Array.from(fileInput.files || []).forEach(file => formData.append('files', file));
    try {
        const result = await KnowledgeBaseService.createKnowledgeBase(formData);
        if (result.status !== 'success') {
            throw new Error(result.message || '上传失败');
        }
        bootstrap.Modal.getOrCreateInstance(document.getElementById('kbCreateModal')).hide();
        if (window.AppUtils && typeof AppUtils.invalidateCache === 'function') {
            AppUtils.invalidateCache(KnowledgeBaseService.routes.list);
            AppUtils.invalidateCache(KnowledgeBaseService.routes.crawledFiles);
        }
        await loadKnowledgeBases();
        appToast(result.message || '上传成功', 'success');
    } catch (error) {
        await appAlert(error.message || '上传失败', '上传失败');
    }
}

async function openKnowledgeDetails(encodedKbId, encodedKbName) {
    const kbId = decodeURIComponent(encodedKbId || '');
    const kbName = decodeURIComponent(encodedKbName || '');
    syncRecentKbAccess(kbId, kbName);
    currentKbId = kbId;
    currentKbName = kbName || '';
    currentDocPage = 1;
    document.getElementById('modalKbName').textContent = kbName || '知识库详情';
    document.getElementById('modalDocCount').textContent = '加载中...';
    document.getElementById('docListBody').innerHTML = '<div class="kb-doc-empty">加载中...</div>';
    document.getElementById('parseScheduleStatusText').textContent = '定时解析状态加载中...';
    bootstrap.Modal.getOrCreateInstance(document.getElementById('kbDetailsModal')).show();
    await refreshParseScheduleStatus();
    await loadKbDocs(1);
}

function openKbHistoryModalByTarget(event, encodedKbId, encodedKbName) {
    event.stopPropagation();
    const kbId = decodeURIComponent(encodedKbId || '');
    const kbName = decodeURIComponent(encodedKbName || '');
    closeKbMenus();
    if (!kbId) return;
    historyTargetKbId = kbId;
    historyTargetKbName = kbName || '知识库';
    document.getElementById('kbHistoryTitle').textContent = `历史记录 · ${historyTargetKbName}`;
    bootstrap.Modal.getOrCreateInstance(document.getElementById('kbHistoryModal')).show();
    refreshKbHistory();
}

function openKbHistoryModal() {
    if (!currentKbId) return;
    historyTargetKbId = currentKbId;
    historyTargetKbName = currentKbName || '知识库';
    document.getElementById('kbHistoryTitle').textContent = `历史记录 · ${historyTargetKbName}`;
    bootstrap.Modal.getOrCreateInstance(document.getElementById('kbHistoryModal')).show();
    refreshKbHistory();
}

async function refreshKbHistory() {
    if (!historyTargetKbId) return;
    const list = document.getElementById('kbHistoryList');
    const summary = document.getElementById('kbHistorySummary');
    list.innerHTML = '加载中...';
    summary.textContent = '加载中...';
    try {
        const result = await KnowledgeBaseService.listHistory(historyTargetKbId, 100);
        if (result.status !== 'success') {
            throw new Error(result.message || '获取历史失败');
        }
        const rows = Array.isArray(result.data) ? result.data : [];
        summary.textContent = `共 ${rows.length} 条记录`;
        if (!rows.length) {
            list.innerHTML = '<div class="text-muted py-3 text-center">暂无历史记录</div>';
            return;
        }
        list.innerHTML = rows.map(row => {
            const evt = row.event_type || '-';
            const when = row.time_str || formatDateTime(row.timestamp);
            const versionText = row.version_id ? ` · 版本 ${escapeHtml(row.version_id)}` : '';
            return `<div class="border rounded px-3 py-2 mb-2"><div class="fw-semibold">${escapeHtml(evt)}${versionText}</div><div class="text-muted">${escapeHtml(when)}</div></div>`;
        }).join('');
    } catch (error) {
        summary.textContent = '加载失败';
        list.innerHTML = `<div class="text-danger py-3 text-center">${escapeHtml(error.message || '加载失败')}</div>`;
    }
}

function openKbVersionModal() {
    if (!currentKbId) return;
    versionTargetKbId = currentKbId;
    versionTargetKbName = currentKbName || '知识库';
    document.getElementById('kbVersionTitle').textContent = `版本管理 · ${versionTargetKbName}`;
    document.getElementById('kbVersionLabelInput').value = '';
    bootstrap.Modal.getOrCreateInstance(document.getElementById('kbVersionModal')).show();
    refreshKbVersions();
}

async function refreshKbVersions() {
    if (!versionTargetKbId) return;
    const list = document.getElementById('kbVersionList');
    const summary = document.getElementById('kbVersionSummary');
    list.innerHTML = '加载中...';
    summary.textContent = '加载中...';
    try {
        const result = await KnowledgeBaseService.listVersions(versionTargetKbId, 100);
        if (result.status !== 'success') {
            throw new Error(result.message || '获取版本失败');
        }
        const rows = Array.isArray(result.data) ? result.data : [];
        summary.textContent = `共 ${rows.length} 个版本`;
        if (!rows.length) {
            list.innerHTML = '<div class="text-muted py-3 text-center">暂无版本快照</div>';
            return;
        }
        list.innerHTML = rows.map(row => {
            const vid = row.version_id || '-';
            const action = row.action || '-';
            const time = row.time_str || '-';
            const docs = Number(row.doc_count || 0);
            return `<div class="border rounded px-3 py-2 mb-2"><div class="fw-semibold">${escapeHtml(vid)}</div><div class="text-muted">${escapeHtml(action)} · ${escapeHtml(time)} · 文档 ${docs}</div></div>`;
        }).join('');
    } catch (error) {
        summary.textContent = '加载失败';
        list.innerHTML = `<div class="text-danger py-3 text-center">${escapeHtml(error.message || '加载失败')}</div>`;
    }
}

async function createKbVersionSnapshot() {
    if (!versionTargetKbId) return;
    const label = (document.getElementById('kbVersionLabelInput')?.value || '').trim();
    try {
        const result = await KnowledgeBaseService.createVersion(versionTargetKbId, label);
        if (result.status !== 'success') {
            throw new Error(result.message || '创建版本失败');
        }
        appToast(result.message || '版本快照已创建', 'success');
        await refreshKbVersions();
        await refreshKbHistory();
    } catch (error) {
        await appAlert(error.message || '创建版本失败');
    }
}

function invalidateCurrentKbDocsCache() {
    if (!currentKbId || !window.AppUtils || typeof AppUtils.invalidateCache !== 'function') return;
    AppUtils.invalidateCache(`/api/knowledge-bases/${encodeURIComponent(currentKbId)}/documents`);
}

async function loadKbDocs(page = 1, options = {}) {
    if (!currentKbId) return;
    currentDocPage = Math.max(1, page);
    try {
        const result = await KnowledgeBaseService.listDocuments(currentKbId, currentDocPage, DOCS_PAGE_SIZE);
        if (result.status !== 'success') {
            throw new Error(result.message || '获取文档失败');
        }
        const data = result.data || {};
        currentKbDocs = Array.isArray(data.docs) ? data.docs : [];
        currentDocTotal = Number(data.total || currentKbDocs.length || 0);
        renderDocTable();
    } catch (error) {
        document.getElementById('docListBody').innerHTML = `<div class="kb-doc-empty text-danger">${escapeHtml(error.message || '加载失败')}</div>`;
    }
}

function renderDocTable() {
    const body = document.getElementById('docListBody');
    const totalPages = Math.max(1, Math.ceil(currentDocTotal / DOCS_PAGE_SIZE));
    if (currentKbDocs.length === 0) {
        body.innerHTML = '<div class="kb-doc-empty">暂无文档</div>';
    } else {
        body.innerHTML = currentKbDocs.map(doc => {
            const docId = String(doc.id || '');
            const name = doc.name || doc.filename || '-';
            const ext = (name.split('.').pop() || '').toUpperCase();
            const runState = parseDocState(doc);
            const chunkState = parseChunkState(doc);
            const vectorState = parseVectorState(doc);
            const vectorStatus = String(doc.vector_status || '').toUpperCase();
            const shouldShowWarning = !!doc.parse_warning && !['INDEXED', 'DONE'].includes(vectorStatus);
            const parseHint = String(doc.parse_error || (shouldShowWarning ? doc.parse_warning : '') || '').trim();
            const parseHintCls = doc.parse_error ? 'text-danger' : 'text-warning';
            const parseHintHtml = parseHint ? `<div class="kb-doc-meta ${parseHintCls}" title="${escapeHtml(parseHint)}">${escapeHtml(parseHint)}</div>` : '';
            const enabled = String(doc.status || '0') === '1';
            const progress = Math.max(0, Math.min(100, Number(doc.parse_percent || doc.progress || 0)));
            const chunkDone = Number(doc.chunk_done || 0);
            const run = String(doc.run || doc.run_status || '').toUpperCase();
            const chunkTotal = Number((run === 'RUNNING' || run === 'PROCESSING') ? (doc.chunk_total || 0) : (doc.chunk_total || doc.chunk_count || 0));
            const doneCount = Math.max(0, Math.min(chunkDone, chunkTotal));
            const progressText = chunkTotal > 0
                ? (doneCount < chunkTotal ? `${doneCount}/${chunkTotal} · 第 ${Math.min(doneCount + 1, chunkTotal)} 块处理中` : `${doneCount}/${chunkTotal} (${progress}%)`)
                : `${progress}%`;
            const progressWidth = chunkTotal > 0 ? Math.max(progress, Math.floor((doneCount * 100) / Math.max(chunkTotal, 1))) : progress;
            const progressBarCls = runState.cls.includes('danger')
                ? 'bg-danger'
                : runState.cls.includes('warning')
                    ? 'bg-warning'
                    : 'bg-success';
            const isPdf = String(name).toLowerCase().endsWith('.pdf');
            const previewBtn = isPdf
                ? `<button class="btn btn-sm btn-outline-primary" onclick="previewKbDoc('${encodeURIComponent(docId)}','${encodeURIComponent(name)}')">预览</button>`
                : '<button class="btn btn-sm btn-outline-secondary" disabled>预览</button>';
            const encodedDocId = encodeURIComponent(docId);
            const encodedDocName = encodeURIComponent(name);
            const isRunning = run === 'RUNNING' || run === 'PROCESSING';
            const parseBtnHtml = isRunning
                ? `<button class="btn btn-sm btn-outline-warning" onclick="parseSingleDoc('${encodedDocId}')">重试解析</button>`
                : `<button class="btn btn-sm btn-outline-success" onclick="parseSingleDoc('${encodedDocId}')">解析</button>`;
            return `<div class="kb-doc-row">
                <div><input type="checkbox" class="form-check-input doc-select" value="${escapeHtml(docId)}"></div>
                <div>
                    <div class="kb-doc-name" title="${escapeHtml(name)}">${escapeHtml(name)}</div>
                    <div class="kb-doc-meta ${escapeHtml(chunkState.cls)}">${escapeHtml(`${runState.text} · ${chunkState.text}`)}</div>
                    <div class="kb-doc-meta ${escapeHtml(vectorState.cls)}">${escapeHtml(vectorState.text)}</div>
                    ${parseHintHtml}
                </div>
                <div class="kb-doc-meta">${escapeHtml(ext || '-')}</div>
                <div class="kb-doc-meta">${escapeHtml(formatFileSize(doc.size))}</div>
                <div class="kb-doc-progress">
                    <div class="progress">
                        <div class="progress-bar ${progressBarCls}" style="width:${progressWidth}%"></div>
                    </div>
                    <div class="kb-doc-progress-text">${progressText}</div>
                </div>
                <div>
                    <div class="form-check form-switch kb-doc-switch">
                        <input class="form-check-input" type="checkbox" ${enabled ? 'checked' : ''} onchange="toggleDocStatus('${encodedDocId}', this.checked)">
                    </div>
                </div>
                <div class="kb-doc-meta">${escapeHtml(formatDateTime(doc.create_time || doc.create_date || doc.update_time))}</div>
                <div class="kb-doc-row-actions">
                    ${previewBtn}
                    ${parseBtnHtml}
                    <button class="btn btn-sm btn-outline-danger" onclick="deleteSingleDoc('${encodedDocId}','${encodedDocName}')">删除</button>
                </div>
            </div>`;
        }).join('');
    }
    document.getElementById('modalDocCount').textContent = `共 ${currentDocTotal} 个文档`;
    document.getElementById('docPaginationText').textContent = `第 ${currentDocPage} / ${totalPages} 页`;
    document.getElementById('docPrevPageBtn').disabled = currentDocPage <= 1;
    document.getElementById('docNextPageBtn').disabled = currentDocPage >= totalPages;
    const selectAll = document.getElementById('selectAllDocs');
    if (selectAll) selectAll.checked = false;
}

function getSelectedDocIds() {
    return Array.from(document.querySelectorAll('#docListBody .doc-select:checked')).map(el => el.value).filter(Boolean);
}

function toggleSelectAllDocs() {
    const checked = !!document.getElementById('selectAllDocs')?.checked;
    document.querySelectorAll('#docListBody .doc-select').forEach(el => { el.checked = checked; });
}

function changeDocPage(delta) {
    const totalPages = Math.max(1, Math.ceil(currentDocTotal / DOCS_PAGE_SIZE));
    const nextPage = Math.min(totalPages, Math.max(1, currentDocPage + Number(delta || 0)));
    if (nextPage !== currentDocPage) {
        loadKbDocs(nextPage);
    }
}

function refreshKbDocs() {
    invalidateCurrentKbDocsCache();
    loadKbDocs(currentDocPage, { forceRefresh: true, allowStale: false });
}

async function parseSelectedDocs() {
    if (!currentKbId) return;
    const selectedIds = getSelectedDocIds();
    if (!selectedIds.length) {
        await appAlert('请先选择文档');
        return;
    }
    await startParseTask(selectedIds);
}

async function startParseTask(docIds = [], options = {}) {
    if (!currentKbId) return;
    if (parseRequestPending) {
        appToast('解析请求处理中，请稍候', 'warning');
        return;
    }
    parseRequestPending = true;
    try {
        const result = await KnowledgeBaseService.parseDocuments(currentKbId, docIds, options);
        if (result.status !== 'success') {
            throw new Error(result.message || '解析请求失败');
        }
        invalidateCurrentKbDocsCache();
        if (window.AppUtils && typeof AppUtils.invalidateCache === 'function') {
            AppUtils.invalidateCache(KnowledgeBaseService.routes.list);
        }
        currentParseTask = result.data || null;
        appToast(result.message || '已开始解析', 'success');
        if (currentParseTask && currentParseTask.task_id) {
            startParsePolling(currentParseTask.task_id);
        } else {
            setTimeout(() => loadKbDocs(currentDocPage), 1500);
        }
    } catch (error) {
        await appAlert(error.message || '解析请求失败', '解析失败');
    } finally {
        parseRequestPending = false;
    }
}
async function parseSingleDoc(encodedDocId) {
    const docId = decodeURIComponent(encodedDocId || '');
    if (!docId) return;
    await startParseTask([docId], { forceRestart: true });
}

function renderParseScheduleStatus(schedule) {
    const statusEl = document.getElementById('parseScheduleStatusText');
    if (!statusEl) return;
    if (!schedule || !schedule.enabled) {
        statusEl.textContent = '定时解析未开启';
        return;
    }
    const interval = Number(schedule.interval_minutes || 0);
    const batchSize = Number(schedule.batch_size || 0);
    const nextIn = Number(schedule.next_run_in_seconds || 0);
    const nextText = nextIn > 0 ? `${nextIn} 秒后执行` : '即将执行';
    const lastMsg = String(schedule.last_message || '运行中');
    statusEl.textContent = `已开启：每 ${interval} 分钟解析 ${batchSize} 篇，${nextText}，${lastMsg}`;
}

function parseScheduleErrorMessage(error, fallback) {
    const statusCode = Number(error && error.status);
    const message = String(error && error.message || '');
    if (statusCode === 404 || message.includes('404')) {
        return '定时解析接口未生效，请重启后端服务后重试';
    }
    return message || fallback;
}

async function refreshParseScheduleStatus() {
    if (!currentKbId) return;
    try {
        const result = await KnowledgeBaseService.getParsingSchedule(currentKbId);
        if (result.status !== 'success') {
            throw new Error(result.message || '获取定时状态失败');
        }
        const data = result.data || {};
        const intervalInput = document.getElementById('parseScheduleInterval');
        const batchInput = document.getElementById('parseScheduleBatchSize');
        if (intervalInput && Number(data.interval_minutes || 0) > 0) {
            intervalInput.value = String(Math.max(1, Math.round(Number(data.interval_minutes))));
        }
        if (batchInput && Number(data.batch_size || 0) > 0) {
            batchInput.value = String(Math.max(1, Math.round(Number(data.batch_size))));
        }
        renderParseScheduleStatus(data);
    } catch (error) {
        renderParseScheduleStatus(null);
    }
}

async function startParseSchedule() {
    if (!currentKbId) return;
    const intervalMinutes = Number(document.getElementById('parseScheduleInterval')?.value || 1);
    const batchSize = Number(document.getElementById('parseScheduleBatchSize')?.value || 4);
    if (!Number.isFinite(intervalMinutes) || intervalMinutes <= 0) {
        await appAlert('请输入有效的定时分钟数');
        return;
    }
    if (!Number.isFinite(batchSize) || batchSize <= 0) {
        await appAlert('请输入有效的每轮解析篇数');
        return;
    }
    try {
        const result = await KnowledgeBaseService.setParsingSchedule(currentKbId, intervalMinutes, batchSize);
        if (result.status !== 'success') {
            throw new Error(result.message || '启动定时解析失败');
        }
        renderParseScheduleStatus(result.data || {});
        appToast(result.message || '定时解析已启动', 'success');
        if (parseScheduleRefreshTimer) clearInterval(parseScheduleRefreshTimer);
        parseScheduleRefreshTimer = setInterval(refreshParseScheduleStatus, 3000);
    } catch (error) {
        await appAlert(parseScheduleErrorMessage(error, '启动定时解析失败'));
    }
}

async function stopParseSchedule() {
    if (!currentKbId) return;
    try {
        const result = await KnowledgeBaseService.stopParsingSchedule(currentKbId);
        if (result.status !== 'success') {
            throw new Error(result.message || '停止定时解析失败');
        }
        renderParseScheduleStatus(result.data || null);
        appToast(result.message || '定时解析已停止', 'success');
    } catch (error) {
        await appAlert(parseScheduleErrorMessage(error, '停止定时解析失败'));
    }
}

async function setSelectedDocsStatus(enabled) {
    if (!currentKbId) return;
    const selectedIds = getSelectedDocIds();
    if (!selectedIds.length) {
        await appAlert('请先选择文档');
        return;
    }
    const result = await KnowledgeBaseService.updateDocumentsStatus(currentKbId, selectedIds, enabled);
    if (result.status !== 'success') {
        throw new Error(result.message || '操作失败');
    }
    invalidateCurrentKbDocsCache();
    if (window.AppUtils && typeof AppUtils.invalidateCache === 'function') {
        AppUtils.invalidateCache(KnowledgeBaseService.routes.list);
    }
    appToast(result.message || '操作成功', 'success');
    await loadKbDocs(currentDocPage, { forceRefresh: true, allowStale: false });
}

async function enableSelectedDocs() {
    try {
        await setSelectedDocsStatus(true);
    } catch (error) {
        await appAlert(error.message || '批量启用失败');
    }
}

async function disableSelectedDocs() {
    try {
        await setSelectedDocsStatus(false);
    } catch (error) {
        await appAlert(error.message || '批量禁用失败');
    }
}

async function toggleDocStatus(encodedDocId, enabled) {
    if (!currentKbId) return;
    const docId = decodeURIComponent(encodedDocId || '');
    if (!docId) return;
    try {
        const result = await KnowledgeBaseService.updateDocumentsStatus(currentKbId, [docId], enabled);
        if (result.status !== 'success') {
            throw new Error(result.message || '状态更新失败');
        }
        invalidateCurrentKbDocsCache();
        if (window.AppUtils && typeof AppUtils.invalidateCache === 'function') {
            AppUtils.invalidateCache(KnowledgeBaseService.routes.list);
        }
        appToast(result.message || '状态已更新', 'success');
        await loadKbDocs(currentDocPage, { forceRefresh: true, allowStale: false });
    } catch (error) {
        await appAlert(error.message || '状态更新失败');
        invalidateCurrentKbDocsCache();
        await loadKbDocs(currentDocPage, { forceRefresh: true, allowStale: false });
    }
}

async function deleteSelectedDocs() {
    if (!currentKbId) return;
    const selectedIds = getSelectedDocIds();
    if (!selectedIds.length) {
        await appAlert('请先选择文档');
        return;
    }
    const ok = await appConfirm(`确定删除选中的 ${selectedIds.length} 个文档吗？`, '删除确认');
    if (!ok) return;
    try {
        const result = await KnowledgeBaseService.deleteDocuments(currentKbId, selectedIds);
        if (result.status !== 'success') {
            throw new Error(result.message || '删除失败');
        }
        invalidateCurrentKbDocsCache();
        if (window.AppUtils && typeof AppUtils.invalidateCache === 'function') {
            AppUtils.invalidateCache(KnowledgeBaseService.routes.list);
        }
        appToast(result.message || '删除成功', 'success');
        await loadKbDocs(currentDocPage, { forceRefresh: true, allowStale: false });
        await loadKnowledgeBases();
    } catch (error) {
        await appAlert(error.message || '删除失败', '删除失败');
    }
}

async function deleteSingleDoc(encodedDocId, encodedDocName) {
    if (!currentKbId) return;
    const docId = decodeURIComponent(encodedDocId || '');
    const docName = decodeURIComponent(encodedDocName || '');
    if (!docId) return;
    const ok = await appConfirm(`确定删除文档「${docName || docId}」吗？`, '删除确认');
    if (!ok) return;
    try {
        const result = await KnowledgeBaseService.deleteDocuments(currentKbId, [docId]);
        if (result.status !== 'success') {
            throw new Error(result.message || '删除失败');
        }
        invalidateCurrentKbDocsCache();
        if (window.AppUtils && typeof AppUtils.invalidateCache === 'function') {
            AppUtils.invalidateCache(KnowledgeBaseService.routes.list);
        }
        appToast(result.message || '删除成功', 'success');
        await loadKbDocs(currentDocPage, { forceRefresh: true, allowStale: false });
        await loadKnowledgeBases();
    } catch (error) {
        await appAlert(error.message || '删除失败', '删除失败');
    }
}

function startParsePolling(taskId) {
    let pollErrorCount = 0;
    const refreshDocs = async () => {
        try {
            await loadKbDocs(currentDocPage);
        } catch (_) {}
    };
    if (parsePollTimer) {
        clearInterval(parsePollTimer);
        parsePollTimer = null;
    }
    parsePollTick = 0;
    refreshDocs();
    parsePollTimer = setInterval(async () => {
        try {
            const result = await KnowledgeBaseService.parseTaskProgress(currentKbId, taskId);
            pollErrorCount = 0;
            if (result.status !== 'success') {
                return;
            }
            const data = result.data || {};
            const progress = data.progress || {};
            const done = Number(progress.done || 0);
            const total = Number(progress.total || 0);
            const chunkDone = Number(progress.chunk_done || 0);
            const chunkTotal = Number(progress.chunk_total || 0);
            const percent = Math.max(0, Math.min(100, Number(progress.percent || 0)));
            const state = String(data.state || '');
            const docPercent = total > 0 ? Math.floor((Math.max(0, done) * 100) / Math.max(1, total)) : 0;
            const displayPercent = Math.max(percent, docPercent);
            if (chunkTotal > 0) {
                document.getElementById('modalDocCount').textContent = `解析进度 ${chunkDone}/${chunkTotal} 块 (${displayPercent}%)`;
            } else if (total > 0) {
                const docLabel = (state === 'running' || state === 'queued') ? `文档 ${done}/${total}` : `${done}/${total}`;
                document.getElementById('modalDocCount').textContent = `解析进度 ${docLabel} (${displayPercent}%)`;
            }
            if (state === 'running' || state === 'queued') {
                parsePollTick += 1;
                await refreshDocs();
                if (parsePollTick % 2 === 0) {
                    await loadKnowledgeBases();
                }
            }
            if (['completed', 'completed_with_errors', 'failed'].includes(state)) {
                clearInterval(parsePollTimer);
                parsePollTimer = null;
                await refreshDocs();
                await loadKnowledgeBases();
                appToast(data.message || '解析完成', state === 'failed' ? 'error' : 'success');
            }
        } catch (error) {
            pollErrorCount += 1;
            const statusCode = Number(error && error.status);
            const message = String(error && error.message || '');
            if (statusCode === 404 || message.includes('任务不存在')) {
                clearInterval(parsePollTimer);
                parsePollTimer = null;
                await refreshDocs();
                await loadKnowledgeBases();
                appToast('解析任务不存在，请重新点击解析', 'warning');
                return;
            }
            if (pollErrorCount >= 4) {
                clearInterval(parsePollTimer);
                parsePollTimer = null;
                appToast('解析进度获取失败，请稍后重试', 'error');
            }
        }
    }, 1500);
}

async function previewKbDoc(encodedDocId, encodedDocName) {
    if (!currentKbId) return;
    const docId = decodeURIComponent(encodedDocId || '');
    const docName = decodeURIComponent(encodedDocName || '');
    document.getElementById('pdfPreviewTitle').textContent = `PDF预览 · ${docName || ''}`;
    document.getElementById('pdfPreviewFrame').src = `${KnowledgeBaseService.previewDocumentUrl(currentKbId, docId)}#toolbar=1`;
    bootstrap.Modal.getOrCreateInstance(document.getElementById('pdfPreviewModal')).show();
}

function openRenameModal(event, encodedKbId, encodedKbName) {
    event.stopPropagation();
    const kbId = decodeURIComponent(encodedKbId || '');
    const kbName = decodeURIComponent(encodedKbName || '');
    renameTargetKbId = kbId;
    renameCurrentKbName = kbName;
    document.getElementById('kbRenameInput').value = kbName;
    closeKbMenus();
    bootstrap.Modal.getOrCreateInstance(document.getElementById('kbRenameModal')).show();
}

async function submitRenameKnowledgeBase() {
    if (!renameTargetKbId) return;
    const newName = (document.getElementById('kbRenameInput').value || '').trim();
    if (!newName) {
        await appAlert('请输入新的知识库名称');
        return;
    }
    if (newName === renameCurrentKbName) {
        bootstrap.Modal.getOrCreateInstance(document.getElementById('kbRenameModal')).hide();
        return;
    }
    try {
        const result = await KnowledgeBaseService.renameKnowledgeBase(renameTargetKbId, newName);
        if (result.status !== 'success') {
            throw new Error(result.message || '重命名失败');
        }
        bootstrap.Modal.getOrCreateInstance(document.getElementById('kbRenameModal')).hide();
        if (window.AppUtils && typeof AppUtils.invalidateCache === 'function') {
            AppUtils.invalidateCache(KnowledgeBaseService.routes.list);
        }
        await loadKnowledgeBases();
        appToast(result.message || '重命名成功', 'success');
    } catch (error) {
        await appAlert(error.message || '重命名失败');
    }
}

async function deleteKnowledgeBase(event, encodedKbId, encodedKbName) {
    event.stopPropagation();
    const kbId = decodeURIComponent(encodedKbId || '');
    const kbName = decodeURIComponent(encodedKbName || '');
    closeKbMenus();
    const ok = await appConfirm(`确定删除知识库「${kbName}」吗？删除后不可恢复。`, '删除确认');
    if (!ok) return;
    try {
        const result = await KnowledgeBaseService.deleteKnowledgeBase(kbId);
        if (result.status !== 'success') {
            throw new Error(result.message || '删除失败');
        }
        if (window.AppUtils && typeof AppUtils.invalidateCache === 'function') {
            AppUtils.invalidateCache(KnowledgeBaseService.routes.list);
        }
        if (currentKbId === kbId) {
            bootstrap.Modal.getOrCreateInstance(document.getElementById('kbDetailsModal')).hide();
            currentKbId = null;
            currentKbName = '';
        }
        selectedKbIds.delete(kbId);
        await loadKnowledgeBases();
        appToast(result.message || '删除成功', 'success');
    } catch (error) {
        await appAlert(error.message || '删除失败', '删除失败');
    }
}

document.addEventListener('click', closeKbMenus);
document.addEventListener('DOMContentLoaded', () => {
    initKbRenderObserver();
    document.getElementById('kbSearchInput')?.addEventListener('input', scheduleRenderKbCards);
    document.getElementById('pdfPreviewModal')?.addEventListener('hidden.bs.modal', () => {
        document.getElementById('pdfPreviewFrame').src = '';
    });
    document.getElementById('kbDetailsModal')?.addEventListener('shown.bs.modal', () => {
        if (parseScheduleRefreshTimer) clearInterval(parseScheduleRefreshTimer);
        parseScheduleRefreshTimer = setInterval(refreshParseScheduleStatus, 3000);
        refreshParseScheduleStatus();
    });
    document.getElementById('kbDetailsModal')?.addEventListener('hidden.bs.modal', () => {
        if (parseScheduleRefreshTimer) {
            clearInterval(parseScheduleRefreshTimer);
            parseScheduleRefreshTimer = null;
        }
    });
    loadKnowledgeBases();
});