let allFiles = [];
let filteredFiles = [];
let currentPage = 1;
let pageSize = 50;
let subFileModalState = {
    list: [],
    page: 1,
    pageSize: 10,
    title: ''
};
let uploadKbState = {
    topDir: '',
    subDir: '',
    relPath: ''
};

// 保持原有的 JS 函数，修改 renderTable 为 renderGrid

function toggleAddMenu(event) {
    event.stopPropagation();
    const menu = document.getElementById('addFileMenu');
    menu.classList.toggle('show');
}

function hideAddMenu() {
    const menu = document.getElementById('addFileMenu');
    menu.classList.remove('show');
}

function setFolderError(message) {
    const input = document.getElementById('folderNameInput');
    const error = document.getElementById('folderNameError');
    error.textContent = message || '';
    input.classList.toggle('invalid', !!message);
}

function setFolderSubmitting(isSubmitting) {
    const submitBtn = document.getElementById('folderSubmitBtn');
    submitBtn.disabled = !!isSubmitting;
    submitBtn.textContent = isSubmitting ? '创建中...' : '确认';
}

function getSubDirFromPath(path, topDir) {
    const parts = String(path || '').split(/[\\/]/).filter(Boolean);
    if (parts.length >= 3 && parts[0] === topDir) return parts[1];
    return '根目录';
}

