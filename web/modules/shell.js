// 社工工作台 UI v5 · 壳层与扁平化导航 shell.js（原生 ES Module）
import { parseHash, route } from './project-wizard.js';

/* ---------------- 登录 / 框架 ---------------- */
export function showLogin() {
  $('loginCard').classList.remove('hidden');
  $('appShell').classList.add('hidden');
  const dock = $('copilotDock');
  if (dock) dock.classList.add('hidden');
  closeModal();
}

export function showApp() {
  $('loginCard').classList.add('hidden');
  $('appShell').classList.remove('hidden');
  const roleLabel = me.role === 'admin' ? '管理员' : me.role === 'editor' ? '社工' : '只读';
  $('me').textContent = `${me.real_name || me.username} · ${roleLabel}`;
  const av = $('meAvatar');
  if (av) av.textContent = String(me.real_name || me.username || '社').slice(0, 1).toUpperCase();
  const myProjects = Object.keys(me.projects || {});
  $('me').title = `${me.username} · ${me.role} · ${myProjects.join(' / ')}`;
  els('[data-admin="1"]').forEach(x => x.classList.toggle('hidden', !isAdmin()));
}

export async function consumeFeishuBindFromSearch() {
  if (window.__feishuBindHandled) return;
  const qs = new URLSearchParams(location.search);
  const tok = (qs.get('feishu_bind') || '').trim();
  if (!tok) return;
  try {
    await api('/feishu/bind', { method: 'POST', body: { token: tok } });
    toast('飞书账号绑定成功！', 'ok');
  } catch (e) {
    toast((e && e.message) || '飞书账号绑定失败', 'err');
  }
  qs.delete('feishu_bind');
  const rest = qs.toString();
  history.replaceState(
    null,
    '',
    location.pathname + (rest ? '?' + rest : '') + '#/settings/credentials'
  );
}

export function canWrite() {
  return me && (me.role === 'admin' || me.role === 'editor');
}

export function logoutLocal() {
  localStorage.removeItem('sw_token');
  token = '';
  me = null;
  projectsCache = null;
  tplCache = null;
  tplSuiteCache = null;
  showLogin();
}

export let tplSuiteCache = null;
export let currentSuite = '';

export function setTplSuiteCache(v) { tplSuiteCache = v; }
export function setCurrentSuite(v) { currentSuite = v; }

export async function ensureTemplateSuites(force = false) {
  if (force || !tplSuiteCache) {
    tplSuiteCache = await api('/template-suites').catch(() => ({ suites: ['益嘉仁'], default: '益嘉仁' }));
  }
  if (!currentSuite) currentSuite = tplSuiteCache.default || (tplSuiteCache.suites && tplSuiteCache.suites[0]) || '益嘉仁';
  return tplSuiteCache;
}

export async function ensureProjects(force = false) {
  if (force) { projectsCache = null; projectsPromise = null; }
  if (projectsCache) return projectsCache;
  if (!projectsPromise) {
    projectsPromise = api('/projects')
      .then(d => { projectsCache = (d && d.items) || []; return projectsCache; })
      .finally(() => { projectsPromise = null; });
  }
  return projectsPromise;
}

export async function ensureTemplates(force = false, suite = null) {
  const sInfo = await ensureTemplateSuites(force);
  const target = suite || currentSuite || sInfo.default || '益嘉仁';
  if (force || !tplCache || tplCache._suite !== target) {
    const list = await api('/templates?suite=' + encodeURIComponent(target));
    tplCache = list || [];
    tplCache._suite = target;
  }
  return tplCache;
}

/* ---------------- 扁平化侧边栏 ---------------- */
function icon(name) {
  const paths = {
    dashboard: '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>',
    project: '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
    template: '<path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z"/><path d="M14 3v6h6"/><path d="M8 13h8M8 17h6"/>',
    sync: '<path d="M21 12a9 9 0 1 1-2.64-6.36"/><path d="M21 3v6h-6"/>',
    users: '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/>',
    docs: '<path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"/>',
    key: '<circle cx="7.5" cy="15.5" r="4.5"/><path d="M21 2l-9.6 9.6"/><path d="M15.5 7.5l3 3L22 7l-3-3"/>',
    shield: '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/>',
    spark: '<path d="M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9z"/>',
  };
  return `<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round">${paths[name] || ''}</svg>`;
}

const NAV_FOLD_KEY = 'sw_nav_fold';
export function navFoldToggle(name) {
  try {
    const raw = JSON.parse(localStorage.getItem(NAV_FOLD_KEY) || '{}');
    raw[name] = !raw[name];
    localStorage.setItem(NAV_FOLD_KEY, JSON.stringify(raw));
  } catch { /* ignore */ }
}

function projectLink(p, curProject) {
  const name = p.name;
  const label = projectShort(p) || name;
  const isActive = name === curProject;
  return `<a class="nav-link nav-proj-link${isActive ? ' active' : ''}" data-nav="proj:${esc(name)}" data-project="${esc(name)}" href="#/project/${enc(name)}/activities" title="${esc(label)}">
    <span class="nav-proj-dot"></span>
    <span class="nav-label">${esc(label)}</span>
  </a>`;
}

