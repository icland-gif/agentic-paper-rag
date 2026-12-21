const EVAL_POLL_INTERVAL_MS = 3000;
let evalPollTimer = null;
let allChats = [];

document.addEventListener('DOMContentLoaded', () => {
    loadChatsForEval();
    loadEvalHistory();
});

async function loadChatsForEval() {
    try {
        const { data: result } = await AppUtils.fetchJSONCached('/api/chat/list', 20000);
        if (result.status === 'success' && Array.isArray(result.data)) {
            allChats = result.data;
            const sel = document.getElementById('evalChatSelect');
            sel.innerHTML = '<option value="">-- 选择对话 --</option>';
            allChats.forEach(chat => {
                const dsInfo = (chat.dataset_ids && chat.dataset_ids.length)
                    ? ` (${chat.dataset_ids.length} 个知识库)` : '';
                sel.innerHTML += `<option value="${chat.id}">${chat.name}${dsInfo}</option>`;
            });
        }
    } catch (e) { console.error(e); }
}

async function loadEvalHistory() {
    const container = document.getElementById('evalHistoryList');
    try {
        const { data: result } = await fetch('/api/evaluation/list').then(r => r.json());
        if (result.status === 'success' && Array.isArray(result.data) && result.data.length) {
            container.innerHTML = result.data.map(r => `
                <a href="#" class="list-group-item list-group-item-action d-flex justify-content-between align-items-center"
                   onclick="loadReport('${r.eval_id}')">
                    <span class="text-truncate small">${r.timestamp || r.eval_id}</span>
                    <small class="text-muted">${r.total_questions}题</small>
                </a>
            `).join('');
        } else {
            container.innerHTML = '<div class="text-muted text-center small">暂无历史报告</div>';
        }
    } catch (e) {
        container.innerHTML = '<div class="text-danger small">加载失败</div>';
    }
}

async function uploadQuestionsFile() {
    const fileInput = document.getElementById('evalFileInput');
    const file = fileInput.files[0];
    if (!file) return;
    const formData = new FormData();
    formData.append('file', file);
    try {
        const resp = await fetch('/api/evaluation/upload', { method: 'POST', body: formData });
        const result = await resp.json();
        if (result.status === 'success') {
            const questions = result.data.questions;
            document.getElementById('evalQuestionsInput').value = questions.map(q =>
                typeof q === 'string' ? q : JSON.stringify(q)
            ).join('\n');
            AppUtils.showAlert(`已加载 ${result.data.count} 道题目`, '上传成功');
        } else {
            AppUtils.showAlert(result.message, '上传失败');
        }
    } catch (e) {
        AppUtils.showAlert('上传出错', '错误');
    }
}

function parseQuestions() {
    const raw = document.getElementById('evalQuestionsInput').value.trim();
    if (!raw) return [];

    // Merge multi-line JSON objects into single lines before parsing
    const merged = [];
    let buf = '';
    for (const line of raw.split('\n')) {
        const trimmed = line.trim();
        if (!trimmed) continue;
        if (buf) {
            buf += ' ' + trimmed;
            if (trimmed.endsWith('}') || trimmed.endsWith('}"') || trimmed.endsWith('"}')) {
                merged.push(buf);
                buf = '';
            }
        } else if (trimmed.startsWith('{') && !trimmed.endsWith('}') && !trimmed.endsWith('}"') && !trimmed.endsWith('"}')) {
            buf = trimmed;
        } else {
            merged.push(trimmed);
        }
    }
    if (buf) merged.push(buf);

    const questions = [];
    for (const line of merged) {
        const trimmed = line.trim();
        if (trimmed.startsWith('{')) {
            try {
                const obj = JSON.parse(trimmed);
                if (obj.question) {
                    questions.push(obj);
                    continue;
                }
            } catch (e) {
                // JSON parse failed, fall through to treat as plain text
            }
        }
        questions.push({ question: trimmed });
    }
    return questions;
}

