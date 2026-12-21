const CHAT_RUNTIME_CONFIG = window.CHAT_RUNTIME_CONFIG || {};
let currentChatId = null;
let currentSessionId = null;
let chatSessions = {}; // Map chatId -> sessionId
let allKnowledgeBases = [];
let allChats = [];
let currentHistory = [];
let chatHistoryCache = {};
const CHAT_HISTORY_TTL_MS = 20000;
const CHAT_LAST_SELECTED_KEY = 'chat:lastSelected';
const CHAT_LAST_HISTORY_KEY = 'chat:lastHistory';
const CHAT_REQUEST_TIMEOUT_RAG_MS = Number(CHAT_RUNTIME_CONFIG?.frontend_timeout_ms?.rag || 180000);
const CHAT_REQUEST_TIMEOUT_SMALLTALK_MS = Number(CHAT_RUNTIME_CONFIG?.frontend_timeout_ms?.smalltalk || 45000);

function resolveChatRequestTimeoutMs(content) {
    const text = String(content || '').trim().toLowerCase();
    if (!text) {
        return CHAT_REQUEST_TIMEOUT_SMALLTALK_MS;
    }
    const normalized = text.replace(/\s+/g, '');
    const ragSignals = ['知识库', 'rag', '检索', '引用', '文献', '论文', '参考资料', '来源', '出处', '根据资料', '数据', '实验', '机理', '参数', '配方', '对比', '结论', '怎么', '如何', '为什么'];
    const smalltalkSignals = ['你好', '您好', '哈喽', '嗨', '在吗', '早上好', '中午好', '下午好', '晚上好', 'hi', 'hello', 'hey', 'thanks', 'thankyou', '谢谢', '多谢', '再见', '拜拜'];
    const ragMatched = ragSignals.some((item) => normalized.includes(item));
    const smalltalkMatched = smalltalkSignals.some((item) => normalized.includes(item));
    if (ragMatched && !smalltalkMatched) {
        return CHAT_REQUEST_TIMEOUT_RAG_MS;
    }
    if (smalltalkMatched && !ragMatched) {
        return CHAT_REQUEST_TIMEOUT_SMALLTALK_MS;
    }
    return normalized.length >= 12 ? CHAT_REQUEST_TIMEOUT_RAG_MS : Math.max(CHAT_REQUEST_TIMEOUT_SMALLTALK_MS, 12000);
}

function normalizeReferences(refs) {
    if (!Array.isArray(refs)) return [];
    const seen = new Set();
    const normalized = [];
    refs.forEach((item) => {
        if (!item) return;
        const refObj = typeof item === 'object' ? item : { document_name: String(item) };
        const datasetId = String(
            refObj.dataset_id ?? refObj.datasetId ?? refObj.kb_id ?? refObj.kbId ?? ''
        ).trim();
        const documentId = String(
            refObj.document_id ?? refObj.documentId ?? refObj.doc_id ?? refObj.docId ?? refObj.id ?? ''
        ).trim();
        const documentName = String(
            refObj.document_name ?? refObj.documentName ?? refObj.doc_name ?? refObj.docName ?? refObj.name ?? refObj.title ?? refObj.file_name ?? ''
        ).trim();
        const url = String(refObj.url ?? refObj.href ?? '').trim();
        if (!datasetId && !documentId && !documentName && !url) return;
        const key = `${datasetId}:${documentId}:${url}:${documentName}`;
        if (seen.has(key)) return;
        seen.add(key);
        normalized.push({ datasetId, documentId, documentName, url });
    });
    return normalized;
}

function normalizeMessageReferences(message) {
    if (!message || typeof message !== 'object') return message;
    const refs = message.references ?? message.reference ?? message.refs ?? [];
    return { ...message, references: normalizeReferences(refs) };
}

