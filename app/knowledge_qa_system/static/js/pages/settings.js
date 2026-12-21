const initialValues = window.RUNTIME_MODELS || {
    keywordExtractModel: "",
    dataCleanModel: "",
    localRagChatModel: "",
    localRagEmbeddingModel: "",
    localRagRerankModel: "",
    localRagVlmModel: "",
    localRagAsrModel: "",
    localRagTtsModel: "",
    localRagChatProvider: "openai",
    localRagEmbeddingProvider: "openai",
    localRagRetrievalMode: "fallback"
};

let providerCatalog = [];
let activeProviderIds = new Set();
let allModelNames = [];
let providerModal = null;
const extraRagModels = ['BAAI/bge-reranker-v2-m3', 'whisper-1', 'tts-1'];

function getProviderById(providerId) {
    return providerCatalog.find(item => item.id === providerId);
}

function getModelsFromProviders() {
    const source = activeProviderIds.size
        ? providerCatalog.filter(item => activeProviderIds.has(item.id))
        : providerCatalog;
    return Array.from(new Set(source.flatMap(item => item.models || []).concat(extraRagModels))).sort((a, b) => a.localeCompare(b));
}

function fillModelSelect(selectId, currentValue) {
    const el = document.getElementById(selectId);
    if (!el) return;
    const modelNames = allModelNames.length ? allModelNames : getModelsFromProviders();
    const baseOptions = [`<option value="">请选择模型</option>`];
    const opts = modelNames.map(name => `<option value="${name}">${name}</option>`);
    el.innerHTML = baseOptions.concat(opts).join('');
    if (currentValue && !modelNames.includes(currentValue)) {
        const ext = document.createElement('option');
        ext.value = currentValue;
        ext.textContent = currentValue;
        el.appendChild(ext);
    }
    el.value = currentValue || '';
}

function fillProviderSelect(selectId, currentProviderId) {
    const el = document.getElementById(selectId);
    if (!el) return;
    const options = providerCatalog
        .filter(item => activeProviderIds.size === 0 || activeProviderIds.has(item.id))
        .map(item => `<option value="${item.id}">${item.name}</option>`);
    el.innerHTML = options.join('');
    if (currentProviderId) {
        el.value = currentProviderId;
    } else if (options.length) {
        el.selectedIndex = 0;
    }
}

function ensureSelectOption(selectEl, value) {
    if (!selectEl || !value) return;
    const exists = Array.from(selectEl.options || []).some(opt => opt.value === value);
    if (!exists) {
        const ext = document.createElement('option');
        ext.value = value;
        ext.textContent = value;
        selectEl.appendChild(ext);
    }
}

