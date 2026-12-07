/* ================================================================
   app.js — 前端交互逻辑 (V3.0)
   中国文化短视频创作系统 · Web 客户端
   ================================================================ */

/* ================================================================
   DOM 引用
   ================================================================ */
const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => document.querySelectorAll(sel);

// -- 导航 --
const navAvatar    = $('#navAvatar');
const navDropdown  = $('#navDropdown');
const themeToggle  = $('#themeToggle');

// -- 操作 --
const themeInput   = $('#themeInput');
const generateBtn  = $('#generateBtn');
const tagsRow      = $('#tagsRow');
const tagsScroll   = $('#tagsScroll');
const tagsToggle   = $('#tagsToggle');
const tagItems     = $$('.tag-item');

// -- 进度 --
const progressBar   = $('#progressBar');
const progressPct   = $('#progressPercent');
const progressTime  = $('#progressTime');

const STEP_IDS = ['knowledge', 'storyboard', 'prepare', 'shots', 'timeline', 'qc'];
const STEP_LABELS = {
    knowledge: '文化考据', storyboard: '脚本分镜', prepare: '配音对齐',
    shots: '镜头生成', timeline: '时间线合成', qc: '智能质检',
};
const STAGE_ORDER = ['knowledge', 'storyboard', 'prepare', 'shots', 'compose', 'qc', 'publish', 'done'];
const STAGE_TO_STEP = {
    knowledge: 'knowledge', storyboard: 'storyboard', prepare: 'prepare',
    shots: 'shots', timeline: 'timeline', compose: 'timeline',
    qc: 'qc', publish: 'qc', done: 'qc',
};
const STAGE_DETAIL = {
    knowledge: '正在检索策展知识、事实与视觉禁忌...',
    storyboard: '正在生成多语种分镜与镜头语言...',
    prepare: '正在逐镜合成配音并锁定时长...',
    shots: '正在逐镜生成动态视频...',
    timeline: '正在构建四轨时间线...',
    compose: '正在转场、混音、烧录字幕...',
    qc: '正在检查规格、动态与音画同步...',
    publish: '正在输出成片与清单...',
};

// -- 日志 --
const logCard       = $('#logCard');
const logContainer  = $('#logContainer');
const logSearch     = $('#logSearch');
const logFilter     = $('#logFilter');
const autoScrollCB  = $('#autoScroll');
const logCollapseBtn = $('#logCollapseBtn');

// -- 结果 --
const resultCard    = $('#resultCard');
const resultSummary = $('#resultSummary');
const resultToolbar = $('#resultToolbar');
const videoGrid     = $('#videoGrid');

// -- 弹窗 --
const toastContainer = $('#toastContainer');
const confirmOverlay = $('#confirmOverlay');
const confirmMsg     = $('#confirmMsg');
const confirmOk      = $('#confirmOk');
const confirmCancel  = $('#confirmCancel');
const videoModal     = $('#videoModal');
const modalVideo     = $('#modalVideo');
const modalClose     = $('#modalClose');

/* ================================================================
   状态管理
   ================================================================ */
const State = {
    isRunning: false,
    startTime: null,
    elapsedInterval: null,
    currentTheme: '',
    videoList: [],
    confirmResolve: null,
    logLines: [],
    jobId: '',
    jobStatus: '',
    jobProgress: 0,
    eventSource: null,
    shotIndex: {},
    reconnectTimer: null,
    terminalKey: '',
};

/* ================================================================
   导航栏交互
   ================================================================ */
navAvatar.addEventListener('click', (e) => {
    e.stopPropagation();
    navDropdown.classList.toggle('show');
});

document.addEventListener('click', () => navDropdown.classList.remove('show'));

// 亮色/暗色模式切换
themeToggle.addEventListener('click', () => {
    document.body.classList.toggle('light-mode');
    const isLight = document.body.classList.contains('light-mode');
    themeToggle.innerHTML = isLight ? '&#x1F31A;' : '&#x1F31E;';
    localStorage.setItem('theme', isLight ? 'light' : 'dark');
    showToast(isLight ? '已切换到亮色模式' : '已切换到暗色模式', 'info');
});

// 页面加载时恢复主题
(function initTheme() {
    const saved = localStorage.getItem('theme');
    if (saved === 'light') {
        document.body.classList.add('light-mode');
        themeToggle.innerHTML = '&#x1F31A;';
    }
})();

/* ================================================================
   标签条交互
   ================================================================ */
tagItems.forEach(tag => {
    tag.addEventListener('click', () => {
        themeInput.value = tag.dataset.theme;
        themeInput.focus();
        tagItems.forEach(t => t.classList.remove('active'));
        tag.classList.add('active');
    });
});

tagsToggle.addEventListener('click', () => {
    tagsRow.classList.toggle('collapsed');
    tagsToggle.innerHTML = tagsRow.classList.contains('collapsed') ? '&#x25BC;' : '&#x25B2;';
    tagsToggle.title = tagsRow.classList.contains('collapsed') ? '展开标签' : '收起标签';
});

// 输入框变化时高亮匹配标签
themeInput.addEventListener('input', () => {
    const val = themeInput.value.trim();
    tagItems.forEach(t => {
        t.classList.toggle('active', t.dataset.theme === val);
    });
});

// 回车提交
themeInput.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !State.isRunning) startGenerate();
});

/* ================================================================
   开始生成（创建后台任务 + 断线可续的事件流）
   ================================================================ */
function collectGenerateParams() {
    const wmSwitch = document.getElementById('watermarkSwitch');
    const bgmMode = (document.getElementById('bgmSelect') || {}).value || 'procedural';
    const num = (id, fallback) => {
        const el = document.getElementById(id);
        const value = el ? parseInt(el.value, 10) : NaN;
        return Number.isFinite(value) ? value : fallback;
    };
    return {
        langs: getSelectedLangs(),
        voice: (document.getElementById('voiceSelect') || {}).value || 'edge',
        volume: parseInt((document.getElementById('volumeSlider') || {}).value || '100', 10),
        subtitle: !!document.getElementById('subtitleSwitch')?.checked,
        shots: num('shotsSelect', 6),
        seconds: num('secondsSelect', 5),
        budget: parseFloat((document.getElementById('budgetInput') || {}).value || '3'),
        consistency_mode: (document.getElementById('consistencySelect') || {}).value || 'text',
        provider: (document.getElementById('providerSelect') || {}).value || 'agnes',
        bgm: bgmMode !== 'off',
        bgm_mode: bgmMode === 'off' ? 'procedural' : bgmMode,
        allow_degraded: !!document.getElementById('degradedSwitch')?.checked,
        watermark_enabled: wmSwitch.checked,
        watermark_text: wmSwitch.checked ? document.getElementById('watermarkInput').value : '',
    };
}

function startGenerate() {
    const theme = themeInput.value.trim();
    if (!theme) {
        showToast('请输入创作主题', 'warning');
        themeInput.focus();
        return;
    }
    if (State.isRunning) return;

    const params = collectGenerateParams();
    beginRunUI(theme);
    addLogLine('SYS', `开始创作主题: ${theme}（${params.langs.length} 语种 / ${params.shots} 镜 × ${params.seconds}s）`);
    createJob(theme, params);
}

function beginRunUI(theme) {
    if (State.eventSource) {
        try { State.eventSource.abort(); } catch (e) { /* ignore */ }
        State.eventSource = null;
    }
    if (State.reconnectTimer) {
        clearTimeout(State.reconnectTimer);
        State.reconnectTimer = null;
    }
    State.isRunning = true;
    State.currentTheme = theme;
    State.jobProgress = 0;
    State.terminalKey = '';
    generateBtn.disabled = true;
    generateBtn.classList.add('loading');
    themeInput.disabled = true;
    setAdvanceDisabled(true);
    resetProgress();
    resetShotGrid();
    State.startTime = Date.now();
    if (State.elapsedInterval) clearInterval(State.elapsedInterval);
    State.elapsedInterval = setInterval(updateElapsed, 1000);
    showJobActions(true);
    setJobBadge('任务创建中...', 'running');
    const cancelBtn = document.getElementById('cancelJobBtn');
    const retryBtn = document.getElementById('retryJobBtn');
    if (cancelBtn) cancelBtn.style.display = '';
    if (retryBtn) retryBtn.style.display = 'none';
}

async function createJob(theme, params) {
    try {
        const response = await fetch('/api/jobs', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ theme, ...params }),
        });
        const payload = await response.json().catch(() => ({}));
        if (!response.ok) {
            const msg = payload.error || '创建任务失败，请检查服务状态';
            addLogLine('ERROR', msg);
            showToast(msg, 'error');
            resetState();
            return;
        }
        State.jobId = payload.job_id;
        State.jobStatus = payload.status || 'queued';
        State.shotIndex = {};
        try { localStorage.setItem('activeJobId', State.jobId); } catch (e) { /* ignore */ }
        setJobBadge('任务已排队', 'running');
        if (payload.estimated_cost_usd !== undefined) {
            const costEl = document.getElementById('jobCost');
            if (costEl) costEl.textContent = `预估成本 $${Number(payload.estimated_cost_usd).toFixed(2)}`;
        }
        addLogLine('INFO', `任务已创建: ${State.jobId}`);
        streamJob(State.jobId, 0);
    } catch (err) {
        addLogLine('ERROR', `创建任务失败: ${err.message}`);
        showToast('网络异常，任务未创建', 'error');
        resetState();
    }
}