function buildReferencesHtml(refs) {
    const list = normalizeReferences(refs);
    const links = list.map((item, idx) => {
        const label = escapeHtml(item.documentName || `文献${idx + 1}`);
        if (item.datasetId && item.documentId) {
            const href = `/api/knowledge-base/${encodeURIComponent(item.datasetId)}/documents/${encodeURIComponent(item.documentId)}/preview`;
            return `<li><a href="${href}" target="_blank" rel="noopener">${label}</a></li>`;
        }
        if (item.url) {
            return `<li><a href="${escapeHtml(item.url)}" target="_blank" rel="noopener">${label}</a></li>`;
        }
        return `<li>${label}</li>`;
    }).join('');
    return `
        <div class="chat-references">
            <div class="title">引用论文</div>
            <ul class="mb-0">${links || '<li class="text-muted">暂无可用引用文献</li>'}</ul>
        </div>
    `;
}

document.addEventListener('DOMContentLoaded', async () => {
    await Promise.all([loadChatList(), loadKnowledgeBases()]);
    const queryChatId = new URLSearchParams(window.location.search).get('chat_id');
    if (queryChatId) {
        const matched = allChats.find((item) => String(item.id) === String(queryChatId));
        if (matched) {
            selectChat(matched.id, matched.name, { preferCache: true, skipNetworkWhenFresh: true });
            return;
        }
    }
    restoreLastSelectedChat();
});

function persistLastSelectedChat(chatId, chatName) {
    try {
        sessionStorage.setItem(CHAT_LAST_SELECTED_KEY, JSON.stringify({
            chatId: String(chatId || ''),
            chatName: String(chatName || ''),
            ts: Date.now()
        }));
    } catch (error) {}
}

function syncRecentChatAccess(chatId, chatName) {
    if (!window.AppUtils || typeof AppUtils.saveRecentAccess !== 'function') return;
    AppUtils.saveRecentAccess('chat', {
        id: chatId,
        title: chatName || '未命名对话',
        href: `/chat?chat_id=${encodeURIComponent(chatId)}`
    });
}

function restoreLastSelectedChat() {
    try {
        const raw = sessionStorage.getItem(CHAT_LAST_SELECTED_KEY);
        if (!raw) return;
        const parsed = JSON.parse(raw);
        const chatId = String(parsed.chatId || '');
        if (!chatId) return;
        const matched = allChats.find((item) => String(item.id) === chatId);
        if (!matched) return;
        selectChat(matched.id, matched.name, { preferCache: true, skipNetworkWhenFresh: true });
    } catch (error) {}
}

function setHistoryCache(chatId, history) {
    if (!chatId || !Array.isArray(history)) return;
    const normalized = history.map((item) => {
        if (!item || typeof item !== 'object') return item;
        const normalizedItem = normalizeMessageReferences(item);
        return { ...normalizedItem, animate: false, animated: true };
    });
    const payload = { ts: Date.now(), history: normalized };
    chatHistoryCache[String(chatId)] = payload;
    try {
        sessionStorage.setItem(CHAT_LAST_HISTORY_KEY, JSON.stringify({
            chatId: String(chatId),
            ts: payload.ts,
            history: normalized
        }));
    } catch (error) {}
}

function getHistoryCache(chatId) {
    const key = String(chatId || '');
    if (!key) return null;
    const local = chatHistoryCache[key];
    if (local && Array.isArray(local.history)) {
        return local;
    }
    try {
        const raw = sessionStorage.getItem(CHAT_LAST_HISTORY_KEY);
        if (!raw) return null;
        const parsed = JSON.parse(raw);
        if (String(parsed.chatId || '') !== key || !Array.isArray(parsed.history)) {
            return null;
        }
        const payload = { ts: Number(parsed.ts || 0), history: parsed.history };
        chatHistoryCache[key] = payload;
        return payload;
    } catch (error) {
        return null;
    }
}

function isHistoryCacheFresh(chatId) {
    const cache = getHistoryCache(chatId);
    if (!cache) return false;
    return (Date.now() - Number(cache.ts || 0)) <= CHAT_HISTORY_TTL_MS;
}

async function loadKnowledgeBases() {
    try {
        const { data: result } = await AppUtils.fetchJSONCached('/api/knowledge-base/list', 30000);
        if (result.status === 'success') {
            allKnowledgeBases = result.data;
        }
    } catch (error) {
        console.error('Failed to load KBs:', error);
    }
}

