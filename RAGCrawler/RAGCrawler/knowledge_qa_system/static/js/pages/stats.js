// Prism color palette for Chart.js
var PRISM = {
    violet: '#5B4CFF',
    cyan: '#0DA6B5',
    coral: '#F2493D',
    green: '#1C8C4A',
    amber: '#D98B1A',
    violetLight: 'rgba(91, 76, 255, 0.15)',
    cyanLight: 'rgba(13, 166, 181, 0.15)',
    coralLight: 'rgba(242, 73, 61, 0.15)',
    greenLight: 'rgba(28, 140, 74, 0.15)',
    amberLight: 'rgba(217, 139, 26, 0.15)',
    gridColor: 'rgba(229, 228, 237, 0.5)',
    textColor: '#5F5F6A',
};

// Chart defaults
Chart.defaults.color = PRISM.textColor;
Chart.defaults.borderColor = PRISM.gridColor;
Chart.defaults.animation = { duration: 400 };

// Chart config with prism palette
var chartOptions = {
    responsive: true,
    maintainAspectRatio: false,
    animation: { duration: 400 },
    plugins: {
        legend: { position: 'top' },
    },
    scales: {
        x: { grid: { color: PRISM.gridColor } },
        y: { grid: { color: PRISM.gridColor } },
    },
};

// Global chart instances
var paperTrendChart = null;
var keywordChart = null;
var sourceChart = null;
var qaChart = null;
var coverageChart = null;
var crawlerSuccessChart = null;
var advancedMetricsChart = null;

document.addEventListener('DOMContentLoaded', function () {
    lazyInitCharts();
    fetchStatistics();
});

function lazyInitCharts() {
    var chartConfigs = [
        { id: 'paperTrendChart', type: 'line', ref: function () { return paperTrendChart; }, setRef: function (c) { paperTrendChart = c; }, opts: chartOptions },
        { id: 'keywordChart', type: 'doughnut', ref: function () { return keywordChart; }, setRef: function (c) { keywordChart = c; }, opts: chartOptions },
        { id: 'sourceChart', type: 'bar', ref: function () { return sourceChart; }, setRef: function (c) { sourceChart = c; }, opts: chartOptions },
        { id: 'qaChart', type: 'line', ref: function () { return qaChart; }, setRef: function (c) { qaChart = c; }, opts: chartOptions },
        { id: 'coverageChart', type: 'bar', ref: function () { return coverageChart; }, setRef: function (c) { coverageChart = c; }, opts: {
            responsive: true, maintainAspectRatio: false, animation: { duration: 400 },
            plugins: { legend: { position: 'top' } },
            scales: { y: { beginAtZero: true, max: 100, title: { display: true, text: '覆盖率 (%)' }, grid: { color: PRISM.gridColor } }, x: { grid: { color: PRISM.gridColor } } },
        }},
        { id: 'crawlerSuccessChart', type: 'doughnut', ref: function () { return crawlerSuccessChart; }, setRef: function (c) { crawlerSuccessChart = c; }, opts: {
            responsive: true, maintainAspectRatio: false, animation: { duration: 400 },
            plugins: { legend: { position: 'bottom' } },
        }},
        { id: 'advancedMetricsChart', type: 'bar', ref: function () { return advancedMetricsChart; }, setRef: function (c) { advancedMetricsChart = c; }, opts: {
            responsive: true, maintainAspectRatio: false, animation: { duration: 400 },
            plugins: { legend: { display: false } },
            scales: { y: { beginAtZero: true, max: 100, title: { display: true, text: '比例 (%)' }, grid: { color: PRISM.gridColor } }, x: { grid: { color: PRISM.gridColor } } },
        }},
    ];

    var observer = new IntersectionObserver(function (entries) {
        entries.forEach(function (entry) {
            if (!entry.isIntersecting) return;
            var canvas = entry.target;
            var config = chartConfigs.find(function (c) { return c.id === canvas.id; });
            if (!config || config.ref()) return; // already initialized
            var ctx = canvas.getContext('2d');
            var chart = new Chart(ctx, { type: config.type, data: { labels: [], datasets: [] }, options: config.opts });
            config.setRef(chart);
        });
    }, { rootMargin: '300px' });

    chartConfigs.forEach(function (config) {
        var canvas = document.getElementById(config.id);
        if (canvas) observer.observe(canvas);
    });
}

// --- fetchStatistics (unchanged logic) ---

async function fetchStatistics() {
    try {
        var timestamp = new Date().getTime();
        var response = await fetch('/api/statistics/overview?t=' + timestamp);
        var data = await response.json();
        if (data.status === 'success') {
            updateDashboard(data.data);
        } else {
            console.error('获取统计数据失败:', data.message);
        }
    } catch (error) {
        console.error('Error:', error);
    }
}

function _ensureChart(chartRef, getCtxFn) {
    if (chartRef) return chartRef;
    var ctx = getCtxFn();
    return ctx ? new Chart(ctx, { type: 'bar', data: { labels: [], datasets: [] }, options: chartOptions }) : null;
}

// --- updateDashboard with prism colors ---