function getBadgeChar(name) {
    const text = String(name || '').trim();
    return text ? text.charAt(0).toUpperCase() : '目';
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

function getSoftCardTone(name) {
    const tones = [
        { bg: '#f8fafc', border: '#e2e8f0' },
        { bg: '#f0f9ff', border: '#bae6fd' },
        { bg: '#ecfeff', border: '#a5f3fc' },
        { bg: '#f0fdf4', border: '#bbf7d0' },
        { bg: '#fefce8', border: '#fef08a' },
        { bg: '#fff7ed', border: '#fed7aa' },
        { bg: '#fff1f2', border: '#fecdd3' },
        { bg: '#f5f3ff', border: '#ddd6fe' }
    ];
    let hash = 0;
    const text = String(name || '');
    for (let i = 0; i < text.length; i += 1) {
        hash = (hash * 31 + text.charCodeAt(i)) % 100000;
    }
    return tones[hash % tones.length];
}

function formatSize(bytes) {
    if (!bytes && bytes !== 0) return '-';
    if (bytes < 1024) return bytes + ' B';
    const kb = bytes / 1024;
    if (kb < 1024) return kb.toFixed(1) + ' KB';
    const mb = kb / 1024;
    if (mb < 1024) return mb.toFixed(1) + ' MB';
    const gb = mb / 1024;
    return gb.toFixed(1) + ' GB';
}

function formatTime(ts) {
    if (!ts) return '-';
    const date = new Date(ts);
    return date.toLocaleString('zh-CN', { hour12: false });
}

function getFileIcon(ext) {
    if (!ext) return 'fa-file';
    const lower = ext.toLowerCase();
    if (lower === '.pdf') return 'fa-file-pdf';
    if (lower === '.doc' || lower === '.docx') return 'fa-file-word';
    if (lower === '.txt' || lower === '.md') return 'fa-file-alt';
    return 'fa-file';
}

function renderGrid() {
    const grouped = {};
    filteredFiles.forEach(item => {
        const key = item.top_dir || '未分类';
        if (!grouped[key]) grouped[key] = [];
        grouped[key].push(item);
    });
    const groupKeys = Object.keys(grouped).sort();
    const totalGroups = groupKeys.length;
    const totalNode = document.getElementById('fileTotal');
    if (totalNode) {
        totalNode.textContent = `总共 ${totalGroups} 条`;
    }
    const totalPages = Math.max(1, Math.ceil(totalGroups / pageSize));
    if (currentPage > totalPages) currentPage = totalPages;
    document.getElementById('pageInfo').textContent = `${currentPage} / ${totalPages}`;
    const start = (currentPage - 1) * pageSize;
    const end = start + pageSize;
    const pageGroupKeys = groupKeys.slice(start, end);
    const grid = document.getElementById('fileGrid');
    grid.innerHTML = '';
    
    if (pageGroupKeys.length === 0) {
        grid.innerHTML = '<div class="text-center text-muted py-5 w-100" style="grid-column: 1/-1;">暂无文件</div>';
        return;
    }
    
    pageGroupKeys.forEach(groupName => {
        const card = document.createElement('div');
        card.className = 'kb-card';
        const tone = getSoftCardTone(groupName);
        card.style.background = tone.bg;
        card.style.borderColor = tone.border;
        card.onclick = () => openDetailModal(groupName);
        
        card.innerHTML = `
            <div class="kb-menu-wrap">
                <button class="kb-menu-trigger" onclick="toggleCardMenu(event)">
                    <i class="fas fa-ellipsis-h"></i>
                </button>
                <div class="kb-menu-dropdown">
                        <button class="kb-menu-item" onclick="renameFile('${escapeHtml(groupName)}')">
                            重命名
                        </button>
                        <button class="kb-menu-item kb-menu-item-danger" onclick="deleteFile('${escapeHtml(groupName)}')">
                            删除
                        </button>
                    </div>
            </div>
            
            <div class="kb-card-title">
                <div class="kb-name-only">
                    <div class="kb-name kb-name-text" title="${escapeHtml(groupName)}">${escapeHtml(groupName)}</div>
                </div>
            </div>
        `;
        grid.appendChild(card);
    });
}

function toggleCardMenu(event) {
    event.stopPropagation();
    const trigger = event.currentTarget;
    const dropdown = trigger.nextElementSibling;
    const isOpen = dropdown.classList.contains('show');
    
    // 关闭所有其他菜单
    document.querySelectorAll('.kb-menu-dropdown.show').forEach(el => el.classList.remove('show'));
    document.querySelectorAll('.kb-menu-wrap.menu-open').forEach(el => el.classList.remove('menu-open'));
    
    if (!isOpen) {
        dropdown.classList.add('show');
        trigger.closest('.kb-menu-wrap').classList.add('menu-open');
    }
}

// 点击外部关闭所有菜单
document.addEventListener('click', function(e) {
    if (!e.target.closest('.kb-menu-wrap') && !e.target.closest('.add-file-wrap') && !e.target.closest('.detail-sub-more-wrap')) {
        document.querySelectorAll('.kb-menu-dropdown.show').forEach(el => el.classList.remove('show'));
        document.querySelectorAll('.kb-menu-wrap.menu-open').forEach(el => el.classList.remove('menu-open'));
        hideAddMenu();
        closeAllSubMenus();
    }
});

function openDetailModal(topDir) {
    // 保持原有逻辑
    const modal = document.getElementById('fileDetailModal');
    const body = document.getElementById('detailBody');
    const files = allFiles.filter(item => item.top_dir === topDir && !item.is_virtual_dir);
    if (files.length === 0) {
        body.innerHTML = '<div class="detail-empty">当前目录暂无文件</div>';
        modal.classList.add('show');
        return;
    }
    const latestAll = files.reduce((max, cur) => Math.max(max, cur.mtime || 0), 0);
    const totalAll = files.reduce((sum, cur) => sum + (cur.size || 0), 0);
    const grouped = {};
    files.forEach(item => {
        const subDir = getSubDirFromPath(item.path, topDir);
        if (!grouped[subDir]) grouped[subDir] = [];
        grouped[subDir].push(item);
    });
    const subDirs = Object.keys(grouped).sort((a, b) => a.localeCompare(b, 'zh-CN'));
    body.innerHTML = `
        <div class="detail-hero">
            <span class="detail-hero-icon">${escapeHtml(getBadgeChar(topDir))}</span>
            <div class="detail-hero-text">
                <div class="detail-hero-name">${escapeHtml(topDir)}</div>
                <div class="detail-hero-meta">${formatTime(latestAll)}</div>
                <div class="detail-hero-chips">
                    <span class="detail-hero-chip">${files.length} 个文件</span>
                    <span class="detail-hero-chip">${subDirs.length} 个子目录</span>
                    <span class="detail-hero-chip">${formatSize(totalAll)}</span>
                </div>
            </div>
        </div>
        <div class="detail-sub-title">按子目录分类</div>
        <div class="detail-sub-row">${
        subDirs.map(subDir => {
            const list = grouped[subDir].slice().sort((a, b) => (b.mtime || 0) - (a.mtime || 0));
            const latest = list.reduce((max, cur) => Math.max(max, cur.mtime || 0), 0);
            const totalSize = list.reduce((sum, cur) => sum + (cur.size || 0), 0);
            const encodedTopDir = encodeURIComponent(topDir);
            const encodedSubDir = encodeURIComponent(subDir);
            
            // 提取第一个关键词
            const keywords = subDir.split(/\s+OR\s+/);
            const firstKeyword = keywords[0] || subDir;
            const cleanKeyword = firstKeyword.replace(/_/g, '');
            const displayKeyword = cleanKeyword.length > 20 ? cleanKeyword.substring(0, 20) + '...' : cleanKeyword;
            
            // 生成首字母和颜色
            const badgeChar = cleanKeyword.charAt(0).toUpperCase();
            const badgeColor = getBadgeColor(subDir);
            
            return `<div class="detail-sub-card" onclick="openSubFilesModal('${encodeURIComponent(topDir)}', '${encodeURIComponent(subDir)}')" style="cursor: pointer; position: relative;">
                <div class="detail-sub-more-wrap" style="position: absolute; top: 10px; right: 10px; z-index: 10;">
                    <button type="button" class="detail-sub-more-btn" onclick="toggleSubCardMenu(event)"><i class="fas fa-ellipsis-h"></i></button>
                    <div class="detail-sub-menu">
                        <button type="button" class="detail-sub-menu-btn" onclick="openUploadKbModal('${encodedTopDir}', '${encodedSubDir}')">上传至知识库</button>
                        <button type="button" class="detail-sub-menu-btn" onclick="renameSubDir('${encodedTopDir}', '${encodedSubDir}')">重命名</button>
                        <button type="button" class="detail-sub-menu-btn danger" onclick="deleteSubDir('${encodedTopDir}', '${encodedSubDir}')">删除</button>
                    </div>
                </div>
                <div class="detail-sub-top">
                    <div class="detail-sub-left">
                        <span class="detail-sub-icon" style="background: ${badgeColor};">${escapeHtml(badgeChar)}</span>
                        <div class="detail-sub-name" title="${escapeHtml(subDir)}" onclick="event.stopPropagation(); openKeywordModal('${encodeURIComponent(subDir)}')">${escapeHtml(displayKeyword)}${keywords.length > 1 ? '...' : ''}</div>
                    </div>
                </div>
                <div class="detail-sub-meta">${formatTime(latest)} · ${formatSize(totalSize)}</div>
                <div class="detail-sub-actions">
                    <div class="detail-sub-progress">
                        <div class="detail-sub-progress-fill"></div>
                    </div>
                    <div class="detail-sub-count" style="position: absolute; bottom: 16px; right: 16px;">${list.length} 个文件</div>
                </div>
            </div>`;
        }).join('')
    }</div>`;
    modal.classList.add('show');
}

function closeDetailModal() {
    document.getElementById('fileDetailModal').classList.remove('show');
}

function openKeywordModal(encodedKeyword) {
    const text = decodeURIComponent(encodedKeyword || '');
    document.getElementById('keywordText').textContent = text || '-';
    document.getElementById('keywordModal').classList.add('show');
}

function closeKeywordModal() {
    document.getElementById('keywordModal').classList.remove('show');
}

function openSubFilesModal(encodedTopDir, encodedSubDir) {
    const topDir = decodeURIComponent(encodedTopDir || '');
    const subDir = decodeURIComponent(encodedSubDir || '');
    subFileModalState.list = allFiles
        .filter(item => item.top_dir === topDir && !item.is_virtual_dir && getSubDirFromPath(item.path, topDir) === subDir)
        .sort((a, b) => (b.mtime || 0) - (a.mtime || 0));
    subFileModalState.page = 1;
    subFileModalState.title = `${subDir} · 详细文件`;
    renderSubFilesPage();
    document.getElementById('subFileModal').classList.add('show');
}

function closeSubFilesModal() {
    document.getElementById('subFileModal').classList.remove('show');
}

function closeAllSubMenus() {
    document.querySelectorAll('.detail-sub-menu.show').forEach(menu => menu.classList.remove('show'));
}

function toggleSubCardMenu(event) {
    event.stopPropagation();
    const wrap = event.currentTarget.closest('.detail-sub-more-wrap');
    if (!wrap) return;
    const menu = wrap.querySelector('.detail-sub-menu');
    if (!menu) return;
    const shouldOpen = !menu.classList.contains('show');
    closeAllSubMenus();
    if (shouldOpen) menu.classList.add('show');
}

function resolveSubDirPath(topDir, subDir) {
    if (!subDir || subDir === '根目录') return topDir;
    return `${topDir}/${subDir}`;
}

async function renameSubDir(topDirEncoded, subDirEncoded) {
    closeAllSubMenus();
    const topDir = decodeURIComponent(topDirEncoded || '');
    const subDir = decodeURIComponent(subDirEncoded || '');
    const relPath = resolveSubDirPath(topDir, subDir);
    const newName = prompt(`请输入"${subDir}"的新名称：`, subDir);
    if (!newName || newName.trim() === subDir) return;
    const trimmedName = newName.trim();
    if (/[\\/:*?"<>|]/.test(trimmedName)) {
        await AppUtils.showAlert('名称包含非法字符', '提示');
        return;
    }
    const response = await fetch('/api/files/rename', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ old_name: relPath, new_name: trimmedName })
    });
    const result = await response.json();
    if (result.status !== 'success') {
        await AppUtils.showAlert(result.message || '重命名失败', '操作失败');
        return;
    }
    AppUtils.invalidateCache('/api/files/list');
    await loadFiles();
    openDetailModal(topDir);
}