async function loadChatList() {
    const container = document.getElementById('chatList');
    try {
        const { data: result } = await AppUtils.fetchJSONCached('/api/chat/list', 20000);
        
        if (result.status === 'success') {
            allChats = result.data;
            container.innerHTML = '';
            if (result.data.length === 0) {
                container.innerHTML = '<div class="text-center py-4 text-muted">暂无对话</div>';
                return;
            }
            
            result.data.forEach(chat => {
                const item = document.createElement('a');
                item.href = '#';
                item.className = `list-group-item list-group-item-action chat-session-item ${currentChatId === chat.id ? 'active' : ''}`;
                item.dataset.chatId = chat.id;
                item.onclick = (e) => { e.preventDefault(); selectChat(chat.id, chat.name); };
                item.innerHTML = `
                    <div class="d-flex w-100 justify-content-between">
                        <h6 class="mb-1 text-truncate">${chat.name}</h6>
                    </div>
                    <small class="text-muted">${chat.create_time_str || ''}</small>
                `;
                container.appendChild(item);
            });
        }
    } catch (error) {
        container.innerHTML = '<div class="text-danger p-3">加载失败</div>';
    }
}

async function ensureSession(chatId) {
    if (chatSessions[chatId]) {
        currentSessionId = chatSessions[chatId];
        return currentSessionId;
    }
    
    try {
        const response = await fetch(`/api/chat/${chatId}/session`, { method: 'POST' });
        const result = await response.json();
        if (result.status === 'success') {
            currentSessionId = result.data.id;
            chatSessions[chatId] = currentSessionId;
            console.log('Session created:', currentSessionId);
            return currentSessionId;
        } else {
            console.error('Failed to create session:', result.message);
            return null;
        }
    } catch (error) {
        console.error('Error creating session:', error);
        return null;
    }
}

function renderHistory() {
    const container = document.getElementById('chatMessages');
    container.innerHTML = '';
    currentHistory.forEach((msg, index) => {
        const element = buildMessageElement(msg, index);
        container.appendChild(element);
        if (msg.role === 'assistant' && msg.animate && !msg.animated) {
            const contentNode = element.querySelector('.chat-content');
            if (contentNode) {
                animateMessage(contentNode, msg);
            }
        }
    });
    container.scrollTop = container.scrollHeight;
}

function buildMessageElement(message, index) {
    const role = message.role || 'assistant';
    const isUser = role === 'user';
    const isAssistant = role === 'assistant';
    const isSystem = role === 'system';
    const wrapper = document.createElement('div');
    wrapper.className = `d-flex mb-3 message-row ${isUser ? 'justify-content-end' : 'justify-content-start'}`;

    const bubbleClass = isUser ? 'bg-primary text-white' : 'bg-white border';
    let htmlContent = message.content || '';
    if (!(isAssistant && message.animate && !message.animated)) {
        try {
            htmlContent = marked.parse(message.content || '');
        } catch (e) {
            console.error('Markdown parse error:', e);
        }
    } else {
        htmlContent = '';
    }

    let actionsHtml = '';
    const referencesHtml = isAssistant ? buildReferencesHtml(message.references) : '';
    if (!isSystem) {
        const showRegenerate = isAssistant && index === currentHistory.length - 1;
        const isLastMessage = index === currentHistory.length - 1;
        actionsHtml = `
            <div class="message-actions ${isUser ? 'align-end' : ''}">
                <div class="message-action-group">
                    <button type="button" class="message-action-btn" onclick="copyMessage(${index})" title="复制">
                        <i class="fas fa-copy"></i>
                    </button>
                    ${showRegenerate ? `
                    <button type="button" class="message-action-btn" onclick="regenerateMessage(${index})" title="重新生成">
                        <i class="fas fa-sync-alt"></i>
                    </button>` : ''}
                    <button type="button" class="message-action-btn" onclick="deleteMessage(${index})" title="删除">
                        <i class="fas fa-trash"></i>
                    </button>
                    ${!isLastMessage ? `
                    <button type="button" class="message-action-btn" onclick="rollbackToMessage(${index})" title="回滚到此">
                        <i class="fas fa-undo-alt"></i>
                    </button>` : ''}
                </div>
            </div>
        `;
    }

    wrapper.innerHTML = `
        <div class="d-flex flex-column" style="max-width: 80%;">
            ${actionsHtml}
            <div class="p-3 rounded shadow-sm ${bubbleClass}">
                <div class="chat-content">
                    ${htmlContent}
                </div>
                ${referencesHtml}
            </div>
        </div>
    `;

    if (!(isAssistant && message.animate && !message.animated)) {
        wrapper.querySelectorAll('pre code').forEach((block) => {
            hljs.highlightElement(block);
        });
    }

    return wrapper;
}

