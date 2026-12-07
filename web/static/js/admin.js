/* ================================================================
   admin.js — 管理后台 V2 (图表 + 完整CRUD)
   ================================================================ */
const $ = s => document.querySelector(s);
const $$ = s => document.querySelectorAll(s);

// ======================== 主题切换 ========================
(function initTheme() {
    var btn = document.getElementById('themeToggle');
    if (!btn) return;
    var saved = localStorage.getItem('theme');
    if (saved === 'light') {
        document.body.classList.add('light-mode');
        btn.innerHTML = '&#x1F31A;';
    }
    btn.addEventListener('click', function() {
        document.body.classList.toggle('light-mode');
        var isLight = document.body.classList.contains('light-mode');
        btn.innerHTML = isLight ? '&#x1F31A;' : '&#x1F31E;';
        localStorage.setItem('theme', isLight ? 'light' : 'dark');
    });
})();

async function api(path, opts = {}) {
    const r = await fetch(path, opts);
    const text = await r.text();
    let data;
    try { data = JSON.parse(text); } catch (e) {
        console.error('API response not JSON:', text.substring(0, 200));
        throw new Error('服务器返回了无效数据，请确认已登录且为管理员');
    }
    if (!r.ok) throw new Error(data.error || '请求失败');
    return data;
}

// ======================== 视频预览 (管理员专用) ========================
// 动态创建视频预览模态（不依赖 HTML 模板，避免浏览器缓存旧 HTML 导致找不到元素）
(function ensureAdminVideoModal() {
    if (document.getElementById('adminVideoModal')) return; // 已存在（模板中有）
    var overlay = document.createElement('div');
    overlay.className = 'modal-overlay';
    overlay.id = 'adminVideoModal';
    overlay.innerHTML =
        '<div class="modal-content" style="max-width:400px;">' +
        '<button class="modal-close" id="adminModalClose">&times;</button>' +
        '<video class="modal-video" id="adminModalVideo" controls autoplay style="width:100%;border-radius:8px;"></video>' +
        '<div id="adminModalActions" style="margin-top:12px;display:flex;gap:8px;justify-content:flex-end;"></div>' +
        '</div>';
    document.body.appendChild(overlay);
    console.log('Admin video modal created by JS (fallback)');
})();

function previewAdminVideo(url, actionsHtml) {
    actionsHtml = actionsHtml || '';
    var modal = document.getElementById('adminVideoModal');
    var video = document.getElementById('adminModalVideo');
    var actions = document.getElementById('adminModalActions');
    // 清除之前的错误
    video.onerror = null;
    video.style.display = '';
    video.src = url;
    video.controls = true;
    modal.classList.add('show');
    actions.innerHTML = actionsHtml;
    // 播放失败时显示提示
    video.onerror = function() {
        video.style.display = 'none';
        actions.innerHTML = '<span style="color:var(--color-error);font-size:0.85rem;">⚠ 视频文件不存在或格式不支持</span>' + actionsHtml;
    };
    video.play().catch(function() {
        video.onerror && video.onerror();
    });
}
function closeAdminVideo() {
    var modal = document.getElementById('adminVideoModal');
    var video = document.getElementById('adminModalVideo');
    var actions = document.getElementById('adminModalActions');
    if (modal) modal.classList.remove('show');
    if (video) { video.pause(); video.src = ''; }
    if (actions) actions.innerHTML = '';
}
function adminDelistVideo(filename) {
    previewAdminVideo('/api/video/' + encodeURIComponent(filename),
        '<span style="color:var(--text-secondary);font-size:0.85rem;flex:1;">确认将该视频从创作广场下架？</span>' +
        '<button class="btn btn-sm" onclick="window.closeAdminVideo()">取消</button>' +
        '<button class="btn btn-sm btn-danger" onclick="window.confirmAdminDelist(\'' + esc(filename) + '\')">确认下架</button>'
    );
}
async function confirmAdminDelist(filename) {
    try {
        var d = await api('/admin/api/square/' + encodeURIComponent(filename) + '/delist', { method: 'POST' });
        closeAdminVideo();
        alert(d.msg || '已下架');
        loadAdminSquare(squareAdminPage);
    } catch (e) { alert('操作失败: ' + e.message); }
}