function renderProviderList(keyword = '') {
    const listEl = document.getElementById('providerList');
    const activeListEl = document.getElementById('activeProviderList');
    if (!listEl || !activeListEl) return;
    const key = String(keyword || '').trim().toLowerCase();
    const list = providerCatalog.filter(item => {
        if (!key) return true;
        if ((item.name || '').toLowerCase().includes(key)) return true;
        return (item.models || []).some(model => model.toLowerCase().includes(key));
    });
    const activeList = list.filter(item => activeProviderIds.has(item.id));
    const marketList = list.filter(item => !activeProviderIds.has(item.id));

    const toCard = (item, isActive) => `
        <div class="provider-item">
            <div class="provider-head">
                <div class="provider-name">${item.name}</div>
            </div>
            <div class="provider-meta">${item.configured ? `已配置Key：${item.api_key_masked || '已配置'}` : '未配置 API Key'}</div>
            <div class="provider-badges">
                ${(item.tags || []).map(tag => `<span class="settings-chip">${tag}</span>`).join('')}
            </div>
            <div class="provider-actions">
                <button type="button" class="btn btn-outline-secondary btn-sm open-provider-config-btn" data-provider="${item.id}">配置API</button>
                <button type="button" class="btn btn-outline-secondary btn-sm toggle-provider-btn" data-provider="${item.id}" data-active="${isActive ? '1' : '0'}">${isActive ? '移除' : '添加'}</button>
                <button type="button" class="btn btn-outline-secondary btn-sm set-provider-btn" data-target="localRagChatProvider" data-provider="${item.id}">设为Chat供应商</button>
                <button type="button" class="btn btn-outline-secondary btn-sm set-provider-btn" data-target="localRagEmbeddingProvider" data-provider="${item.id}">设为Embedding供应商</button>
            </div>
            <div class="quick-bind">
                <button type="button" class="btn btn-outline-secondary btn-sm bind-model-btn" data-target="keywordExtractModel" data-model="${(item.models || [])[0] || ''}">设为关键词模型</button>
                <button type="button" class="btn btn-outline-secondary btn-sm bind-model-btn" data-target="dataCleanModel" data-model="${(item.models || [])[0] || ''}">设为清洗模型</button>
                <button type="button" class="btn btn-outline-secondary btn-sm bind-model-btn" data-target="localRagChatModel" data-model="${(item.models || [])[0] || ''}">设为Chat模型</button>
                <button type="button" class="btn btn-outline-secondary btn-sm bind-model-btn" data-target="localRagEmbeddingModel" data-model="${((item.models || []).slice(-1)[0]) || ''}">设为Embedding</button>
                <button type="button" class="btn btn-outline-secondary btn-sm bind-model-btn" data-target="localRagRerankModel" data-model="${((item.models || []).slice(-1)[0]) || ''}">设为Rerank</button>
                <button type="button" class="btn btn-outline-secondary btn-sm bind-model-btn" data-target="localRagVlmModel" data-model="${(item.models || [])[0] || ''}">设为VLM</button>
                <button type="button" class="btn btn-outline-secondary btn-sm bind-model-btn" data-target="localRagAsrModel" data-model="${(item.models || [])[0] || ''}">设为ASR</button>
                <button type="button" class="btn btn-outline-secondary btn-sm bind-model-btn" data-target="localRagTtsModel" data-model="${(item.models || [])[0] || ''}">设为TTS</button>
            </div>
        </div>
    `;

    activeListEl.innerHTML = activeList.length
        ? activeList.map(item => toCard(item, true)).join('')
        : '<div class="text-muted small">暂无已添加供应商</div>';
    listEl.innerHTML = marketList.length
        ? marketList.map(item => toCard(item, false)).join('')
        : '<div class="text-muted small">没有匹配的可添加供应商</div>';
}

function refreshSelects() {
    allModelNames = getModelsFromProviders();
    fillModelSelect('keywordExtractModel', document.getElementById('keywordExtractModel')?.value || initialValues.keywordExtractModel);
    fillModelSelect('dataCleanModel', document.getElementById('dataCleanModel')?.value || initialValues.dataCleanModel);
    fillModelSelect('localRagChatModel', document.getElementById('localRagChatModel')?.value || initialValues.localRagChatModel);
    fillModelSelect('localRagEmbeddingModel', document.getElementById('localRagEmbeddingModel')?.value || initialValues.localRagEmbeddingModel);
    fillModelSelect('localRagRerankModel', document.getElementById('localRagRerankModel')?.value || initialValues.localRagRerankModel);
    fillModelSelect('localRagVlmModel', document.getElementById('localRagVlmModel')?.value || initialValues.localRagVlmModel);
    fillModelSelect('localRagAsrModel', document.getElementById('localRagAsrModel')?.value || initialValues.localRagAsrModel);
    fillModelSelect('localRagTtsModel', document.getElementById('localRagTtsModel')?.value || initialValues.localRagTtsModel);
    fillProviderSelect('localRagChatProvider', document.getElementById('localRagChatProvider')?.value || initialValues.localRagChatProvider);
    fillProviderSelect('localRagEmbeddingProvider', document.getElementById('localRagEmbeddingProvider')?.value || initialValues.localRagEmbeddingProvider);
    const retrievalMode = document.getElementById('localRagRetrievalMode');
    if (retrievalMode) {
        retrievalMode.value = retrievalMode.value || initialValues.localRagRetrievalMode || 'fallback';
    }
}