function animateMessage(node, message) {
    const text = message.content || '';
    let index = 0;
    let lastRenderedLength = -1;
    const chunkSize = 4;
    const step = () => {
        if (index < text.length) {
            index = Math.min(text.length, index + chunkSize);
            const current = text.slice(0, index);
            if (current.length !== lastRenderedLength) {
                try {
                    node.innerHTML = marked.parse(current);
                } catch (e) {
                    node.textContent = current;
                }
                lastRenderedLength = current.length;
            }
            setTimeout(step, 15);
        } else {
            message.animated = true;
            message.animate = false;
            try {
                node.innerHTML = marked.parse(text);
            } catch (e) {
                node.textContent = text;
            }
            node.querySelectorAll('pre code').forEach((block) => {
                hljs.highlightElement(block);
            });
        }
    };
    step();
}

function addLocalMessage(role, content, extra = {}) {
    const message = normalizeMessageReferences({ role, content, ...extra });
    if (role === 'assistant') {
        message.animate = true;
    }
    currentHistory.push(message);
    if (currentChatId) {
        setHistoryCache(currentChatId, currentHistory);
    }
    renderHistory();
}

async function reloadHistory() {
    if (!currentChatId) return;
    try {
        const endpoint = `/api/chat/${currentChatId}/history`;
        const { data: result } = await AppUtils.fetchJSONCached(endpoint, 8000);
        if (result.status === 'success' && Array.isArray(result.data)) {
            currentHistory = result.data.map((item) => normalizeMessageReferences(item));
            setHistoryCache(currentChatId, currentHistory);
        } else {
            currentHistory = [];
            setHistoryCache(currentChatId, currentHistory);
        }
    } catch (error) {
        console.error('Failed to load history:', error);
        currentHistory = [];
        setHistoryCache(currentChatId, currentHistory);
    }
    renderHistory();
}

function copyMessage(index) {
    const msg = currentHistory[index];
    if (!msg) return;
    const text = msg.content || '';
    navigator.clipboard.writeText(text);
}

async function deleteMessage(index) {
    if (!currentChatId) return;
    try {
        const response = await fetch(`/api/chat/${currentChatId}/history/delete`, {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({ index })
        });
        const result = await response.json();
        if (result.status === 'success') {
            AppUtils.invalidateCache(`/api/chat/${currentChatId}/history`);
            await reloadHistory();
        } else {
            await AppUtils.showAlert('删除失败: ' + result.message, '删除失败');
        }
    } catch (error) {
        await AppUtils.showAlert('删除失败', '删除失败');
    }
}

async function rollbackToMessage(index) {
    if (!currentChatId) return;
    const deletedCount = currentHistory.length - index - 1;
    const confirmed = await AppUtils.showConfirm(
        `将回滚到此消息，删除之后的 ${deletedCount} 条消息。此操作不可撤销，确定继续吗？`,
        '回滚确认',
        '回滚',
        '取消'
    );
    if (!confirmed) return;

    try {
        const response = await fetch(`/api/chat/${currentChatId}/history/rollback`, {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({ index })
        });
        const result = await response.json();
        if (result.status === 'success') {
            AppUtils.invalidateCache(`/api/chat/${currentChatId}/history`);
            await reloadHistory();
        } else {
            await AppUtils.showAlert('回滚失败: ' + result.message, '回滚失败');
        }
    } catch (error) {
        await AppUtils.showAlert('回滚失败', '回滚失败');
    }
}