// 绑定关闭事件 & 挂到 window
(function initAdminVideoModal() {
    var modal = document.getElementById('adminVideoModal');
    modal.addEventListener('click', function(e) {
        if (e.target === modal) closeAdminVideo();
    });
    document.getElementById('adminModalClose').addEventListener('click', closeAdminVideo);
    document.addEventListener('keydown', function(e) {
        if (e.key === 'Escape' && modal.classList.contains('show')) closeAdminVideo();
    });
    window.previewAdminVideo = previewAdminVideo;
    window.closeAdminVideo = closeAdminVideo;
    window.adminDelistVideo = adminDelistVideo;
    window.confirmAdminDelist = confirmAdminDelist;

    // ---- 动态创建"返回顶部"按钮 ----
    if (!document.getElementById('backToTop')) {
        var btn = document.createElement('button');
        btn.id = 'backToTop';
        btn.title = '返回顶部';
        btn.innerHTML = '▲';
        btn.style.cssText =
            'position:fixed;bottom:32px;right:32px;z-index:500;' +
            'width:40px;height:40px;border-radius:50%;' +
            'background:rgba(19,21,28,0.85);border:1px solid rgba(255,255,255,0.08);' +
            'color:var(--text-secondary);font-size:1.1rem;cursor:pointer;' +
            'opacity:0;visibility:hidden;transform:translateY(8px);' +
            'transition:all 0.25s cubic-bezier(0.4,0,0.2,1);' +
            'display:flex;align-items:center;justify-content:center;' +
            'backdrop-filter:blur(12px);-webkit-backdrop-filter:blur(12px);' +
            'box-shadow:0 4px 16px rgba(0,0,0,0.3);';
        btn.onclick = function() {
            var main = document.querySelector('.admin-main');
            if (main) main.scrollTo({top: 0, behavior: 'smooth'});
        };
        document.body.appendChild(btn);

        var main = document.querySelector('.admin-main');
        if (main) {
            main.addEventListener('scroll', function() {
                if (main.scrollTop > 300) {
                    btn.style.opacity = '1';
                    btn.style.visibility = 'visible';
                    btn.style.transform = 'translateY(0)';
                } else {
                    btn.style.opacity = '0';
                    btn.style.visibility = 'hidden';
                    btn.style.transform = 'translateY(8px)';
                }
            });
        }
    }
})();
// ======================== 标签页 ========================
document.querySelectorAll('#sidebar a[data-tab]').forEach(link => {
    link.addEventListener('click', () => {
        document.querySelectorAll('#sidebar a').forEach(l => l.classList.remove('active'));
        link.classList.add('active');
        document.querySelectorAll('.admin-section').forEach(s => s.classList.remove('active'));
        const sec = document.getElementById('sec-' + link.dataset.tab);
        if (sec) sec.classList.add('active');
        const loaders = {dashboard:loadDashboard, users:()=>loadUsers(1), tasks:()=>loadTasks(1), jobs:()=>loadJobMonitor(1), review:()=>loadReviews(1), square:()=>loadAdminSquare(1), violations:loadViolations, config:loadConfig, announce:loadAnnouncements, logs:loadLogs};
        if (loaders[link.dataset.tab]) loaders[link.dataset.tab]();
    });
});