async function loadProviderSettings() {
    try {
        const response = await fetch('/api/settings/providers');
        const data = await response.json();
        if (data.status !== 'success' || !data.data) return;
        providerCatalog = Array.isArray(data.data.catalog) ? data.data.catalog : [];
        activeProviderIds = new Set(providerCatalog.filter(item => item.configured).map(item => item.id));
        if (!activeProviderIds.size && providerCatalog.length) {
            const fallback = providerCatalog.find(item => item.id === 'openai') || providerCatalog[0];
            if (fallback) activeProviderIds.add(fallback.id);
        }
        initialValues.localRagChatProvider = data.data.rag_chat_provider || initialValues.localRagChatProvider;
        initialValues.localRagEmbeddingProvider = data.data.rag_embedding_provider || initialValues.localRagEmbeddingProvider;
        refreshSelects();
        renderProviderList(document.getElementById('providerSearch')?.value || '');
    } catch (error) {}
}

function openProviderConfig(providerId) {
    const provider = getProviderById(providerId);
    if (!provider) return;
    document.getElementById('providerConfigId').value = provider.id;
    document.getElementById('providerConfigTitle').textContent = `配置 ${provider.name}`;
    document.getElementById('providerApiKey').value = '';
    document.getElementById('providerBaseUrl').value = provider.base_url || provider.default_base_url || '';
    document.getElementById('providerConfigHint').textContent = provider.default_base_url ? `默认地址：${provider.default_base_url}` : '';
    if (providerModal) providerModal.show();
}

async function saveProviderConfig(button) {
    const providerId = document.getElementById('providerConfigId').value;
    const apiKey = document.getElementById('providerApiKey').value.trim();
    const baseUrl = document.getElementById('providerBaseUrl').value.trim();
    if (!providerId) return;
    const originalHtml = button.innerHTML;
    button.innerHTML = '<i class="fas fa-spinner fa-spin me-1"></i>保存中...';
    button.disabled = true;
    try {
        const response = await fetch('/api/settings/provider', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ provider: providerId, api_key: apiKey, base_url: baseUrl })
        });
        const data = await response.json();
        if (data.status === 'success') {
            if (providerModal) providerModal.hide();
            await loadProviderSettings();
            await loadRuntimeUsage();
            await AppUtils.showAlert(data.message || '供应商配置保存成功', '保存成功');
        } else {
            await AppUtils.showAlert(data.message || '保存失败', '保存失败');
        }
    } catch (error) {
        await AppUtils.showAlert('保存失败，请稍后重试', '保存失败');
    } finally {
        button.innerHTML = originalHtml;
        button.disabled = false;
    }
}

async function removeProviderConfig(providerId) {
    if (!providerId) return;
    try {
        const response = await fetch('/api/settings/provider', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ provider: providerId, remove: true })
        });
        const data = await response.json();
        if (data.status === 'success') {
            if (providerModal) providerModal.hide();
            await loadProviderSettings();
            await loadRuntimeUsage();
            await AppUtils.showAlert(data.message || '已移除配置', '操作成功');
        } else {
            await AppUtils.showAlert(data.message || '移除失败', '操作失败');
        }
    } catch (error) {
        await AppUtils.showAlert('移除失败，请稍后重试', '操作失败');
    }
}

function togglePassword(inputId, buttonEl) {
    const input = document.getElementById(inputId);
    const icon = buttonEl.querySelector('i');
    if (!input || !icon) return;
    if (input.type === 'password') {
        input.type = 'text';
        icon.className = 'fas fa-eye-slash';
    } else {
        input.type = 'password';
        icon.className = 'fas fa-eye';
    }
}