async function deleteSubDir(topDirEncoded, subDirEncoded) {
    closeAllSubMenus();
    const topDir = decodeURIComponent(topDirEncoded || '');
    const subDir = decodeURIComponent(subDirEncoded || '');
    const relPath = resolveSubDirPath(topDir, subDir);
    if (!(await AppUtils.showConfirm(`将删除 ${subDir} 下全部文件，是否继续？`, '删除确认'))) return;
    if (!(await AppUtils.showConfirm('请再次确认删除操作，删除后不可恢复。', '二次确认', '确认删除', '取消'))) return;
    const response = await fetch('/api/files/delete', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ path: relPath })
    });
    const result = await response.json();
    if (result.status !== 'success') {
        await AppUtils.showAlert(result.message || '删除失败', '操作失败');
        return;
    }
    AppUtils.invalidateCache('/api/files/list');
    await loadFiles();
    openDetailModal(topDir);
}

async function openUploadKbModal(topDirEncoded, subDirEncoded) {
    closeAllSubMenus();
    const topDir = decodeURIComponent(topDirEncoded || '');
    const subDir = decodeURIComponent(subDirEncoded || '');
    uploadKbState.topDir = topDir;
    uploadKbState.subDir = subDir;
    uploadKbState.relPath = resolveSubDirPath(topDir, subDir);
    document.getElementById('uploadKbTargetText').textContent = `来源目录：${topDir} / ${subDir}`;
    const select = document.getElementById('kbTargetSelect');
    select.innerHTML = '<option value="">加载中...</option>';
    document.getElementById('kbNewNameWrap').classList.add('d-none');
    document.getElementById('kbNewNameInput').value = '';
    document.getElementById('uploadKbModal').classList.add('show');
    try {
        const { data: result } = await AppUtils.fetchJSONCached('/api/knowledge-base/list', 15000);
        const list = result.status === 'success' ? (result.data || []) : [];
        const options = list.map(item => {
            const name = item.name || '';
            return `<option value="${escapeHtml(name)}">${escapeHtml(name)}</option>`;
        }).join('');
        select.innerHTML = `<option value="">请选择知识库</option>${options}<option value="__new__">+ 新建知识库</option>`;
    } catch (e) {
        select.innerHTML = '<option value="">加载知识库失败</option><option value="__new__">+ 新建知识库</option>';
    }
}

