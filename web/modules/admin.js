// 社工管理界面 · 拆分模块 admin.js（原生 ES Module）
import { closeModal, ensureProjects, openModal, pageHead, setTitle } from './shell.js';
import { dropdownMenu, segmentedTabs } from './ui.js';
import { renderAiOpsBoardHtml } from './workbench-ext.js';

function adminTabs(active) {
  return segmentedTabs([
    { key: 'projects', label: '项目管理', href: '#/admin/projects' },
    { key: 'users', label: '用户与权限', href: '#/admin/users' },
    { key: 'audit', label: 'AI 看板与审计', href: '#/admin/audit' },
  ], active, 'ws-tabs admin-tabs');
}
/* ============================================================
 * 8. 管理：用户 / 审计
 * ============================================================ */
/* 项目权限下拉：每个项目一个「无 / 只读 / 读写」。
 * 选项来自 /api/projects（不写死项目名），value 用目录名，后端会归一。 */
function projectPermSelects(projects, selected, attr) {
  const cur = selected || {};
  const rows = (projects || []).map(p => {
    const name = p.name;
    const label = projectShort(p) || name;
    const access = cur[name] || cur[label] || '';
    return `<label class="muted" style="display:inline-flex;align-items:center;gap:6px;margin:4px 14px 4px 0">
      <span>${esc(label)}</span>
      <select ${attr}="${esc(name)}" style="width:auto">
        <option value=""${access === '' ? ' selected' : ''}>无</option>
        <option value="readonly"${access === 'readonly' ? ' selected' : ''}>只读</option>
        <option value="write"${access === 'write' ? ' selected' : ''}>读写</option>
      </select>
    </label>`;
  }).join('');
  return rows || '<span class="muted">暂无项目</span>';
}

/* 从一组 data-* 下拉收集 {项目名: readonly|write}，选择「无」的不提交 */
function readProjectPerms(dsKey) {
  const out = {};
  els(`[data-${dsKey}]`).forEach(sel => {
    if (sel.value) out[sel.dataset[dsKey]] = sel.value;
  });
  return out;
}