async function streamJob(jobId, afterSeq) {
    if (State.eventSource) {
        try { State.eventSource.abort(); } catch (e) { /* ignore */ }
    }
    const controller = new AbortController();
    State.eventSource = controller;
    let lastSeq = afterSeq || 0;

    try {
        const response = await fetch(
            `/api/jobs/${encodeURIComponent(jobId)}/events?after_seq=${lastSeq}`,
            { signal: controller.signal, headers: { 'Accept': 'text/event-stream' } }
        );
        if (!response.ok) {
            const err = await response.json().catch(() => ({}));
            addLogLine('ERROR', err.error || '无法连接任务事件流');
            resetState();
            return;
        }

        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        let buffer = '';
        let eventType = '';

        while (true) {
            const { done, value } = await reader.read();
            if (done) break;
            buffer += decoder.decode(value, { stream: true });
            const lines = buffer.split('\n');
            buffer = lines.pop() || '';
            for (const line of lines) {
                if (line.startsWith('event: ')) {
                    eventType = line.slice(7).trim();
                } else if (line.startsWith('id: ')) {
                    const parsed = parseInt(line.slice(4).trim(), 10);
                    if (Number.isFinite(parsed)) lastSeq = parsed;
                } else if (line.startsWith('data: ')) {
                    handleJobEvent(eventType, line.slice(6));
                    eventType = '';
                }
            }
        }
        // 正常终止由 job/done 事件处理；若连接被意外关闭则重连续传。
        if (!controller.signal.aborted && State.isRunning) {
            State.reconnectTimer = setTimeout(() => streamJob(jobId, lastSeq), 1500);
        }
    } catch (err) {
        if (controller.signal.aborted) return;
        addLogLine('WARN', `事件流中断，正在重连…（${err.message}）`);
        if (State.isRunning) {
            State.reconnectTimer = setTimeout(() => streamJob(jobId, lastSeq), 1800);
        }
    }
}

function handleJobEvent(type, raw) {
    let data;
    try { data = JSON.parse(raw); } catch (e) { return; }
    switch (type) {
        case 'stage': applyStage(data); break;
        case 'tts': updateTtsProgress(data); break;
        case 'shot': updateShotFromEvent(data); break;
        case 'timeline': applyStage({ stage: 'timeline', progress: data.progress }); break;
        case 'compose': applyStage({
            stage: 'compose', progress: data.progress,
            detail: data.lang ? `${data.lang} 成片合成完成` : STAGE_DETAIL.compose,
        }); break;
        case 'qc': applyStage({ stage: 'qc', progress: data.progress }); break;
        case 'error':
            addLogLine('ERROR', data.message || '任务失败');
            markCurrentStageError(data.message || '任务执行失败');
            break;
        case 'cancelled':
            addLogLine('WARN', '任务已取消');
            break;
        case 'finished':
            addLogLine('INFO', '任务执行结束，正在加载结果…');
            break;
        case 'job':
            applyJobSnapshot(data);
            break;
    }
}

/* ================================================================
   阶段 / 镜头进度
   ================================================================ */
function applyStage(data) {
    const stage = data.stage || '';
    if (stage === 'done') {
        STEP_IDS.forEach(id => markStep(id, 'done'));
        setOverallProgress(100);
        return;
    }
    const step = STAGE_TO_STEP[stage];
    if (!step) return;
    const index = STEP_IDS.indexOf(step);
    STEP_IDS.slice(0, index).forEach(id => markStep(id, 'done'));
    if (stage === 'publish') {
        markStep(step, 'done', '成片与清单已输出');
    } else {
        markStep(step, 'running', data.detail || STAGE_DETAIL[stage] || '');
    }
    if (typeof data.progress === 'number') setOverallProgress(data.progress);
}

function updateTtsProgress(data) {
    if (!data || data.duration_s === undefined) return;
    const detail = `${data.lang || ''} ${data.shot_id || ''} · ${Number(data.duration_s).toFixed(1)}s`;
    markStep('prepare', 'running', detail);
}

function markCurrentStageError(message) {
    for (const id of STEP_IDS) {
        const indicator = document.querySelector(`#step-${id} .step-indicator`);
        if (indicator && indicator.classList.contains('running')) {
            markStep(id, 'error', message);
            return;
        }
    }
    markStep('qc', 'error', message);
}

/* ================================================================
   镜头网格
   ================================================================ */
const SHOT_STATUS_LABEL = {
    queued: '排队中', running: '生成中', succeeded: '已完成',
    cached: '缓存命中', degraded: '降级', failed: '失败',
};

function resetShotGrid() {
    State.shotIndex = {};
    const grid = document.getElementById('shotGrid');
    if (grid) {
        grid.innerHTML = '';
        grid.classList.add('hidden');
    }
}

function ensureShotCard(index, shotId) {
    const grid = document.getElementById('shotGrid');
    if (!grid) return null;
    grid.classList.remove('hidden');
    let card = document.getElementById(`shot-${index}`);
    if (card) return card;
    card = document.createElement('div');
    card.id = `shot-${index}`;
    card.className = 'shot-card queued';
    card.innerHTML = `
        <div class="shot-card-head">
            <span class="shot-card-title">镜头 ${String(index).padStart(2, '0')}</span>
            <span class="shot-card-status queued">排队中</span>
        </div>
        <div class="shot-card-meta"></div>`;
    grid.appendChild(card);
    State.shotIndex[index] = { shotId: shotId || `s${String(index).padStart(2, '0')}` };
    return card;
}

function renderShotGrid(shots) {
    const grid = document.getElementById('shotGrid');
    if (!grid) return;
    grid.innerHTML = '';
    grid.classList.add('hidden');
    State.shotIndex = {};
    (shots || []).forEach(shot => {
        const index = shot.shot_index || parseInt(String(shot.shot_id || '').replace(/\D/g, ''), 10);
        if (!index) return;
        const card = ensureShotCard(index, shot.shot_id);
        if (card) updateShotCard(card, shot);
    });
    if (grid.children.length) grid.classList.remove('hidden');
}

function updateShotFromEvent(data) {
    const index = data.shot_index;
    if (!index) return;
    const card = ensureShotCard(index, data.shot_id);
    if (!card) return;
    updateShotCard(card, {
        shot_index: index,
        shot_id: data.shot_id,
        status: data.status || 'running',
        attempts: data.attempt,
        degraded: data.degraded,
        cache_hit: data.cache_hit,
        error_msg: data.error,
    });
}

function updateShotCard(card, shot) {
    const status = shot.status || 'queued';
    const label = SHOT_STATUS_LABEL[status] || status;
    card.className = `shot-card ${status}`;
    const statusEl = card.querySelector('.shot-card-status');
    if (statusEl) {
        statusEl.className = `shot-card-status ${status}`;
        statusEl.innerHTML = status === 'running'
            ? '<span class="shot-spinner"></span>生成中' : label;
    }
    const meta = card.querySelector('.shot-card-meta');
    if (meta) {
        const parts = [`模型镜头 ${String(shot.shot_id || '').toUpperCase()}`];
        if (shot.attempts) parts.push(`尝试 ${shot.attempts} 次`);
        if (shot.cache_hit) parts.push('缓存命中');
        if (shot.degraded) parts.push('已降级');
        if (shot.error_msg) parts.push(String(shot.error_msg).slice(0, 80));
        meta.textContent = parts.join(' · ');
    }
    let retryBtn = card.querySelector('.shot-card-retry');
    if (!retryBtn) {
        retryBtn = document.createElement('button');
        retryBtn.className = 'shot-card-retry';
        retryBtn.textContent = '重试';
        retryBtn.addEventListener('click', () => retryShot(shot.shot_index || parseInt(card.id.replace('shot-', ''), 10)));
        card.appendChild(retryBtn);
    }
    const terminal = !State.isRunning && ['failed', 'partially_succeeded', 'cancelled'].includes(State.jobStatus);
    retryBtn.style.display = (terminal && (status === 'failed' || shot.degraded)) ? '' : 'none';
}

/* ================================================================
   任务终态 / 操作
   ================================================================ */
async function finishJob(jobId) {
    if (!jobId) return;
    try {
        const resp = await fetch(`/api/jobs/${encodeURIComponent(jobId)}`);
        const job = await resp.json();
        if (!resp.ok) throw new Error(job.error || '任务不存在');
        applyJobSnapshot(job);
    } catch (err) {
        addLogLine('ERROR', `加载任务结果失败: ${err.message}`);
        stopRunUI();
    }
}