function closeUploadKbModal() {
    document.getElementById('uploadKbModal').classList.remove('show');
}

function toggleKbNewName() {
    const select = document.getElementById('kbTargetSelect');
    const wrap = document.getElementById('kbNewNameWrap');
    if (select.value === '__new__') {
        wrap.classList.remove('d-none');
    } else {
        wrap.classList.add('d-none');
    }
}

// 绑定事件，因为是动态生成的HTML，之前可能是直接在HTML里写onclick，这里也保持onclick
document.getElementById('kbTargetSelect').addEventListener('change', toggleKbNewName);

async function submitUploadKb() {
    const submitBtn = document.getElementById('kbUploadSubmitBtn');
    if (submitBtn.disabled) return;
    const select = document.getElementById('kbTargetSelect');
    const newName = (document.getElementById('kbNewNameInput').value || '').trim();
    const kbName = select.value === '__new__' ? newName : (select.value || '').trim();
    if (!kbName) {
        await AppUtils.showAlert('请选择知识库或输入新知识库名称', '提示');
        return;
    }
    submitBtn.disabled = true;
    submitBtn.textContent = '上传中...';
    try {
        const formData = new FormData();
        formData.append('kb_name', kbName);
        
        // 检查是否是批量上传
        if (window.selectedUploadPaths && window.selectedUploadPaths.length > 0) {
            // 批量上传，使用多个crawled_dirs参数
            window.selectedUploadPaths.forEach(path => {
                formData.append('crawled_dirs', path);
            });
        } else {
            // 单个上传
            formData.append('crawled_dirs', uploadKbState.relPath);
        }
        
        const response = await fetch('/api/knowledge-base/upload', {
            method: 'POST',
            body: formData
        });
        const result = await response.json();
        if (result.status !== 'success') {
            await AppUtils.showAlert(result.message || '上传失败', '上传失败');
            return;
        }
        closeUploadKbModal();
        await AppUtils.showAlert(result.message || '上传成功', '上传完成');
        
        // 清除选中的路径
        if (window.selectedUploadPaths) {
            delete window.selectedUploadPaths;
        }
    } catch (e) {
        await AppUtils.showAlert('上传失败', '上传失败');
    } finally {
        submitBtn.disabled = false;
        submitBtn.textContent = '确认上传';
    }
}

