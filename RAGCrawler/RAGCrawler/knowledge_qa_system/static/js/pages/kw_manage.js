(() => {
    const initialRecords = window.__initialRecords || [];
    const domainGrid = document.getElementById('domainCardGrid');
    const domainSearchInput = document.getElementById('domainSearchInput');
    const domainRecordsModal = document.getElementById('domainRecordsModal');
    const domainModalTitle = document.getElementById('domainModalTitle');
    const domainRecordsBody = document.getElementById('domainRecordsBody');
    const renameModal = document.getElementById('renameModal');
    const renameInput = document.getElementById('renameInput');
    const renameHint = document.getElementById('renameHint');
    const comboModal = document.getElementById('customComboModal');
    const keywordList = document.getElementById('keywordList');
    const comboExpression = document.getElementById('comboExpression');
    const previewResult = document.getElementById('previewResult');
    const comboHint = document.getElementById('comboHint');
    const saveExpressionName = document.getElementById('saveExpressionName');
    const savedExpressions = document.getElementById('savedExpressions');
    const comboApplyBtn = document.getElementById('comboApply');
    let allSessions = Array.isArray(initialRecords) ? initialRecords : [];
    let currentDomain = '';
    let currentId = '';
    let comboCurrentId = '';
    let comboKeywords = [];
    let savedExprs = {};
    let expressionHistory = [];
    let historyIndex = -1;

    function showToast(message, level = 'info') {
        if (window.AppUtils && window.AppUtils.showToast) {
            window.AppUtils.showToast(message, level);
        }
    }

    

    function getBadgeChar(name) {
        const text = String(name || '').trim();
        return text ? text.charAt(0).toUpperCase() : '?';
    }

    function getBadgeColor(name) {
        const colors = ['#4f7cff', '#37c8ab', '#8b5cf6', '#f97316', '#10b981', '#f43f5e', '#0ea5e9'];
        let hash = 0;
        for (let i = 0; i < name.length; i += 1) {
            hash = (hash * 31 + name.charCodeAt(i)) % 100000;
        }
        return colors[hash % colors.length];
    }

    function formatTime(ts) {
        if (!ts) return '-';
        const text = String(ts).replace('T', ' ');
        return text.slice(0, 19);
    }

    function saveToHistory(expression) {
        if (historyIndex < expressionHistory.length - 1) {
            expressionHistory = expressionHistory.slice(0, historyIndex + 1);
        }
        expressionHistory.push(expression);
        historyIndex = expressionHistory.length - 1;
    }

    function undoExpression() {
        if (historyIndex > 0) {
            historyIndex -= 1;
            comboExpression.value = expressionHistory[historyIndex];
            validateExpression();
            return;
        }
        if (historyIndex === 0) {
            historyIndex = -1;
            comboExpression.value = '';
            validateExpression();
        }
    }

    function validateExpression() {
        const expr = comboExpression.value.trim();
        comboExpression.classList.remove('is-valid', 'is-invalid');
        previewResult.classList.remove('text-success', 'text-danger');
        if (!expr) {
            previewResult.textContent = '';
            return false;
        }
        let bracket = 0;
        for (let i = 0; i < expr.length; i += 1) {
            if (expr[i] === '(') bracket += 1;
            if (expr[i] === ')') bracket -= 1;
            if (bracket < 0) break;
        }
        if (bracket !== 0) {
            comboExpression.classList.add('is-invalid');
            previewResult.textContent = '括号不匹配';
            previewResult.classList.add('text-danger');
            return false;
        }
        comboExpression.classList.add('is-valid');
        previewResult.textContent = '表达式语法正确';
        previewResult.classList.add('text-success');
        return true;
    }

    function addToken(token) {
        if (comboExpression.value && !/\s$/.test(comboExpression.value)) {
            comboExpression.value += ' ';
        }
        comboExpression.value += token;
        saveToHistory(comboExpression.value);
        validateExpression();
    }

    async function loadAllSessions() {
        let page = 1;
        const all = [];
        while (true) {
            const response = await fetch(`/keywords-manage/sessions?page=${page}&page_size=200`);
            const result = await response.json();
            if (!result.ok) break;
            const pageData = Array.isArray(result.data) ? result.data : [];
            all.push(...pageData);
            const totalPages = Number(result.pagination?.total_pages || 1);
            if (page >= totalPages) break;
            page += 1;
        }
        allSessions = all;
    }

    function getDomainGroups() {
        const grouped = {};
        allSessions.forEach((item) => {
            const domain = String(item.source || '未命名领域').trim() || '未命名领域';
            if (!grouped[domain]) grouped[domain] = [];
            grouped[domain].push(item);
        });
        return Object.keys(grouped)
            .sort((a, b) => a.localeCompare(b, 'zh-CN'))
            .map((name) => {
                const list = grouped[name].slice().sort((a, b) => String(b.ts || '').localeCompare(String(a.ts || '')));
                return { name, items: list, latest: list[0]?.ts || '' };
            });
    }

    function renderDomainGrid() {
        const keyword = (domainSearchInput.value || '').trim().toLowerCase();
        const groups = getDomainGroups().filter((group) => group.name.toLowerCase().includes(keyword));
        if (!groups.length) {
            domainGrid.innerHTML = '<div class="text-center text-muted py-5 w-100" style="grid-column:1/-1;">暂无领域记录</div>';
            return;
        }
        domainGrid.innerHTML = groups.map((group) => {
            const badgeColor = getBadgeColor(group.name);
            return `
                <div class="kb-card" data-domain="${escapeHtml(group.name)}">
                    <div class="kb-card-title">
                        <span class="kb-badge" style="background:${badgeColor}">${escapeHtml(getBadgeChar(group.name))}</span>
                        <div style="min-width:0;flex:1;">
                            <div class="kb-name" title="${escapeHtml(group.name)}">${escapeHtml(group.name)}</div>
                        </div>
                        <div class="kb-card-menu">
                            <button type="button" class="kb-menu-button" title="操作">
                                <i class="fas fa-ellipsis-v"></i>
                            </button>
                            <div class="kb-menu-dropdown">
                                <button type="button" class="kb-menu-item" data-action="rename-domain">重命名</button>
                                <button type="button" class="kb-menu-item" data-action="delete-domain">删除</button>
                            </div>
                        </div>
                    </div>
                </div>
            `;
        }).join('');
    }

    function renderDomainRecords(domain) {
        const records = allSessions
            .filter((item) => (String(item.source || '未命名领域').trim() || '未命名领域') === domain)
            .sort((a, b) => String(b.ts || '').localeCompare(String(a.ts || '')));
        if (!records.length) {
            domainRecordsBody.innerHTML = '<div class="km-empty">该领域暂无记录</div>';
            return;
        }
        domainRecordsBody.innerHTML = `
            <div class="mb-2 text-muted small">共 ${records.length} 次生成，点击卡片进入组合界面</div>
            <div class="km-session-grid">
                ${records.map((record) => `
                    <div class="km-session-card" data-id="${escapeHtml(record.id || '')}" data-source="${escapeHtml(record.source || '')}">
                        <div class="km-session-top">
                            <div class="km-session-time">${escapeHtml(formatTime(record.ts || ''))}</div>
                            <div class="km-session-actions">
                                <button type="button" class="km-session-action" data-action="rename" title="重命名"><i class="fas fa-edit"></i></button>
                                <button type="button" class="km-session-action" data-action="delete" title="删除"><i class="fas fa-trash-alt"></i></button>
                            </div>
                        </div>
                        <div class="km-session-name">${escapeHtml(record.source || '未命名领域')}</div>
                        <div class="km-session-keywords">
                            ${((record.keywords || []).slice(0, 4)).map((kw) => `<span class="km-session-keyword" title="${escapeHtml(kw)}">${escapeHtml(kw)}</span>`).join('')}
                        </div>
                    </div>
                `).join('')}
            </div>
        `;
    }

    function openDomainModal(domain) {
        currentDomain = domain;
        domainModalTitle.textContent = `${domain} · 关键词记录`;
        renderDomainRecords(domain);
        domainRecordsModal.classList.add('show');
    }

    window.closeDomainModal = function() {
        domainRecordsModal.classList.remove('show');
        currentDomain = '';
    };

    window.openRenameModal = function(id, name) {
        currentId = id;
        renameInput.value = name || '';
        renameHint.textContent = '';
        renameModal.classList.add('show');
        setTimeout(() => renameInput.focus(), 50);
    };

    window.closeRenameModal = function() {
        renameModal.classList.remove('show');
        currentId = '';
        renameHint.textContent = '';
        renameInput.value = '';
    };

    async function deleteRecord(id) {
        if (!id) return;
        if (!(await AppUtils.showConfirm('确定删除该记录？该操作不可恢复', '删除确认', '删除', '取消'))) return;
        const response = await fetch('/keywords-manage/session/delete', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ id })
        });
        const result = await response.json();
        if (!result.ok) {
            await AppUtils.showAlert(result.msg || '删除失败', '删除失败');
            return;
        }
        await loadAllSessions();
        renderDomainGrid();
        if (currentDomain) {
            renderDomainRecords(currentDomain);
        }
        showToast('删除成功', 'success');
    }

    function renderSavedExpressions() {
        savedExpressions.innerHTML = '';
        const names = Object.keys(savedExprs);
        if (!names.length) {
            savedExpressions.innerHTML = '<div class="text-muted small text-center py-3">暂无保存的表达式</div>';
            return;
        }
        names.forEach((name) => {
            const item = document.createElement('div');
            item.className = 'd-flex justify-content-between align-items-center p-2 mb-1 bg-white rounded border';
            item.style.cursor = 'pointer';
            item.innerHTML = `<span class="text-truncate" style="max-width:80%;">${escapeHtml(name)}</span><i class="fas fa-play-circle text-primary"></i>`;
            item.addEventListener('click', () => {
                comboExpression.value = savedExprs[name];
                saveToHistory(comboExpression.value);
                validateExpression();
            });
            savedExpressions.appendChild(item);
        });
    }

    function initSavedExpressions() {
        try {
            savedExprs = JSON.parse(localStorage.getItem('keywordCombinations') || '{}');
        } catch {
            savedExprs = {};
        }
        renderSavedExpressions();
    }

    function saveCurrentExpression() {
        const name = saveExpressionName.value.trim();
        const expr = comboExpression.value.trim();
        if (!name || !expr) {
            comboHint.textContent = '请输入表达式名称并构建表达式';
            comboHint.className = 'text-danger small mt-2';
            return;
        }
        savedExprs[name] = expr;
        localStorage.setItem('keywordCombinations', JSON.stringify(savedExprs));
        renderSavedExpressions();
        saveExpressionName.value = '';
        comboHint.textContent = '表达式已保存';
        comboHint.className = 'text-success small mt-2';
        setTimeout(() => {
            comboHint.textContent = '';
            comboHint.className = 'text-danger small mt-2';
        }, 1500);
    }

    function renderKeywordList() {
        keywordList.innerHTML = '';
        if (!comboKeywords.length) {
            keywordList.innerHTML = '<div class="text-muted small">暂无可用关键词</div>';
            return;
        }
        comboKeywords.forEach((keyword, index) => {
            const row = document.createElement('div');
            row.className = 'd-inline-flex align-items-center border rounded px-2 py-1 me-2 mb-2';
            row.style.background = '#fff';
            row.innerHTML = `
                <button type="button" class="btn btn-link p-0 text-decoration-none text-dark" data-action="insert" data-index="${index}">${escapeHtml(keyword)}</button>
                <button type="button" class="btn btn-sm btn-link text-danger p-0 ms-2" data-action="remove" data-index="${index}"><i class="fas fa-times-circle"></i></button>
            `;
            keywordList.appendChild(row);
        });
    }

    async function openComboModal(id) {
        comboCurrentId = id;
        comboHint.textContent = '';
        const draft = sessionStorage.getItem(`combo_draft_${id}`);
        comboExpression.value = draft || '';
        expressionHistory = comboExpression.value ? [comboExpression.value] : [];
        historyIndex = expressionHistory.length ? 0 : -1;
        comboExpression.classList.remove('is-valid', 'is-invalid');
        previewResult.textContent = '';
        const response = await fetch('/keywords-manage/session/get', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ id })
        });
        const result = await response.json();
        if (!result.ok) {
            await AppUtils.showAlert(result.msg || '加载记录失败', '提示');
            return;
        }
        comboKeywords = result.data.keywords || [];
        renderKeywordList();
        comboModal.classList.add('show');
    }

    window.closeComboModal = function() {
        comboModal.classList.remove('show');
        comboCurrentId = '';
        comboKeywords = [];
        comboHint.textContent = '';
    };

    async function applyCustomCombo() {
        const expr = comboExpression.value.trim();
        if (!comboCurrentId) return;
        if (!validateExpression()) {
            comboHint.textContent = '请输入有效表达式';
            comboHint.className = 'text-danger small mt-2';
            return;
        }
        comboApplyBtn.disabled = true;
        comboApplyBtn.textContent = '保存中...';
        try {
            const response = await fetch('/keywords-manage/session/update', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ id: comboCurrentId, keywords: [expr] })
            });
            const result = await response.json();
            if (!result.ok) {
                comboHint.textContent = result.msg || '保存失败';
                comboHint.className = 'text-danger small mt-2';
                return;
            }
            sessionStorage.removeItem(`combo_draft_${comboCurrentId}`);
            await loadAllSessions();
            renderDomainGrid();
            if (currentDomain) {
                renderDomainRecords(currentDomain);
            }
            closeComboModal();
            showToast('组合已保存', 'success');
        } finally {
            comboApplyBtn.disabled = false;
            comboApplyBtn.textContent = '应用组合';
        }
    }

    function initComboButtonEvents() {
        const comboButton = document.querySelector('.combo-button');
        if (!comboButton) return;
        comboButton.addEventListener('itemClick', async (event) => {
            const action = event.detail.action;
            if (action === 'refresh') {
                await loadAllSessions();
                renderDomainGrid();
                showToast('已刷新', 'success');
                return;
            }
            if (action === 'export') {
                window.location.href = '/keywords-manage/export';
                return;
            }
            if (action === 'clear') {
                if (!(await AppUtils.showConfirm('将删除所有关键词记录，是否继续？', '清空确认', '清空', '取消'))) return;
                const ids = allSessions.map((item) => item.id).filter(Boolean);
                if (!ids.length) return;
                const response = await fetch('/api/keywords_manage/delete_batch', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ ids })
                });
                const result = await response.json();
                if (result.success) {
                    await loadAllSessions();
                    renderDomainGrid();
                    if (currentDomain) {
                        renderDomainRecords(currentDomain);
                    }
                    showToast(result.message || '清空成功', 'success');
                } else {
                    await AppUtils.showAlert(result.message || '清空失败', '提示');
                }
            }
        });
    }

    domainGrid.addEventListener('click', (event) => {
        const card = event.target.closest('.kb-card[data-domain]');
        if (!card) return;
        
        const menuItem = event.target.closest('.kb-menu-item[data-action]');
        if (menuItem) {
            event.stopPropagation();
            const action = menuItem.dataset.action;
            const domain = card.dataset.domain || '';
            
            if (action === 'rename-domain') {
                // 实现重命名功能
                const newName = prompt('请输入新的领域名称:', domain);
                if (newName && newName.trim() !== domain) {
                    // 这里需要实现重命名的API调用
                    showToast('重命名功能开发中', 'info');
                }
            } else if (action === 'delete-domain') {
                // 实现删除功能
                if (confirm('确定要删除该领域及其所有记录吗？')) {
                    // 这里需要实现删除的API调用
                    showToast('删除功能开发中', 'info');
                }
            }
            return;
        }
        
        openDomainModal(card.dataset.domain || '');
    });

    domainRecordsBody.addEventListener('click', (event) => {
        const actionButton = event.target.closest('[data-action]');
        const card = event.target.closest('.km-session-card');
        if (!card) return;
        const id = card.dataset.id;
        const source = card.dataset.source || '';
        if (actionButton) {
            event.stopPropagation();
            const action = actionButton.dataset.action;
            if (action === 'rename') {
                openRenameModal(id, source);
                return;
            }
            if (action === 'delete') {
                deleteRecord(id);
                return;
            }
            if (action === 'insert') {
                const index = Number(actionButton.dataset.index || -1);
                if (index >= 0 && comboKeywords[index]) {
                    addToken(`"${comboKeywords[index]}"`);
                }
                return;
            }
            if (action === 'remove') {
                const index = Number(actionButton.dataset.index || -1);
                if (index >= 0) {
                    comboKeywords.splice(index, 1);
                    renderKeywordList();
                }
                return;
            }
        }
        openComboModal(id);
    });

    keywordList.addEventListener('click', (event) => {
        const button = event.target.closest('[data-action]');
        if (!button) return;
        const action = button.dataset.action;
        const index = Number(button.dataset.index || -1);
        if (action === 'insert' && index >= 0 && comboKeywords[index]) {
            addToken(`"${comboKeywords[index]}"`);
        }
        if (action === 'remove' && index >= 0) {
            comboKeywords.splice(index, 1);
            renderKeywordList();
        }
    });

    document.querySelectorAll('.operator-btn').forEach((button) => {
        button.addEventListener('click', () => {
            const op = button.dataset.op || '';
            addToken(op);
        });
    });

    comboExpression.addEventListener('input', () => {
        if (comboCurrentId) {
            sessionStorage.setItem(`combo_draft_${comboCurrentId}`, comboExpression.value);
        }
    });

    document.getElementById('undoExpression').addEventListener('click', undoExpression);
    document.getElementById('clearExpression').addEventListener('click', () => {
        comboExpression.value = '';
        saveToHistory('');
        validateExpression();
    });
    document.getElementById('saveExpression').addEventListener('click', saveCurrentExpression);
    document.getElementById('comboCancel').addEventListener('click', closeComboModal);
    comboApplyBtn.addEventListener('click', applyCustomCombo);
    document.getElementById('renameCancel').addEventListener('click', closeRenameModal);
    document.getElementById('renameSave').addEventListener('click', async () => {
        const name = renameInput.value.trim();
        if (!name) {
            renameHint.textContent = '名称不能为空';
            return;
        }
        const response = await fetch('/keywords-manage/session/update', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ id: currentId, name })
        });
        const result = await response.json();
        if (!result.ok) {
            renameHint.textContent = result.msg || '更新失败';
            return;
        }
        closeRenameModal();
        await loadAllSessions();
        renderDomainGrid();
        if (currentDomain) {
            renderDomainRecords(currentDomain);
        }
        showToast('重命名成功', 'success');
    });

    domainSearchInput.addEventListener('input', renderDomainGrid);
    domainRecordsModal.addEventListener('click', (event) => {
        if (event.target === domainRecordsModal) {
            closeDomainModal();
        }
    });

    initSavedExpressions();
    initComboButtonEvents();
    loadAllSessions()
        .then(renderDomainGrid)
        .catch(() => {
            showToast('加载失败，展示当前页数据', 'warning');
            renderDomainGrid();
        });
})();