async function regenerateMessage(index) {
    if (!currentChatId) return;
    const target = currentHistory[index];
    if (!target || target.role !== 'assistant') return;
    let userContent = null;
    for (let i = index - 1; i >= 0; i -= 1) {
        if (currentHistory[i] && currentHistory[i].role === 'user') {
            userContent = currentHistory[i].content;
            break;
        }
    }
    if (!userContent) {
        alert('未找到对应的用户问题');
        return;
    }
    // 构建该消息之前的对话历史
    const priorHistory = currentHistory
        .slice(0, index)
        .filter(m => m.role === 'user' || m.role === 'assistant')
        .slice(-50)
        .map(m => ({ role: m.role, content: m.content }));
    priorHistory.push({ role: 'user', content: userContent });

    if (!currentSessionId) {
        await ensureSession(currentChatId);
        if (!currentSessionId) {
            alert('无法建立会话，请稍后重试');
            return;
        }
    }
    try {
        const response = await fetch(`/api/chat/${currentChatId}/message/regenerate`, {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({
                assistant_index: index,
                user_message: userContent,
                messages: priorHistory,
                session_id: currentSessionId
            })
        });
        const result = await response.json();
        if (result.status === 'success') {
            AppUtils.invalidateCache(`/api/chat/${currentChatId}/history`);
            await reloadHistory();
        } else {
            alert('重新生成失败: ' + result.message);
        }
    } catch (error) {
        alert('重新生成失败');
    }
}

// --- New Chat Wizard ---

function showNewChatModal() {
    // Reset Modal
    document.getElementById('newChatTitle').value = '';
    document.getElementById('step1').style.display = 'block';
    document.getElementById('step2').style.display = 'none';
    
    const modal = new bootstrap.Modal(document.getElementById('newChatModal'));
    modal.show();
}

function goToStep2() {
    const title = document.getElementById('newChatTitle').value.trim();
    if (!title) {
        alert('请输入对话标题');
        return;
    }
    
    document.getElementById('step1').style.display = 'none';
    document.getElementById('step2').style.display = 'block';
    
    renderKbSelection('kbSelectionList');
}

function goToStep1() {
    document.getElementById('step2').style.display = 'none';
    document.getElementById('step1').style.display = 'block';
}

function renderKbSelection(containerId, selectedIds = []) {
    const container = document.getElementById(containerId);
    container.innerHTML = '';
    
    if (allKnowledgeBases.length === 0) {
        container.innerHTML = '<div class="text-center text-muted">暂无可用知识库</div>';
        return;
    }
    
    allKnowledgeBases.forEach(kb => {
        const label = document.createElement('label');
        label.className = 'list-group-item d-flex gap-2';
        const isChecked = selectedIds.includes(kb.id) ? 'checked' : '';
        
        label.innerHTML = `
            <input class="form-check-input flex-shrink-0" type="checkbox" value="${kb.id}" ${isChecked}>
            <span>
                ${kb.name}
                <small class="d-block text-muted">${kb.document_count} 文档</small>
            </span>
        `;
        container.appendChild(label);
    });
}

async function createNewChat() {
    const title = document.getElementById('newChatTitle').value.trim();
    const checkedKbs = Array.from(document.querySelectorAll('#kbSelectionList input:checked')).map(cb => cb.value);
    
    const btn = event.target;
    const originalText = btn.innerHTML;
    btn.disabled = true;
    btn.innerHTML = '创建中...';
    
    try {
        // 1. Create Chat
        const createRes = await fetch('/api/chat/create', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({ name: title })
        });
        const createResult = await createRes.json();
        
        if (createResult.status === 'success') {
            const chatId = createResult.data.id;
            
            // 2. Update with KBs if selected
            if (checkedKbs.length > 0) {
                await fetch(`/api/chat/${chatId}/update`, {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({ kb_ids: checkedKbs })
                });
            }
            
            // Close modal and load chat
            bootstrap.Modal.getInstance(document.getElementById('newChatModal')).hide();
            AppUtils.invalidateCache('/api/chat/list');
            loadChatList();
            selectChat(chatId, title);
        } else {
            alert('创建失败: ' + createResult.message);
        }
    } catch (error) {
        console.error(error);
        alert('创建出错');
    } finally {
        btn.disabled = false;
        btn.innerHTML = originalText;
    }
}