function openFilePreview(encodedPath, encodedName) {
    const path = decodeURIComponent(encodedPath || '');
    const name = decodeURIComponent(encodedName || '');
    if (!String(name).toLowerCase().endsWith('.pdf')) {
        AppUtils.showAlert('当前仅支持PDF预览', '提示');
        return;
    }
    document.getElementById('pdfPreviewTitle').textContent = `PDF预览 · ${name}`;
    document.getElementById('pdfPreviewFrame').src = `/api/files/preview?path=${encodeURIComponent(path)}#toolbar=1`;
    document.getElementById('pdfPreviewModal').classList.add('show');
}

function closePdfPreviewModal() {
    document.getElementById('pdfPreviewModal').classList.remove('show');
    document.getElementById('pdfPreviewFrame').src = '';
}

function renderSubFilesPage() {
    const total = subFileModalState.list.length;
    const pageSize = subFileModalState.pageSize;
    const totalPages = Math.max(1, Math.ceil(total / pageSize));
    if (subFileModalState.page > totalPages) subFileModalState.page = totalPages;
    if (subFileModalState.page < 1) subFileModalState.page = 1;
    const start = (subFileModalState.page - 1) * pageSize;
    const pageItems = subFileModalState.list.slice(start, start + pageSize);
    document.getElementById('subFileTitle').textContent = subFileModalState.title || '详细文件';
    document.getElementById('subFileBody').innerHTML = total === 0
        ? '<div class="detail-empty">当前子目录暂无文件</div>'
        : `<div class="detail-subfile-list">${
            pageItems.map(file => {
                const isPdf = String(file.name || '').toLowerCase().endsWith('.pdf');
                const encodedPath = encodeURIComponent(file.path || '');
                const encodedName = encodeURIComponent(file.name || '');
                const rowAction = isPdf
                    ? ` role="button" tabindex="0" onclick="openFilePreview('${encodedPath}', '${encodedName}')" onkeydown="if(event.key==='Enter' || event.key===' '){event.preventDefault();openFilePreview('${encodedPath}', '${encodedName}');}"`
                    : '';
                const rowClass = isPdf ? 'detail-subfile-item clickable' : 'detail-subfile-item';
                const iconTitle = isPdf ? '预览PDF' : '仅PDF支持预览';
                return `<div class="${rowClass}"${rowAction}>
                <button type="button" class="detail-subfile-icon-btn" title="${iconTitle}">
                    <i class="fas fa-file-pdf"></i>
                </button>
                <div class="detail-subfile-main">
                    <div class="detail-subfile-name" title="${escapeHtml(file.name)}">${escapeHtml(file.name)}</div>
                    <div class="detail-subfile-meta">${formatTime(file.mtime)} · ${formatSize(file.size)}</div>
                </div>
            </div>`;
            }).join('')
        }</div>
        <div class="detail-subfile-pagination">
            <span class="detail-subfile-page-info">第 ${subFileModalState.page} / ${totalPages} 页 · 共 ${total} 篇</span>
            <div>
                <button type="button" class="detail-link-btn" onclick="prevSubFilesPage()" ${subFileModalState.page <= 1 ? 'disabled' : ''}>上一页</button>
                <button type="button" class="detail-link-btn" onclick="nextSubFilesPage()" ${subFileModalState.page >= totalPages ? 'disabled' : ''}>下一页</button>
            </div>
        </div>`;
}