function renderRuntimeUsage(items) {
    const list = document.getElementById('runtimeUsageList');
    if (!list) return;
    const rows = Array.isArray(items) ? items : [];
    if (!rows.length) {
        list.innerHTML = '<div class="text-muted small">暂无运行时数据</div>';
        return;
    }
    list.innerHTML = rows.map(item => `
        <div class="runtime-item">
            <div class="runtime-item-name">${item.label || '-'}</div>
            <div class="runtime-item-meta">实际生效：${item.effective || '未设置'}</div>
            <div class="runtime-item-meta">供应商：${item.provider || '未指定'}</div>
            <div class="runtime-item-meta">配置来源：${item.source || '-'}</div>
            <div class="runtime-item-meta">调用位置：${item.consumer || '-'}</div>
        </div>
    `).join('');
}

async function loadRuntimeUsage(button) {
    const originalHtml = button ? button.innerHTML : '';
    if (button) {
        button.innerHTML = '刷新中...';
        button.disabled = true;
    }
    try {
        const response = await fetch('/api/settings/runtime-models');
        const data = await response.json();
        if (data.status === 'success' && data.data) {
            const rows = Object.values(data.data);
            renderRuntimeUsage(rows);
        } else {
            renderRuntimeUsage([]);
        }
    } catch (error) {
        renderRuntimeUsage([]);
    } finally {
        if (button) {
            button.innerHTML = originalHtml;
            button.disabled = false;
        }
    }
}

async function testLocalKnowledgeBase(button) {
    const originalHtml = button.innerHTML;
    button.innerHTML = '<i class="fas fa-spinner fa-spin me-1"></i>测试中...';
    button.disabled = true;
    try {
        const { data, resp } = await AppUtils.fetchJSONCached('/api/knowledge-base/list', 30000);
        if ((!resp || resp.ok) && data.status === 'success') {
            await AppUtils.showAlert('本地知识库可用，已成功获取知识库列表。', '检查成功');
        } else {
            await AppUtils.showAlert(data.message || '本地知识库不可用，请检查服务日志。', '检查失败');
        }
    } catch (error) {
        await AppUtils.showAlert('检查失败，请检查系统服务状态。', '检查失败');
    } finally {
        button.innerHTML = originalHtml;
        button.disabled = false;
    }
}

async function saveSettings(button) {
    const payload = {
        keyword_extract_model: document.getElementById('keywordExtractModel').value.trim(),
        data_clean_model: document.getElementById('dataCleanModel').value.trim(),
        local_rag_chat_model: document.getElementById('localRagChatModel').value.trim(),
        local_rag_embedding_model: document.getElementById('localRagEmbeddingModel').value.trim(),
        local_rag_rerank_model: document.getElementById('localRagRerankModel').value.trim(),
        local_rag_vlm_model: document.getElementById('localRagVlmModel').value.trim(),
        local_rag_asr_model: document.getElementById('localRagAsrModel').value.trim(),
        local_rag_tts_model: document.getElementById('localRagTtsModel').value.trim(),
        rag_chat_provider: document.getElementById('localRagChatProvider').value,
        rag_embedding_provider: document.getElementById('localRagEmbeddingProvider').value,
        local_rag_retrieval_mode: document.getElementById('localRagRetrievalMode').value
    };
    const originalHtml = button.innerHTML;
    button.innerHTML = '<i class="fas fa-spinner fa-spin me-1"></i>保存中...';
    button.disabled = true;
    try {
        const response = await fetch('/settings', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });
        const data = await response.json();
        if (data.status === 'success') {
            await loadRuntimeUsage();
            await AppUtils.showAlert(data.message || '设置保存成功', '保存成功');
        } else {
            await AppUtils.showAlert('保存失败: ' + (data.message || '未知错误'), '保存失败');
        }
    } catch (error) {
        await AppUtils.showAlert('保存失败，请检查网络或联系管理员', '保存失败');
    } finally {
        button.innerHTML = originalHtml;
        button.disabled = false;
    }
}