// ======================== 数据看板 (含图表) ========================
async function loadDashboard() {
    try {
        const r = await api('/admin/api/dashboard');
        $('#dashStats').innerHTML = `
            <div class="stat-card"><div class="value">${r.total_users}</div><div class="label">总用户</div></div>
            <div class="stat-card"><div class="value">${r.today_users}</div><div class="label">今日新增</div></div>
            <div class="stat-card"><div class="value">${r.total_tasks}</div><div class="label">总任务数</div></div>
            <div class="stat-card"><div class="value">${r.today_tasks}</div><div class="label">今日生成</div></div>
            <div class="stat-card"><div class="value">${r.success_tasks}</div><div class="label">成功视频</div></div>
            <div class="stat-card"><div class="value">${r.pending_reviews}</div><div class="label">待审核</div></div>`;

        // 扇形图 (语种分布)
        const ln = {zh:'中文',en:'英文',ja:'日文',ko:'韩文',fr:'法文',es:'西班牙文'};
        const colors = ['#c8960c','#27ae60','#2980b9','#8e44ad','#c0392b','#e67e22'];
        const entries = Object.entries(r.lang_dist).filter(([,v])=>v>0);
        const total = entries.reduce((s,[,v])=>s+v, 0) || 1;

        let pieHTML = '<div style="display:flex;align-items:center;gap:24px;flex-wrap:wrap;">';
        // SVG pie
        pieHTML += '<svg width="160" height="160" viewBox="0 0 160 160">';
        let angle = 0;
        entries.forEach(([,v], i) => {
            const slice = (v / total) * 360;
            const endAngle = angle + slice;
            const x1 = 80 + 70 * Math.cos((angle - 90) * Math.PI / 180);
            const y1 = 80 + 70 * Math.sin((angle - 90) * Math.PI / 180);
            const x2 = 80 + 70 * Math.cos((endAngle - 90) * Math.PI / 180);
            const y2 = 80 + 70 * Math.sin((endAngle - 90) * Math.PI / 180);
            const large = slice > 180 ? 1 : 0;
            pieHTML += `<path d="M80,80 L${x1},${y1} A70,70 0 ${large},1 ${x2},${y2} Z" fill="${colors[i]}" stroke="#1a1a2e" stroke-width="1"/>`;
            angle = endAngle;
        });
        pieHTML += '<circle cx="80" cy="80" r="35" fill="var(--bg-primary)"/></svg>';

        // Legend
        pieHTML += '<div>';
        entries.forEach(([k, v], i) => {
            pieHTML += `<div style="margin:4px 0;display:flex;align-items:center;gap:6px;"><span style="width:12px;height:12px;background:${colors[i]};border-radius:2px;display:inline-block;"></span><span style="font-size:0.8rem;">${ln[k]||k}: ${v} (${(v/total*100).toFixed(1)}%)</span></div>`;
        });
        pieHTML += '</div></div>';

        // 横向条形图
        const maxL = Math.max(1, ...entries.map(([,v])=>v));
        pieHTML += '<div style="margin-top:16px;">';
        entries.forEach(([k, v], i) => {
            pieHTML += `<div style="margin:4px 0;display:flex;align-items:center;gap:8px;"><span style="width:60px;font-size:0.8rem;">${ln[k]||k}</span><div style="flex:1;height:22px;background:var(--bg-tertiary);border-radius:4px;overflow:hidden;"><div style="height:100%;width:${(v/maxL*100)}%;background:${colors[i]};border-radius:4px;transition:width 0.5s;"></div></div><span style="font-size:0.8rem;min-width:30px;">${v}</span></div>`;
        });
        pieHTML += '</div>';

        document.getElementById('dashLangChart').innerHTML = pieHTML;
    } catch(e) { console.error('Dashboard error:', e); }
}

// ======================== 用户管理 ========================
let userPage = 1;

async function loadUsers(page) {
    userPage = page || userPage;
    const params = new URLSearchParams({ page: userPage, per_page: 15 });
    const searchVal = ($('#userSearch')?.value || '').trim();
    if (searchVal) params.set('search', searchVal);
    const roleVal = $('#userRoleFilter')?.value || '';
    if (roleVal) params.set('role', roleVal);
    const statusVal = $('#userStatusFilter')?.value || '';
    if (statusVal) params.set('status', statusVal);

    try {
        const d = await api('/admin/api/users?' + params);
        const tbody = document.querySelector('#userTable tbody');
        if (!d.items || !d.items.length) {
            tbody.innerHTML = '<tr><td colspan="8" style="text-align:center;padding:20px;color:var(--text-muted);">暂无数据</td></tr>';
        } else {
            tbody.innerHTML = d.items.map(u => `<tr>
                <td>${u.id}</td><td>${esc(u.username)}</td><td>${u.phone||'-'}</td>
                <td><span class="badge ${u.is_admin?'badge-info':'badge-ok'}">${u.is_admin?'管理员':'用户'}</span></td>
                <td><span class="badge ${u.is_banned?'badge-err':'badge-ok'}">${u.is_banned?'封禁':'正常'}</span></td>
                <td>${fmtGenCount(u.generations_used, u.max_generations)}</td>
                <td>${u.created_at}</td>
                <td>${u.is_admin?'—':`
                    <button class="btn btn-sm" onclick="editUser(${u.id},'${esc(u.username)}','${u.phone||''}',${u.is_admin?'true':'false'},${Number.isFinite(u.max_generations) ? u.max_generations : -1},${Number.isFinite(u.generations_used) ? u.generations_used : 0})">编辑</button>
                    <button class="btn btn-sm ${u.is_banned?'btn-success':'btn-danger'}" onclick="toggleBan(${u.id},${!u.is_banned})">${u.is_banned?'解禁':'封禁'}</button>
                    ${!u.is_banned ? `<button class="btn btn-sm btn-danger" onclick="deleteUser(${u.id},'${esc(u.username)}')">删除</button>` : ''}
                `}</td>
            </tr>`).join('');
        }
        renderPagination('userPagination', d.total, d.per_page, userPage, 'loadUsers');
    } catch(e) { console.error('Load users error:', e); alert('加载用户失败: ' + e.message); }
}