function applyJobSnapshot(job) {
    State.jobId = job.job_id || State.jobId;
    State.jobStatus = job.status || '';
    State.currentTheme = job.keyword || State.currentTheme;
    if (typeof job.progress === 'number') setOverallProgress(job.progress);
    renderShotGrid(job.shots || []);

    const terminal = ['succeeded', 'partially_succeeded', 'failed', 'cancelled'].includes(State.jobStatus);
    if (!terminal) {
        if (job.stage) applyStage({ stage: job.stage, progress: job.progress });
        setJobBadge('生成中…', 'running');
        return;
    }

    const terminalKey = `${job.job_id || State.jobId}:${job.status}:${job.finished_at || ''}`;
    if (State.terminalKey === terminalKey) return;
    State.terminalKey = terminalKey;

    if (job.status === 'succeeded' || job.status === 'partially_succeeded') {
        STEP_IDS.forEach(id => markStep(id, 'done'));
        setOverallProgress(100);
        const videos = job.videos || [];
        const languages = new Set(videos.map(v => v.lang).filter(Boolean)).size;
        handleFinish({
            theme: job.keyword,
            languages,
            video_list: videos,
            elapsed: State.startTime ? Math.round((Date.now() - State.startTime) / 1000) : 0,
            degraded: !!job.degraded,
            cost_usd: job.cost_usd || 0,
            job_id: job.job_id,
        });
        setJobBadge(job.degraded ? '已完成（含降级镜头）' : '已完成', job.degraded ? 'degraded' : 'succeeded');
    } else if (job.status === 'cancelled') {
        setJobBadge('已取消', 'failed');
        addLogLine('WARN', '任务已取消，已生成的镜头资产会保留，可稍后重试。');
    } else {
        setJobBadge('任务失败', 'failed');
        markCurrentStageError(job.error_msg || '任务失败');
        addLogLine('ERROR', job.error_msg || '任务失败');
    }

    const costEl = document.getElementById('jobCost');
    if (costEl) {
        costEl.textContent = `成本 $${Number(job.cost_usd || 0).toFixed(2)}` +
            (job.estimated_cost_usd ? ` / 预估 $${Number(job.estimated_cost_usd).toFixed(2)}` : '');
    }
    stopRunUI();

    const retryBtn = document.getElementById('retryJobBtn');
    if (retryBtn) {
        const hasRetryable = (job.shots || []).some(s => s.status === 'failed' || s.degraded);
        retryBtn.style.display = (job.status !== 'succeeded' && hasRetryable) ? '' : 'none';
    }
    const cancelBtn = document.getElementById('cancelJobBtn');
    if (cancelBtn) cancelBtn.style.display = 'none';
}

function showJobActions(show) {
    const el = document.getElementById('jobActions');
    if (el) el.classList.toggle('hidden', !show);
}

function setJobBadge(text, cls) {
    const el = document.getElementById('jobBadge');
    if (!el) return;
    el.textContent = text;
    el.className = `job-badge ${cls || ''}`;
}

async function cancelJob() {
    if (!State.jobId) return;
    try {
        const resp = await fetch(`/api/jobs/${encodeURIComponent(State.jobId)}/cancel`, { method: 'POST' });
        const data = await resp.json().catch(() => ({}));
        if (resp.ok) {
            addLogLine('WARN', '已请求取消任务，等待当前镜头结束…');
            showToast('已请求取消任务', 'info');
        } else {
            showToast(data.error || '取消失败', 'error');
        }
    } catch (e) {
        showToast('取消请求失败', 'error');
    }
}

async function retryJobAll() {
    if (!State.jobId || State.isRunning) return;
    await retryJob([]);
}

async function retryShot(index) {
    if (!State.jobId || State.isRunning || !Number.isFinite(index)) return;
    await retryJob([index]);
}

async function retryJob(shotIndices) {
    try {
        const before = await fetch(`/api/jobs/${encodeURIComponent(State.jobId)}`).then(r => r.json());
        const afterSeq = before.last_event_seq || 0;
        const resp = await fetch(`/api/jobs/${encodeURIComponent(State.jobId)}/retry`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ shot_indices: shotIndices && shotIndices.length ? shotIndices : null }),
        });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok) {
            showToast(data.error || '重试失败', 'error');
            return;
        }
        showToast(shotIndices && shotIndices.length
            ? `已重新生成镜头 ${shotIndices.join(', ')}` : '已重新排队失败镜头', 'info');
        beginRunUI(State.currentTheme);
        State.jobStatus = 'queued';
        setJobBadge('重试中…', 'running');
        streamJob(State.jobId, afterSeq);
    } catch (e) {
        showToast('重试请求失败', 'error');
    }
}

// 从日志文本推断级别
function classifyLevel(msg) {
    const m = msg.toUpperCase();
    if (m.includes('[ERROR]') || m.includes('[错误]') || m.includes('✗') || m.includes('失败') || m.includes('异常')) return 'ERROR';
    if (m.includes('[WARN]') || m.includes('WARNING') || m.includes('警告') || m.includes('备用')) return 'WARN';
    if (m.includes('成功') || m.includes('✓') || m.includes('达标') || m.includes('完成')) return 'SUCCESS';
    if (m.includes('[系统]') || m.includes('SYS')) return 'SYS';
    return 'INFO';
}

// 去掉日志中的重复前缀
function stripLogMeta(msg) {
    return msg.replace(/^\[(INFO|WARN|WARNING|ERROR|系统)\]\s*/i, '').trim();
}

/* ================================================================
   日志系统
   ================================================================ */
function addLogLine(level, msg) {
    const now = new Date();
    const time = `${pad(now.getHours())}:${pad(now.getMinutes())}:${pad(now.getSeconds())}`;
    const tagMap = {
        'SYS':     { tag: 'SYS',  cls: 'log-tag-system' },
        'INFO':    { tag: 'INFO', cls: 'log-tag-info' },
        'SUCCESS': { tag: 'OK',   cls: 'log-tag-success' },
        'WARN':    { tag: 'WARN', cls: 'log-tag-warn' },
        'ERROR':   { tag: 'ERR',  cls: 'log-tag-error' },
    };
    const t = tagMap[level] || tagMap['INFO'];

    // 存储日志行
    State.logLines.push({ level, msg, time });

    // 普通用户没有日志面板，仅存储不渲染
    if (!logContainer) return;

    // 检查筛选
    const filterVal = logFilter.value;
    if (filterVal !== 'all') {
        const filterMap = { 'INFO': ['INFO', 'SUCCESS'], 'WARN': ['WARN'], 'ERROR': ['ERROR'] };
        if (!(filterMap[filterVal] || []).includes(level)) return;
    }

    // 检查搜索
    const searchVal = logSearch.value.trim().toLowerCase();
    if (searchVal && !msg.toLowerCase().includes(searchVal)) return;

    const div = document.createElement('div');
    div.className = `log-line${level === 'ERROR' ? ' highlight' : ''}`;
    div.innerHTML = `<span class="log-tag ${t.cls}">${t.tag}</span><span class="log-msg">${escapeHtml(msg)}</span><span class="log-time">${time}</span>`;
    logContainer.appendChild(div);

    // 自动滚动
    if (autoScrollCB.checked) {
        logContainer.scrollTop = logContainer.scrollHeight;
    }

    // 错误行自动高亮 3s 后移除
    if (level === 'ERROR') {
        setTimeout(() => div.classList.remove('highlight'), 3000);
    }
}

function pad(n) { return n < 10 ? '0' + n : '' + n; }

// 搜索 (仅管理员有日志面板)
if (logSearch) logSearch.addEventListener('input', () => refilterLogs());
if (logFilter) logFilter.addEventListener('change', () => refilterLogs());

function refilterLogs() {
    if (!logContainer) return;
    logContainer.innerHTML = '';
    const filterVal = logFilter.value;
    const searchVal = logSearch.value.trim().toLowerCase();

    const filterMap = { 'INFO': ['INFO', 'SUCCESS'], 'WARN': ['WARN'], 'ERROR': ['ERROR'] };

    State.logLines.forEach(entry => {
        if (filterVal !== 'all' && !(filterMap[filterVal] || []).includes(entry.level)) return;
        if (searchVal && !entry.msg.toLowerCase().includes(searchVal)) return;
        const tagMap = {
            'SYS': { tag: 'SYS', cls: 'log-tag-system' },
            'INFO': { tag: 'INFO', cls: 'log-tag-info' },
            'SUCCESS': { tag: 'OK', cls: 'log-tag-success' },
            'WARN': { tag: 'WARN', cls: 'log-tag-warn' },
            'ERROR': { tag: 'ERR', cls: 'log-tag-error' },
        };
        const t = tagMap[entry.level] || tagMap['INFO'];
        const div = document.createElement('div');
        div.className = 'log-line';
        div.innerHTML = `<span class="log-tag ${t.cls}">${t.tag}</span><span class="log-msg">${escapeHtml(entry.msg)}</span><span class="log-time">${entry.time}</span>`;
        logContainer.appendChild(div);
    });
}

// 复制日志
function copyLogs() {
    const text = State.logLines.map(l => `[${l.time}] [${l.level}] ${l.msg}`).join('\n');
    navigator.clipboard.writeText(text).then(
        () => showToast('日志已复制到剪贴板', 'success'),
        () => showToast('复制失败', 'error')
    );
}