async function startEvaluation() {
    const chatId = document.getElementById('evalChatSelect').value;
    const questions = parseQuestions();
    if (!chatId) { AppUtils.showAlert('请选择对话', '参数错误'); return; }
    if (!questions.length) { AppUtils.showAlert('请输入至少一道测试题', '参数错误'); return; }

    const btn = document.getElementById('evalRunBtn');
    btn.disabled = true;
    btn.innerHTML = '<i class="fas fa-spinner fa-spin"></i> 提交中...';

    try {
        const resp = await fetch('/api/evaluation/run', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ chat_id: chatId, test_questions: questions })
        });
        const result = await resp.json();
        if (result.status === 'success') {
            document.getElementById('evalProgressArea').classList.remove('d-none');
            document.getElementById('evalProgressBar').style.width = '0%';
            document.getElementById('evalProgressText').textContent = '评测中...';
            document.getElementById('evalStatusBadge').className = 'badge bg-warning status-badge';
            document.getElementById('evalStatusBadge').textContent = '运行中';
            pollProgress(result.data.eval_id);
        } else {
            AppUtils.showAlert(result.message, '启动失败');
        }
    } catch (e) {
        AppUtils.showAlert('启动评测失败', '错误');
    } finally {
        btn.disabled = false;
        btn.innerHTML = '<i class="fas fa-play"></i> 开始评测';
    }
}

function pollProgress(evalId) {
    if (evalPollTimer) clearInterval(evalPollTimer);
    evalPollTimer = setInterval(async () => {
        try {
            const resp = await fetch(`/api/evaluation/${evalId}/progress`);
            const result = await resp.json();
            if (result.status !== 'success') return;

            const p = result.data;
            const bar = document.getElementById('evalProgressBar');
            const pct = p.progress.total > 0 ? Math.round((p.progress.completed / p.progress.total) * 100) : 0;
            bar.style.width = `${pct}%`;
            document.getElementById('evalProgressText').textContent = p.message;

            if (p.state === 'completed') {
                clearInterval(evalPollTimer);
                evalPollTimer = null;
                document.getElementById('evalStatusBadge').className = 'badge bg-success status-badge';
                document.getElementById('evalStatusBadge').textContent = '已完成';
                loadReport(evalId);
                loadEvalHistory();
            } else if (p.state === 'failed') {
                clearInterval(evalPollTimer);
                evalPollTimer = null;
                document.getElementById('evalStatusBadge').className = 'badge bg-danger status-badge';
                document.getElementById('evalStatusBadge').textContent = '失败';
                AppUtils.showAlert(p.message, '评测失败');
            }
        } catch (e) { /* retry next poll */ }
    }, EVAL_POLL_INTERVAL_MS);
}

async function loadReport(evalId) {
    const area = document.getElementById('evalResultsArea');
    area.innerHTML = '<div class="text-center py-4"><i class="fas fa-spinner fa-spin"></i> 加载报告...</div>';
    try {
        const resp = await fetch(`/api/evaluation/${evalId}/report`);
        const result = await resp.json();
        if (result.status === 'success') {
            renderReport(result.data);
        } else {
            area.innerHTML = `<div class="text-danger text-center py-4">${result.message}</div>`;
        }
    } catch (e) {
        area.innerHTML = '<div class="text-danger text-center py-4">加载失败</div>';
    }
}

