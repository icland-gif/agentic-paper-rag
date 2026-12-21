/**
 * Shared utility functions for Agentic-Paper-RAG.
 * Loaded in base.html — available globally on all pages.
 * Also exposed via window.AppUtils for explicit access.
 */
(function () {
    'use strict';

    function escapeHtml(value) {
        return String(value || '')
            .replaceAll('&', '&amp;')
            .replaceAll('<', '&lt;')
            .replaceAll('>', '&gt;')
            .replaceAll('"', '&quot;')
            .replaceAll("'", '&#39;');
    }

    function formatDateTime(value) {
        if (!value) return '-';
        if (typeof value === 'string' && value.includes('-')) return value;
        var num = Number(value);
        if (Number.isFinite(num) && num > 0) {
            var dt = new Date(num > 1e12 ? num : num * 1000);
            if (!Number.isNaN(dt.getTime())) {
                return dt.getFullYear() + '-' +
                    String(dt.getMonth() + 1).padStart(2, '0') + '-' +
                    String(dt.getDate()).padStart(2, '0') + ' ' +
                    String(dt.getHours()).padStart(2, '0') + ':' +
                    String(dt.getMinutes()).padStart(2, '0') + ':' +
                    String(dt.getSeconds()).padStart(2, '0');
            }
        }
        return String(value);
    }

    function formatDate(value) {
        if (!value) return '-';
        if (typeof value === 'string' && value.includes('-')) {
            return value.slice(0, 10);
        }
        var num = Number(value);
        if (Number.isFinite(num) && num > 0) {
            var dt = new Date(num > 1e12 ? num : num * 1000);
            if (!Number.isNaN(dt.getTime())) {
                return dt.getFullYear() + '-' +
                    String(dt.getMonth() + 1).padStart(2, '0') + '-' +
                    String(dt.getDate()).padStart(2, '0');
            }
        }
        return String(value);
    }

    // Export globally
    window.escapeHtml = escapeHtml;
    window.formatDateTime = formatDateTime;
    window.formatDate = formatDate;
})();