// 导出日志
function exportLogs() {
    const text = State.logLines.map(l => `[${l.time}] [${l.level}] ${l.msg}`).join('\n');
    const blob = new Blob([text], { type: 'text/plain;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `pipeline_${State.currentTheme || 'log'}_${new Date().toISOString().slice(0,10)}.log`;
    a.click();
    URL.revokeObjectURL(url);
    showToast('日志已导出', 'success');
}

// 清空确认
function confirmClearLogs() {
    showConfirm('确定清空全部日志吗？此操作不可撤销。').then(confirmed => {
        if (confirmed) {
            State.logLines = [];
            if (logContainer) logContainer.innerHTML = '';
            addLogLine('SYS', '日志已清空。');
        }
    });
}

// 折叠日志 (仅管理员有日志面板)
if (logCollapseBtn) {
    logCollapseBtn.addEventListener('click', () => {
        logCard.classList.toggle('collapsed');
        logCollapseBtn.innerHTML = logCard.classList.contains('collapsed') ? '&#x25BC;' : '&#x25B2;';
    });
}

/* ================================================================
   进度系统
   ================================================================ */
function resetProgress() {
    STEP_IDS.forEach(id => {
        const step = $(`#step-${id}`);
        if (!step) return;
        const indicator = step.querySelector('.step-indicator');
        indicator.className = 'step-indicator pending';
        indicator.textContent = STEP_IDS.indexOf(id) + 1;
        step.classList.remove('error');
        step.querySelector('.step-detail').textContent = '';
        const tooltip = step.querySelector('.step-tooltip');
        if (tooltip) tooltip.textContent = '';
    });
    setOverallProgress(0);
    progressTime.textContent = '等待开始';
    const costEl = document.getElementById('jobCost');
    if (costEl) costEl.textContent = '';
}

function markStep(stepId, status, detail) {
    const step = $(`#step-${stepId}`);
    if (!step) return;
    const indicator = step.querySelector('.step-indicator');
    indicator.className = `step-indicator ${status}`;
    if (status === 'running') indicator.textContent = '●';
    else if (status === 'done') indicator.textContent = '✓';
    else if (status === 'error') { indicator.textContent = '✗'; step.classList.add('error'); }
    if (status !== 'error') step.classList.remove('error');
    const detailEl = step.querySelector('.step-detail');
    const tooltip = step.querySelector('.step-tooltip');
    if (detail) {
        if (detailEl) detailEl.textContent = detail;
        if (tooltip) tooltip.textContent = detail;
    }
}

function setOverallProgress(pct) {
    const value = Math.max(0, Math.min(100, Number(pct) || 0));
    State.jobProgress = value;
    progressBar.style.width = `${value}%`;
    progressPct.textContent = `${Math.round(value)}%`;
}

// 兼容旧调用
function updateStepProgress(module, status, detail) {
    const mapped = STAGE_TO_STEP[module] || module;
    markStep(mapped, status, detail);
}

function updateElapsed() {
    if (!State.startTime) return;
    const elapsed = Math.floor((Date.now() - State.startTime) / 1000);
    progressTime.textContent = `已运行 ${elapsed} 秒`;
}

/* ================================================================
   完成处理
   ================================================================ */
function handleFinish(data) {
    const degraded = data.degraded ? '（含降级镜头，已在质检中标记）' : '';
    addLogLine('SUCCESS', `全部流程完成${degraded}！主题: ${data.theme} | 语种: ${data.languages} | 耗时: ${data.elapsed}s | 成本 $${Number(data.cost_usd || 0).toFixed(2)}`);
    showToast(degraded ? '任务完成，含降级镜头' : '🎉 全部任务完成！', degraded ? 'warning' : 'success');

    // 显示视频结果
    if (data.video_list && data.video_list.length > 0) {
        State.videoList = data.video_list;
        renderVideoCards(data.video_list);
    } else {
        addLogLine('WARN', '未生成任何视频文件');
    }
}

/* ================================================================
   视频卡片渲染 (增强播放/暂停控制)
   ================================================================ */
function renderVideoCards(videos) {
    videoGrid.innerHTML = '';

    const successCount = videos.filter(v => !v.failed).length;
    const failCount = videos.filter(v => v.failed).length;

    resultSummary.innerHTML = `共 <strong>${videos.length}</strong> 条，成功 <strong class="text-success">${successCount}</strong>${failCount > 0 ? ` / 失败 <strong class="text-error">${failCount}</strong>` : ''}`;
    resultCard.classList.remove('hidden');
    resultToolbar.classList.remove('hidden');

    videos.forEach((v, idx) => {
        const card = document.createElement('div');
        card.className = `video-card${v.failed ? ' failed' : ''}`;

        const langMatch = v.filename.match(/_(\w{2})\.mp4$/);
        const langCode = langMatch ? langMatch[1] : '??';
        const langNames = { zh: '中文', en: '英文', ja: '日文', ko: '韩文', fr: '法文', es: '西班牙文' };
        const langName = langNames[langCode] || langCode;

        // ★ 状态标签
        const statusMap = {
            'private':  { label: '私密', cls: 'badge-private' },
            'pending':  { label: '审核中', cls: 'badge-pending' },
            'public':   { label: '已公开', cls: 'badge-public' },
            'rejected': { label: '未通过', cls: 'badge-rejected' },
        };
        const st = statusMap[v.status] || { label: '', cls: '' };
        const statusBadge = st.label ? `<span class="video-status-badge ${st.cls}">${st.label}</span>` : '';

        if (v.failed) {
            card.innerHTML = `
                <div class="video-thumb">
                    <span class="fail-icon">&#x26A0;</span>
                    <span class="fail-reason">${v.error || '合成失败'}</span>
                </div>
                <div class="video-meta">
                    <span class="video-lang-tag">${langName}</span>
                    <div class="video-info-right"><span class="video-duration">--</span></div>
                </div>
                <button class="video-action-btn retry" onclick="regenerateSingle('${langCode}')">&#x21BB; 重试</button>
            `;
        } else {
            const videoId = `video-${idx}-${Date.now()}`;
            // 缩略图 URL: 文件名 .mp4 → _thumb.jpg
            const posterUrl = `/api/thumbnail/${v.filename.replace(/\.mp4$/, '_thumb.jpg')}`;
            card.innerHTML = `
                <div class="video-thumb" id="thumb-${videoId}">
                    <video id="${videoId}" preload="metadata" src="${v.url}" playsinline
                           poster="${posterUrl}"
                           onerror="onVideoError('${videoId}')"
                           ontimeupdate="updateVideoProgress('${videoId}')"
                           onloadedmetadata="updateVideoDuration('${videoId}')"
                           onended="onVideoEnded('${videoId}')"
                           onplay="onVideoPlay('${videoId}')"
                           onpause="onVideoPause('${videoId}')"></video>
                    <button class="video-play-btn" onclick="toggleVideoPlay('${videoId}')" title="播放 / 暂停">&#x25B6;</button>
                    <div class="video-progress-bar"><div class="video-progress-fill" id="progress-${videoId}"></div></div>
                    <div class="video-bottom-bar">
                        <button class="video-mini-btn" onclick="toggleVideoPlay('${videoId}')" id="mini-btn-${videoId}">&#x23F8;</button>
                        <span class="video-time-display" id="time-${videoId}">0:00 / 0:00</span>
                    </div>
                </div>
                <div class="video-actions">
                    <button class="video-action-btn fav-btn" id="fav-btn-${escapeHtml(v.filename)}" onclick="toggleFavorite('${escapeHtml(v.filename)}', '${escapeHtml(State.currentTheme || '')}', '${langCode}', ${v.size_mb || 0})" title="收藏">&#x2606;</button>
                    <button class="video-action-btn" onclick="previewVideo('${v.url}')" title="大窗预览">&#x26F6;</button>
                    <button class="video-action-btn" onclick="downloadVideo('${v.url}', '${v.filename}')" title="下载">&#x2B07;</button>
                    <button class="video-action-btn danger" onclick="deleteVideo('${v.filename}')" title="删除">&#x1F5D1;</button>
                </div>
                <div class="video-meta">
                    <span class="video-lang-tag">${langName}</span>
                    ${statusBadge}
                    <div class="video-info-right">
                        <span class="video-duration" id="dur-${videoId}">MP4</span>
                        <span class="video-size">${v.size_mb} MB</span>
                    </div>
                </div>
                ${v.status === 'private' || v.status === 'rejected' ? `
                <div class="video-square-action">
                    <button class="video-action-btn square-submit-btn" onclick="event.stopPropagation();submitToSquare('${escapeHtml(v.filename)}', '${escapeHtml(State.currentTheme || '')}', '${langCode}')" title="上传至创作广场">📤</button>
                </div>` : ''}
                ${v.status === 'public' ? `
                <div class="video-square-action">
                    <button class="video-action-btn square-delist-btn" onclick="event.stopPropagation();delistFromSquare('${escapeHtml(v.filename)}')" title="从创作广场下架">📥</button>
                </div>` : ''}
            `;
            // 存储元数据
            card.dataset.videoId = videoId;
            card.dataset.videoUrl = v.url;
            card.dataset.filename = v.filename;
        }

        videoGrid.appendChild(card);
    });

    // 渲染完成后更新收藏按钮状态
    setTimeout(() => loadFavoritedStatus(), 200);
}

/* ---- 播放/暂停控制 ---- */

/** 切换单个视频的播放/暂停，同时暂停其他所有视频 */
function toggleVideoPlay(videoId) {
    const video = document.getElementById(videoId);
    if (!video) return;

    if (video.paused) {
        // 先暂停所有其他视频
        pauseAllVideos(videoId);
        video.muted = false;
        video.controls = false; // 用自定义控件替代原生
        video.play().catch(e => {
            showToast('内嵌播放失败，请点击 &#x26F6; 大窗预览', 'warning');
        });
    } else {
        video.pause();
    }
}

/** 暂停页面上除 excludeId 之外的所有视频 */
function pauseAllVideos(excludeId) {
    $$('.video-thumb video').forEach(v => {
        if (v.id !== excludeId && !v.paused) {
            v.pause();
        }
    });
}

/** 视频开始播放：更新按钮图标、添加 playing 类 */
function onVideoPlay(videoId) {
    const video = document.getElementById(videoId);
    if (!video) return;
    const thumb = document.getElementById('thumb-' + videoId);
    const card = thumb ? thumb.closest('.video-card') : null;
    const btn = thumb ? thumb.querySelector('.video-play-btn') : null;
    const miniBtn = document.getElementById('mini-btn-' + videoId);

    if (thumb) thumb.classList.add('playing');
    if (card) card.classList.add('playing');
    if (btn) btn.innerHTML = '&#x23F8;';
    if (miniBtn) miniBtn.innerHTML = '&#x23F8;';
}

/** 视频暂停：恢复播放图标、移除 playing 类 */
function onVideoPause(videoId) {
    const video = document.getElementById(videoId);
    if (!video) return;
    const thumb = document.getElementById('thumb-' + videoId);
    const card = thumb ? thumb.closest('.video-card') : null;
    const btn = thumb ? thumb.querySelector('.video-play-btn') : null;
    const miniBtn = document.getElementById('mini-btn-' + videoId);

    if (thumb) thumb.classList.remove('playing');
    if (card) card.classList.remove('playing');
    if (btn) btn.innerHTML = '&#x25B6;';
    if (miniBtn) miniBtn.innerHTML = '&#x25B6;';
}

/** 视频加载/播放错误 */
function onVideoError(videoId) {
    const video = document.getElementById(videoId);
    const thumb = document.getElementById('thumb-' + videoId);
    const btn = thumb ? thumb.querySelector('.video-play-btn') : null;
    if (thumb) thumb.classList.remove('playing');
    if (btn) btn.innerHTML = '⚠';
    // 显示错误提示，引导用户使用大窗预览
    const card = thumb ? thumb.closest('.video-card') : null;
    if (card) {
        const meta = card.querySelector('.video-duration');
        if (meta) meta.textContent = '点击预览';
    }
}

/** 视频播放结束 */
function onVideoEnded(videoId) {
    const video = document.getElementById(videoId);
    if (!video) return;
    const thumb = document.getElementById('thumb-' + videoId);
    const card = thumb ? thumb.closest('.video-card') : null;
    const btn = thumb ? thumb.querySelector('.video-play-btn') : null;
    const miniBtn = document.getElementById('mini-btn-' + videoId);

    if (thumb) thumb.classList.remove('playing');
    if (card) card.classList.remove('playing');
    if (btn) btn.innerHTML = '&#x21BA;'; // 重新播放图标
    if (miniBtn) miniBtn.innerHTML = '&#x21BA;';
}

/** 更新视频进度条和时间 */
function updateVideoProgress(videoId) {
    const video = document.getElementById(videoId);
    const progressFill = document.getElementById('progress-' + videoId);
    const timeDisplay = document.getElementById('time-' + videoId);
    if (!video || !progressFill) return;

    const pct = video.duration ? (video.currentTime / video.duration) * 100 : 0;
    progressFill.style.width = `${pct}%`;

    if (timeDisplay) {
        timeDisplay.textContent = `${fmtTime(video.currentTime)} / ${fmtTime(video.duration || 0)}`;
    }
}

/** 更新视频总时长显示 */
function updateVideoDuration(videoId) {
    const video = document.getElementById(videoId);
    const durEl = document.getElementById('dur-' + videoId);
    const timeDisplay = document.getElementById('time-' + videoId);
    if (!video || !video.duration) return;

    const dur = fmtTime(video.duration);
    if (durEl && !isNaN(video.duration)) durEl.textContent = dur;
    if (timeDisplay) timeDisplay.textContent = `0:00 / ${dur}`;
}

function fmtTime(sec) {
    if (!sec || isNaN(sec)) return '0:00';
    const m = Math.floor(sec / 60);
    const s = Math.floor(sec % 60);
    return `${m}:${s < 10 ? '0' + s : s}`;
}

/* ---- 视频预览（大窗模态） ---- */
function previewVideo(url) {
    pauseAllVideos(null); // 暂停所有卡片内视频
    modalVideo.src = url;
    videoModal.classList.add('show');
    modalVideo.controls = true;
    modalVideo.play().catch(() => {});
}

modalClose.addEventListener('click', closeVideoModal);
videoModal.addEventListener('click', (e) => {
    if (e.target === videoModal) closeVideoModal();
});
document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && videoModal.classList.contains('show')) closeVideoModal();
});