export async function pageUsers(params) {
  setTitle('用户管理');
  if (!isAdmin()) { $('view').innerHTML = empty('需要 admin 权限'); return; }
  // 从「新建项目」向导跳过来时带 ?grant=<项目>：置顶该项目并默认给「读写」，
  // 让「建完项目 → 立刻授权」是两步点击，而不是让管理员在新下拉里自己找。
  const grantProject = (params && params.get && params.get('grant')) || '';
  $('view').innerHTML = loading();
  const [d, projects, kd] = await Promise.all([
    api('/admin/users'), ensureProjects(true),
    // Key 列表失败不拖垮整个用户管理页
    api('/sw/keys').catch(() => ({ items: [] })),
  ]);
  const users = d.items || [];
  usersCache = users;

  // 每个用户取最新一把有效 Key；keys 已按 id DESC，第一条即最新
  const keys = (kd && kd.items) || [];
  keysCache = {};
  const latestKey = {};
  for (const k of keys) {
    if (k.active && !latestKey[k.user_id]) latestKey[k.user_id] = k;
  }

  const rows = users.map(u => {
    const moreOps = `
      <div class="dd-group">
        <button class="dd-item" type="button" data-act="user-creds" data-uid="${u.id}" data-name="${esc(u.username)}">参数与凭据</button>
        <button class="dd-item" type="button" data-act="user-pass" data-uid="${u.id}" data-name="${esc(u.username)}">重置密码</button>
        <button class="dd-item" type="button" data-act="user-kick" data-uid="${u.id}" data-name="${esc(u.username)}">踢下线</button>
        <button class="dd-item" type="button" data-act="user-toggle" data-uid="${u.id}" data-enabled="${u.enabled ? '1' : '0'}">${u.enabled ? '禁用账号' : '启用账号'}</button>
        ${u.id === me.id ? '' : `<button class="dd-item danger" type="button" data-act="user-del" data-uid="${u.id}" data-name="${esc(u.username)}">删除账号</button>`}
      </div>`;
    return `<tr>
      <td>
        <div class="cell-primary">${esc(u.real_name || u.username)}</div>
        <div class="cell-sub mono">${esc(u.username)}</div>
      </td>
      <td><span class="badge ${u.role === 'admin' ? 'info' : u.role === 'editor' ? 'ok' : 'muted'}">${esc(u.role)}</span></td>
      <td>${u.enabled ? '<span class="badge ok">启用</span>' : '<span class="badge err">禁用</span>'}</td>
      <td class="nowrap">${u.feishu_bound ? '<span class="badge ok" title="可使用飞书卡片一键免登">已绑</span>' : '<span class="badge muted">未绑</span>'}</td>
      <td class="muted" title="${esc(permText(u.projects))}" style="max-width:220px;overflow:hidden;text-overflow:ellipsis">${esc(permText(u.projects))}</td>
      <td class="nowrap">${keyCell(u, latestKey[u.id])}</td>
      <td class="nowrap">
        <div class="row-actions">
          ${u.role === 'admin' ? '' : `<button class="btn sm" data-act="user-perms" data-uid="${u.id}">项目权限</button>`}
          <button class="btn sm" data-act="user-edit" data-uid="${u.id}">编辑</button>
          ${dropdownMenu('更多', moreOps, { btnCls: 'btn ghost sm' })}
        </div>
      </td>
    </tr>`;
  }).join('');

  // 每个项目被多少非 admin 账号授权（含 0）——新建项目在这里能立刻看出「还没人有权」
  const grantedCount = {};
  for (const p of (projects || [])) grantedCount[p.name] = 0;
  for (const u of users) {
    if (u.role === 'admin') continue;
    for (const key of Object.keys(u.projects || {})) {
      if (key in grantedCount) grantedCount[key] += 1;
    }
  }
  const permSummary = (projects || []).map(p => {
    const n = grantedCount[p.name] || 0;
    return `<span class="chip"${n ? '' : ' style="border-color:#f0c0c0;color:#a33"'}>${esc(projectShort(p))} · ${n ? n + ' 人可访问' : '无人有权'}</span>`;
  }).join('');

  $('view').innerHTML = `
    ${pageHead('系统管理', '项目管理、账号权限与 AI 审计看板')}
    ${adminTabs('users')}
    ${grantProject ? `<div class="notice green" style="margin-bottom:12px">
      <b>新项目「${esc(grantProject)}」还没有分配权限。</b>
      编辑用户 → 在项目权限里选「只读 / 读写」→ 保存即可生效
      （保存后该用户 GET /api/me 的 projects 立即出现该项目）。
    </div>` : ''}
    <div class="card">
      <div class="card-head"><h3>项目权限总览</h3><span class="muted">非 admin 账号授权人数</span></div>
      <div class="row" style="flex-wrap:wrap;gap:8px">${permSummary || '<span class="muted">暂无项目</span>'}</div>
      <div class="hint" style="margin-top:8px">admin 按角色恒有全部项目权限，不占 user_projects 记录。点下面的「项目权限」可直接批准某用户。</div>
    </div>
    <div class="muted" style="margin:-4px 0 12px">API Key 明文加密存储；点「显示 / 复制」时按需解密，每次查看记审计。加密改造前签发的老 Key 无明文，需重新签发。</div>
    <div class="card">
      <div class="card-head"><h3>新建用户</h3></div>
      <div class="row">
        <input id="nuName" placeholder="用户名" style="width:140px">
        <input id="nuReal" placeholder="真实姓名" style="width:140px">
        <input id="nuPass" type="password" placeholder="密码" style="width:150px">
        <select id="nuRole">
          <option value="viewer">viewer（只读）</option>
          <option value="editor">editor（读写）</option>
          <option value="admin">admin（全部）</option>
        </select>
        <button class="btn primary" data-act="user-create">建号</button>
      </div>
      <div class="row" style="margin-top:10px;flex-wrap:wrap">
        <span class="muted">项目权限：</span>${projectPermSelects(projects, grantProject ? { [grantProject]: 'write' } : {}, 'data-newproj')}
      </div>
      <div id="nuMsg" style="margin-top:8px"></div>
    </div>
    <div class="card pad0">
      <div class="card-head" style="padding:16px 16px 0"><h3>用户列表</h3><span class="muted">${users.length} 个</span></div>
      <div class="table-wrap"><table>
        <thead><tr><th>用户</th><th>角色</th><th>状态</th><th>飞书</th><th>项目权限</th><th>API Key</th><th>操作</th></tr></thead>
        <tbody>${rows || `<tr><td colspan="7">${empty('暂无用户')}</td></tr>`}</tbody>
      </table></div>
    </div>`;
}

function keyCell(u, k) {
  if (!k) {
    return `<button class="btn sm" data-act="user-key-issue" data-uid="${u.id}">签发</button>`;
  }
  return `<span class="mono key-secret" id="keysec-${k.id}" title="点「显示」解密">${esc(k.prefix)}…</span>
    <button class="btn sm" data-act="key-show" data-keyid="${k.id}" data-uid="${u.id}">显示</button>
    <button class="btn sm" data-act="key-copy" data-keyid="${k.id}" data-uid="${u.id}">复制</button>
    <button class="btn sm danger" data-act="key-revoke" data-keyid="${k.id}">吊销</button>`;
}

