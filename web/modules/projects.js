// 社工工作台 UI v5 · 今日工作台 & 统一项目工作区 projects.js（原生 ES Module）
import { renderChecklistHtml } from './activity.js';
import { parseHash } from './project-wizard.js';
import { canWrite, openModal, setTitle } from './shell.js';
import { badge, dropdownMenu, emptyBox, progressRing, segmentedTabs } from './ui.js';

function todayLabel() {
  const d = new Date();
  const wk = ['日', '一', '二', '三', '四', '五', '六'][d.getDay()];
  return `${d.getMonth() + 1}月${d.getDate()}日 · 星期${wk}`;
}

function summarizeActs(acts) {
  const planned = acts.planned || [];
  const existing = acts.existing || [];
  const missing = acts.missing || [];
  const extra = acts.extra || [];
  const total = planned.length ? (planned.length + extra.length) : existing.length;
  return { planned, existing, missing, extra, total };
}

function isEmptyCheck(check) {
  if (!check) return true;
  return (
    Number(check.ok_count || 0) === 0
    && Number(check.partial_count || 0) === 0
    && Number(check.signed_count || 0) === 0
  );
}

function computeStatsFromDetails(acts, details) {
  const { planned, existing, missing, extra, total } = summarizeActs(acts);
  let complete = 0;
  let empty = missing.length;
  let inProgress = 0;
  for (const dir of existing) {
    const det = details[dir];
    const ck = det && det.check;
    if (!ck) {
      empty += 1;
    } else if (ck.complete) {
      complete += 1;
    } else if (isEmptyCheck(ck)) {
      empty += 1;
    } else {
      inProgress += 1;
    }
  }
  return {
    total: total || (planned.length + extra.length),
    complete,
    empty,
    inProgress,
  };
}

/* ============================================================
 * 1. 今日工作台（面向行动）
 * ============================================================ */
