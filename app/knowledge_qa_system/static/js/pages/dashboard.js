document.addEventListener('DOMContentLoaded', function () {
        fetchLogs();
        fetchHomeCollections();
        setInterval(fetchLogs, 5000);
    });

    function fetchLogs() {
        fetch('/api/logs')
            .then(response => response.json())
            .then(data => {
                if (data.status !== 'success') return;
                renderLogs(data.data || []);
            })
            .catch(() => {});
    }

    function renderLogs(logs) {
        const container = document.getElementById('systemLogs');
        if (!logs.length) {
            container.innerHTML = '<div class="text-center opacity-75 mt-4">暂无日志记录</div>';
            return;
        }
        container.innerHTML = logs.slice(0, 40).map(log => {
            const level = (log.level || 'info').toLowerCase();
            const colorMap = { error: '#ff8686', warning: '#ffd35e', success: '#6bdf9f', info: '#dbe6ff' };
            const color = colorMap[level] || '#dbe6ff';
            return `<div class="small-log-row" style="color:${color};"><span class="opacity-75 me-2">[${log.timestamp || ''}]</span><span class="fw-semibold me-2">[${(log.level || 'INFO').toUpperCase()}]</span><span>${log.message || ''}</span></div>`;
        }).join('');
    }

    async function fetchHomeCollections() {
        await Promise.all([fetchKnowledgeBases(), fetchChatSessions()]);
    }

    async function fetchKnowledgeBases() {
        const container = document.getElementById('kbQuickGrid');
        const colorPalette = ['#3b82f6', '#10b981', '#22c55e', '#0ea5e9'];
        const iconPalette = ['fa-layer-group', 'fa-database', 'fa-folder-open', 'fa-book'];
        try {
            const { data: result } = await AppUtils.fetchJSONCached('/api/knowledge-base/list', 15000);
            if (result.status !== 'success') throw new Error(result.message || '加载失败');
            const items = (result.data || []).slice(0, 4);
            const cards = items.map((kb, idx) => {
                const icon = iconPalette[idx % iconPalette.length];
                const color = colorPalette[idx % colorPalette.length];
                const name = escapeHtml(kb.name || '未命名知识库');
                const docCount = Number(kb.document_count || 0).toLocaleString();
                const parsedCount = Number(kb.parsed_doc_count || 0).toLocaleString();
                const time = escapeHtml(kb.create_time || '');
                return `<a href="/knowledge-base" class="quick-card"><div class="quick-card-top"><span class="quick-icon" style="background: ${color};"><i class="fas ${icon}"></i></span><span class="quick-name">${name}</span></div><div class="quick-sub">${parsedCount}/${docCount} 文档已解析</div><div class="quick-time">${time || '创建时间未知'}</div></a>`;
            });
            if (!items.length) {
                cards.push('<a href="/knowledge-base" class="quick-card"><div class="quick-card-top"><span class="quick-icon" style="background: #64748b;"><i class="fas fa-inbox"></i></span><span class="quick-name">暂无知识库</span></div><div class="quick-sub">去创建你的第一个知识库</div><div class="quick-time">点击进入管理页</div></a>');
            }
            cards.push('<a href="/knowledge-base" class="quick-card quick-view-all">See All <i class="fas fa-angle-right ms-2"></i></a>');
            container.innerHTML = cards.join('');
        } catch (_) {
            container.innerHTML = '<a href="/knowledge-base" class="quick-card"><div class="quick-card-top"><span class="quick-icon" style="background: #ef4444;"><i class="fas fa-circle-exclamation"></i></span><span class="quick-name">知识库加载失败</span></div><div class="quick-sub">请检查服务状态</div><div class="quick-time">点击进入管理页</div></a><a href="/knowledge-base" class="quick-card quick-view-all">See All <i class="fas fa-angle-right ms-2"></i></a>';
        }
    }

    async function fetchChatSessions() {
        const container = document.getElementById('chatQuickGrid');
        const colorPalette = ['#8b5cf6', '#6366f1', '#f59e0b', '#14b8a6'];
        const iconPalette = ['fa-message', 'fa-comments', 'fa-robot', 'fa-pen-to-square'];
        try {
            const { data: result } = await AppUtils.fetchJSONCached('/api/chat/list', 12000);
            if (result.status !== 'success') throw new Error(result.message || '加载失败');
            const items = (result.data || []).slice(0, 4);
            const cards = items.map((chat, idx) => {
                const icon = iconPalette[idx % iconPalette.length];
                const color = colorPalette[idx % colorPalette.length];
                const name = escapeHtml(chat.name || '未命名会话');
                const prompt = escapeHtml((chat.prompt || chat.prompt_text || '').slice(0, 24));
                const time = escapeHtml(chat.create_time_str || '');
                return `<a href="/chat" class="quick-card"><div class="quick-card-top"><span class="quick-icon" style="background: ${color};"><i class="fas ${icon}"></i></span><span class="quick-name">${name}</span></div><div class="quick-sub">${prompt || '知识增强对话会话'}</div><div class="quick-time">${time || '创建时间未知'}</div></a>`;
            });
            if (!items.length) {
                cards.push('<a href="/chat" class="quick-card"><div class="quick-card-top"><span class="quick-icon" style="background: #64748b;"><i class="fas fa-comment-slash"></i></span><span class="quick-name">暂无会话</span></div><div class="quick-sub">去创建你的第一个会话</div><div class="quick-time">点击进入聊天页</div></a>');
            }
            cards.push('<a href="/chat" class="quick-card quick-view-all">See All <i class="fas fa-angle-right ms-2"></i></a>');
            container.innerHTML = cards.join('');
        } catch (_) {
            container.innerHTML = '<a href="/chat" class="quick-card"><div class="quick-card-top"><span class="quick-icon" style="background: #ef4444;"><i class="fas fa-circle-exclamation"></i></span><span class="quick-name">会话加载失败</span></div><div class="quick-sub">请检查服务状态</div><div class="quick-time">点击进入聊天页</div></a><a href="/chat" class="quick-card quick-view-all">See All <i class="fas fa-angle-right ms-2"></i></a>';
        }
    }

    