function closeVideoModal() {
    videoModal.classList.remove('show');
    modalVideo.pause();
    modalVideo.src = '';
}

/* ---- 下载 ---- */
function downloadVideo(url, filename) {
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
}

/* ---- 删除 ---- */
function deleteVideo(filename) {
    showConfirm(`确定删除视频 "${filename}" 吗？此操作不可撤销。`).then(confirmed => {
        if (confirmed) {
            fetch(`/api/video/${encodeURIComponent(filename)}`, { method: 'DELETE' })
                .then(r => r.json())
                .then(data => {
                    if (data.ok) {
                        showToast('视频已删除', 'success');
                        loadExistingVideos();
                    } else {
                        showToast(data.error || '删除失败', 'error');
                    }
                })
                .catch(() => showToast('删除请求失败', 'error'));
        }
    });
}

// 重生成单个
function regenerateSingle(langCode) {
    const theme = State.currentTheme || themeInput.value.trim();
    if (!theme) { showToast('请先输入创作主题', 'warning'); return; }
    addLogLine('INFO', `请求重生成 ${langCode} 语种视频，主题: ${theme}`);
    showToast(`已提交重生成任务 (${langCode})`, 'info');
    startGenerate(); // 重新跑当前主题的完整流水线
}

// 全选 / 批量
function selectAllVideos() {
    const cards = $$('.video-card:not(.failed)');
    const allSelected = [...cards].every(c => c.classList.contains('selected'));
    cards.forEach(c => c.classList.toggle('selected', !allSelected));
    showToast(allSelected ? '已取消全选' : '已全选', 'info');
}
function batchDownload() {
    if (!State.videoList.length) return;
    State.videoList.filter(v => !v.failed).forEach((v, i) => {
        setTimeout(() => downloadVideo(v.url, v.filename), i * 500);
    });
    showToast(`开始批量下载 ${State.videoList.filter(v => !v.failed).length} 个视频`, 'info');
}
function batchDelete() {
    const count = State.videoList.filter(v => !v.failed).length;
    showConfirm(`确定删除全部 ${count} 个视频吗？此操作不可撤销。`).then(confirmed => {
        if (confirmed) {
            Promise.all(State.videoList.map(v =>
                fetch(`/api/video/${encodeURIComponent(v.filename)}`, { method: 'DELETE' }).then(r => r.json())
            )).then(() => {
                showToast('全部视频已删除', 'success');
                loadExistingVideos();
            });
        }
    });
}

/* ================================================================
   重置状态
   ================================================================ */
function stopRunUI() {
    State.isRunning = false;
    generateBtn.disabled = false;
    generateBtn.classList.remove('loading');
    themeInput.disabled = false;
    setAdvanceDisabled(false);
    if (State.eventSource) {
        try { State.eventSource.abort(); } catch (e) { /* ignore */ }
        State.eventSource = null;
    }
    if (State.reconnectTimer) {
        clearTimeout(State.reconnectTimer);
        State.reconnectTimer = null;
    }
    if (State.elapsedInterval) {
        clearInterval(State.elapsedInterval);
        State.elapsedInterval = null;
    }
    if (State.startTime) {
        const elapsed = Math.floor((Date.now() - State.startTime) / 1000);
        progressTime.textContent = `总耗时 ${elapsed} 秒`;
    }
    State.startTime = null;
}

function resetState() {
    stopRunUI();
    State.jobId = '';
    State.jobStatus = '';
    State.jobProgress = 0;
    try { localStorage.removeItem('activeJobId'); } catch (e) { /* ignore */ }
    showJobActions(false);
    resetShotGrid();
    setTimeout(() => loadExistingVideos(), 300);
}

/* ================================================================
   Toast 通知
   ================================================================ */
function showToast(msg, type) {
    type = type || 'info';
    const toast = document.createElement('div');
    toast.className = `toast ${type}`;
    toast.textContent = msg;
    toastContainer.appendChild(toast);

    // 自动移除
    setTimeout(() => {
        toast.classList.add('removing');
        toast.addEventListener('animationend', () => toast.remove());
    }, 3500);

    // 点击提前关闭
    toast.addEventListener('click', () => {
        toast.classList.add('removing');
        toast.addEventListener('animationend', () => toast.remove());
    });
}

/* ================================================================
   确认弹窗 (Promise-based)
   ================================================================ */