function openUserModal() {
    const el = id => document.getElementById(id);
    el('umUserId').value = ''; el('umUsername').value = ''; el('umPassword').value = '';
    el('umPhone').value = ''; el('umRole').value = '0'; el('umMaxGen').value = '-1';
    el('umUsedGen').value = '0'; el('userModalTitle').textContent = '新增用户';
    el('userModal').style.display = 'flex';
    el('userModal').classList.add('show');
}
function closeUserModal() {
    document.getElementById('userModal').style.display = 'none';
    document.getElementById('userModal').classList.remove('show');
}
function editUser(id, name, phone, admin, maxGen, used) {
    const el = id => document.getElementById(id);
    el('umUserId').value = id; el('umUsername').value = name; el('umPassword').value = '';
    el('umPhone').value = phone; el('umRole').value = admin ? '1' : '0';
    el('umMaxGen').value = maxGen; el('umUsedGen').value = used;
    el('userModalTitle').textContent = '编辑: ' + name;
    el('userModal').style.display = 'flex';
    el('userModal').classList.add('show');
}

async function saveUser() {
    const el = id => document.getElementById(id);
    const uid = el('umUserId').value;
    const username = el('umUsername').value.trim();
    const password = el('umPassword').value;
    const phone = el('umPhone').value.trim();
    const isAdmin = el('umRole').value === '1';
    const maxGen = parseInt(el('umMaxGen').value) || -1;
    const usedGen = parseInt(el('umUsedGen').value) || 0;

    console.log('saveUser called, uid:', uid, 'username:', username);

    // ---- 通用校验 ----
    if (phone && !/^\d{11}$/.test(phone)) {
        alert('手机号必须为11位数字');
        return;
    }

    try {
        if (uid) {
            // ---- 编辑用户 ----
            if (password && password.length < 6) {
                alert('密码至少6位');
                return;
            }
            const body = { phone, is_admin: isAdmin, max_generations: maxGen, generations_used: usedGen };
            if (password) body.password = password;
            const d = await api('/admin/api/users/' + uid, { method: 'PUT', headers: {'Content-Type':'application/json'}, body: JSON.stringify(body) });
            alert(d.msg || '已更新');
        } else {
            // ---- 新增用户 ----
            if (!username) { alert('请输入用户名'); return; }
            if (!password || password.length < 6) { alert('密码至少6位'); return; }
            const body = { username, password: password, phone, is_admin: isAdmin, max_generations: maxGen };
            console.log('Creating user:', body);
            const d = await api('/admin/api/users', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(body) });
            alert(d.msg || '已创建');
        }
        el('userModal').style.display = 'none';
        el('userModal').classList.remove('show');
        loadUsers(userPage);
    } catch(e) { console.error('Save error:', e); alert('保存失败: ' + e.message); }
}

async function toggleBan(uid, ban) {
    if (!confirm((ban ? '封禁' : '解禁') + '该用户？')) return;
    let reason = '';
    if (ban) { reason = prompt('封禁原因（可选）:') || ''; }
    try {
        const d = await api('/admin/api/users/' + uid + '/ban', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({ banned: ban, reason: reason })
        });
        alert(d.msg || (ban ? '已封禁' : '已解禁'));
        loadUsers(userPage);
    } catch(e) { alert('操作失败: ' + e.message); }
}