export async function pageDashboard() {
  setTitle('今日工作台');
  $('view').innerHTML = loading();
  const d = await api('/dashboard');
  const ps = d.projects || [];
  const total = ps.reduce((s, p) => s + Number(p.activity_total || 0), 0);
  const done = ps.reduce((s, p) => s + Number(p.activity_complete || 0), 0);
  const emptyTotal = ps.reduce((s, p) => s + Number(p.activity_empty || 0), 0);
  const inProgTotal = ps.reduce((s, p) => s + Number(p.activity_in_progress || 0), 0);
  const pending = Math.max(0, total - done);
  const overallPct = total ? Math.round(done / total * 100) : 0;
  const todosAll = d.todos || [];
  const todos = todosAll.slice(0, 8);

  const cards = ps.map(p => {
    const t = Number(p.activity_total || 0);
    const c = Number(p.activity_complete || 0);
    const emp = Number(p.activity_empty || 0);
    const prog = Number(p.activity_in_progress || 0);
    const ap = Number(p.approved_count || 0);
    const pct = t ? Math.round(c / t * 100) : 0;
    const dueCls = p.days_left != null && p.days_left < 0 ? 'err' : p.days_left != null && p.days_left <= 30 ? 'warn' : 'muted';
    const dueText = p.days_left != null
      ? (p.days_left < 0 ? `超期 ${Math.abs(p.days_left)} 天` : `剩 ${p.days_left} 天`)
      : '';
    return `<div class="proj-card">
      <div class="proj-card-head">
        <div class="proj-card-title-wrap">
          <a class="proj-card-title" href="#/project/${enc(p.name)}/activities">${esc(projectShort(p))}</a>
          <div class="proj-card-sub">${esc(p.name)}</div>
        </div>
        ${progressRing(pct, 46, 4.5, `活动完备率 ${pct}%（已完成 ${c}/${t}，进行中 ${prog}，未开始 ${emp}）`)}
      </div>
      <div class="proj-card-tags">
        ${p.budget_total != null ? `<span class="meta-pill">预算 ¥${esc(String(p.budget_total))}</span>` : ''}
        ${dueText ? `<span class="meta-pill tone-${dueCls}">${esc(dueText)}</span>` : ''}
        <span class="meta-pill">完整 <b>${c}</b>/${t}</span>
        ${prog ? `<span class="meta-pill">进行中 <b>${prog}</b></span>` : ''}
        ${emp ? `<span class="meta-pill">未开始 <b>${emp}</b></span>` : ''}
        ${ap ? `<span class="meta-pill">已审 <b>${ap}</b></span>` : ''}
      </div>
      <div class="proj-card-foot">
        <a class="btn ghost sm" href="#/project/${enc(p.name)}">项目档案</a>
        <a class="btn primary sm" href="#/project/${enc(p.name)}/activities">进入活动 →</a>
      </div>
    </div>`;
  }).join('');

  const todosHtml = todos.length
    ? `<div class="card todo-card">
        <div class="card-head">
          <h3>需要你立即处理</h3>
          ${badge(`${todosAll.length} 项待办`, todosAll.some(t => t.priority === 'high') ? 'err' : 'warn')}
        </div>
        <div class="todo-list">${todos.map(t => {
          const href = t.href || (t.activity
            ? `#/project/${enc(t.project)}/activity/${enc(t.activity)}`
            : (t.project ? `#/project/${enc(t.project)}` : '#/people'));
          const pri = t.priority === 'high' ? 'high' : t.priority === 'medium' ? 'medium' : 'low';
          const tag = pri === 'high' ? '紧急' : pri === 'medium' ? '待办' : '提醒';
          return `<a class="todo-row pri-${pri}" href="${href}">
            <span class="todo-dot"></span>
            <span class="todo-tag">${tag}</span>
            <span class="todo-text">${esc(t.title)}</span>
            <span class="todo-go">去处理 →</span>
          </a>`;
        }).join('')}</div>
      </div>`
    : `<div class="card todo-card todo-clear">
        <div class="todo-clear-inner">
          <span class="todo-clear-ico">✓</span>
          <div>
            <strong>今日紧急待办已清空</strong>
            <div class="muted" style="font-size:12.5px">所有活动进展有序，可直接点击下方项目继续推进材料。</div>
          </div>
        </div>
      </div>`;

  const recent = (d.recent || []).slice(0, 8).map(r => {
    const pObj = ps.find(p => p.name === r.project) || { name: r.project };
    return `<a class="recent-row" href="#/project/${enc(r.project)}/activity/${enc(r.activity)}">
      <div class="recent-main">
        <div class="recent-title">${esc(r.activity)}</div>
        <div class="recent-sub">${esc(projectShort(pObj))}</div>
      </div>
      <div class="recent-right">
        ${statusBadge(r.status)}
        <span class="recent-time">${esc(fmtTime(r.mtime))}</span>
      </div>
    </a>`;
  }).join('');

  $('view').innerHTML = `
    <section class="dash-welcome">
      <div>
        <div class="dash-date">${esc(todayLabel())}</div>
        <h2>你好，${esc((me && (me.real_name || me.username)) || '')}</h2>
        <p class="muted">在手 <b>${ps.length}</b> 个项目 · 共 <b>${total}</b> 场活动 · 材料完备率 <b>${overallPct}%</b></p>
      </div>
      <div class="dash-actions">
        ${canWrite() ? '<button class="btn primary" data-act="open-newproject">+ 新建项目</button>' : ''}
        <a class="btn" href="#/people">人员通讯录</a>
        <a class="btn" href="#/kb">知识中心</a>
      </div>
    </section>

    <section class="kpi-strip">
      <div class="kpi-cell tone-primary"><span class="k">在手项目</span><strong class="v">${ps.length}</strong></div>
      <div class="kpi-cell tone-neutral"><span class="k">活动总数</span><strong class="v">${total}${emptyTotal ? `<small>未开始 ${emptyTotal}</small>` : ''}</strong></div>
      <div class="kpi-cell tone-ok"><span class="k">整体完备率</span><strong class="v">${overallPct}%<small>${done}/${total}</small></strong></div>
      <div class="kpi-cell tone-${pending ? 'warn' : 'ok'}"><span class="k">待补/未齐活动</span><strong class="v">${pending}${inProgTotal ? `<small>进行中 ${inProgTotal}</small>` : ''}</strong></div>
    </section>

    ${todosHtml}

    <section class="dash-split">
      <div class="card">
        <div class="card-head">
          <h3>活跃项目</h3>
          <span class="muted">${ps.length} 个项目</span>
        </div>
        ${cards ? `<div class="proj-grid">${cards}</div>` : emptyBox('还没有项目', '点击右上角「+ 新建项目」上传项目书即可自动建档')}
      </div>

      <div class="card">
        <div class="card-head">
          <h3>最近动态</h3>
          <span class="muted">最新修改</span>
        </div>
        ${recent ? `<div class="recent-list">${recent}</div>` : emptyBox('暂无改动记录')}
      </div>
    </section>`;
}

/* ============================================================
 * 2. 统一项目工作区公共头部与页签
 * ============================================================ */
function renderProjectWorkspaceShell(proj, acts, activeTab, bodyHtml, stats = null, checkCount = null) {
  const name = proj.name;
  const d = proj.data || {};
  const p = d.project || {};
  const staff = d.staff || {};
  const budget = d.budget || {};
  const period = p.period || d.period || {};
  const { missing, total } = summarizeActs(acts);
  const stTotal = stats && stats.total != null ? Number(stats.total) : total;
  const stComplete = stats && stats.complete != null ? Number(stats.complete) : 0;
  const stEmpty = stats && stats.empty != null ? Number(stats.empty) : 0;
  const stInProg = stats && stats.inProgress != null ? Number(stats.inProgress) : Math.max(0, stTotal - stComplete - stEmpty);
  const doneRatio = stTotal ? Math.round((stComplete / stTotal) * 100) : 0;
  const ringTip = `材料完备率 ${doneRatio}%（已完整 ${stComplete}/${stTotal}，进行中 ${stInProg}，未开始 ${stEmpty}）`;

  const periodStr = [period.start, period.end].filter(Boolean).join(' ～ ');
  const metaPills = [
    p.level ? `<span class="meta-pill">${esc(p.level)}</span>` : '',
    periodStr ? `<span class="meta-pill">${esc(periodStr)}</span>` : '',
    (staff.leader || {}).name ? `<span class="meta-pill">负责人：${esc(staff.leader.name)}</span>` : '',
    (staff.social_worker || {}).name ? `<span class="meta-pill">执行社工：${esc(staff.social_worker.name)}</span>` : '',
    budget.total != null ? `<span class="meta-pill">预算 ¥${esc(String(budget.total))}</span>` : '',
    stTotal ? `<span class="meta-pill">完整 <b>${stComplete}</b>/${stTotal}</span>` : '',
    stEmpty ? `<span class="meta-pill">未开始 <b>${stEmpty}</b></span>` : '',
  ].filter(Boolean).join('');

  const write = canWrite();
  const primaryBtn = activeTab === 'activities' && write
    ? `<button class="btn primary sm" data-act="open-create-act" data-project="${esc(name)}">+ 新建活动</button>`
    : (write
      ? `<button class="btn primary sm" data-act="open-projfile" data-project="${esc(name)}">+ 上传项目资料</button>`
      : `<a class="btn primary sm" href="#/project/${enc(name)}/activities">查看活动</a>`);

  const moreSections = `
    <div class="dd-group">
      <div class="dd-group-title">项目资料</div>
      <button class="dd-item" type="button" data-act="open-projfile" data-project="${esc(name)}" ${write ? '' : 'disabled'}>上传项目资料</button>
      <button class="dd-item" type="button" data-act="export-proj-pack" data-project="${esc(name)}">导出验收包 (.zip)</button>
    </div>
    ${write ? `<div class="dd-group">
      <div class="dd-group-title">目录与编号维护</div>
      <button class="dd-item" type="button" data-act="open-split">按指标初始化目录${missing.length ? `<span class="dd-item-badge warn">缺 ${missing.length}</span>` : ''}</button>
      <button class="dd-item" type="button" data-act="do-backfill-code" data-project="${esc(name)}">编号批量回填</button>
    </div>` : ''}
    ${isAdmin() ? `<div class="dd-group">
      <div class="dd-group-title">管理</div>
      <button class="dd-item" type="button" data-act="open-perm-audit" data-project="${esc(name)}">权限审计</button>
    </div>` : ''}`;

  const tabsHtml = segmentedTabs([
    { key: 'activities', label: '活动执行', count: stTotal, href: `#/project/${enc(name)}/activities` },
    { key: 'check', label: '项目档案核对', count: checkCount != null ? String(checkCount) : '19', href: `#/project/${enc(name)}` },
    { key: 'info', label: '项目信息与指标', count: (d.indicators || []).length || null, href: `#/project/${enc(name)}?tab=info` },
  ], activeTab, 'ws-tabs');

  return `
    <section class="ws-head card pad0">
      <div class="ws-head-top">
        <div class="ws-head-info">
          <div class="ws-title-row">
            <h2>${esc(projectShort(proj))}</h2>
            ${p.category ? badge(p.category, 'info') : ''}
          </div>
          <div class="ws-sub">${esc(p.name || name)}</div>
          <div class="ws-meta-row">${metaPills}</div>
        </div>
        <div class="ws-head-right">
          ${progressRing(doneRatio, 50, 4.5, ringTip)}
          <div class="ws-actions">
            ${primaryBtn}
            <button class="btn sm" data-act="export-proj-pack" data-project="${esc(name)}">导出验收包</button>
            ${dropdownMenu('更多', moreSections, { badgeText: missing.length ? String(missing.length) : '' })}
          </div>
        </div>
      </div>
      <div class="ws-head-tabs">${tabsHtml}</div>
    </section>
    <div class="ws-body">${bodyHtml}</div>`;
}

