// 社工管理界面 · 拆分模块 shell.js（原生 ES Module）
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
  $('me').textContent = `${me.username} · ${me.role}`;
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

// 写权限判定。拆分前是 app.js 顶层的全局函数，ESM 化后必须显式导出/导入，
// 否则各模块调用时抛 "canWrite is not defined"（2026-12-10 实测整站白屏）。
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

// 同上：这些是模块间共享的可变状态，外部只能读；写入统一走 setter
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

/* ---------------- 侧边栏 ---------------- */
function icon(name) {
  const paths = {
    dashboard: '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>',
    project: '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
    template: '<path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z"/><path d="M14 3v6h6"/><path d="M8 13h8M8 17h6"/>',
    sync: '<path d="M21 12a9 9 0 1 1-2.64-6.36"/><path d="M21 3v6h-6"/>',
    search: '<circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/>',
    users: '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/>',
    audit: '<path d="M8 6h13M8 12h13M8 18h13"/><circle cx="3.5" cy="6" r="1"/><circle cx="3.5" cy="12" r="1"/><circle cx="3.5" cy="18" r="1"/>',
    docs: '<path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"/>',
    key: '<circle cx="7.5" cy="15.5" r="4.5"/><path d="M21 2l-9.6 9.6"/><path d="M15.5 7.5l3 3L22 7l-3-3"/>',
    spark: '<path d="M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9z"/>',
  };
  return `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">${paths[name] || ''}</svg>`;
}

/* 侧边栏项目折叠状态：默认收起，用户点开的记在 localStorage。
 * 当前所在项目由 renderSidebar 强制展开（不进这个集合也能看到子项）。*/
const NAV_FOLD_KEY = 'sw_nav_fold';
function navFoldOpen(name) {
  try {
    const raw = JSON.parse(localStorage.getItem(NAV_FOLD_KEY) || '{}');
    return !!raw[name];
  } catch { return false; }
}
export function navFoldToggle(name) {
  try {
    const raw = JSON.parse(localStorage.getItem(NAV_FOLD_KEY) || '{}');
    raw[name] = !raw[name];
    localStorage.setItem(NAV_FOLD_KEY, JSON.stringify(raw));
  } catch { /* 存不了就只在本次会话生效 */ }
}

export async function renderSidebar() {
  let projects = [];
  try { projects = await ensureProjects(); } catch (e) { toast('项目列表加载失败：' + e.message, 'err'); }
  // 侧边栏两级折叠（2026-11-23 用户要求）：
  //   一级：仪表盘 / 项目 / 模板 / 检索 / 管理 都可折叠（项目按社区再分一层）
  //   二级：项目 → 社区 → 具体项目 → 概览/活动列表
  // 以前只有 3 个项目还看得过来，以后项目多了必须分层。
  const cur = parseHash().parts;
  const curProject = cur[0] === 'project' ? cur[1] : '';
  const curCommunity = curProject
    ? (projects.find(p => p.name === curProject) || {}).community || ''
    : '';

  // 按社区分组
  const byCommunity = new Map();
  for (const p of projects) {
    const c = String(p.community || '未分组');
    if (!byCommunity.has(c)) byCommunity.set(c, []);
    byCommunity.get(c).push(p);
  }

  const projItem = (p) => {
    const name = p.name;
    const open = name === curProject || navFoldOpen(name);
    return `<div class="nav-project${open ? ' open' : ''}" data-project-wrap="${esc(name)}">
      <a class="nav-project-head" data-project="${esc(name)}" href="#/project/${enc(name)}" title="${esc(projectShort(p))}">
        <span class="nav-fold" data-act="nav-fold" data-fold="${esc(name)}" title="${open ? '收起' : '展开'}">${open ? '▾' : '▸'}</span>
        <span class="dot"></span><span class="nav-name">${esc(projectShort(p))}</span>
      </a>
      <div class="nav-sub">
        <a class="nav-link" data-nav="project:${esc(name)}" href="#/project/${enc(name)}"><span>概览</span></a>
        <a class="nav-link" data-nav="activities:${esc(name)}" href="#/project/${enc(name)}/activities"><span>活动列表</span></a>
      </div>
    </div>`;
  };

  const communityBlock = ([cname, list]) => {
    const open = cname === curCommunity || navFoldOpen('社区:' + cname);
    return `<div class="nav-community${open ? ' open' : ''}">
      <div class="nav-community-head" data-act="nav-fold" data-fold="社区:${esc(cname)}"
           title="${open ? '收起' : '展开'}">
        <span class="nav-fold-ico">${open ? '▾' : '▸'}</span>
        <span>${esc(cname)}</span>
        <span class="nav-count">${list.length}</span>
      </div>
      <div class="nav-community-body">${list.map(projItem).join('')}</div>
    </div>`;
  };

  const projectNav = projects.length
    ? Array.from(byCommunity.entries()).map(communityBlock).join('')
    : '<div class="nav-link"><span class="muted">暂无项目</span></div>';

  // 5 大业务分区：工作台 / 项目空间 / 知识中心 / 模板与自动化 / 个人与管理
  const curGroup = cur[0] === 'project' ? 'projects'
    : cur[0] === 'templates' || cur[0] === 'sync' ? 'auto'
    : cur[0] === 'admin' ? 'admin' : '';
  const group = (key, iconName, label, inner, href) => {
    const open = key === curGroup || navFoldOpen('组:' + key);
    const head = href
      ? `<a class="nav-group-title nav-group-toggle" href="${href}">
           <span class="nav-fold" data-act="nav-fold" data-fold="组:${key}">${open ? '▾' : '▸'}</span>
           ${icon(iconName)}<span>${esc(label)}</span></a>`
      : `<div class="nav-group-title nav-group-toggle" data-act="nav-fold" data-fold="组:${key}">
           <span class="nav-fold">${open ? '▾' : '▸'}</span>${icon(iconName)}<span>${esc(label)}</span>
         </div>`;
    return `<div class="nav-group${open ? ' open' : ''}" data-group-wrap="${key}">
      ${head}<div class="nav-group-body">${inner}</div>
    </div>`;
  };

  $('sidebarNav').innerHTML = `
    <a class="nav-link" data-nav="copilot" href="#/copilot">${icon('spark')}<span>AI 助手</span></a>
    <a class="nav-link" data-nav="dashboard" href="#/dashboard">${icon('dashboard')}<span>今日工作台</span></a>
    ${group('projects', 'project', '项目空间', projectNav)}
    <a class="nav-link" data-nav="people" href="#/people">${icon('users')}<span>人员通讯录</span></a>
    <a class="nav-link" data-nav="kb" href="#/kb">${icon('docs')}<span>知识中心</span></a>
    ${group('auto', 'sync', '模板与自动化',
      `<a class="nav-link" data-nav="templates" href="#/templates"><span>文书模板库</span></a>
       <a class="nav-link" data-nav="sync" data-admin="1" href="#/sync"><span>同步 · 备份 · 批处理</span></a>`,
      isAdmin() ? '#/sync' : '#/templates')}
    <a class="nav-link" data-nav="credentials" href="#/settings/credentials">${icon('key')}<span>个人中心</span></a>
    ${me && me.role === 'admin' ? group('admin', 'users', '系统管理',
      `<a class="nav-link" data-nav="admin-projects" href="#/admin/projects"><span>项目管理</span></a>
       <a class="nav-link" data-nav="users" href="#/admin/users"><span>用户与权限</span></a>
       <a class="nav-link" data-nav="audit" href="#/admin/audit"><span>AI 看板与审计</span></a>`,
      '#/admin/users') : ''}`;
  // 这里原来无条件调用 showApp()，后果是：只要在登录页可见时有任何路径碰到
  // renderSidebar（遗留的异步回调、失败的登录请求收尾等），主界面就被强行
  // 打开——用户输错密码却"进来了"（2026-11-24 实测复现）。
  // 主界面显隐只由登录流程（boot / 登录成功）显式控制，渲染函数不碰它。
  if (me) showApp();
  updateActiveNav(parseHash().parts);
}