export async function renderSidebar() {
  let projects = [];
  try { projects = await ensureProjects(); } catch (e) { toast('项目列表加载失败：' + e.message, 'err'); }
  const cur = parseHash().parts;
  const curProject = cur[0] === 'project' ? cur[1] : '';

  // 项目 ≤ 8 个时完全扁平列出；超过 8 个才用轻量只读社区小标题分组（无多层折叠按钮）
  let projectListHtml = '';
  if (!projects.length) {
    projectListHtml = '<div class="nav-empty muted">暂无项目</div>';
  } else if (projects.length <= 8) {
    projectListHtml = projects.map(p => projectLink(p, curProject)).join('');
  } else {
    const byCommunity = new Map();
    for (const p of projects) {
      const c = String(p.community || '其他');
      if (!byCommunity.has(c)) byCommunity.set(c, []);
      byCommunity.get(c).push(p);
    }
    projectListHtml = Array.from(byCommunity.entries()).map(([cname, list]) =>
      `<div class="nav-subhead">${esc(cname)}</div>${list.map(p => projectLink(p, curProject)).join('')}`
    ).join('');
  }

  const addBtn = canWrite()
    ? '<button type="button" class="nav-sec-add" data-act="open-newproject" title="新建项目" aria-label="新建项目">＋</button>'
    : '';

  $('sidebarNav').innerHTML = `
    <div class="nav-section">
      <a class="nav-link nav-copilot-entry" data-nav="copilot" href="#/copilot">${icon('spark')}<span class="nav-label">AI 助手</span></a>
      <a class="nav-link" data-nav="dashboard" href="#/dashboard">${icon('dashboard')}<span class="nav-label">今日工作台</span></a>
    </div>

    <div class="nav-section">
      <div class="nav-sec-head"><span>我的项目</span>${addBtn}</div>
      ${projectListHtml}
    </div>

    <div class="nav-section">
      <div class="nav-sec-head"><span>工作模块</span></div>
      <a class="nav-link" data-nav="people" href="#/people">${icon('users')}<span class="nav-label">人员通讯录</span></a>
      <a class="nav-link" data-nav="kb" href="#/kb">${icon('docs')}<span class="nav-label">知识中心</span></a>
      <a class="nav-link" data-nav="templates" href="#/templates">${icon('template')}<span class="nav-label">文书模板库</span></a>
      ${isAdmin() ? `<a class="nav-link" data-nav="sync" data-admin="1" href="#/sync">${icon('sync')}<span class="nav-label">自动化与批处理</span></a>` : ''}
    </div>

    <div class="nav-section nav-section-bottom">
      <a class="nav-link" data-nav="credentials" href="#/settings/credentials">${icon('key')}<span class="nav-label">个人中心</span></a>
      ${isAdmin() ? `<a class="nav-link" data-nav="admin" data-admin="1" href="#/admin/projects">${icon('shield')}<span class="nav-label">系统管理</span></a>` : ''}
    </div>`;

  if (me) showApp();
  updateActiveNav(parseHash().parts);
}

export function updateActiveNav(parts) {
  let key = 'dashboard';
  if (parts[0] === 'copilot') key = 'copilot';
  else if (parts[0] === 'project' && parts[1]) key = `proj:${parts[1]}`;
  else if (parts[0] === 'people') key = 'people';
  else if (parts[0] === 'templates') key = 'templates';
  else if (parts[0] === 'sync') key = 'sync';
  else if (parts[0] === 'search' || parts[0] === 'docs' || parts[0] === 'doc' || parts[0] === 'kb') key = 'kb';
  else if (parts[0] === 'settings' && parts[1] === 'credentials') key = 'credentials';
  else if (parts[0] === 'admin') key = 'admin';

  els('#sidebarNav [data-nav]').forEach(a => {
    a.classList.toggle('active', a.dataset.nav === key);
  });
}

/* ---------------- 弹窗 ---------------- */
export function openModal(title, body, foot, wide = false) {
  $('modalTitle').textContent = title;
  $('modalBody').innerHTML = body;
  $('modalFoot').innerHTML = foot || '';
  $('modal').classList.toggle('wide', !!wide);
  $('modal').classList.remove('hidden');
}

export function closeModal() {
  $('modal').classList.add('hidden');
  $('modalBody').innerHTML = '';
  $('modalFoot').innerHTML = '';
  if (previewUrl) { URL.revokeObjectURL(previewUrl); previewUrl = ''; }
}

/* ---------------- 通用片段 ---------------- */
export function setTitle(text, crumbs = null) {
  $('pageTitle').textContent = text;
  document.title = text + ' · 社工工作台';
  setBreadcrumb(crumbs);
}

export function setBreadcrumb(items) {
  const elCrumb = $('pageCrumb');
  if (!elCrumb) return;
  if (!items || !items.length) {
    elCrumb.innerHTML = '';
    elCrumb.classList.add('hidden');
    return;
  }
  elCrumb.innerHTML = items.map((it, idx) => {
    const sep = idx ? '<span class="crumb-sep">/</span>' : '';
    return it.href
      ? `${sep}<a href="${it.href}">${esc(it.label)}</a>`
      : `${sep}<span>${esc(it.label)}</span>`;
  }).join('');
  elCrumb.classList.remove('hidden');
}

export function pageHead(title, sub, actions) {
  return `<div class="page-head">
    <div class="page-head-main"><h2>${esc(title)}</h2>${sub ? `<div class="sub">${sub}</div>` : ''}</div>
    ${actions ? `<div class="actions">${actions}</div>` : ''}
  </div>`;
}

export function errorState(e) {
  return `<div class="error-box">加载失败：${esc(e && e.message ? e.message : e)}
    <div style="margin-top:12px"><button class="btn sm" data-act="reload">重试</button></div>
  </div>`;
}