document.addEventListener('DOMContentLoaded', function() {
    providerModal = new bootstrap.Modal(document.getElementById('providerConfigModal'));
    refreshSelects();
    loadProviderSettings();
    loadRuntimeUsage();

    const search = document.getElementById('providerSearch');
    if (search) {
        search.addEventListener('input', function() {
            renderProviderList(search.value);
        });
    }

    document.body.addEventListener('click', function(e) {
        const quickBtn = e.target.closest('.quick-set-btn');
        if (quickBtn) {
            const target = quickBtn.getAttribute('data-target');
            const model = quickBtn.getAttribute('data-model') || '';
            const select = document.getElementById(target);
            if (select) {
                ensureSelectOption(select, model);
                select.value = model;
            }
        }
        const bindBtn = e.target.closest('.bind-model-btn');
        if (bindBtn) {
            const target = bindBtn.getAttribute('data-target');
            const model = bindBtn.getAttribute('data-model') || '';
            const select = document.getElementById(target);
            if (select) {
                ensureSelectOption(select, model);
                select.value = model;
            }
        }
        const configBtn = e.target.closest('.open-provider-config-btn');
        if (configBtn) {
            openProviderConfig(configBtn.getAttribute('data-provider'));
        }
        const toggleBtn = e.target.closest('.toggle-provider-btn');
        if (toggleBtn) {
            const providerId = toggleBtn.getAttribute('data-provider');
            const isActive = toggleBtn.getAttribute('data-active') === '1';
            if (isActive) {
                activeProviderIds.delete(providerId);
            } else {
                activeProviderIds.add(providerId);
            }
            refreshSelects();
            renderProviderList(document.getElementById('providerSearch')?.value || '');
        }
        const setProviderBtn = e.target.closest('.set-provider-btn');
        if (setProviderBtn) {
            const target = setProviderBtn.getAttribute('data-target');
            const providerId = setProviderBtn.getAttribute('data-provider');
            if (providerId && !activeProviderIds.has(providerId)) {
                activeProviderIds.add(providerId);
                refreshSelects();
                renderProviderList(document.getElementById('providerSearch')?.value || '');
            }
            const select = document.getElementById(target);
            if (select) select.value = providerId || '';
        }
    });

    const testBtn = document.getElementById('testConnBtn');
    if (testBtn) {
        testBtn.addEventListener('click', function() {
            testLocalKnowledgeBase(testBtn);
        });
    }

    const saveBtn = document.getElementById('saveSettingsBtn');
    if (saveBtn) {
        saveBtn.addEventListener('click', function() {
            saveSettings(saveBtn);
        });
    }

    const refreshRuntimeBtn = document.getElementById('refreshRuntimeBtn');
    if (refreshRuntimeBtn) {
        refreshRuntimeBtn.addEventListener('click', function() {
            loadRuntimeUsage(refreshRuntimeBtn);
        });
    }

    const openChatProviderConfigBtn = document.getElementById('openChatProviderConfigBtn');
    if (openChatProviderConfigBtn) {
        openChatProviderConfigBtn.addEventListener('click', function() {
            const providerId = document.getElementById('localRagChatProvider')?.value || '';
            openProviderConfig(providerId);
        });
    }

    const openEmbeddingProviderConfigBtn = document.getElementById('openEmbeddingProviderConfigBtn');
    if (openEmbeddingProviderConfigBtn) {
        openEmbeddingProviderConfigBtn.addEventListener('click', function() {
            const providerId = document.getElementById('localRagEmbeddingProvider')?.value || '';
            openProviderConfig(providerId);
        });
    }

    const saveProviderConfigBtn = document.getElementById('saveProviderConfigBtn');
    if (saveProviderConfigBtn) {
        saveProviderConfigBtn.addEventListener('click', function() {
            saveProviderConfig(saveProviderConfigBtn);
        });
    }

    const deleteProviderConfigBtn = document.getElementById('deleteProviderConfigBtn');
    if (deleteProviderConfigBtn) {
        deleteProviderConfigBtn.addEventListener('click', function() {
            const providerId = document.getElementById('providerConfigId').value;
            removeProviderConfig(providerId);
        });
    }
});