// --- Chat Logic ---

async function selectChat(chatId, chatName, options = {}) {
    const preferCache = options.preferCache !== false;
    const skipNetworkWhenFresh = options.skipNetworkWhenFresh !== false;
    const sameChat = String(currentChatId || '') === String(chatId || '');
    currentChatId = chatId;
    currentSessionId = null; // Reset current session
    
    document.getElementById('chatHeader').style.display = 'flex';
    document.getElementById('chatHeader').style.setProperty('display', 'flex', 'important');
    document.getElementById('chatMessages').style.display = 'block';
    document.getElementById('chatInputArea').style.display = 'block';
    
    document.getElementById('currentChatTitle').textContent = chatName;
    persistLastSelectedChat(chatId, chatName);
    syncRecentChatAccess(chatId, chatName);
    
    // Highlight in sidebar
    document.querySelectorAll('#chatList .list-group-item').forEach(item => {
        item.classList.remove('active');
        if (item.dataset.chatId === String(chatId)) {
            item.classList.add('active');
        }
    });
    
    const cached = preferCache ? getHistoryCache(chatId) : null;
    if (cached && Array.isArray(cached.history)) {
        currentHistory = [...cached.history];
        renderHistory();
    } else {
        currentHistory = [];
        renderHistory();
    }
    if (!sameChat && (!cached || !skipNetworkWhenFresh || !isHistoryCacheFresh(chatId))) {
        await reloadHistory();
    } else if (!cached) {
        await reloadHistory();
    }
    if (currentHistory.length === 0) {
        addLocalMessage('system', '您好！我是您的智能助手，请问有什么可以帮您？');
    }
    
    // Initialize session
    ensureSession(chatId);
}

async function sendMessage() {
    const input = document.getElementById('messageInput');
    const content = input.value.trim();

    if (!content || !currentChatId) return;

    // Ensure session exists
    if (!currentSessionId) {
        await ensureSession(currentChatId);
        if (!currentSessionId) {
            addLocalMessage('system', '无法建立会话，请稍后重试');
            return;
        }
    }

    // UI Update
    addLocalMessage('user', content);
    input.value = '';

    // Try streaming first, fall back to non-streaming
    const supportsStream = typeof ReadableStream !== 'undefined' && typeof TextDecoder !== 'undefined';
    if (supportsStream) {
        await sendMessageStream(content);
    } else {
        await sendMessageNonStream(content);
    }
}