function prevSubFilesPage() {
    if (subFileModalState.page <= 1) return;
    subFileModalState.page -= 1;
    renderSubFilesPage();
}

function nextSubFilesPage() {
    const totalPages = Math.max(1, Math.ceil(subFileModalState.list.length / subFileModalState.pageSize));
    if (subFileModalState.page >= totalPages) return;
    subFileModalState.page += 1;
    renderSubFilesPage();
}

function applyFilters() {
    const query = document.getElementById('fileSearch').value.trim().toLowerCase();
    if (!query) {
        filteredFiles = [...allFiles];
    } else {
        filteredFiles = allFiles.filter(item => {
            const nameMatch = (item.name || '').toLowerCase().includes(query);
            const pathMatch = (item.path || '').toLowerCase().includes(query);
            const dirMatch = (item.top_dir || '').toLowerCase().includes(query);
            return nameMatch || pathMatch || dirMatch;
        });
    }
    currentPage = 1;
    renderGrid();
}

async function loadFiles() {
    const applyResult = (result) => {
        if (result && result.status === 'success' && Array.isArray(result.data)) {
            allFiles = result.data;
        } else {
            allFiles = [];
        }
        applyFilters();
    };
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 12000);
    try {
        const { data: result } = await AppUtils.fetchJSONCached('/api/files/list', 12000, {
            signal: controller.signal,
            allowStale: false,
            forceRefresh: true
        });
        applyResult(result);
    } catch (e) {
        try {
            const { data: retry } = await AppUtils.fetchJSON('/api/files/list', { cache: 'no-store' });
            applyResult(retry);
        } catch (_) {
            allFiles = [];
            applyFilters();
        }
    } finally {
        clearTimeout(timeout);
    }
}

function triggerUpload() {
    document.getElementById('fileUploadInput').click();
}

async function uploadFiles(files) {
    const formData = new FormData();
    Array.from(files).forEach(file => formData.append('files', file));
    const response = await fetch('/api/files/upload', { method: 'POST', body: formData });
    const result = await response.json();
    if (result.status !== 'success') {
        await AppUtils.showAlert(result.message || '上传失败', '上传失败');
        return;
    }
    AppUtils.invalidateCache('/api/files/list');
    await loadFiles();
}

function chooseUpload() {
    hideAddMenu();
    triggerUpload();
}

async function createFolder() {
    hideAddMenu();
    const modal = document.getElementById('folderModal');
    const input = document.getElementById('folderNameInput');
    input.value = '';
    setFolderError('');
    modal.classList.add('show');
    setTimeout(() => input.focus(), 0);
}

function closeFolderModal() {
    document.getElementById('folderModal').classList.remove('show');
}

async function submitCreateFolder() {
    const input = document.getElementById('folderNameInput');
    const name = input.value.trim();
    if (!name) {
        setFolderError('请输入文件夹名称');
        return;
    }
    if (/[\\/:*?"<>|]/.test(name)) {
        setFolderError('名称包含非法字符');
        return;
    }
    setFolderSubmitting(true);
    try {
        const response = await fetch('/api/files/create_folder', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ name })
        });
        const result = await response.json();
        if (result.status !== 'success') {
            setFolderError(result.message || '创建失败');
            return;
        }
        closeFolderModal();
        AppUtils.invalidateCache('/api/files/list');
        await loadFiles();
    } catch (e) {
        setFolderError('创建失败');
    } finally {
        setFolderSubmitting(false);
    }
}

function deleteFile(groupName) {
    deleteSelectedFiles([groupName]);
}