async function deleteUser(uid, name) {
    if (!confirm('确定删除用户 "' + name + '"？此操作不可撤销。')) return;
    try {
        const d = await api('/admin/api/users/' + uid, { method: 'DELETE' });
        alert(d.msg || '已删除');
        loadUsers(userPage);
    } catch(e) { alert('删除失败: ' + e.message); }
}

function exportUsers() { window.open('/admin/api/users/export'); }

async function batchImportUsers(e) {
    const file = e.target.files[0]; if (!file) return;
    const fd = new FormData(); fd.append('file', file);
    try {
        const d = await api('/admin/api/users/batch', { method: 'POST', body: fd });
        alert(d.msg + (d.errors?.length ? '\n失败: ' + d.errors.slice(0,5).join(', ') : ''));
        loadUsers(1);
    } catch(e) { alert('导入失败: ' + e.message); }
    e.target.value = '';
}

// ======================== 任务管理 ========================
let taskPage = 1;
async function loadTasks(page) {
    taskPage = page || taskPage;
    const p = new URLSearchParams({ page: taskPage, search: ($('#taskSearch')?.value||'').trim(), status: $('#taskStatusFilter')?.value||'' });
    try {
        const d = await api('/admin/api/tasks?' + p);
        document.querySelector('#taskTable tbody').innerHTML = (d.items||[]).length ? d.items.map(t => `<tr>
            <td>${t.id}</td><td>${esc(t.username)}</td><td>${esc(t.theme)}</td><td>${t.languages}</td>
            <td><span class="badge badge-${t.status==='success'?'ok':t.status==='failed'?'err':'warn'}">${t.status}</span></td>
            <td>${t.duration}s</td><td>${(t.file_size||0).toFixed(1)}MB</td><td>${t.created_at}</td>
            <td><button class="btn btn-sm btn-danger" onclick="deleteTask(${t.id})">删除</button></td>
        </tr>`).join('') : '<tr><td colspan="9" style="text-align:center;padding:20px;color:var(--text-muted);">暂无数据</td></tr>';
        renderPagination('taskPagination', d.total, d.per_page, taskPage, 'loadTasks');
    } catch(e) { console.error(e); }
}
async function deleteTask(tid) { if(!confirm('删除此任务?'))return; await api('/admin/api/tasks/'+tid,{method:'DELETE'}); loadTasks(taskPage); }

// ======================== 镜头任务监控 ========================
async function loadJobMonitor(page) {
    const status = $('#jobStatusFilter')?.value || '';
    const limit = 50;
    const offset = Math.max(0, ((page || 1) - 1) * limit);
    const p = new URLSearchParams({ limit, offset });
    if (status) p.set('status', status);
    try {
        const [d, costs, providers] = await Promise.all([
            api('/api/admin/jobs?' + p),
            api('/api/admin/costs?days=7'),
            api('/api/admin/providers')
        ]);
        const badge = s => s === 'succeeded' ? 'badge-ok'
            : s === 'partially_succeeded' ? 'badge-warn'
            : s === 'running' ? 'badge-warn'
            : s === 'failed' ? 'badge-err' : '';
        document.querySelector('#jobMonitorTable tbody').innerHTML = (d.items || []).length
            ? d.items.map(j => `<tr>
                <td title="${esc(j.job_id)}"><code>${esc((j.job_id || '').slice(-6))}</code></td>
                <td>${esc(j.username || j.user_id || '')}</td>
                <td>${esc(j.keyword)}</td>
                <td><span class="badge ${badge(j.status)}">${esc(j.status)}</span></td>
                <td>${esc(j.stage)} ${Math.round(j.progress || 0)}%</td>
                <td>${j.shot_ok}/${j.shot_total}${j.shot_failed ? ` <span style="color:#e06050">✗${j.shot_failed}</span>` : ''}</td>
                <td>${j.degraded ? `<span class="badge badge-warn" title="${esc((j.degradation_reasons||[]).join('; '))}">degraded</span>` : '—'}</td>
                <td>${j.qc_passed === null ? '—' : (j.qc_passed ? '<span class="badge badge-ok">pass</span>' : '<span class="badge badge-err">fail</span>')}</td>
                <td>$${(j.cost_usd || 0).toFixed(3)}</td>
                <td>${esc((j.created_at || '').slice(0, 19).replace('T', ' '))}</td>
            </tr>`).join('')
            : '<tr><td colspan="10" style="text-align:center;padding:20px;color:var(--text-muted);">暂无镜头任务</td></tr>';

        const prov = (providers.items || []).map(x =>
            `<div class="admin-card"><h4>${esc(x.name)} ${x.healthy ? '🟢' : '🔴'}</h4>
             <div style="font-size:0.75rem;color:var(--text-muted)">${esc(x.detail || '')}</div></div>`
        ).join('');
        $('#jobCostStats').innerHTML = `
            <div class="stat-card"><div class="value">$${costs.spent_usd.toFixed(3)}</div><div class="label">累计成本</div></div>
            <div class="stat-card"><div class="value">$${costs.reserved_usd.toFixed(3)}</div><div class="label">预算预留</div></div>
            ${prov}`;
    } catch (e) {
        console.error(e);
        document.querySelector('#jobMonitorTable tbody').innerHTML =
            `<tr><td colspan="10" style="text-align:center;padding:20px;color:#e06050;">加载失败: ${esc(e.message)}</td></tr>`;
    }
}

