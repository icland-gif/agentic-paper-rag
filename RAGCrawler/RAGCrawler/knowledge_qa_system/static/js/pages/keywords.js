document.addEventListener('DOMContentLoaded', function() {
        const form = document.getElementById('keywordExtractionForm');
        const resultsContainer = document.getElementById('resultsContainer');
        const keywordList = document.getElementById('keywordList');
        const rawText = document.getElementById('rawText');
        const loadingOverlay = document.getElementById('loadingOverlay');
        const saveButton = document.getElementById('saveKeywords');
        const copyButton = document.getElementById('copyKeywords');
        const historyList = document.getElementById('historyList');
        const emptyHistory = document.getElementById('emptyHistory');
        const resultCount = document.getElementById('resultCount');
        const domainInput = document.getElementById('domain');
        const countInput = document.getElementById('keywordCount');
        const contextInput = document.getElementById('additionalContext');
        const extractButton = document.getElementById('extractButton');
        const historyStorageKey = 'keywordsExtractionHistory';

        if (keywordList.children.length > 0) {
            resultsContainer.style.display = 'block';
        }

        loadHistory();

        form.addEventListener('submit', async function(e) {
            e.preventDefault();

            const domain = domainInput.value.trim();
            if (!domain) {
                if(window.AppUtils && window.AppUtils.showToast) window.AppUtils.showToast('请输入研究领域或主题', 'warning');
                return;
            }

            loadingOverlay.classList.remove('d-none');
            loadingOverlay.classList.add('d-flex');
            extractButton.disabled = true;
            extractButton.innerHTML = '<i class="fas fa-spinner fa-spin"></i>';

            try {
                const formData = new FormData();
                formData.append('key', domain);
                const count = parseInt(countInput.value) || 15;
                const ctx = contextInput.value.trim();
                formData.append('count', String(count));
                formData.append('context', ctx);

                const response = await fetch('/gen', {
                    method: 'POST',
                    body: formData
                });
                
                const text = await response.text();
                const normalizedText = String(text || '').trim();
                if (!response.ok || /^生成失败[:：]/.test(normalizedText)) {
                    throw new Error(normalizedText || '提取失败，请稍后重试');
                }
                displayKeywords(text);
                await addToHistory(domain);
                
                if(window.AppUtils && window.AppUtils.showToast) window.AppUtils.showToast('关键词提取完成', 'success');
                
            } catch (err) {
                console.error('提取失败:', err);
                const message = String((err && err.message) || '').trim() || '提取失败，请稍后重试';
                if(window.AppUtils && window.AppUtils.showToast) window.AppUtils.showToast(message, 'danger');
            } finally {
                loadingOverlay.classList.remove('d-flex');
                loadingOverlay.classList.add('d-none');
                extractButton.disabled = false;
                extractButton.innerHTML = '<i class="fas fa-play"></i>';

            }
        });

        function displayKeywords(text) {
            rawText.textContent = text;
            keywordList.innerHTML = '';

            const keywords = text.split(/[,，\n]+/).map(k => k.trim()).filter(Boolean);
            const desired = parseInt(countInput.value) || keywords.length;
            const sliced = keywords.slice(0, desired);
            
            if (sliced.length === 0) {
                keywordList.innerHTML = '<span class="text-muted small">未解析到关键词</span>';
            } else {
                sliced.forEach(keyword => {
                    const keywordElement = document.createElement('span');
                    keywordElement.className = 'keyword-chip';
                    keywordElement.innerHTML = `
                        <i class="fas fa-tag text-primary me-2 small"></i>
                        <span class="keyword-text">${escapeHtml(keyword)}</span>
                    `;
                    keywordList.appendChild(keywordElement);
                });
            }

            resultCount.textContent = `${sliced.length} 个`;
            resultsContainer.style.display = 'block';
        }

        saveButton.addEventListener('click', async function() {
            const domain = domainInput.value.trim();
            const keywords = Array.from(keywordList.querySelectorAll('.keyword-text'))
                .map(span => span.textContent);

            if (keywords.length === 0) {
                if(window.AppUtils && window.AppUtils.showToast) window.AppUtils.showToast('没有关键词可保存', 'warning');
                return;
            }

            try {
                const response = await fetch('/keywords-manage/add', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ keywords: keywords, source: domain })
                });
                
                const result = await response.json();
                
                if (result.ok) {
                    if(window.AppUtils && window.AppUtils.showToast) window.AppUtils.showToast('已保存到关键词库', 'success');
                } else {
                    if(window.AppUtils && window.AppUtils.showToast) window.AppUtils.showToast(result.msg || '保存失败', 'danger');
                }
            } catch (e) {
                console.error('保存失败:', e);
                if(window.AppUtils && window.AppUtils.showToast) window.AppUtils.showToast('保存失败，请稍后重试', 'danger');
            }
        });

        copyButton.addEventListener('click', function() {
            const keywords = Array.from(keywordList.querySelectorAll('.keyword-text'))
                .map(span => span.textContent);

            if (keywords.length === 0) {
                if(window.AppUtils && window.AppUtils.showToast) window.AppUtils.showToast('没有关键词可复制', 'warning');
                return;
            }

            const textToCopy = keywords.join(', ');
            if (!navigator.clipboard) {
                const temp = document.createElement('textarea');
                temp.value = textToCopy;
                document.body.appendChild(temp);
                temp.select();
                document.execCommand('copy');
                document.body.removeChild(temp);
                if(window.AppUtils && window.AppUtils.showToast) window.AppUtils.showToast('关键词已复制到剪贴板', 'success');
                return;
            }
            navigator.clipboard.writeText(textToCopy).then(() => {
                if(window.AppUtils && window.AppUtils.showToast) window.AppUtils.showToast('关键词已复制到剪贴板', 'success');
            }).catch(err => {
                console.error('复制失败:', err);
                if(window.AppUtils && window.AppUtils.showToast) window.AppUtils.showToast('复制失败，请手动复制', 'danger');
            });
        });

        async function addToHistory(domain) {
            const keywords = Array.from(keywordList.querySelectorAll('.keyword-text'))
                .map(span => span.textContent);
            if (keywords.length === 0) {
                return;
            }
            const optimisticRecord = {
                domain: domain || '未命名主题',
                time: new Date().toLocaleString(),
                keywords
            };
            prependHistoryItem(optimisticRecord);
            persistHistoryLocal();
            const saved = await saveHistoryRecord(domain, keywords);
            if (!saved && window.AppUtils && window.AppUtils.showToast) {
                window.AppUtils.showToast('历史记录保存失败，已仅本页显示', 'warning');
            }
        }

        function prependHistoryItem(itemData) {
            emptyHistory.style.display = 'none';
            const data = {
                domain: itemData.domain || '未命名主题',
                time: itemData.time || '',
                keywords: Array.isArray(itemData.keywords) ? itemData.keywords : []
            };
            const itemKey = buildHistoryKey(data);
            const exists = Array.from(historyList.querySelectorAll('[data-history-item="1"]'))
                .some(el => el.dataset.historyKey === itemKey);
            if (exists) {
                return;
            }
            const historyItem = document.createElement('div');
            historyItem.className = 'kw-history-item';
            historyItem.dataset.historyItem = '1';
            historyItem.dataset.historyKey = itemKey;
            historyItem.dataset.keywords = JSON.stringify(data.keywords || []);
            historyItem.innerHTML = `
                <div class="kw-history-top">
                    <div class="kw-history-domain">${escapeHtml(data.domain)}</div>
                    <div class="kw-history-time">${escapeHtml(data.time)}</div>
                </div>
                ${renderHistoryKeywords(data.keywords || [])}
            `;
            historyList.insertBefore(historyItem, historyList.firstChild);
            trimHistory();
        }

        function trimHistory() {
            const items = historyList.querySelectorAll('[data-history-item="1"]');
            if (items.length <= 15) return;
            for (let i = 15; i < items.length; i += 1) {
                items[i].remove();
            }
            persistHistoryLocal();
        }

        function collectHistoryRecordsFromDom() {
            return Array.from(historyList.querySelectorAll('[data-history-item="1"]')).map(el => {
                const domainEl = el.querySelector('.kw-history-domain');
                const timeEl = el.querySelector('.kw-history-time');
                let keywords = [];
                try {
                    keywords = JSON.parse(el.dataset.keywords || '[]');
                } catch (e) {
                    keywords = [];
                }
                return {
                    domain: domainEl ? domainEl.textContent : '',
                    time: timeEl ? timeEl.textContent : '',
                    keywords: Array.isArray(keywords) ? keywords : []
                };
            });
        }

        function persistHistoryLocal() {
            try {
                const items = collectHistoryRecordsFromDom();
                localStorage.setItem(historyStorageKey, JSON.stringify(items));
            } catch (e) {
                console.error('本地持久化失败:', e);
            }
        }

        function loadHistoryLocal() {
            try {
                const raw = localStorage.getItem(historyStorageKey);
                if (!raw) {
                    return [];
                }
                const data = JSON.parse(raw);
                if (!Array.isArray(data)) {
                    return [];
                }
                return data;
            } catch (e) {
                return [];
            }
        }

        async function saveHistoryRecord(domain, keywords) {
            try {
                const response = await fetch('/keywords/history/add', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ domain, keywords })
                });
                const text = await response.text();
                let payload = null;
                try {
                    payload = JSON.parse(text);
                } catch (e) {
                    payload = null;
                }
                if (!response.ok || !payload || !payload.ok || !payload.data) {
                    return false;
                }
                return true;
            } catch (e) {
                console.error('保存历史失败:', e);
                return false;
            }
        }

        async function loadHistory() {
            const localItems = loadHistoryLocal();
            if (localItems.length > 0) {
                emptyHistory.style.display = 'none';
                for (let i = localItems.length - 1; i >= 0; i -= 1) {
                    const item = localItems[i];
                    prependHistoryItem({
                        domain: item.domain || '未命名主题',
                        time: item.time || '',
                        keywords: Array.isArray(item.keywords) ? item.keywords : []
                    });
                }
            }
            try {
                const response = await fetch('/keywords/history?limit=15');
                const payload = await response.json();
                if (!response.ok || !payload.ok || !Array.isArray(payload.data)) {
                    trimHistory();
                    persistHistoryLocal();
                    return;
                }
                const existingCount = historyList.querySelectorAll('[data-history-item="1"]').length;
                if (payload.data.length === 0 && existingCount === 0) {
                    emptyHistory.style.display = '';
                    persistHistoryLocal();
                    return;
                }
                emptyHistory.style.display = 'none';
                for (let i = payload.data.length - 1; i >= 0; i -= 1) {
                    const item = payload.data[i];
                    prependHistoryItem({
                        domain: item.domain || '未命名主题',
                        time: item.time || '',
                        keywords: Array.isArray(item.keywords) ? item.keywords : []
                    });
                }
                trimHistory();
                persistHistoryLocal();
            } catch (e) {
                console.error('加载历史失败:', e);
                trimHistory();
                persistHistoryLocal();
            }
        }

        function buildHistoryKey(itemData) {
            const domain = String(itemData.domain || '');
            const time = String(itemData.time || '');
            const kws = Array.isArray(itemData.keywords) ? itemData.keywords.map(s => String(s || '')) : [];
            return `${domain}__${time}__${kws.join('|')}`;
        }

        function renderHistoryKeywords(keywords) {
            const safeKeywords = Array.isArray(keywords) ? keywords.filter(Boolean) : [];
            const showKeywords = safeKeywords.slice(0, 3);
            const chips = showKeywords.map(function(keyword) {
                return `<span class="kw-history-keyword-chip">${escapeHtml(String(keyword))}</span>`;
            }).join('');
            const tail = safeKeywords.length > 3 ? '<span class="kw-history-ellipsis">...</span>' : '';
            return `<div class="kw-history-keywords">${chips}${tail}</div>`;
        }

        function showToast(message, type) {
            alert(message);
        }

        if (!(window.AppUtils && window.AppUtils.showToast)) {
            window.AppUtils = {
                showToast
            };
        }
    });