async function sendMessageStream(content) {
    const loadingId = 'loading-' + Date.now();
    const loadingDiv = document.createElement('div');
    loadingDiv.id = loadingId;
    loadingDiv.className = 'd-flex mb-3 justify-content-start';
    loadingDiv.innerHTML = `
        <div class="p-3 rounded shadow-sm bg-white border">
            <i class="fas fa-spinner fa-spin text-muted"></i> 思考中...
        </div>
    `;
    document.getElementById('chatMessages').appendChild(loadingDiv);

    let timeoutId = null;
    const controller = new AbortController();

    const removeLoading = () => {
        const loadingEl = document.getElementById(loadingId);
        if (loadingEl) loadingEl.remove();
    };

    try {
        const requestTimeoutMs = resolveChatRequestTimeoutMs(content);
        timeoutId = setTimeout(() => controller.abort(), requestTimeoutMs);

        const MAX_HISTORY = 50;
        const historyMessages = currentHistory
            .filter(m => m.role === 'user' || m.role === 'assistant')
            .slice(-MAX_HISTORY)
            .map(m => ({ role: m.role, content: m.content }));
        const messages = [...historyMessages, { role: 'user', content: content }];

        const response = await fetch(`/api/chat/${currentChatId}/completions/stream`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            signal: controller.signal,
            body: JSON.stringify({ messages, session_id: currentSessionId })
        });

        if (!response.ok) {
            throw new Error('HTTP ' + response.status);
        }

        // Replace loading spinner with an empty assistant bubble
        removeLoading();
        const bubbleId = 'msg-stream-' + Date.now();
        const bubbleDiv = document.createElement('div');
        bubbleDiv.id = bubbleId;
        bubbleDiv.className = 'd-flex mb-3 justify-content-start';
        bubbleDiv.innerHTML = `<div class="p-3 rounded shadow-sm bg-white border" style="max-width:85%;"><div class="markdown-content" id="${bubbleId}-content"></div></div>`;
        document.getElementById('chatMessages').appendChild(bubbleDiv);

        const contentEl = document.getElementById(bubbleId + '-content');
        let fullText = '';
        let referencesSeen = [];

        // Read SSE stream
        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        let buffer = '';

        while (true) {
            const { done, value } = await reader.read();
            if (done) break;
            buffer += decoder.decode(value, { stream: true });

            // Parse SSE data lines
            const lines = buffer.split('\n');
            buffer = lines.pop() || '';  // keep incomplete line in buffer

            for (const line of lines) {
                if (!line.startsWith('data: ')) continue;
                try {
                    const event = JSON.parse(line.slice(6));
                    if (event.type === 'token') {
                        fullText += event.content;
                        contentEl.innerHTML = marked.parse(fullText);
                        // Scroll to bottom
                        bubbleDiv.scrollIntoView({ behavior: 'smooth', block: 'end' });
                    } else if (event.type === 'done') {
                        referencesSeen = event.references || [];
                        fullText = event.answer || fullText;
                        contentEl.innerHTML = marked.parse(fullText);
                    } else if (event.type === 'error') {
                        contentEl.innerHTML = marked.parse(fullText + '\n\n⚠️ ' + event.message);
                    }
                } catch (e) { /* skip malformed SSE lines */ }
            }
            // Flush remaining buffer
            if (buffer && !done) {
                // Try parsing whatever remains
            }
        }

        // Finalize: add references if any
        if (referencesSeen && referencesSeen.length > 0) {
            const refHtml = '<hr class="my-2"><small class="text-muted"><i class="fas fa-book-open me-1"></i>参考来源：' +
                referencesSeen.map(r => `<span class="badge bg-light text-dark me-1">${r.document_name || r.document_id}</span>`).join('') +
                '</small>';
            contentEl.innerHTML += refHtml;
        }

        // Update local history
        currentHistory.push({ role: 'user', content });
        currentHistory.push({ role: 'assistant', content: fullText, references: referencesSeen });
        AppUtils.invalidateCache(`/api/chat/${currentChatId}/history`);

    } catch (error) {
        removeLoading();
        if (timeoutId) clearTimeout(timeoutId);
        if (error && error.name === 'AbortError') {
            addLocalMessage('system', '响应超时，请稍后重试');
        } else {
            // Fall back to non-streaming on error
            console.warn('Stream failed, falling back to non-streaming:', error);
            await sendMessageNonStream(content);
        }
    }
}