// ======================== 审核管理 ========================
let reviewPage = 1;
async function loadReviews(page) {
    reviewPage = page || reviewPage;
    const p = new URLSearchParams({ page: reviewPage, status: $('#reviewStatusFilter')?.value||'', search: ($('#reviewSearch')?.value||'').trim() });
    try {
        const d = await api('/admin/api/reviews?' + p);
        document.querySelector('#reviewTable tbody').innerHTML = (d.items||[]).length ? d.items.map(rv => {
            // 处理多文件列表：video_file 可能是 "file1.mp4, file2.mp4, ..."
            const vfList = (rv.video_file || '').split(/,\s*/).filter(Boolean);
            let previewHTML = '';
            if (vfList.length === 1) {
                previewHTML = `<button class="btn btn-sm" onclick="window.previewAdminVideo('/api/video/'+encodeURIComponent('${esc(vfList[0])}'))" title="预览视频">▶ 预览</button>`;
            } else if (vfList.length > 1) {
                const langMap = {zh:'中文',en:'英文',ja:'日文',ko:'韩文',fr:'法文',es:'西班牙文'};
                const opts = vfList.map(f => {
                    const m = f.match(/_(\w{2})\.mp4$/);
                    return `<option value="${esc(f)}">${langMap[m?.[1]] || f}</option>`;
                }).join('');
                previewHTML = `<button class="btn btn-sm" onclick="window.previewAdminVideo('/api/video/'+encodeURIComponent('${esc(vfList[0])}'))" title="预览视频">▶ 预览</button>
                    <select class="btn btn-sm" onchange="if(this.value)window.previewAdminVideo('/api/video/'+encodeURIComponent(this.value))" style="padding:3px 6px;font-size:0.72rem;max-width:90px;" title="切换语种">
                        <option value="">🌐</option>${opts}
                    </select>`;
            }
            return `<tr>
                <td>${rv.id}</td><td>${esc(rv.username)}</td><td>${esc(rv.theme)}</td><td>${rv.review_type}</td>
                <td><span class="badge badge-${rv.status==='approved'?'ok':rv.status==='rejected'?'err':'warn'}">${rv.status}</span></td>
                <td>${rv.reason||'-'}</td><td>${rv.created_at}</td>
                <td>
                    ${previewHTML}
                    ${rv.status==='pending'?`
                    <button class="btn btn-sm btn-success" onclick="reviewAction(${rv.id},'approved')">通过</button>
                    <button class="btn btn-sm btn-danger" onclick="reviewReject(${rv.id})">驳回</button>`:'—'}
                </td>
            </tr>`;
        }).join('') : '<tr><td colspan="8" style="text-align:center;padding:20px;color:var(--text-muted);">暂无数据</td></tr>';
        renderPagination('reviewPagination', d.total, d.per_page, reviewPage, 'loadReviews');
    } catch(e) { console.error(e); }
}
async function reviewAction(rid, status) {
    try {
        await api('/admin/api/reviews/' + rid, { method: 'PUT', headers: {'Content-Type':'application/json'}, body: JSON.stringify({status}) });
        loadReviews(reviewPage);
    } catch(e) { alert('操作失败: ' + e.message); }
}
async function reviewReject(rid) {
    const reason = prompt('驳回原因:'); if (!reason) return;
    try {
        await api('/admin/api/reviews/' + rid, { method: 'PUT', headers: {'Content-Type':'application/json'}, body: JSON.stringify({status: 'rejected', reason}) });
        loadReviews(reviewPage);
    } catch(e) { alert('操作失败: ' + e.message); }
}