/* ============================================================
 * 3. 项目档案核对 / 项目信息与指标（#/project/:name[?tab=info]）
 * ============================================================ */
export async function pageProject(name, params = null) {
  const tab = params && params.get && params.get('tab') === 'info' ? 'info' : 'check';
  setTitle(tab === 'info' ? '项目信息与指标' : '项目档案核对', [
    { label: '工作台', href: '#/dashboard' },
    { label: name },
  ]);
  $('view').innerHTML = loading();
  const [proj, acts, projCheck, dash] = await Promise.all([
    api('/projects/' + enc(name)),
    api(`/projects/${enc(name)}/activities`),
    api(`/projects/${enc(name)}/check`).catch(() => null),
    api('/dashboard').catch(() => ({ projects: [] })),
  ]);
  const dashProj = (dash && dash.projects || []).find(x => x.name === name);
  const wsStats = dashProj ? {
    total: Number(dashProj.activity_total || 0),
    complete: Number(dashProj.activity_complete || 0),
    empty: Number(dashProj.activity_empty || 0),
    inProgress: Number(dashProj.activity_in_progress || 0),
  } : null;
  const checkCount = projCheck && Array.isArray(projCheck.items) ? projCheck.items.length : 19;
  const short = projectShort(proj);
  setTitle(short, [
    { label: '今日工作台', href: '#/dashboard' },
    { label: short },
  ]);

  let bodyHtml = '';
  if (tab === 'info') {
    const d = proj.data || {};
    const p = d.project || {};
    const parties = d.parties || {};
    const staff = d.staff || {};
    const budget = d.budget || {};
    const period = p.period || d.period || {};
    const indList = d.indicators || [];
    const totalCount = indList.reduce((s, it) => s + Number(it.count || 1), 0);
    const totalBudget = indList.reduce((s, it) => s + Number(it.budget || 0), 0);
    const kv = (k, v) => `<div class="kv-row"><span class="k">${esc(k)}</span><span class="v">${v}</span></div>`;

    const indicators = indList.map((ind, i) => `<tr>
      <td class="nowrap mono">${esc(ind.code || String(i + 1))}</td>
      <td>${esc(ind.strategy || '—')}</td>
      <td>${esc(ind.name || '')}</td>
      <td>${esc(ind.target || '—')}</td>
      <td class="num">${esc(ind.count || 1)}</td>
      <td class="num">${ind.budget != null ? esc(String(ind.budget)) : '—'}</td>
    </tr>`).join('');

    bodyHtml = `
      <div class="info-split">
        <div class="card">
          <div class="card-head"><h3>基本信息与主体</h3></div>
          <div class="kv-group">
            <div class="kv-group-title">项目概况</div>
            <div class="kv">
              ${kv('项目简称', esc(p.short || name))}
              ${kv('类别 / 级别', esc([p.category, p.level].filter(Boolean).join(' · ') || '—'))}
              ${kv('项目周期', esc([period.start, period.end].filter(Boolean).join(' ～ ') || '—'))}
              ${kv('项目负责人', esc((staff.leader || {}).name || '—'))}
              ${(staff.social_worker || {}).name ? kv('执行社工', esc(staff.social_worker.name)) : ''}
            </div>
          </div>
          <div class="kv-group">
            <div class="kv-group-title">立项与执行方</div>
            <div class="kv">
              ${kv('立项社区', esc((parties.funder || {}).name || '—'))}
              ${kv('执行机构', esc((parties.executer || {}).name || '—'))}
            </div>
          </div>
          <div class="kv-group">
            <div class="kv-group-title">预算与编码规则</div>
            <div class="kv">
              ${kv('预算总额', budget.total != null ? `<b>¥${esc(String(budget.total))}</b>` : '—')}
              ${kv('活动编号规则', `<span class="mono muted">${esc(projectCodeHint(p))}</span>`)}
              ${kv('存储目录', `<span class="mono muted">${esc(name)}</span>`)}
            </div>
          </div>
        </div>

        <div class="card pad0">
          <div class="card-head" style="padding:16px 18px 12px">
            <h3>量化指标</h3>
            <span class="muted">共 ${indList.length} 条 · 合计 ${totalCount} 期</span>
          </div>
          <div class="table-wrap">
            <table>
              <thead><tr><th>编号</th><th>策略</th><th>指标</th><th>目标</th><th class="num">期数</th><th class="num">预算</th></tr></thead>
              <tbody>
                ${indicators || `<tr><td colspan="6">${empty('项目配置中暂无量化指标')}</td></tr>`}
                ${indList.length ? `<tr class="table-sum-row"><td colspan="4">合计</td><td class="num">${totalCount}</td><td class="num">${totalBudget ? '¥' + esc(String(totalBudget)) : '—'}</td></tr>` : ''}
              </tbody>
            </table>
          </div>
        </div>
      </div>`;
  } else {
    const items = (projCheck && projCheck.items) || [];
    const okC = Number((projCheck && projCheck.ok_count) || 0);
    const partC = Number((projCheck && projCheck.partial_count) || 0);
    const missC = Number((projCheck && projCheck.missing_count) || 0);
    const naC = Number((projCheck && projCheck.na_count) || 0);
    const appl = okC + partC + missC;
    const pct = appl ? Math.round(okC / appl * 100) : 0;

    bodyHtml = `
      <div class="card checklist pad0" id="projCheckCard">
        <div class="check-toolbar">
          <div class="check-toolbar-left">
            <div class="check-prog-line">
              <span class="check-prog-label">档案完备度 <b>${pct}%</b></span>
              <span class="muted">${okC} 已齐 · ${partC} 待补 · ${missC} 缺失${naC ? ` · ${naC} 不适用` : ''}</span>
            </div>
            <div class="bar"><i style="width:${pct}%"></i></div>
          </div>
          <div class="filter-pills" data-filter-group="proj-check">
            <button type="button" class="fp-btn active" data-act="proj-check-filter" data-filter="all">全部 ${items.length}</button>
            <button type="button" class="fp-btn" data-act="proj-check-filter" data-filter="missing">缺失 ${missC}</button>
            <button type="button" class="fp-btn" data-act="proj-check-filter" data-filter="partial">待补 ${partC}</button>
            <button type="button" class="fp-btn" data-act="proj-check-filter" data-filter="ok">已齐 ${okC}</button>
          </div>
        </div>
        <div id="projCheckList" class="check-list-body">
          ${projCheck ? renderChecklistHtml(projCheck) : empty('项目级核对暂不可用')}
        </div>
        ${projCheck ? `<div class="check-sum">${checkSummary(projCheck)}</div>` : ''}
      </div>`;
  }

  $('view').innerHTML = renderProjectWorkspaceShell(proj, acts, tab, bodyHtml, wsStats, checkCount);
}