function showConfirm(message) {
    return new Promise(resolve => {
        confirmMsg.textContent = message;
        confirmOverlay.classList.add('show');
        State.confirmResolve = resolve;
    });
}

confirmOk.addEventListener('click', () => {
    confirmOverlay.classList.remove('show');
    if (State.confirmResolve) { State.confirmResolve(true); State.confirmResolve = null; }
});
confirmCancel.addEventListener('click', () => {
    confirmOverlay.classList.remove('show');
    if (State.confirmResolve) { State.confirmResolve(false); State.confirmResolve = null; }
});
confirmOverlay.addEventListener('click', (e) => {
    if (e.target === confirmOverlay) {
        confirmOverlay.classList.remove('show');
        if (State.confirmResolve) { State.confirmResolve(false); State.confirmResolve = null; }
    }
});

/* ================================================================
   页面初始化：加载已有视频
   ================================================================ */
async function loadExistingVideos() {
    try {
        const resp = await fetch('/api/videos');
        const videos = await resp.json();
        if (videos.length > 0) {
            State.videoList = videos;
            renderVideoCards(videos);
        }
    } catch(e) { /* noop */ }
}

// 初始加载
async function initPage() {
    await loadExistingVideos();
    loadAnnouncements();      // 检查并显示公告弹窗
    loadFavoritedStatus();    // 加载收藏状态，标记已收藏视频

    let jobId = '';
    try { jobId = localStorage.getItem('activeJobId') || ''; } catch (e) { /* ignore */ }
    if (!jobId) return;
    try {
        const resp = await fetch(`/api/jobs/${encodeURIComponent(jobId)}`);
        if (!resp.ok) {
            localStorage.removeItem('activeJobId');
            return;
        }
        const job = await resp.json();
        State.jobId = job.job_id;
        State.jobStatus = job.status;
        State.currentTheme = job.keyword || '';
        State.startTime = Date.now();
        themeInput.value = job.keyword || '';
        renderShotGrid(job.shots || []);
        if (job.status === 'queued' || job.status === 'running') {
            beginRunUI(State.currentTheme);
            State.jobStatus = job.status;
            renderShotGrid(job.shots || []);
            setOverallProgress(job.progress || 0);
            if (job.stage) applyStage({ stage: job.stage, progress: job.progress });
            setJobBadge('任务进行中（已恢复连接）', 'running');
            addLogLine('SYS', `已恢复任务 ${job.job_id} 的进度`);
            streamJob(job.job_id, job.last_event_seq || 0);
        } else {
            applyJobSnapshot(job);
            addLogLine('SYS', `已加载最近任务 ${job.job_id}`);
        }
    } catch (e) {
        localStorage.removeItem('activeJobId');
    }
}

initPage();

/* ================================================================
   工具函数
   ================================================================ */
/* ================================================================
   高级参数面板
   ================================================================ */
function toggleAdvance() {
    const panel = document.getElementById('advancePanel');
    const toggle = document.getElementById('advanceToggle');
    const arrow = document.getElementById('advanceArrow');
    const isOpen = !panel.classList.contains('hidden');
    if (isOpen) {
        panel.classList.add('hidden');
        toggle.classList.remove('open');
        arrow.textContent = '▾';
    } else {
        panel.classList.remove('hidden');
        toggle.classList.add('open');
        arrow.textContent = '▴';
    }
}
/** 禁用/启用高级参数按钮 */
function setAdvanceDisabled(disabled) {
    const toggle = document.getElementById('advanceToggle');
    toggle.disabled = disabled;
}

function toggleWatermarkInput() {
    const wmSwitch = document.getElementById('watermarkSwitch');
    const wmInput = document.getElementById('watermarkInput');
    const wmPreview = document.getElementById('watermarkPreview');
    const show = wmSwitch.checked;
    wmInput.style.display = show ? 'block' : 'none';
    wmPreview.style.display = show ? 'block' : 'none';
    if (show) wmInput.focus();
}