// ======================== 创作广场管理 ========================
let squareAdminPage = 1;
async function loadAdminSquare(page) {
    squareAdminPage = page || squareAdminPage;
    const p = new URLSearchParams({
        page: squareAdminPage,
        per_page: 15,
        search: ($('#squareAdminSearch')?.value || '').trim(),
        status: $('#squareAdminStatus')?.value || ''
    });
    try {
        const d = await api('/admin/api/square?' + p);
        const statusMap = {
            'private':  { label: '私密', cls: 'badge-info' },
            'pending':  { label: '审核中', cls: 'badge-warn' },
            'public':   { label: '已公开', cls: 'badge-ok' },
            'rejected': { label: '未通过', cls: 'badge-err' },
        };
        const langNames = { zh:'中文', en:'英文', ja:'日文', ko:'韩文', fr:'法文', es:'西班牙文' };
        document.querySelector('#squareAdminTable tbody').innerHTML = (d.items || []).length ? d.items.map(v => {
            const st = statusMap[v.status] || { label: v.status, cls: '' };
            const langMatch = (v.filename||'').match(/_(\w{2})\.mp4$/);
            const langCode = langMatch ? langMatch[1] : '??';
            const langName = langNames[langCode] || langCode;
            return `<tr>
                <td>${v.id}</td>
                <td>${esc(v.username)}</td>
                <td>${esc(v.theme)}</td>
                <td style="font-size:0.72rem;max-width:180px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${esc(v.filename)}">${esc(v.filename)}</td>
                <td>${langName}</td>
                <td><span class="badge ${st.cls}">${st.label}</span></td>
                <td>${(v.size_mb||0).toFixed(1)}MB</td>
                <td>${(v.created_at||'').slice(0,10)}</td>
                <td>
                    <button class="btn btn-sm" onclick="window.previewAdminVideo('/api/video/'+encodeURIComponent('${esc(v.filename)}'))" title="预览视频">▶ 预览</button>
                    ${v.status === 'public' ? `<button class="btn btn-sm btn-danger" onclick="window.adminDelistVideo('${esc(v.filename)}')">下架</button>` : '—'}
                </td>
            </tr>`;
        }).join('') : '<tr><td colspan="9" style="text-align:center;padding:20px;color:var(--text-muted);">暂无视频</td></tr>';
        renderPagination('squareAdminPagination', d.total, d.per_page, squareAdminPage, 'loadAdminSquare');
    } catch (e) { console.error(e); }
}

// ======================== 违规管理 ========================
async function loadViolations() {
    try {
        const d = await api('/admin/api/violations');
        document.querySelector('#violationTable tbody').innerHTML = (d.items||[]).length ? d.items.map(v => `<tr><td>${v.id}</td><td>${esc(v.username)}</td><td>${esc(v.reason)}</td><td>${v.action}</td><td>${v.created_at}</td></tr>`).join('') : '<tr><td colspan="5" style="text-align:center;padding:20px;color:var(--text-muted);">暂无数据</td></tr>';
    } catch(e) { console.error(e); }
    loadSensitiveWords();
}
async function loadSensitiveWords() {
    try {
        const words = await api('/admin/api/sensitive-words');
        $('#sensitiveWordsList').innerHTML = words.length ? words.map(w => `<span class="badge badge-warn" style="cursor:pointer" onclick="delSW(${w.id})" title="点击删除">${esc(w.word)} ✕</span>`).join('') : '<span style="color:var(--text-muted);font-size:0.8rem;">暂无敏感词</span>';
    } catch(e) { console.error(e); }
}
async function addSensitiveWord() {
    const w = $('#swInput').value.trim(); if(!w) return;
    try { await api('/admin/api/sensitive-words', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({word:w}) }); $('#swInput').value=''; loadSensitiveWords(); }
    catch(e) { alert('添加失败: ' + e.message); }
}
async function delSW(id) { await api('/admin/api/sensitive-words/'+id, {method:'DELETE'}); loadSensitiveWords(); }