async function sendMessageNonStream(content) {
    const loadingId = 'loading-' + Date.now();
    const loadingDiv = document.createElement('div');
    loadingDiv.id = loadingId;
    loadingDiv.className = 'd-flex mb-3 justify-content-start';
    loadingDiv.innerHTML = `
        <div class="p-3 rounded shadow-sm bg-white border">
            <i class="fas fa-spinner fa-spin text-muted"></i> 思考中...
        </div>
    `;
    document.getElementById('chatMessages').appendChild(loadingDiv);

    let timeoutId = null;
    const controller = new AbortController();
    const removeLoading = () => {
        const loadingEl = document.getElementById(loadingId);
        if (loadingEl) loadingEl.remove();
    };

    try {
        const requestTimeoutMs = resolveChatRequestTimeoutMs(content);
        timeoutId = setTimeout(() => controller.abort(), requestTimeoutMs);

        const MAX_HISTORY = 50;
        const historyMessages = currentHistory
            .filter(m => m.role === 'user' || m.role === 'assistant')
            .slice(-MAX_HISTORY)
            .map(m => ({ role: m.role, content: m.content }));
        const messages = [...historyMessages, { role: 'user', content: content }];

        const response = await fetch(`/api/chat/${currentChatId}/completions`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            signal: controller.signal,
            body: JSON.stringify({ messages, session_id: currentSessionId })
        });

        const result = await response.json();
        removeLoading();
        if (timeoutId) clearTimeout(timeoutId);

        if (result.status === 'success') {
            let answerContent = result.data;
            let references = [];
            if (typeof result.data === 'object' && result.data !== null) {
                answerContent = result.data.answer || result.data.content || JSON.stringify(result.data);
                references = result.data.references ?? result.data.reference ?? [];
            }
            addLocalMessage('assistant', answerContent, { references });
            AppUtils.invalidateCache(`/api/chat/${currentChatId}/history`);
        } else {
            addLocalMessage('system', 'Error: ' + result.message);
        }
    } catch (error) {
        removeLoading();
        if (timeoutId) clearTimeout(timeoutId);
        if (error && error.name === 'AbortError') {
            addLocalMessage('system', '响应超时，请稍后重试');
        } else {
            addLocalMessage('system', '网络错误，请重试');
        }
    }
}

// Handle Enter key
document.getElementById('messageInput').addEventListener('keypress', function(e) {
    if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault();
        sendMessage();
    }
});

// --- Settings & Delete ---

function showChatSettings() {
    const chat = allChats.find(c => c.id === currentChatId);
    if (!chat) return;

    // Pre-fill Prompt
    document.getElementById('settingsPrompt').value = chat.prompt || chat.prompt_text || chat.description || ''; 

    // Pre-fill Parameters
    document.getElementById('settingsThreshold').value = chat.similarity_threshold !== undefined ? chat.similarity_threshold : 0.2;
    document.getElementById('settingsTopN').value = chat.top_n !== undefined ? chat.top_n : 8;

    // Pre-select KBs
    // chat.dataset_ids might be the field
    const selectedKbIds = chat.dataset_ids || [];
    
    renderKbSelection('settingsKbList', selectedKbIds);
    const modal = new bootstrap.Modal(document.getElementById('chatSettingsModal'));
    modal.show();
}

async function saveChatSettings() {
    const checkedKbs = Array.from(document.querySelectorAll('#settingsKbList input:checked')).map(cb => cb.value);
    const prompt = document.getElementById('settingsPrompt').value.trim();
    const threshold = document.getElementById('settingsThreshold').value;
    const topN = document.getElementById('settingsTopN').value;
    
    try {
        await fetch(`/api/chat/${currentChatId}/update`, {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({ 
                kb_ids: checkedKbs,
                prompt: prompt,
                similarity_threshold: threshold,
                top_n: topN
            })
        });
        bootstrap.Modal.getInstance(document.getElementById('chatSettingsModal')).hide();
        await AppUtils.showAlert('设置已更新，请刷新页面查看最新状态', '更新成功');
        AppUtils.invalidateCache('/api/chat/list');
        loadChatList(); // Reload to get updated config
    } catch (error) {
        await AppUtils.showAlert('更新失败', '更新失败');
    }
}

async function deleteCurrentChat() {
    if (!(await AppUtils.showConfirm('确定要删除当前对话吗？', '删除确认', '删除', '取消'))) return;
    
    try {
        await fetch(`/api/chat/${currentChatId}/delete`, { method: 'POST' });
        AppUtils.invalidateCache('/api/chat/list');
        AppUtils.invalidateCache(`/api/chat/${currentChatId}/history`);
        loadChatList();
        currentChatId = null;
        document.getElementById('chatHeader').style.setProperty('display', 'none', 'important');
        document.getElementById('chatMessages').style.display = 'none';
        document.getElementById('chatInputArea').style.display = 'none';
    } catch (error) {
        await AppUtils.showAlert('删除失败', '删除失败');
    }
}