/* 单把 Key 按需解密：明文只留在当前页面内存，列表接口不返回明文 */
export async function revealKey(keyid) {
  if (keysCache[keyid]) return keysCache[keyid];
  const r = await api('/sw/keys/' + enc(keyid) + '/reveal', { method: 'POST' });
  keysCache[keyid] = r.key;
  return r.key;
}

/* 无明文可解（加密改造前签发，或密钥文件已更换）：原地换成重签按钮 */
export function keyLegacy(keyid, uid, msg) {
  const span = $('keysec-' + keyid);
  const td = span && span.closest('td');
  if (!td) return;
  td.innerHTML = `<span class="muted">（${esc(msg || '该 Key 无明文可查看，请重新签发')}）</span>
    <button class="btn sm" data-act="user-key-issue" data-uid="${uid}">重新签发</button>`;
}

export async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
  } catch (e) {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    document.execCommand('copy');
    ta.remove();
  }
  toast('已复制到剪贴板', 'ok');
}

export async function issueUserKey(uid) {
  const u = (usersCache || []).find(x => String(x.id) === String(uid));
  if (!u) return;
  const name = 'web-' + new Date().toISOString().slice(0, 10);
  const r = await api('/sw/keys', { method: 'POST', body: { user: u.username, name } });
  await pageUsers();
  // 签发后直接把新 Key 明文展开，省一次点「显示」
  keysCache[r.id] = r.key;
  const span = $('keysec-' + r.id);
  const btn = el(`[data-act="key-show"][data-keyid="${r.id}"]`);
  if (span) span.textContent = r.key;
  if (btn) { btn.dataset.shown = '1'; btn.textContent = '隐藏'; }
  toast('已签发，可点「复制」发送', 'ok');
}

export async function createUser() {
  try {
    await api('/admin/users', {
      method: 'POST',
      body: {
        username: el('#nuName').value.trim(),
        real_name: el('#nuReal').value.trim(),
        password: el('#nuPass').value,
        role: el('#nuRole').value,
        projects: readProjectPerms('newproj'),
      },
    });
    el('#nuMsg').innerHTML = '<span class="ok">已创建</span>';
    toast('用户已创建', 'ok');
    await pageUsers();
  } catch (e) {
    el('#nuMsg').innerHTML = `<span class="err">失败：${esc(e.message)}</span>`;
    toast('创建失败：' + e.message, 'err');
  }
}

/* 单用户项目权限弹窗：从用户列表的「项目权限」按钮进来。
 * 与「编辑用户」分开，是因为授权是日常最高频的运维动作，
 * 不该混在改密码/改角色/禁用之类的危险操作旁边。 */
export async function openUserPerms(uid) {
  const u = (usersCache || []).find(x => String(x.id) === String(uid));
  if (!u) return;
  const projects = await ensureProjects(true);
  if (u.role === 'admin') {
    toast('admin 按角色恒有全部项目权限，无需单独授权', 'warn');
    return;
  }
  openModal(`项目权限 · ${u.real_name || u.username}`, `
    <div class="notice blue">每个项目选「无 / 只读 / 读写」。保存后立即生效：
      该账号 GET /api/me 的 projects 里会马上出现授权项目。</div>
    <div style="display:flex;flex-wrap:wrap;margin-top:12px">${projectPermSelects(projects, u.projects, 'data-permsproj')}</div>
  `, `<button class="btn" data-close-modal>取消</button>
      <button class="btn primary" data-act="user-perms-save" data-uid="${u.id}">保存权限</button>`, true);
}

export async function saveUserPerms(uid) {
  await api('/admin/users/' + uid, {
    method: 'PATCH',
    body: { projects: readProjectPerms('permsproj') },
  });
  closeModal();
  toast('项目权限已更新', 'ok');
  await pageUsers();
}

