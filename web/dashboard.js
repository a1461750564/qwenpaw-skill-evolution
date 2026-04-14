/* dashboard.js — SkillEval Console (Read-Only Monitor v2.1.0) */
(function () {
    'use strict';

    // ---- Constants ----
    var API_BASE = '';
    var REFRESH_INTERVAL = 10000; // 10s
    var DIMENSION_LABELS = {
        'structure': '结构',
        'completeness': '完整性',
        'conciseness': '简洁度',
        'safety': '安全性',
        'code_quality': '代码质量',
    };
    var TRUST_LABELS = {
        'builtin': '内置',
        'evolved': '进化',
        'verified': '已验证',
        'untested': '未测试',
    };
    var PLATFORM_LABELS = { darwin: 'macOS', linux: 'Linux', win32: 'Windows' };

    // ---- State ----
    var state = {
        skills: [],
        staged: [],
        selectedSkill: null,
        selectedAgent: '',  // '' = default
        radarChart: null,
        trendChart: null,
        currentPlatform: '',
        autoRefreshTimer: null,
        autoRefreshEnabled: true,
        lastStatsHash: '',
    };

    // ---- API Helpers ----
    function buildUrl(path) {
        if (!state.selectedAgent) return API_BASE + path;
        var sep = path.indexOf('?') === -1 ? '?' : '&';
        return API_BASE + path + sep + 'agent_id=' + encodeURIComponent(state.selectedAgent);
    }

    async function apiPost(path, body) {
        var opts = {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
        };
        if (body) {
            opts.body = JSON.stringify(body);
        }
        var resp = await fetch(buildUrl(path), opts);
        if (!resp.ok) {
            var err = await resp.json().catch(function () { return { detail: 'Unknown error' }; });
            throw new Error(err.detail || resp.statusText);
        }
        return resp.json();
    }

    function apiGet(path) {
        return fetch(buildUrl(path)).then(function (r) { return r.json(); });
    }

    // ---- Toast ----
    function showToast(msg, type) {
        var el = document.getElementById('toast');
        document.getElementById('toastMessage').textContent = msg;
        el.className = 'toast' + (type ? ' ' + type : '');
        el.style.display = 'block';
        setTimeout(function () { el.style.display = 'none'; }, 3000);
    }

    // ---- Modal ----
    window.closeModal = function (id) {
        document.getElementById(id).style.display = 'none';
    };

    function openModal(id) {
        document.getElementById(id).style.display = 'flex';
    }

    // ---- Stats Bar ----
    function renderStats(stats) {
        document.getElementById('statTotal').textContent = stats.total_skills || 0;
        document.getElementById('statAvgScore').textContent = (stats.avg_score || 0).toFixed(2);
        document.getElementById('statStaged').textContent = stats.staged_pending || 0;

        // Staged badge pulse
        var stagedItem = document.getElementById('statStagedItem');
        if (stats.staged_pending > 0) {
            stagedItem.classList.add('has-pending');
        } else {
            stagedItem.classList.remove('has-pending');
        }

        document.getElementById('statLastUpdate').textContent =
            stats.last_updated ? relativeTime(stats.last_updated) : '--';
        document.getElementById('pluginVersion').textContent =
            'v' + (stats.plugin_version || '2.1.0');

        // Sync selected agent from stats
        if (stats.agent_id && !state.selectedAgent) {
            state.selectedAgent = stats.agent_id;
        }
    }

    function relativeTime(ts) {
        if (!ts) return '--';
        var now = Date.now() / 1000;
        var diff = now - ts;
        if (diff < 60) return '刚刚';
        if (diff < 3600) return Math.floor(diff / 60) + '分钟前';
        if (diff < 86400) return Math.floor(diff / 3600) + '小时前';
        return Math.floor(diff / 86400) + '天前';
    }

    // ---- Connection Status ----
    function setConnectionStatus(online) {
        var dot = document.getElementById('statusDot');
        var label = document.getElementById('statusLabel');
        if (online) {
            dot.className = 'status-dot status-dot--online';
            label.textContent = '在线';
        } else {
            dot.className = 'status-dot status-dot--offline';
            label.textContent = '断开';
        }
    }

    // ---- Render Skill List ----
    function renderSkillList() {
        var container = document.getElementById('skillList');
        var countEl = document.getElementById('skillCount');
        var query = (document.getElementById('searchInput').value || '').toLowerCase();

        var filtered = state.skills.filter(function (s) {
            return s.name.toLowerCase().indexOf(query) !== -1;
        });

        countEl.textContent = filtered.length;

        if (filtered.length === 0) {
            container.innerHTML = state.skills.length === 0
                ? '<div class="empty-state">暂无技能</div>'
                : '<div class="empty-state">无匹配结果</div>';
            return;
        }

        container.innerHTML = filtered.map(function (s) {
            var scoreClass = s.score_color || (s.score >= 0.8 ? 'success' : s.score >= 0.6 ? 'warning' : 'error');
            var activeClass = state.selectedSkill === s.name ? ' active' : '';
            var trustLabel = TRUST_LABELS[s.trust_tier] || s.trust_tier;
            var descHtml = s.description ? '<div class="skill-item-desc">' + escHtml(s.description) + '</div>' : '';
            var sourceBadge = s.source && s.source !== 'customized'
                ? '<span class="source-badge source--' + escHtml(s.source) + '">' + escHtml(s.source) + '</span>'
                : '';
            return '<div class="skill-item' + activeClass + '" data-name="' + escHtml(s.name) + '">' +
                '<div class="skill-item-left">' +
                '<div class="skill-item-name">' + escHtml(s.name) + sourceBadge + '</div>' +
                descHtml +
                '<div class="skill-item-meta">' +
                '<span class="score-pill score-pill--' + scoreClass + '">' + (s.score || 0).toFixed(2) + '</span>' +
                '<span class="badge badge-trust">' + escHtml(trustLabel) + '</span>' +
                '</div>' +
                '</div>' +
                '</div>';
        }).join('');

        container.querySelectorAll('.skill-item').forEach(function (el) {
            el.addEventListener('click', function () {
                selectSkill(el.getAttribute('data-name'));
            });
        });
    }

    // ---- Select Skill ----
    async function selectSkill(name) {
        state.selectedSkill = name;
        renderSkillList();

        // Reset right panel scroll to top
        var content = document.querySelector('.content');
        if (content) content.scrollTop = 0;

        document.getElementById('welcomeState').style.display = 'none';
        document.getElementById('skillDetail').style.display = 'block';

        document.getElementById('detailName').textContent = name;
        document.getElementById('scoreValue').textContent = '...';
        document.getElementById('dimensionGrid').innerHTML = '<div class="loading">加载评估数据...</div>';

        try {
            var report = await apiPost('/api/eval/get_report', { name: name });
            renderSkillDetail(report);
        } catch (e) {
            document.getElementById('dimensionGrid').innerHTML =
                '<div class="constraint-fail">加载失败: ' + escHtml(e.message) + '</div>';
        }
    }

    // ---- Render Skill Detail ----
    function renderSkillDetail(report) {
        var meta = report.manifest || {};
        var metadata = meta.metadata || {};

        // Name + Description
        document.getElementById('detailName').textContent = report.name || state.selectedSkill;
        var desc = metadata.description || meta.description || '';
        var descEl = document.getElementById('detailDesc');
        if (descEl) {
            descEl.textContent = desc;
            descEl.style.display = desc ? 'block' : 'none';
        }

        // Badges
        var badgesEl = document.getElementById('detailBadges');
        var trustLabel = TRUST_LABELS[metadata.trust_tier] || '未测试';
        var version = metadata.version_text || '1.0.0';
        var badgesHtml = '<span class="badge badge-trust">' + escHtml(trustLabel) + '</span>';
        badgesHtml += '<span class="badge badge-version">v' + escHtml(version) + '</span>';

        var platforms = meta.platforms || metadata.platforms || ['darwin', 'linux'];
        if (Array.isArray(platforms)) {
            platforms.forEach(function (p) {
                var label = PLATFORM_LABELS[p] || p;
                var isCurrent = state.currentPlatform === p;
                badgesHtml += '<span class="badge badge-platform' + (isCurrent ? ' badge-platform-current' : '') + '">' + escHtml(label) + (isCurrent ? ' ✓' : '') + '</span>';
            });
        }
        badgesEl.innerHTML = badgesHtml;

        // Score
        document.getElementById('scoreValue').textContent = (report.evaluation.overall || 0).toFixed(2);

        // Radar Chart
        renderRadarChart(report.evaluation.dimensions || []);

        // Dimension Cards
        var grid = document.getElementById('dimensionGrid');
        grid.innerHTML = (report.evaluation.dimensions || []).map(function (d) {
            var color = d.score >= 0.7 ? 'var(--color-success)' : d.score >= 0.4 ? 'var(--color-warning)' : 'var(--color-error)';
            var label = DIMENSION_LABELS[d.name] || d.name;
            var detailsHtml = d.details ? '<div class="dim-details">' + escHtml(d.details) + '</div>' : '';
            return '<div class="dimension-card">' +
                '<div class="dim-name">' + escHtml(label) + '</div>' +
                '<div class="dim-score" style="color:' + color + '">' + d.score.toFixed(2) + '</div>' +
                '<div class="dim-bar"><div class="dim-bar-fill" style="width:' + (d.score * 100) + '%;background:' + color + '"></div></div>' +
                detailsHtml +
                '</div>';
        }).join('');

        // Constraints
        var constrEl = document.getElementById('constraintStatus');
        if (report.constraints) {
            if (report.constraints.passed) {
                constrEl.innerHTML = '<div class="constraint-status constraint-pass">全部约束通过</div>';
            } else {
                var source = report.source || (report.manifest && report.manifest.source) || 'unknown';
                var isEvolved = (source === 'evolved');
                var constrClass = isEvolved ? 'constraint-fail' : 'constraint-warn';
                var prefix = isEvolved
                    ? ''
                    : '<span style="font-size:0.8rem;">（仅供参考，非进化技能不强制拦截）</span><br>';
                constrEl.innerHTML = '<div class="' + constrClass + '">' +
                    prefix +
                    report.constraints.failures.map(function (f) { return escHtml(f.name) + ': ' + escHtml(f.reason); }).join('<br>') +
                    '</div>';
            }
        }

        // Trace
        var traceEl = document.getElementById('traceSection');
        if (report.trace && report.trace.has_failures && report.trace.root_causes.length > 0) {
            traceEl.style.display = 'block';
            var html = '<h4>根因</h4><ul>' + report.trace.root_causes.map(function (c) { return '<li>' + escHtml(c) + '</li>'; }).join('') + '</ul>';
            html += '<h4>改进建议</h4><ul>' + report.trace.suggestions.map(function (s) { return '<li>' + escHtml(s) + '</li>'; }).join('') + '</ul>';
            document.getElementById('traceReport').innerHTML = html;
        } else {
            traceEl.style.display = 'none';
        }

        // Backups
        var verEl = document.getElementById('versionHistory');
        if (report.backups && report.backups.length > 0) {
            verEl.innerHTML = report.backups.map(function (b) {
                return '<div class="version-item">' +
                    '<span>' + escHtml(b.name) + '</span>' +
                    '<span>' + (b.size / 1024).toFixed(1) + ' KB</span>' +
                    '</div>';
            }).join('');
        } else {
            verEl.innerHTML = '<div class="empty-state">暂无历史版本</div>';
        }

        // Score trend (placeholder — data from backups or empty)
        renderTrendChart(report.backups || []);
    }

    // ---- Radar Chart ----
    function renderRadarChart(dimensions) {
        var canvas = document.getElementById('radarChart');
        if (!canvas) return;
        if (typeof Chart === 'undefined') {
            canvas.parentNode.innerHTML = '<div class="empty-state">Chart.js 未加载</div>';
            return;
        }

        if (state.radarChart) {
            state.radarChart.destroy();
        }

        var labels = [];
        var data = [];
        dimensions.forEach(function (d) {
            labels.push(DIMENSION_LABELS[d.name] || d.name);
            data.push(d.score);
        });

        Object.keys(DIMENSION_LABELS).forEach(function (key) {
            if (labels.indexOf(DIMENSION_LABELS[key]) === -1) {
                labels.push(DIMENSION_LABELS[key]);
                data.push(0);
            }
        });

        state.radarChart = new Chart(canvas, {
            type: 'radar',
            data: {
                labels: labels,
                datasets: [{
                    label: '技能评分',
                    data: data,
                    backgroundColor: 'rgba(59, 130, 246, 0.15)',
                    borderColor: 'rgba(59, 130, 246, 1)',
                    borderWidth: 2,
                    pointBackgroundColor: 'rgba(59, 130, 246, 1)',
                }]
            },
            options: {
                scales: {
                    r: { min: 0, max: 1, ticks: { stepSize: 0.2 } }
                },
                plugins: { legend: { display: false } },
            }
        });
    }

    // ---- Score Trend Chart ----
    function renderTrendChart(backups) {
        var canvas = document.getElementById('trendLineChart');
        if (!canvas) return;
        if (typeof Chart === 'undefined') return;

        if (state.trendChart) {
            state.trendChart.destroy();
        }

        // Placeholder: show empty state if no trend data
        if (!backups || backups.length === 0) {
            canvas.parentNode.innerHTML = '<div class="chart-empty">暂无趋势数据（应用进化后自动显示）</div>';
            return;
        }

        // If we had stored historical scores, we'd map them here.
        // For now, show a placeholder chart with backup timestamps.
        var labels = backups.map(function (b) {
            return new Date(b.modified * 1000).toLocaleDateString();
        });
        var data = backups.map(function () { return null; }); // No score data yet

        state.trendChart = new Chart(canvas, {
            type: 'line',
            data: {
                labels: labels,
                datasets: [{
                    label: '评分趋势',
                    data: data,
                    borderColor: 'rgba(16, 185, 129, 1)',
                    backgroundColor: 'rgba(16, 185, 129, 0.1)',
                    tension: 0.3,
                    fill: true,
                }]
            },
            options: {
                scales: {
                    y: { min: 0, max: 1, ticks: { stepSize: 0.2 } }
                },
                plugins: { legend: { display: false } },
            }
        });
    }

    // ---- Render Staged List ----
    function renderStagedList() {
        var container = document.getElementById('stagedList');
        var countEl = document.getElementById('stagedCount');
        countEl.textContent = state.staged.length;

        if (state.staged.length === 0) {
            container.innerHTML = '<div class="empty-state">暂存区为空</div>';
            return;
        }

        container.innerHTML = state.staged.map(function (s) {
            var name = s.name;
            var oldScore = (s.old_score || 0).toFixed(2);
            var newScore = (s.new_score || 0).toFixed(2);
            var diff = ((s.new_score || 0) - (s.old_score || 0)).toFixed(2);
            var diffColor = diff >= 0 ? 'var(--color-success)' : 'var(--color-error)';
            var stagedAt = s.staged_at || '';
            return '<div class="staged-item">' +
                '<div class="staged-item-header">' +
                '<span class="staged-item-name">' + escHtml(name) + '</span>' +
                '<span class="staged-score-change">' + oldScore + ' → ' + newScore +
                ' (<span style="color:' + diffColor + '">' + (diff >= 0 ? '+' : '') + diff + '</span>)</span>' +
                '</div>' +
                (stagedAt ? '<div class="staged-at">' + escHtml(stagedAt) + '</div>' : '') +
                '<div class="staged-item-actions">' +
                '<button class="btn btn-small btn-copy" data-action="apply" data-name="' + escHtml(name) + '">📋 复制 Apply 命令</button>' +
                '<button class="btn btn-small btn-copy" data-action="reject" data-name="' + escHtml(name) + '">📋 复制 Reject 命令</button>' +
                '</div>' +
                '</div>';
        }).join('');

        // Bind copy buttons
        container.querySelectorAll('.btn-copy').forEach(function (btn) {
            btn.addEventListener('click', function () {
                var action = btn.getAttribute('data-action');
                var name = btn.getAttribute('data-name');
                copyCommand(action, name);
            });
        });
    }

    // ---- Copy Command to Clipboard ----
    function copyCommand(action, name) {
        var safeName = JSON.stringify(name); // Escapes quotes, safe for JSON payload
        var url = 'http://127.0.0.1:8788';
        var cmd = '';
        if (action === 'apply') {
            cmd = 'curl -s -X POST ' + url + '/api/eval/apply_staged ' +
                '-H "Content-Type: application/json" ' +
                "-d '{\"name\":" + safeName + "}'";
        } else if (action === 'reject') {
            cmd = 'curl -s -X POST ' + url + '/api/eval/reject_staged ' +
                '-H "Content-Type: application/json" ' +
                "-d '{\"name\":" + safeName + "}'";
        }

        if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(cmd).then(function () {
                showToast('已复制到剪贴板', 'success');
            }).catch(function () {
                fallbackCopy(cmd);
            });
        } else {
            fallbackCopy(cmd);
        }
    }

    function fallbackCopy(text) {
        var ta = document.createElement('textarea');
        ta.value = text;
        ta.style.position = 'fixed';
        ta.style.left = '-9999px';
        document.body.appendChild(ta);
        ta.select();
        try {
            document.execCommand('copy');
            showToast('已复制到剪贴板', 'success');
        } catch (e) {
            showToast('复制失败，请手动复制', 'error');
        }
        document.body.removeChild(ta);
    }

    // ---- View Content ----
    document.getElementById('viewContentBtn').addEventListener('click', async function () {
        if (!state.selectedSkill) return;
        try {
            var skill = await apiPost('/api/eval/view_skill', { name: state.selectedSkill });
            if (skill.error) {
                showToast(skill.error, 'error');
                return;
            }
            document.getElementById('contentModalTitle').textContent = skill.name + ' (' + skill.estimated_tokens + ' tokens)';
            document.getElementById('contentModalBody').textContent = skill.content;
            openModal('contentModal');
        } catch (e) {
            showToast('加载失败: ' + escHtml(e.message), 'error');
        }
    });

    // ---- Refresh ----
    async function refreshAll() {
        try {
            var data = await apiGet('/api/dashboard_summary');

            // Connection online
            setConnectionStatus(true);

            state.skills = data.skills || [];
            state.staged = data.staged || [];

            renderStats(data.stats);
            renderSkillList();
            renderStagedList();

            // If selected skill still exists, keep detail visible
            if (state.selectedSkill) {
                var stillExists = state.skills.some(function (s) { return s.name === state.selectedSkill; });
                if (!stillExists) {
                    state.selectedSkill = null;
                    document.getElementById('welcomeState').style.display = 'block';
                    document.getElementById('skillDetail').style.display = 'none';
                }
            }
        } catch (e) {
            console.error('Dashboard refresh failed:', e);
            setConnectionStatus(false);
            document.getElementById('skillList').innerHTML =
                '<div class="empty-state">连接失败: ' + escHtml(e.message) + '</div>';
        }
    }

    // ---- Auto Refresh ----
    function startAutoRefresh() {
        stopAutoRefresh();
        if (state.autoRefreshEnabled) {
            state.autoRefreshTimer = setInterval(refreshAll, REFRESH_INTERVAL);
        }
    }

    function stopAutoRefresh() {
        if (state.autoRefreshTimer) {
            clearInterval(state.autoRefreshTimer);
            state.autoRefreshTimer = null;
        }
    }

    document.getElementById('refreshBtn').addEventListener('click', refreshAll);

    document.getElementById('autoRefreshToggle').addEventListener('change', function () {
        state.autoRefreshEnabled = this.checked;
        if (state.autoRefreshEnabled) {
            startAutoRefresh();
            showToast('自动刷新已开启', 'success');
        } else {
            stopAutoRefresh();
            showToast('自动刷新已关闭', '');
        }
    });

    // Search filter
    document.getElementById('searchInput').addEventListener('input', renderSkillList);

    // ---- Scroll to Staged ----
    window.scrollToStaged = function () {
        document.getElementById('stagingPanel').scrollIntoView({ behavior: 'smooth' });
    };

    // ---- Config ----
    async function loadConfig() {
        try {
            var config = await apiGet('/api/config');
            var badge = document.getElementById('platformBadge');
            state.currentPlatform = config.platform || '';
            badge.textContent = PLATFORM_LABELS[state.currentPlatform] || state.currentPlatform;
        } catch (e) {
            // Ignore config errors
        }
    }

    // ---- Agent Switcher ----
    async function loadAgents() {
        try {
            var data = await apiGet('/api/list_agents');
            var sel = document.getElementById('agentSwitch');
            if (!data.agents || data.agents.length === 0) {
                sel.innerHTML = '<option value="">无可用 Agent</option>';
                return;
            }
            sel.innerHTML = data.agents.map(function (a) {
                var label = a.label;
                var count = a.skill_count || 0;
                return '<option value="' + escHtml(a.id) + '">' + escHtml(label) + ' (' + count + ' 技能)</option>';
            }).join('');

            // Set current agent from stats
            if (state.selectedAgent) {
                sel.value = state.selectedAgent;
            }
        } catch (e) {
            var sel = document.getElementById('agentSwitch');
            sel.innerHTML = '<option value="">加载失败</option>';
        }
    }

    document.getElementById('agentSwitch').addEventListener('change', function () {
        var newAgent = this.value;
        if (newAgent !== state.selectedAgent) {
            state.selectedAgent = newAgent;
            state.selectedSkill = null;  // Clear selection on agent switch
            document.getElementById('welcomeState').style.display = 'block';
            document.getElementById('skillDetail').style.display = 'none';
            refreshAll();
        }
    });

    // ---- utilities ----
    function escHtml(str) {
        if (!str) return '';
        var div = document.createElement('div');
        div.textContent = str;
        return div.innerHTML;
    }

    // ---- Init ----
    async function init() {
        await loadConfig();
        await loadAgents();
        await refreshAll();
        startAutoRefresh();
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();