function updateLangCount() {
    const checks = document.querySelectorAll('#langChecks input[type="checkbox"]');
    const checked = [...checks].filter(c => c.checked).length;
    document.getElementById('langCountHint').textContent = `已选 ${checked} / ${checks.length} 语种`;
}
/** 获取当前选中的语种列表 */
function getSelectedLangs() {
    const checks = document.querySelectorAll('#langChecks input[type="checkbox"]:checked');
    return [...checks].map(c => c.value);
}
function saveTemplate() {
    const wmSwitch = document.getElementById('watermarkSwitch');
    const template = {
        langs: getSelectedLangs(),
        voice: document.getElementById('voiceSelect').value,
        volume: document.getElementById('volumeSlider').value,
        subtitle: document.getElementById('subtitleSwitch').checked,
        shots: document.getElementById('shotsSelect').value,
        seconds: document.getElementById('secondsSelect').value,
        budget: document.getElementById('budgetInput').value,
        consistency_mode: document.getElementById('consistencySelect').value,
        provider: document.getElementById('providerSelect').value,
        bgm_mode: document.getElementById('bgmSelect').value,
        allow_degraded: document.getElementById('degradedSwitch').checked,
        watermark_enabled: wmSwitch.checked,
        watermark_text: wmSwitch.checked ? document.getElementById('watermarkInput').value : '',
    };
    const json = JSON.stringify(template, null, 2);
    const blob = new Blob([json], { type: 'application/json' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = `template_${new Date().toISOString().slice(0,10)}.json`;
    a.click();
    URL.revokeObjectURL(a.href);
    showToast('模板已下载', 'success');
}
function loadTemplate() {
    document.getElementById('templateFile').click();
}
function handleTemplateLoad(event) {
    const file = event.target.files[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = function(e) {
        try {
            const t = JSON.parse(e.target.result);
            // 应用语种
            document.querySelectorAll('#langChecks input[type="checkbox"]').forEach(c => {
                c.checked = (t.langs || []).includes(c.value);
            });
            updateLangCount();
            if (t.voice) document.getElementById('voiceSelect').value = t.voice;
            if (t.volume) { document.getElementById('volumeSlider').value = t.volume; document.getElementById('volumeVal').textContent = t.volume + '%'; }
            if (typeof t.subtitle === 'boolean') document.getElementById('subtitleSwitch').checked = t.subtitle;
            if (t.shots) document.getElementById('shotsSelect').value = t.shots;
            if (t.seconds) document.getElementById('secondsSelect').value = t.seconds;
            if (t.budget) document.getElementById('budgetInput').value = t.budget;
            if (t.consistency_mode) document.getElementById('consistencySelect').value = t.consistency_mode;
            if (t.provider) document.getElementById('providerSelect').value = t.provider;
            if (t.bgm_mode) document.getElementById('bgmSelect').value = t.bgm_mode;
            if (typeof t.allow_degraded === 'boolean') document.getElementById('degradedSwitch').checked = t.allow_degraded;
            if (typeof t.watermark_enabled === 'boolean') {
                document.getElementById('watermarkSwitch').checked = t.watermark_enabled;
                if (t.watermark_text) document.getElementById('watermarkInput').value = t.watermark_text;
                toggleWatermarkInput();
            }
            showToast('模板已加载', 'success');
        } catch (_) { showToast('模板文件格式无效', 'error'); }
    };
    reader.readAsText(file);
    event.target.value = '';
}

/* ================================================================
   任务历史侧边栏
   ================================================================ */
function openHistory() {
    document.getElementById('historyOverlay').classList.add('show');
    document.getElementById('historySidebar').classList.add('show');
    loadHistory();
}
function closeHistory() {
    document.getElementById('historyOverlay').classList.remove('show');
    document.getElementById('historySidebar').classList.remove('show');
}
async function loadHistory() {
    const list = document.getElementById('historyList');
    list.innerHTML = '<div style="text-align:center;padding:40px;color:var(--text-muted);">加载中...</div>';
    try {
        const resp = await fetch('/api/history');
        const data = await resp.json();
        if (!data.length) {
            list.innerHTML = '<div style="text-align:center;padding:40px;color:var(--text-muted);">暂无历史任务</div>';
            return;
        }
        const langNames = { zh:'中文', en:'英文', ja:'日文', ko:'韩文', fr:'法文', es:'西班牙文' };
        list.innerHTML = data.map(t => `
            <div class="history-item" onclick="setTheme('${t.theme}');closeHistory();">
                <div class="history-item-header">
                    <span class="history-theme">${t.theme}</span>
                    <span class="history-time">${t.updated_str}</span>
                </div>
                <div class="history-stats">
                    <span>&#x1F3AC; ${t.count} 视频 &middot; ${t.total_size_mb} MB</span>
                </div>
            </div>
        `).join('');
    } catch (_) {
        list.innerHTML = '<div style="text-align:center;padding:40px;color:var(--text-muted);">加载失败</div>';
    }
}

/* ================================================================
   数据统计看板
   ================================================================ */
function toggleStats() {
    const panel = document.getElementById('statsPanel');
    const bar = document.getElementById('statsBar');
    const isOpen = !panel.classList.contains('hidden');
    if (isOpen) {
        panel.classList.add('hidden');
        bar.classList.remove('open');
    } else {
        panel.classList.remove('hidden');
        bar.classList.add('open');
        loadStats();
        // 平滑滚动到底部数据面板
        setTimeout(() => bar.scrollIntoView({ behavior: 'smooth', block: 'center' }), 150);
    }
}
async function loadStats() {
    try {
        const resp = await fetch('/api/stats');
        const s = await resp.json();
        document.getElementById('statTotalTasks').textContent = s.total_tasks;
        document.getElementById('statTotalVideos').textContent = s.total_videos;
        document.getElementById('statSuccessRate').textContent = s.success_rate + '%';
        document.getElementById('statToday').textContent = s.today;

        const langNames = { zh:'中文', en:'英文', ja:'日文', ko:'韩文', fr:'法文', es:'西班牙文' };
        const colors = ['gold','gold-dark','info','success','warning','error'];
        const maxLang = Math.max(1, ...Object.values(s.lang_dist));
        document.getElementById('langChart').innerHTML = Object.entries(s.lang_dist).map(([lc, n], i) => `
            <div class="chart-bar-row">
                <span class="chart-bar-label">${langNames[lc]||lc}</span>
                <div class="chart-bar-track"><div class="chart-bar-fill ${colors[i%6]}" style="width:${(n/maxLang*100)}%"></div></div>
                <span class="chart-bar-val">${n}</span>
            </div>
        `).join('');

        const maxTheme = Math.max(1, ...Object.values(s.theme_dist));
        document.getElementById('themeChart').innerHTML = Object.entries(s.theme_dist).map(([theme, n], i) => `
            <div class="chart-bar-row">
                <span class="chart-bar-label">${theme}</span>
                <div class="chart-bar-track"><div class="chart-bar-fill ${colors[i%6]}" style="width:${(n/maxTheme*100)}%"></div></div>
                <span class="chart-bar-val">${n}</span>
            </div>
        `).join('');
    } catch (_) { /* ignore */ }
}

function escapeHtml(text) {
    const div = document.createElement('div');
    div.textContent = text;
    return div.innerHTML;
}

/* ================================================================
   公告弹窗 — 用户登录后自动弹出
   ================================================================ */
let announceTimer = null;

async function loadAnnouncements() {
    try {
        const resp = await fetch('/api/announcements/active');
        if (!resp.ok) return;
        const list = await resp.json();
        if (!list || !list.length) return;

        // 显示第一条生效公告（最新）
        const ann = list[0];
        showAnnouncePopup(ann.title, ann.content);
    } catch (e) { /* 静默失败，不影响主流程 */ }
}

function showAnnouncePopup(title, content) {
    const overlay = document.getElementById('announceOverlay');
    if (!overlay) return;

    document.getElementById('announceTitle').textContent = title;
    document.getElementById('announceContent').textContent = content;
    overlay.classList.add('show');

    let secondsLeft = 10;
    const timerEl = document.getElementById('announceTimer');
    timerEl.textContent = `${secondsLeft} 秒后自动关闭`;

    // 倒计时
    announceTimer = setInterval(() => {
        secondsLeft--;
        timerEl.textContent = `${secondsLeft} 秒后自动关闭`;
        if (secondsLeft <= 0) {
            closeAnnouncePopup();
        }
    }, 1000);

    // 手动关闭
    document.getElementById('announceClose').onclick = closeAnnouncePopup;
    // 点击遮罩关闭
    overlay.onclick = (e) => {
        if (e.target === overlay) closeAnnouncePopup();
    };
}

function closeAnnouncePopup() {
    const overlay = document.getElementById('announceOverlay');
    if (overlay) overlay.classList.remove('show');
    if (announceTimer) { clearInterval(announceTimer); announceTimer = null; }
}

/* ================================================================
   收藏夹功能
   ================================================================ */
let favoritedSet = new Set(); // 当前用户已收藏的文件名集合

/** 打开收藏夹侧边栏 */
async function openFavorites() {
    document.getElementById('favOverlay').classList.add('show');
    document.getElementById('favSidebar').classList.add('show');
    await loadFavorites();
}

/** 关闭收藏夹侧边栏 */
function closeFavorites() {
    document.getElementById('favOverlay').classList.remove('show');
    document.getElementById('favSidebar').classList.remove('show');
}

/** 加载收藏列表到侧边栏 */
async function loadFavorites() {
    const list = document.getElementById('favList');
    list.innerHTML = '<div style="text-align:center;padding:40px;color:var(--text-muted);">加载中...</div>';
    try {
        const resp = await fetch('/api/favorites');
        const favs = await resp.json();
        if (!favs || !favs.length) {
            list.innerHTML = '<div style="text-align:center;padding:40px;color:var(--text-muted);">暂无收藏</div>';
            return;
        }
        list.innerHTML = favs.map(f => `
            <div class="fav-item">
                <div class="fav-item-info">
                    <span class="fav-theme">${escapeHtml(f.theme || f.filename)}</span>
                    <span class="fav-meta">${escapeHtml(f.lang || '')} · ${(f.size_mb || 0).toFixed(1)} MB · ${f.created_at}</span>
                </div>
                <div class="fav-item-actions">
                    <button class="btn-sm" onclick="previewVideo('/api/video/' + encodeURIComponent('${escapeHtml(f.filename)}'))" title="预览">&#x26F6;</button>
                    <button class="btn-sm" onclick="downloadVideo('/api/video/' + encodeURIComponent('${escapeHtml(f.filename)}'), '${escapeHtml(f.filename)}')" title="下载">&#x2B07;</button>
                    <button class="btn-sm danger" onclick="removeFavAndRefresh('${escapeHtml(f.filename)}')" title="取消收藏">&#x2715;</button>
                </div>
            </div>
        `).join('');
    } catch (e) {
        list.innerHTML = '<div style="text-align:center;padding:40px;color:var(--text-error);">加载失败</div>';
    }
}

/** 收藏/取消收藏切换 */
async function toggleFavorite(filename, theme, lang, sizeMb) {
    const btn = document.getElementById('fav-btn-' + filename);
    if (!btn) return;

    if (favoritedSet.has(filename)) {
        // 取消收藏
        try {
            const resp = await fetch('/api/favorites/' + encodeURIComponent(filename), { method: 'DELETE' });
            const data = await resp.json();
            if (data.ok) {
                favoritedSet.delete(filename);
                btn.innerHTML = '&#x2606;'; // ☆
                btn.classList.remove('favorited');
                showToast('已取消收藏', 'info');
            }
        } catch (e) { showToast('操作失败', 'error'); }
    } else {
        // 添加收藏
        try {
            const resp = await fetch('/api/favorites', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ filename, theme, lang, size_mb: sizeMb })
            });
            const data = await resp.json();
            if (data.ok) {
                favoritedSet.add(filename);
                btn.innerHTML = '&#x2605;'; // ★
                btn.classList.add('favorited');
                showToast('已加入收藏夹', 'success');
            }
        } catch (e) { showToast('操作失败', 'error'); }
    }
}

/** 从收藏夹中取消并刷新列表 */
async function removeFavAndRefresh(filename) {
    try {
        await fetch('/api/favorites/' + encodeURIComponent(filename), { method: 'DELETE' });
        favoritedSet.delete(filename);
        // 更新卡片上的按钮状态
        const btn = document.getElementById('fav-btn-' + filename);
        if (btn) { btn.innerHTML = '&#x2606;'; btn.classList.remove('favorited'); }
        await loadFavorites();
    } catch (e) { /* ignore */ }
}

/** 页面加载时获取已收藏列表，标记已收藏的视频 */
async function loadFavoritedStatus() {
    try {
        const resp = await fetch('/api/favorites/filenames');
        const names = await resp.json();
        favoritedSet = new Set(names || []);
        // 更新当前页面上已有的收藏按钮
        favoritedSet.forEach(fn => {
            const btn = document.getElementById('fav-btn-' + fn);
            if (btn) { btn.innerHTML = '&#x2605;'; btn.classList.add('favorited'); }
        });
    } catch (e) { /* ignore */ }
}

/** 上传视频至创作广场（提交审核） */
async function submitToSquare(filename, theme, lang) {
    try {
        const resp = await fetch('/api/square/submit', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ filename, theme, lang })
        });
        const data = await resp.json();
        if (data.ok) {
            showToast('已提交审核，等待管理员审核', 'success');
            // 刷新按钮状态
            await loadFavoritedStatus();
            loadExistingVideos();
        } else {
            showToast(data.error || '提交失败', 'error');
        }
    } catch (e) { showToast('操作失败', 'error'); }
}

/** 从创作广场下架视频 */
async function delistFromSquare(filename) {
    showConfirm('确定将该视频从创作广场下架吗？下架后仅自己可见。').then(async confirmed => {
        if (!confirmed) return;
        try {
            const resp = await fetch('/api/square/delist', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ filename })
            });
            const data = await resp.json();
            if (data.ok) {
                showToast('已下架', 'success');
                loadExistingVideos();
            } else {
                showToast(data.error || '下架失败', 'error');
            }
        } catch (e) { showToast('操作失败', 'error'); }
    });
}

/* ================================================================
   创作广场
   ================================================================ */
let squarePage = 1, squareTotalPages = 1;

/** 打开创作广场侧边栏 */
async function openSquare() {
    document.getElementById('squareOverlay').classList.add('show');
    document.getElementById('squareSidebar').classList.add('show');
    squarePage = 1;
    document.getElementById('squareSearch').value = '';
    await loadSquare();
}