export function updateActiveNav(parts) {
  let key = 'dashboard';
  if (parts[0] === 'copilot') key = 'copilot';
  else if (parts[0] === 'project' && parts[1]) {
    const name = parts[1];
    key = parts[2] === 'activities' ? `activities:${name}` : `project:${name}`;
  } else if (parts[0] === 'people') key = 'people';
  else if (parts[0] === 'templates') key = 'templates';
  else if (parts[0] === 'sync') key = 'sync';
  else if (parts[0] === 'search' || parts[0] === 'docs' || parts[0] === 'doc' || parts[0] === 'kb') key = 'kb';
  else if (parts[0] === 'settings' && parts[1] === 'credentials') key = 'credentials';
  else if (parts[0] === 'admin' && parts[1] === 'users') key = 'users';
  else if (parts[0] === 'admin' && parts[1] === 'audit') key = 'audit';
  else if (parts[0] === 'admin' && parts[1] === 'projects') key = 'admin-projects';
  els('#sidebarNav [data-nav]').forEach(a => {
    a.classList.toggle('active', a.dataset.nav === key);
  });
  const currentProject = parts[0] === 'project' ? parts[1] : '';
  els('#sidebarNav [data-project]').forEach(a => {
    a.classList.toggle('current', a.dataset.project === currentProject);
  });
  // 当前项目自动展开：renderSidebar 在 route() 之前调用，那时 hash 还没变成
  // 项目路径，展开判断拿不到当前项目。route() 每次会调 updateActiveNav，
  // 在这里补一次（2026-11-23 实测：进项目页后侧边栏仍是收起的）。
  if (currentProject) {
    els('#sidebarNav .nav-project').forEach(w => {
      const name = w.dataset.projectWrap;
      const open = name === currentProject || navFoldOpen(name);
      w.classList.toggle('open', open);
      const fold = w.querySelector('.nav-fold');
      if (fold) { fold.textContent = open ? '▾' : '▸'; fold.title = open ? '收起' : '展开'; }
    });
  }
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
  // 预览用的 blob URL 必须释放，否则每预览一次就在内存里漏一份文件
  if (previewUrl) { URL.revokeObjectURL(previewUrl); previewUrl = ''; }
}

/* ---------------- 通用片段 ---------------- */
export function setTitle(text) {
  $('pageTitle').textContent = text;
  document.title = text + ' · 社工管理';
}

export function pageHead(title, sub, actions) {
  return `<div class="page-head">
    <div><h2>${esc(title)}</h2>${sub ? `<div class="sub">${sub}</div>` : ''}</div>
    ${actions ? `<div class="actions">${actions}</div>` : ''}
  </div>`;
}

export function errorState(e) {
  return `<div class="error-box">加载失败：${esc(e && e.message ? e.message : e)}
    <div style="margin-top:12px"><button class="btn sm" data-act="reload">重试</button></div>
  </div>`;
}