export async function openUserEdit(uid) {
  const u = (usersCache || []).find(x => String(x.id) === String(uid));
  if (!u) return;
  const projects = await ensureProjects();
  openModal('编辑用户', `
    <div class="row" style="margin-bottom:12px">
      <label class="muted">用户名 <input value="${esc(u.username)}" disabled style="width:140px"></label>
      <label class="muted">真实姓名 <input id="euReal" value="${esc(u.real_name || '')}" style="width:140px"></label>
    </div>
    <div class="row" style="margin-bottom:12px">
      <label class="muted">角色
        <select id="euRole">
          <option value="viewer"${u.role === 'viewer' ? ' selected' : ''}>viewer（只读）</option>
          <option value="editor"${u.role === 'editor' ? ' selected' : ''}>editor（读写）</option>
          <option value="admin"${u.role === 'admin' ? ' selected' : ''}>admin（全部）</option>
        </select>
      </label>
      <label class="muted">状态
        <select id="euEnabled">
          <option value="1"${u.enabled ? ' selected' : ''}>启用</option>
          <option value="0"${u.enabled ? '' : ' selected'}>禁用</option>
        </select>
      </label>
    </div>
    <div class="muted" style="margin-bottom:6px">项目权限</div>
    <div style="display:flex;flex-wrap:wrap">${projectPermSelects(projects, u.projects, 'data-editproj')}</div>
  `, `<button class="btn" data-close-modal>取消</button>
      <button class="btn primary" data-act="user-save" data-uid="${u.id}">保存</button>`);
}

export async function saveUser(uid) {
  await api('/admin/users/' + uid, {
    method: 'PATCH',
    body: {
      real_name: el('#euReal').value.trim(),
      role: el('#euRole').value,
      enabled: el('#euEnabled').value === '1',
      projects: readProjectPerms('editproj'),
    },
  });
  closeModal();
  toast('用户已更新', 'ok');
  await pageUsers();
}


function _auditCatMatch(action, cat) {
  const a = String(action || '').toLowerCase();
  if (!cat || cat === 'all') return true;
  if (cat === 'people') return a.startsWith('people_');
  if (cat === 'feishu') return a.startsWith('feishu_');
  if (cat === 'auth') return a.includes('login') || a.includes('user') || a.includes('key') || a.includes('logout');
  if (cat === 'docs') return !a.startsWith('people_') && !a.startsWith('feishu_') && !a.includes('login') && !a.includes('user') && !a.includes('key');
  return true;
}

export async function pageAudit() {
  setTitle('AI 看板与审计');
  if (!isAdmin()) { $('view').innerHTML = empty('需要 admin 权限'); return; }
  $('view').innerHTML = loading();
  const [aiBoard, d] = await Promise.all([
    renderAiOpsBoardHtml(),
    api('/admin/audit?limit=100'),
  ]);
  const allItems = d.items || [];
  const renderRows = (cat) => {
    const filtered = allItems.filter(r => _auditCatMatch(r.action, cat));
    if (!filtered.length) return `<tr><td colspan="7">${empty('当前筛选下暂无审计记录')}</td></tr>`;
    return filtered.map(r => `<tr>
      <td class="nowrap">${esc(fmtTime(r.ts))}</td>
      <td>${esc(r.username || '—')}</td>
      <td><span class="badge muted">${esc(r.action || '')}</span></td>
      <td>${esc(r.project || '—')}</td>
      <td>${esc(r.target || '—')}</td>
      <td class="mono">${esc(r.ip || '—')}</td>
      <td class="muted" title="${esc(r.detail || '')}">${esc(String(r.detail || '').slice(0, 80))}</td>
    </tr>`).join('');
  };

  $('view').innerHTML = `
    ${pageHead('系统管理', 'LLM 调用监控、去 AI 味采纳统计与最近 100 条操作审计')}
    ${adminTabs('audit')}
    ${aiBoard}
    <div class="card pad0">
      <div class="card-head" style="padding:14px 16px 10px">
        <h3>最近操作审计</h3>
        <div class="row" style="gap:8px;align-items:center">
          <label class="muted" for="auditCatFilter" style="font-size:12.5px">筛选</label>
          <select id="auditCatFilter" style="width:auto">
            <option value="all">全部（${allItems.length}）</option>
            <option value="people">隐私与通讯录（people_*）</option>
            <option value="feishu">飞书绑定与免登（feishu_*）</option>
            <option value="auth">登录与账号 / Key</option>
            <option value="docs">活动与文档</option>
          </select>
        </div>
      </div>
      <div class="table-wrap"><table>
        <thead><tr><th>时间</th><th>用户</th><th>动作</th><th>项目</th><th>对象</th><th>IP</th><th>详情</th></tr></thead>
        <tbody id="auditTbody">${renderRows('all')}</tbody>
      </table></div>
    </div>`;
  const sel = $('auditCatFilter');
  if (sel) {
    sel.addEventListener('change', () => {
      const tb = $('auditTbody');
      if (tb) tb.innerHTML = renderRows(sel.value);
    });
  }
}