function renameFile(groupName) {
    const newName = prompt(`请输入"${groupName}"的新名称：`, groupName);
    if (newName && newName.trim() !== groupName) {
        const trimmedName = newName.trim();
        if (/[\\/:*?"<>|]/.test(trimmedName)) {
            AppUtils.showAlert('名称包含非法字符', '提示');
            return;
        }
        
        fetch('/api/files/rename', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ old_name: groupName, new_name: trimmedName })
        })
        .then(response => response.json())
        .then(result => {
            if (result.status === 'success') {
                AppUtils.showAlert('重命名成功', '提示');
                AppUtils.invalidateCache('/api/files/list');
                loadFiles();
            } else {
                AppUtils.showAlert(result.message || '重命名失败', '操作失败');
            }
        })
        .catch(() => {
            AppUtils.showAlert('重命名请求失败', '错误');
        });
    }
}

async function deleteSelectedFiles(targets) {
    if (!targets) {
        const checks = document.querySelectorAll('.file-check:checked');
        if (checks.length === 0) {
            await AppUtils.showAlert('请先选择要删除的文件', '提示');
            return;
        }
        targets = Array.from(checks).map(c => c.dataset.path);
    }
    if (!(await AppUtils.showConfirm(`将删除 ${targets.length} 个目录及其下所有文件，确认继续？`, '删除确认'))) return;
    if (!(await AppUtils.showConfirm('删除操作不可恢复，是否确定删除？', '二次确认', '确定删除', '取消'))) return;
    
    try {
        const response = await fetch('/api/files/delete', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ paths: targets })
        });
        const result = await response.json();
        
        AppUtils.invalidateCache('/api/files/list');
        await loadFiles();

        if (result.status === 'success') {
            if (result.message && result.message.includes('部分删除成功')) {
                await AppUtils.showAlert(result.message, '提示');
            } else {
                await AppUtils.showAlert('删除成功', '提示');
            }
        } else {
            await AppUtils.showAlert(result.message || '删除失败', '操作失败');
        }
    } catch (e) {
        console.error(e);
        await AppUtils.showAlert('删除请求失败', '错误');
    }
}

async function uploadSelectedToKnowledgeBase() {
    const checks = document.querySelectorAll('.file-check:checked');
    if (checks.length === 0) {
        await AppUtils.showAlert('请先选择要上传的目录', '提示');
        return;
    }
    const selectedPaths = Array.from(checks).map(c => c.dataset.path);
    
    // 显示上传模态框
    document.getElementById('uploadKbTargetText').textContent = `来源目录：${selectedPaths.length} 个目录`;
    const select = document.getElementById('kbTargetSelect');
    select.innerHTML = '<option value="">加载中...</option>';
    document.getElementById('kbNewNameWrap').classList.add('d-none');
    document.getElementById('kbNewNameInput').value = '';
    document.getElementById('uploadKbModal').classList.add('show');
    
    try {
        const { data: result } = await AppUtils.fetchJSONCached('/api/knowledge-base/list', 15000);
        const list = result.status === 'success' ? (result.data || []) : [];
        const options = list.map(item => {
            const name = item.name || '';
            return `<option value="${escapeHtml(name)}">${escapeHtml(name)}</option>`;
        }).join('');
        select.innerHTML = `<option value="">请选择知识库</option>${options}<option value="__new__">+ 新建知识库</option>`;
        
        // 保存选中的路径
        window.selectedUploadPaths = selectedPaths;
    } catch (e) {
        select.innerHTML = '<option value="">加载知识库失败</option><option value="__new__">+ 新建知识库</option>';
    }
}

function prevPage() {
    if (currentPage <= 1) return;
    currentPage--;
    renderGrid();
}

function nextPage() {
    const grouped = {};
    filteredFiles.forEach(item => {
        const key = item.top_dir || '未分类';
        if (!grouped[key]) grouped[key] = [];
        grouped[key].push(item);
    });
    const totalGroups = Object.keys(grouped).length;
    const totalPages = Math.max(1, Math.ceil(totalGroups / pageSize));
    if (currentPage >= totalPages) return;
    currentPage++;
    renderGrid();
}

// 初始化
document.addEventListener('DOMContentLoaded', () => {
    loadFiles();
    document.getElementById('fileUploadInput').addEventListener('change', function() {
        if (this.files.length > 0) uploadFiles(this.files);
    });
});