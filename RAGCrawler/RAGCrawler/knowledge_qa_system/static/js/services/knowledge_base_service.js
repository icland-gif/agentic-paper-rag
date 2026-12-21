(function () {
    const routes = {
        list: '/api/knowledge-bases',
        listLegacy: '/api/knowledge-base/list',
        create: '/api/knowledge-bases',
        import: '/api/knowledge-bases/import',
        crawledFiles: '/api/knowledge-bases/crawled-files',
        crawledFilesLegacy: '/api/knowledge-base/crawled-files',
        batchUpload: '/api/knowledge-bases/batch-upload',
        batchDelete: '/api/knowledge-bases',
        batchExport: '/api/knowledge-bases/batch-export'
    };

    function kbPath(kbId) {
        return `/api/knowledge-bases/${encodeURIComponent(kbId)}`;
    }

    function kbLegacyPath(kbId) {
        return `/api/knowledge-base/${encodeURIComponent(kbId)}`;
    }

    function parseJsonResponse(res) {
        return res.text().then(text => {
            let parsed = null;
            if (text) {
                try {
                    parsed = JSON.parse(text);
                } catch (error) {
                    const nonJsonError = new Error(`接口返回非JSON: ${res.status} ${res.statusText}`);
                    nonJsonError.status = res.status;
                    throw nonJsonError;
                }
            }
            if (!res.ok) {
                const message = (parsed && (parsed.message || parsed.error)) || `请求失败: ${res.status} ${res.statusText}`;
                const error = new Error(message);
                error.status = res.status;
                throw error;
            }
            return parsed || {};
        });
    }

    function requestJson(url, init) {
        return fetch(url, init).then(parseJsonResponse);
    }

    function jsonRequest(url, method, payload) {
        return requestJson(url, {
            method,
            headers: { 'Content-Type': 'application/json' },
            body: payload == null ? undefined : JSON.stringify(payload)
        });
    }

    function formRequest(url, formData) {
        return fetch(url, { method: 'POST', body: formData }).then(parseJsonResponse);
    }

    function fetchJson(url) {
        return fetch(url).then(parseJsonResponse);
    }

    function fetchJsonWithFallback(urls) {
        const chain = (urls || []).filter(Boolean);
        if (!chain.length) {
            return Promise.reject(new Error('缺少接口地址'));
        }
        const is404Error = (error) => Number(error && error.status) === 404 || /404/.test(String(error && error.message || ''));
        let idx = 0;
        const next = () => {
            const url = chain[idx++];
            return fetchJson(url).catch(error => {
                if (idx < chain.length && is404Error(error)) {
                    return next();
                }
                throw error;
            });
        };
        return next();
    }

    function with404Fallback(attempts) {
        const chain = (attempts || []).filter(fn => typeof fn === 'function');
        if (!chain.length) {
            return Promise.reject(new Error('缺少请求'));
        }
        const is404Error = (error) => Number(error && error.status) === 404 || /404/.test(String(error && error.message || ''));
        let idx = 0;
        const next = () => {
            const fn = chain[idx++];
            return fn().catch(error => {
                if (idx < chain.length && is404Error(error)) {
                    return next();
                }
                throw error;
            });
        };
        return next();
    }

    const service = {
        routes,
        listKnowledgeBases() {
            return fetchJsonWithFallback([routes.list, routes.listLegacy]);
        },
        listCrawledFiles() {
            return fetchJsonWithFallback([routes.crawledFiles, routes.crawledFilesLegacy]);
        },
        createKnowledgeBase(formData) {
            return formRequest(routes.create, formData);
        },
        importKnowledgeBase(formData) {
            return formRequest(routes.import, formData);
        },
        batchUpload(formData) {
            return formRequest(routes.batchUpload, formData);
        },
        batchDelete(kbIds) {
            return jsonRequest(routes.batchDelete, 'DELETE', { kb_ids: kbIds });
        },
        batchExport(kbIds) {
            return fetch(routes.batchExport, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ kb_ids: kbIds })
            });
        },
        exportUrl(kbId) {
            return `${kbPath(kbId)}/export`;
        },
        renameKnowledgeBase(kbId, name) {
            return jsonRequest(kbPath(kbId), 'PATCH', { name });
        },
        deleteKnowledgeBase(kbId) {
            return fetch(kbPath(kbId), { method: 'DELETE' }).then(parseJsonResponse);
        },
        listDocuments(kbId, page, pageSize) {
            const query = `?page=${page}&page_size=${pageSize}`;
            return fetchJsonWithFallback([
                `${kbPath(kbId)}/documents${query}`,
                `${kbLegacyPath(kbId)}/documents${query}`
            ]);
        },
        updateDocumentsStatus(kbId, docIds, enabled) {
            const payload = { doc_ids: docIds, enabled: !!enabled };
            return with404Fallback([
                () => jsonRequest(`${kbPath(kbId)}/documents/status`, 'PATCH', payload),
                () => jsonRequest(`${kbLegacyPath(kbId)}/documents/${enabled ? 'enable' : 'disable'}`, 'POST', { doc_ids: docIds })
            ]);
        },
        deleteDocuments(kbId, docIds) {
            return with404Fallback([
                () => requestJson(`${kbPath(kbId)}/documents`, {
                    method: 'DELETE',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ doc_ids: docIds })
                }),
                () => jsonRequest(`${kbLegacyPath(kbId)}/documents/delete`, 'POST', { doc_ids: docIds })
            ]);
        },
        parseDocuments(kbId, docIds, options) {
            const payload = {
                doc_ids: docIds,
                force_restart: !!(options && options.forceRestart)
            };
            return with404Fallback([
                () => jsonRequest(`${kbPath(kbId)}/parsing-tasks`, 'POST', payload),
                () => jsonRequest(`${kbLegacyPath(kbId)}/parse`, 'POST', payload)
            ]);
        },
        parseTaskProgress(kbId, taskId) {
            const task = encodeURIComponent(taskId);
            return fetchJsonWithFallback([
                `${kbPath(kbId)}/parsing-tasks/${task}`,
                `${kbLegacyPath(kbId)}/parse/${task}/progress`
            ]);
        },
        getParsingSchedule(kbId) {
            return fetchJsonWithFallback([
                `${kbPath(kbId)}/parsing-schedule`,
                `${kbLegacyPath(kbId)}/parse/schedule`
            ]);
        },
        setParsingSchedule(kbId, intervalMinutes, batchSize) {
            const payload = {
                enabled: true,
                interval_minutes: Number(intervalMinutes || 1),
                batch_size: Number(batchSize || 4)
            };
            return with404Fallback([
                () => jsonRequest(`${kbPath(kbId)}/parsing-schedule`, 'POST', payload),
                () => jsonRequest(`${kbLegacyPath(kbId)}/parse/schedule`, 'POST', payload)
            ]);
        },
        stopParsingSchedule(kbId) {
            return with404Fallback([
                () => requestJson(`${kbPath(kbId)}/parsing-schedule`, { method: 'DELETE' }),
                () => requestJson(`${kbLegacyPath(kbId)}/parse/schedule`, { method: 'DELETE' })
            ]);
        },
        listHistory(kbId, limit) {
            return fetchJson(`${kbPath(kbId)}/history?limit=${limit}`);
        },
        listVersions(kbId, limit) {
            return fetchJson(`${kbPath(kbId)}/versions?limit=${limit}`);
        },
        createVersion(kbId, label) {
            return jsonRequest(`${kbPath(kbId)}/versions`, 'POST', { label });
        },
        previewDocumentUrl(kbId, docId) {
            return `${kbPath(kbId)}/documents/${encodeURIComponent(docId)}/preview`;
        }
    };

    window.KnowledgeBaseService = service;
})();