/** 关闭创作广场侧边栏 */
function closeSquare() {
    document.getElementById('squareOverlay').classList.remove('show');
    document.getElementById('squareSidebar').classList.remove('show');
}

/** 加载创作广场视频列表 */
async function loadSquare(page) {
    squarePage = page || squarePage;
    const list = document.getElementById('squareList');
    const search = document.getElementById('squareSearch')?.value || '';

    list.innerHTML = '<div style="text-align:center;padding:40px;color:var(--text-muted);">加载中...</div>';
    try {
        const params = new URLSearchParams({ page: squarePage, per_page: 12, search });
        const resp = await fetch('/api/square?' + params);
        const data = await resp.json();
        const videos = data.items || [];

        squareTotalPages = Math.ceil((data.total || 0) / (data.per_page || 12)) || 1;

        if (!videos.length) {
            list.innerHTML = '<div style="text-align:center;padding:40px;color:var(--text-muted);">'
                + (search ? '没有匹配的视频' : '创作广场暂无视频，快去创作吧！')
                + '</div>';
            return;
        }

        const langNames = { zh:'中文', en:'英文', ja:'日文', ko:'韩文', fr:'法文', es:'西班牙文' };

        let html = videos.map(v => {
            const langMatch = v.filename.match(/_(\w{2})\.mp4$/);
            const langCode = langMatch ? langMatch[1] : '??';
            const langName = langNames[langCode] || langCode;
            return `
                <div class="square-item">
                    <div class="square-item-info">
                        <span class="square-theme">${escapeHtml(v.theme || v.filename)}</span>
                        <span class="square-meta">
                            <span>👤 ${escapeHtml(v.username || '未知')}</span>
                            <span>🌐 ${langName}</span>
                            <span>📅 ${(v.created_at || '').slice(0, 10)}</span>
                        </span>
                    </div>
                    <div class="square-item-actions">
                        <button class="btn-sm" onclick="previewVideo('/api/video/' + encodeURIComponent('${escapeHtml(v.filename)}'))" title="预览">&#x26F6;</button>
                        <button class="btn-sm" onclick="downloadVideo('/api/video/' + encodeURIComponent('${escapeHtml(v.filename)}'), '${escapeHtml(v.filename)}')" title="下载">&#x2B07;</button>
                    </div>
                </div>
            `;
        }).join('');

        // 分页
        html += `<div class="square-pagination">
            <button class="btn-sm" ${squarePage <= 1 ? 'disabled' : ''} onclick="loadSquare(${squarePage - 1})">上一页</button>
            <span>${squarePage} / ${squareTotalPages}</span>
            <button class="btn-sm" ${squarePage >= squareTotalPages ? 'disabled' : ''} onclick="loadSquare(${squarePage + 1})">下一页</button>
        </div>`;

        list.innerHTML = html;
    } catch (e) {
        list.innerHTML = '<div style="text-align:center;padding:40px;color:var(--text-error);">加载失败</div>';
    }
}

/* ================================================================
   管理员 — 用户管理 (分页/搜索/封禁/限制)
   ================================================================ */
let adminPage = 1, adminTotalPages = 1;
let pendingBanUserId = null, pendingLimitUserId = null;

async function loadUserList(page) {
    const tbody = document.getElementById('userTableBody');
    if (!tbody) return;
    adminPage = page || adminPage;
    const search = document.getElementById('userSearch')?.value || '';

    tbody.innerHTML = '<tr><td colspan="8" style="text-align:center;padding:40px;color:var(--text-muted);">加载中...</td></tr>';
    try {
        const params = new URLSearchParams({ page: adminPage, per_page: 10, search });
        const resp = await fetch('/api/admin/users?' + params);
        if (!resp.ok) throw new Error('权限不足');
        const data = await resp.json();

        document.getElementById('userCount').textContent = `共 ${data.total} 位用户`;
        adminTotalPages = Math.ceil(data.total / data.per_page) || 1;

        tbody.innerHTML = data.users.map(u => {
            const statusHtml = u.is_banned
                ? `<span class="badge-banned" title="${escapeHtml(u.ban_reason || '')}">已封禁</span>`
                : `<span class="badge-active">正常</span>`;
            const genInfo = u.max_generations >= 0
                ? `${u.generations_used} / ${u.max_generations}`
                : `${u.generations_used} / ∞`;

            let actions = '';
            if (!u.is_admin) {
                if (u.is_banned) {
                    actions += `<button class="btn-action btn-unban" onclick="banUser(${u.id}, false)">解禁</button>`;
                } else {
                    actions += `<button class="btn-action btn-ban" onclick="openBanModal(${u.id}, '${escapeHtml(u.username)}')">封禁</button>`;
                }
                actions += `<button class="btn-action btn-limit" onclick="openLimitModal(${u.id}, '${escapeHtml(u.username)}', ${u.max_generations})">限制</button>`;
                actions += `<button class="btn-action btn-del" onclick="deleteUser(${u.id}, '${escapeHtml(u.username)}')">删除</button>`;
            } else {
                actions = '<span style="color:var(--text-muted);font-size:0.7rem;">—</span>';
            }

            return `<tr>
                <td>${u.id}</td>
                <td><strong>${escapeHtml(u.username)}</strong></td>
                <td>${u.phone || '-'}</td>
                <td><span class="${u.is_admin ? 'badge-admin' : 'badge-user'}">${u.is_admin ? '管理员' : '普通用户'}</span></td>
                <td>${statusHtml}</td>
                <td>${genInfo}</td>
                <td>${u.created_at}</td>
                <td>${actions}</td>
            </tr>`;
        }).join('');

        renderPagination();
    } catch (e) {
        console.error('loadUserList error:', e);
        tbody.innerHTML = '<tr><td colspan="8" style="text-align:center;padding:40px;color:var(--text-error);">加载失败，请确认服务器已重启<br><small>' + e.message + '</small></td></tr>';
    }
}

function renderPagination() {
    const pg = document.getElementById('userPagination');
    if (!pg) return;
    let html = '';
    html += `<button ${adminPage <= 1 ? 'disabled' : ''} onclick="loadUserList(${adminPage - 1})">上一页</button>`;
    html += `<span>第 ${adminPage} / ${adminTotalPages} 页</span>`;
    html += `<button ${adminPage >= adminTotalPages ? 'disabled' : ''} onclick="loadUserList(${adminPage + 1})">下一页</button>`;
    pg.innerHTML = html;
}

// ---- 封禁/解禁 ----
function openBanModal(userId, username) {
    pendingBanUserId = userId;
    document.getElementById('banModalTitle').textContent = `封禁用户: ${username}`;
    document.getElementById('banReasonInput').value = '';
    document.getElementById('banModal').style.display = 'flex';
}
function closeBanModal() {
    pendingBanUserId = null;
    document.getElementById('banModal').style.display = 'none';
}
const banConfirmBtn = document.getElementById('banConfirmBtn');
if (banConfirmBtn) banConfirmBtn.addEventListener('click', async () => {
    const reason = document.getElementById('banReasonInput').value.trim();
    await banUser(pendingBanUserId, true, reason);
    closeBanModal();
});
async function banUser(userId, banned, reason) {
    try {
        const resp = await fetch(`/api/admin/users/${userId}/ban`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ banned, reason })
        });
        const data = await resp.json();
        showToast(data.msg || (banned ? '已封禁' : '已解禁'), data.ok ? 'success' : 'error');
        if (data.ok) loadUserList(adminPage);
    } catch (e) { showToast('操作失败', 'error'); }
}

// ---- 次数限制 ----
function openLimitModal(userId, username, current) {
    pendingLimitUserId = userId;
    document.getElementById('limitModalTitle').textContent = `限制生成次数: ${username}`;
    document.getElementById('limitInput').value = current >= 0 ? current : 10;
    document.getElementById('limitModal').style.display = 'flex';
}
function closeLimitModal() {
    pendingLimitUserId = null;
    document.getElementById('limitModal').style.display = 'none';
}
const limitConfirmBtn = document.getElementById('limitConfirmBtn');
if (limitConfirmBtn) limitConfirmBtn.addEventListener('click', async () => {
    const maxVal = parseInt(document.getElementById('limitInput').value);
    try {
        const resp = await fetch(`/api/admin/users/${pendingLimitUserId}/limit`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ max_generations: maxVal })
        });
        const data = await resp.json();
        showToast(data.msg, data.ok ? 'success' : 'error');
        if (data.ok) loadUserList(adminPage);
    } catch (e) { showToast('操作失败', 'error'); }
    closeLimitModal();
});

// ---- 删除 ----
async function deleteUser(userId, username) {
    const confirmed = await showConfirm(`确定删除用户 "${username}" 吗？此操作不可撤销。`);
    if (!confirmed) return;
    try {
        const resp = await fetch('/api/admin/users/' + userId, { method: 'DELETE' });
        const data = await resp.json();
        if (data.ok) { showToast(`"${username}" 已删除`, 'success'); loadUserList(adminPage); }
        else { showToast(data.error || '删除失败', 'error'); }
    } catch (e) { showToast('请求失败', 'error'); }
}

// 管理员页面自动加载
if (document.getElementById('userTableBody')) {
    loadUserList(1);
}