/* ============================================================
 * 4. 活动执行清单（#/project/:name/activities）
 * ============================================================ */
export async function pageActivities(name, params) {
  const view = ['plan', 'disk', 'diff'].includes(params.get('view')) ? params.get('view') : 'plan';
  setTitle('活动执行', [
    { label: '今日工作台', href: '#/dashboard' },
    { label: name },
  ]);
  $('view').innerHTML = loading();
  const [proj, data] = await Promise.all([
    api('/projects/' + enc(name)).catch(() => ({ name, data: {} })),
    api(`/projects/${enc(name)}/activities`),
  ]);
  const short = projectShort(proj);
  setTitle(short, [
    { label: '今日工作台', href: '#/dashboard' },
    { label: short },
    { label: '活动执行' },
  ]);

  const planned = data.planned || [];
  const existing = data.existing || [];
  const missing = data.missing || [];
  const extra = data.extra || [];

  const details = {};
  await Promise.all(existing.map(async dir => {
    try { details[dir] = await api(`/projects/${enc(name)}/activities/${enc(dir)}`); }
    catch { details[dir] = null; }
  }));

  const subTabs = [
    ['plan', '执行清单'],
    ['disk', '文件夹视图'],
    ['diff', `指标差异${missing.length + extra.length ? ` (${missing.length + extra.length})` : ''}`],
  ].map(([k, label]) =>
    `<button type="button" data-act="act-view" data-view="${k}" class="seg-btn${view === k ? ' active' : ''}">${esc(label)}</button>`
  ).join('');

  let body = '';
  if (view === 'plan') {
    const seqOf = d => { const m = /^(\d{2,3})-/.exec(d || ''); return m ? m[1] : ''; };
    const items = [];
    planned.forEach((item, idx) => {
      const real = item.existing || (existing.includes(item.dirname) ? item.dirname : null);
      const det = details[real || item.dirname];
      const exists = !!real;
      const planSeq = String(item.seq).padStart(2, '0');
      const diskSeq = real ? seqOf(real) : '';
      const shownSeq = diskSeq || planSeq;
      const driftTip = exists && diskSeq !== planSeq
        ? `计划序号 ${planSeq}，沿用历史序号 ${diskSeq}` : '';
      items.push({
        planIdx: idx,
        shownSeq,
        seqNum: shownSeq ? Number(shownSeq) : 999999,
        dir: real || item.dirname,
        exists,
        isExtra: false,
        driftTip,
        det,
        code: (det && det.code) || '',
        status: det ? String(det.status || 'created') : '__missing__',
        checkDone: Boolean(det && det.check && det.check.complete),
      });
    });
    extra.forEach((dir, idx) => {
      const det = details[dir];
      const diskSeq = seqOf(dir);
      items.push({
        planIdx: planned.length + idx,
        shownSeq: diskSeq || '—',
        seqNum: diskSeq ? Number(diskSeq) : 999999,
        dir,
        exists: true,
        isExtra: true,
        driftTip: '未在指标中配置的补充目录',
        det,
        code: (det && det.code) || '',
        status: det ? String(det.status || 'created') : '',
        checkDone: Boolean(det && det.check && det.check.complete),
      });
    });

    const drift = planned.filter(i => i.existing && seqOf(i.existing) !== String(i.seq).padStart(2, '0')).length;
    const statusOpts = [...new Set(items.map(i => i.status).filter(Boolean))].sort();

    body = `
      <div class="table-toolbar">
        <div class="seg-control">${subTabs}</div>
        <div class="table-filters">
          <input id="act-filter-q" type="search" placeholder="搜索活动名称或编号…" />
          <select id="act-filter-status">
            <option value="">全部状态</option>
            ${statusOpts.map(s => `<option value="${esc(s)}">${s === '__missing__' ? '未初始化' : esc(STATUS_TEXT[s] || s)}</option>`).join('')}
          </select>
          <select id="act-filter-check">
            <option value="">全部核对</option>
            <option value="done">核对已齐</option>
            <option value="todo">待补齐</option>
          </select>
          <select id="act-sort">
            <option value="seq-asc" selected>序号 ↑</option>
            <option value="seq-desc">序号 ↓</option>
            <option value="plan">指标顺序</option>
            <option value="code-asc">编号 ↑</option>
          </select>
        </div>
        <span id="act-filter-count" class="muted toolbar-count"></span>
      </div>
      <div class="table-wrap"><table>
        <thead><tr><th class="num" style="width:52px">序号</th><th>活动名称 / 编号</th><th style="width:120px">状态</th><th style="width:130px">材料核对</th><th style="width:108px">操作</th></tr></thead>
        <tbody id="act-plan-tbody"></tbody>
      </table></div>
      ${(drift || extra.length) ? `<div class="table-foot-hints">
        ${drift ? `<span>${drift} 项沿用历史编号，已按活动名自动对齐</span>` : ''}
        ${extra.length ? `<span>含 ${extra.length} 个指标外补充活动目录</span>` : ''}
      </div>` : ''}`;

    const renderPlanRows = () => {
      const q = ($('act-filter-q')?.value || '').trim().toLowerCase();
      const st = $('act-filter-status')?.value || '';
      const ck = $('act-filter-check')?.value || '';
      const sortMode = $('act-sort')?.value || 'seq-asc';

      let filtered = items.filter(it => {
        if (q && !it.dir.toLowerCase().includes(q) && !it.code.toLowerCase().includes(q)) return false;
        if (st && it.status !== st) return false;
        if (ck === 'done' && !it.checkDone) return false;
        if (ck === 'todo' && it.checkDone) return false;
        return true;
      });

      filtered = filtered.slice().sort((a, b) => {
        if (sortMode === 'seq-desc') return (b.seqNum - a.seqNum) || a.dir.localeCompare(b.dir, 'zh');
        if (sortMode === 'plan') return a.planIdx - b.planIdx;
        if (sortMode === 'code-asc') return (a.code || 'ZZZ').localeCompare(b.code || 'ZZZ') || (a.seqNum - b.seqNum);
        return (a.seqNum - b.seqNum) || a.dir.localeCompare(b.dir, 'zh');
      });

      const tbody = $('act-plan-tbody');
      if (!tbody) return;
      tbody.innerHTML = filtered.length ? filtered.map(it => {
        const href = `#/project/${enc(name)}/activity/${enc(it.dir)}`;
        return `<tr>
          <td class="num${it.isExtra ? ' muted' : ''}"${it.driftTip ? ` title="${esc(it.driftTip)}"` : ''}>${esc(it.shownSeq)}</td>
          <td>
            <div class="cell-primary">${it.exists ? `<a href="${href}">${esc(it.dir)}</a>` : esc(it.dir)}</div>
            ${it.code ? `<div class="cell-sub mono">${esc(it.code)}</div>` : ''}
          </td>
          <td class="nowrap">${it.det ? statusBadge(it.det.status) : '<span class="badge muted">待初始化</span>'}</td>
          <td class="nowrap">${it.det ? checkBadge(it.det.check) : '<span class="badge muted">—</span>'}</td>
          <td class="nowrap">${it.exists ? `<a class="btn sm" href="${href}">进入工作台</a>` : '<span class="muted" style="font-size:12px">待建目录</span>'}</td>
        </tr>`;
      }).join('') : `<tr><td colspan="5">${empty('没有匹配的活动')}</td></tr>`;
      const cntEl = $('act-filter-count');
      if (cntEl) cntEl.textContent = `${filtered.length} / ${items.length} 项`;
    };

    requestAnimationFrame(() => {
      renderPlanRows();
      ['act-filter-q', 'act-filter-status', 'act-filter-check', 'act-sort'].forEach(id => {
        const elNode = $(id);
        if (!elNode) return;
        elNode.addEventListener(id === 'act-filter-q' ? 'input' : 'change', renderPlanRows);
      });
    });
  } else if (view === 'disk') {
    const rows = existing.map((dir, i) => {
      const det = details[dir];
      const fileCount = det ? (det.files || []).length + (det.dirs || []).length : '—';
      const href = `#/project/${enc(name)}/activity/${enc(dir)}`;
      return `<tr>
        <td class="num">${i + 1}</td>
        <td>
          <div class="cell-primary"><a href="${href}">${esc(dir)}</a></div>
          ${det && det.code ? `<div class="cell-sub mono">${esc(det.code)}</div>` : ''}
        </td>
        <td class="nowrap">${det ? statusBadge(det.status) : '<span class="badge muted">—</span>'}</td>
        <td class="nowrap">${det ? checkBadge(det.check) : '<span class="badge muted">—</span>'}</td>
        <td class="num">${esc(fileCount)}</td>
        <td class="nowrap"><a class="btn sm" href="${href}">进入工作台</a></td>
      </tr>`;
    }).join('');
    body = `
      <div class="table-toolbar">
        <div class="seg-control">${subTabs}</div>
        <span class="muted toolbar-count">共 ${existing.length} 个活动文件夹</span>
      </div>
      <div class="table-wrap"><table>
        <thead><tr><th class="num" style="width:46px">#</th><th>活动目录 / 编号</th><th style="width:110px">状态</th><th style="width:120px">核对</th><th class="num" style="width:76px">条目</th><th style="width:108px">操作</th></tr></thead>
        <tbody>${rows || `<tr><td colspan="6">${empty('还没有已创建的活动文件夹')}</td></tr>`}</tbody>
      </table></div>`;
  } else {
    const chipList = (arr, isMissing) => arr.length
      ? `<div class="chips">${arr.map(d => isMissing
        ? `<span class="chip">${esc(d)}</span>`
        : `<a class="chip" href="#/project/${enc(name)}/activity/${enc(d)}">${esc(d)}</a>`).join('')}</div>`
      : '<div class="muted" style="font-size:13px">无差异</div>';
    body = `
      <div class="table-toolbar">
        <div class="seg-control">${subTabs}</div>
      </div>
      <div class="diff-grid">
        <div class="diff-card">
          <div class="card-head">
            <h3>待初始化目录（指标已规划）</h3>
            ${badge(`${missing.length} 项`, missing.length ? 'warn' : 'ok')}
          </div>
          ${chipList(missing, true)}
          ${canWrite() && missing.length ? '<div style="margin-top:12px"><button class="btn primary sm" data-act="open-split">按指标初始化目录</button></div>' : ''}
        </div>
        <div class="diff-card">
          <div class="card-head">
            <h3>指标外补充目录</h3>
            ${badge(`${extra.length} 项`, 'muted')}
          </div>
          ${chipList(extra, false)}
          <div class="hint" style="margin-top:10px">这些活动不在项目指标自动拆分结果中，通常为临时新增场次。</div>
        </div>
      </div>`;
  }

  const wsStats = computeStatsFromDetails(data, details);
  $('view').innerHTML = renderProjectWorkspaceShell(proj, data, 'activities', `<div class="card pad0">${body}</div>`, wsStats);
}

export async function openSplitModal() {
  const name = (actCtx && actCtx.projectName) || parseHash().parts[1];
  if (!name) return;
  const pre = await api(`/projects/${enc(name)}/activities/split`, {
    method: 'POST', body: { dry_run: true },
  });
  const create = pre.would_create || [];
  const skip = pre.would_skip || [];
  const listHtml = arr => arr.length
    ? `<div class="chips">${arr.map(d => `<span class="chip">${esc(d)}</span>`).join('')}</div>`
    : '<div class="muted">无</div>';
  openModal('按指标初始化目录 · 预演', `
    <div class="notice blue">预演不会修改任何文件。确认后仅补建缺失的活动目录，已有目录自动跳过。</div>
    <div class="section-title">将新建（${create.length}）</div>${listHtml(create)}
    <div class="section-title">已存在，跳过（${skip.length}）</div>${listHtml(skip)}
  `, `<button class="btn" data-close-modal>取消</button>
      <button class="btn primary" data-act="split-create" data-project="${esc(name)}" ${create.length ? '' : 'disabled'}>
        ${create.length ? `确认创建 ${create.length} 个目录` : '无需创建'}
      </button>`);
}