function updateDashboard(data) {
    // Update overview numbers
    var totalPapersEl = document.getElementById('totalPapers');
    var totalKeywordsEl = document.getElementById('totalKeywords');
    var knowledgeSizeEl = document.getElementById('knowledgeSize');
    var qaCountEl = document.getElementById('qaCount');
    if (totalPapersEl) totalPapersEl.textContent = (data.total_papers || 0).toLocaleString();
    if (totalKeywordsEl) totalKeywordsEl.textContent = (data.total_keywords || 0).toLocaleString();
    if (knowledgeSizeEl) knowledgeSizeEl.textContent = data.knowledge_size || '-';
    if (qaCountEl) qaCountEl.textContent = (data.qa_count || 0).toLocaleString();

    var months = ['1月', '2月', '3月', '4月', '5月', '6月'];

    // Paper trend chart (violet)
    if (paperTrendChart) {
        paperTrendChart.data = {
            labels: months,
            datasets: [{
                label: '论文数量',
                data: data.paper_trend || [],
                borderColor: PRISM.violet,
                backgroundColor: PRISM.violetLight,
                tension: 0.2,
                borderWidth: 2,
                pointBackgroundColor: PRISM.violet,
            }]
        };
        paperTrendChart.update();
    }

    // Keyword distribution (prism palette)
    if (keywordChart && data.keyword_distribution) {
        keywordChart.data = {
            labels: data.keyword_distribution.labels,
            datasets: [{
                data: data.keyword_distribution.data,
                backgroundColor: [
                    PRISM.violet, PRISM.cyan, PRISM.coral, PRISM.green, PRISM.amber,
                    'rgba(91, 76, 255, 0.6)', 'rgba(13, 166, 181, 0.6)',
                ]
            }]
        };
        keywordChart.update();
    }

    // Source distribution (cyan)
    if (sourceChart && data.source_distribution) {
        sourceChart.data = {
            labels: data.source_distribution.labels,
            datasets: [{
                label: '论文数量',
                data: data.source_distribution.data,
                backgroundColor: PRISM.cyan,
                borderRadius: 6,
            }]
        };
        sourceChart.update();
    }

    // QA trend (amber)
    var days = ['周一', '周二', '周三', '周四', '周五', '周六', '周日'];
    if (qaChart) {
        qaChart.data = {
            labels: days,
            datasets: [{
                label: '问答次数',
                data: data.qa_trend || [],
                borderColor: PRISM.amber,
                backgroundColor: PRISM.amberLight,
                tension: 0.2,
                borderWidth: 2,
                pointBackgroundColor: PRISM.amber,
            }]
        };
        qaChart.update();
    }

    // Keyword coverage (green)
    if (coverageChart && data.keyword_coverage && data.keyword_coverage.labels && data.keyword_coverage.labels.length > 0) {
        coverageChart.data = {
            labels: data.keyword_coverage.labels,
            datasets: [{
                label: '领域术语覆盖率',
                data: data.keyword_coverage.rates,
                backgroundColor: PRISM.green,
                borderRadius: 6,
            }]
        };
        coverageChart.update();
    } else if (coverageChart) {
        coverageChart.data = {
            labels: ['暂无数据'],
            datasets: [{ label: '覆盖率', data: [0], backgroundColor: 'rgba(200, 200, 200, 0.5)' }]
        };
        coverageChart.update();
    }

    // Crawler success rate (green + coral)
    if (crawlerSuccessChart && data.crawler_success_rate) {
        var success = data.crawler_success_rate.total_success || 0;
        var failed = Math.max(0, (data.crawler_success_rate.total_target || 0) - success);
        var rate = data.crawler_success_rate.success_rate || 0;
        crawlerSuccessChart.data = {
            labels: ['成功爬取', '失败/未达目标'],
            datasets: [{
                data: [success, failed],
                backgroundColor: [PRISM.green, PRISM.coral],
                borderWidth: 0,
            }]
        };
        crawlerSuccessChart.options.plugins.title = {
            display: true,
            text: '总体成功率: ' + rate + '%',
            position: 'top',
        };
        crawlerSuccessChart.update();
    }

    // Advanced metrics (full prism palette)
    if (advancedMetricsChart && data.advanced_metrics) {
        advancedMetricsChart.data = {
            labels: ['字段完整率', '抽取准确率', '页面去重率', '反爬通过率', 'Recall@10', 'Precision@10', '文档分块完整率'],
            datasets: [{
                data: [
                    data.advanced_metrics.completeness_rate,
                    data.advanced_metrics.accuracy_rate,
                    data.advanced_metrics.deduplication_rate,
                    data.advanced_metrics.anti_crawl_bypass_rate,
                    data.advanced_metrics.recall_at_10_rate,
                    data.advanced_metrics.precision_at_10_rate,
                    data.advanced_metrics.chunk_completeness_rate,
                ],
                backgroundColor: [
                    PRISM.violet, PRISM.cyan, PRISM.green, PRISM.amber,
                    PRISM.coral, 'rgba(91, 76, 255, 0.65)', 'rgba(13, 166, 181, 0.65)',
                ],
                borderRadius: 6,
            }]
        };
        if (data.advanced_metrics.mrr_score != null) {
            advancedMetricsChart.options.plugins.title = {
                display: true,
                text: 'RAG MRR 得分: ' + Number(data.advanced_metrics.mrr_score).toFixed(3),
                position: 'top',
            };
        }
        advancedMetricsChart.update();
    }

    // Update details table
    var tbody = document.getElementById('statsTableBody');
    if (!tbody) return;
    if (data.details && data.details.length > 0) {
        tbody.innerHTML = '';
        data.details.forEach(function (item) {
            var row = document.createElement('tr');
            row.innerHTML =
                '<td><i class="' + (item.icon || 'fas fa-chart-bar') + ' me-2"></i>' + (item.name || '') + '</td>' +
                '<td>' + (item.week || '-') + '</td>' +
                '<td>' + (item.month || '-') + '</td>' +
                '<td>' + ((item.total || 0).toLocaleString()) + '</td>' +
                '<td><span class="' + (item.growth_class || '') + '"><i class="' + (item.growth_icon || '') + '"></i> ' + (item.growth || '-') + '</span></td>';
            tbody.appendChild(row);
        });
    } else {
        tbody.innerHTML = '<tr><td colspan="5" class="text-center text-muted">暂无详细数据</td></tr>';
    }
}