function renderReport(report) {
    const summary = report.metrics_summary || {};
    const perQuestion = report.per_question || [];

    const scoreClass = (v) => {
        if (v == null) return 'na';
        if (v >= 0.8) return 'excellent';
        if (v >= 0.6) return 'good';
        return 'poor';
    };

    const scoreLabel = (v) => v != null ? (v * 100).toFixed(1) + '%' : 'N/A';

    const metricDefs = [
        { key: 'faithfulness', label: '忠实度', desc: '回答是否基于检索内容' },
        { key: 'answer_relevancy', label: '相关性', desc: '回答是否切题' },
        { key: 'context_precision', label: '上下文精度', desc: '检索排序准确性' },
        { key: 'context_recall', label: '上下文召回', desc: '检索覆盖标准答案程度' },
        { key: 'answer_correctness', label: '正确性', desc: '与标准答案的事实一致性' },
    ];

    const availableMetrics = metricDefs.filter(m => summary[m.key] != null);
    const hasGroundTruth = summary['context_recall'] != null || summary['answer_correctness'] != null;

    // Scoring cards
    let cardsHtml = '<div class="d-flex flex-wrap gap-2 mb-4">';
    availableMetrics.forEach(m => {
        cardsHtml += `
            <div class="score-card score-${scoreClass(summary[m.key])}">
                <div class="value">${scoreLabel(summary[m.key])}</div>
                <div class="label" title="${m.desc}">${m.label}</div>
            </div>`;
    });
    if (!availableMetrics.length) {
        cardsHtml += '<div class="text-muted">暂无指标数据</div>';
    }
    cardsHtml += '</div>';

    // Info row
    let infoHtml = `<div class="d-flex gap-3 text-muted small mb-4">
        <span><i class="fas fa-robot"></i> 评测模型: ${report.eval_model || 'N/A'}</span>
        <span><i class="fas fa-question-circle"></i> 题目数: ${report.total_questions}</span>
        <span><i class="fas fa-calendar"></i> ${report.timestamp || ''}</span>
        ${hasGroundTruth ? '<span class="badge bg-info">含 Ground Truth</span>' : ''}
    </div>`;

    // Per-question table
    let tableHtml = '<h6 class="fw-semibold mb-2">逐题详情</h6>';
    tableHtml += '<div class="table-responsive" style="max-height: 500px; overflow-y:auto;">';
    tableHtml += '<table class="table table-sm table-hover"><thead><tr>';
    tableHtml += '<th>#</th><th>问题</th>';
    availableMetrics.forEach(m => { tableHtml += `<th>${m.label}</th>`; });
    tableHtml += '</tr></thead><tbody>';

    perQuestion.forEach((item, i) => {
        const qText = (item.question || '').length > 60
            ? item.question.slice(0, 60) + '...' : item.question;
        tableHtml += `<tr class="per-question-row" onclick="toggleQuestionDetail(${i})" data-row="${i}">`;
        tableHtml += `<td>${i + 1}</td>`;
        tableHtml += `<td class="text-truncate" style="max-width: 180px;" title="${escapeHtml(item.question || '')}">${escapeHtml(qText)}</td>`;
        availableMetrics.forEach(m => {
            const v = item[m.key];
            const cls = v != null ? (v >= 0.8 ? 'dot-green' : v >= 0.6 ? 'dot-yellow' : 'dot-red') : 'dot-gray';
            const txt = v != null ? (v * 100).toFixed(0) + '%' : '-';
            tableHtml += `<td><span class="metric-dot ${cls}"></span>${txt}</td>`;
        });
        tableHtml += '</tr>';
        // Hidden detail row
        tableHtml += `<tr id="qdetail-${i}" style="display:none;"><td colspan="${3 + availableMetrics.length}">`;
        tableHtml += '<div class="p-2 small">';
        tableHtml += `<strong>问题:</strong> ${escapeHtml(item.question || '')}<br>`;
        tableHtml += `<strong>回答:</strong> ${escapeHtml(item.answer || '')}<br>`;
        if (item.ground_truth) {
            tableHtml += `<strong>标准答案:</strong> ${escapeHtml(item.ground_truth)}<br>`;
        }
        if (item.retrieval_ms != null) {
            tableHtml += `<strong>耗时:</strong> 检索 ${item.retrieval_ms}ms, LLM ${item.llm_ms}ms<br>`;
        }
        if (item.contexts && item.contexts.length) {
            tableHtml += `<strong>检索上下文 (${item.contexts.length} 条):</strong>`;
            item.contexts.forEach((ctx, j) => {
                tableHtml += `<div class="border-start border-primary ps-2 mt-1 text-muted" style="max-height:60px;overflow:hidden;">[${j+1}] ${escapeHtml(ctx)}</div>`;
            });
        }
        tableHtml += '</div></td></tr>';
    });
    tableHtml += '</tbody></table></div>';

    const area = document.getElementById('evalResultsArea');
    area.innerHTML = cardsHtml + infoHtml + tableHtml;
}

function toggleQuestionDetail(idx) {
    const row = document.getElementById('qdetail-' + idx);
    if (row) {
        row.style.display = row.style.display === 'none' ? 'table-row' : 'none';
    }
}