// ======================== 系统配置 ========================
async function loadConfig() {
    try {
        const cfg = await api('/admin/api/config');
        $('#configForm').innerHTML = Object.entries(cfg).map(([k,v]) => `<div class="form-row"><label style="font-size:0.75rem;">${k}</label><input id="cfg_${k}" value="${esc(String(v))}" style="flex:1;"></div>`).join('');
    } catch(e) { console.error(e); }
}
async function saveConfig() {
    const data = {}; document.querySelectorAll('#configForm input').forEach(inp => { data[inp.id.replace('cfg_','')] = inp.value; });
    try { const d = await api('/admin/api/config', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(data) }); alert(d.msg || '已保存'); }
    catch(e) { alert('保存失败: ' + e.message); }
}

// ======================== 公告管理 ========================
async function loadAnnouncements() {
    try {
        const list = await api('/admin/api/announcements');
        $('#announcementList').innerHTML = list.length ? list.map(a => `<div class="admin-card"><strong>${esc(a.title)}</strong> <span class="badge badge-${a.is_active?'ok':'err'}">${a.is_active?'生效':'停用'}</span><p style="font-size:0.85rem;color:var(--text-secondary);">${esc(a.content)}</p><small>${a.created_at}</small> ${a.is_active?`<button class="btn btn-sm" onclick="deactivateAnn(${a.id})">停用</button>`:''}</div>`).join('') : '<div class="admin-card" style="text-align:center;color:var(--text-muted);">暂无公告</div>';
    } catch(e) { console.error(e); }
}
async function createAnnouncement() {
    const title = $('#annTitle').value.trim(), content = $('#annContent').value.trim(), target = $('#annTarget').value;
    if(!title||!content) return alert('请填写标题和内容');
    try { await api('/admin/api/announcements', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({title,content,target}) }); $('#annTitle').value=''; $('#annContent').value=''; loadAnnouncements(); }
    catch(e) { alert('发布失败: ' + e.message); }
}
async function deactivateAnn(aid) { await api('/admin/api/announcements/'+aid+'/deactivate', {method:'POST'}); loadAnnouncements(); }

// ======================== 操作日志 ========================
async function loadLogs() {
    try {
        const d = await api('/admin/api/logs');
        document.querySelector('#logTable tbody').innerHTML = (d.items||[]).length ? d.items.map(l => `<tr><td>${l.id}</td><td>${esc(l.username)}</td><td>${esc(l.action)}</td><td>${esc(l.detail)}</td><td>${l.created_at}</td></tr>`).join('') : '<tr><td colspan="5" style="text-align:center;padding:20px;color:var(--text-muted);">暂无日志</td></tr>';
    } catch(e) { console.error(e); }
}

// ======================== 工具 ========================
function esc(s) { if(!s) return ''; const d=document.createElement('div'); d.textContent=String(s); return d.innerHTML; }
function fmtGenCount(used, max) {
    const u = (typeof used === 'number' && used >= 0) ? used : 0;
    if (typeof max !== 'number' || max < 0) {
        return u + ' / <span style="color:#27ae60;">无限</span>';
    }
    const pct = max > 0 ? Math.round(u / max * 100) : 0;
    const color = pct >= 80 ? '#c0392b' : pct >= 50 ? '#f39c12' : '#27ae60';
    return u + ' / ' + max + ' <span style="color:' + color + ';font-size:0.7rem;">(' + pct + '%)</span>';
}
function renderPagination(id, total, pp, page, fnName) {
    const totalPages = Math.ceil(total/pp)||1;
    const fn = fnName === 'loadUsers' ? loadUsers : fnName === 'loadTasks' ? loadTasks : fnName === 'loadReviews' ? loadReviews : fnName === 'loadAdminSquare' ? loadAdminSquare : (()=>{});
    document.getElementById(id).innerHTML = `
        <button ${page<=1?'disabled':''} onclick="${fnName}(${page-1})">上一页</button>
        <span>${page}/${totalPages} (${total}条)</span>
        <button ${page>=totalPages?'disabled':''} onclick="${fnName}(${page+1})">下一页</button>`;
}

// 初始加载
loadDashboard();
