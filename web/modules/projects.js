// 社工管理界面 · 拆分模块 projects.js（原生 ES Module）
import { renderChecklistHtml } from './activity.js';
import { parseHash } from './project-wizard.js';
import { canWrite, openModal, pageHead, setTitle } from './shell.js';
/* ============================================================
 * 1. 仪表盘
 * ============================================================ */
export async function pageDashboard() {
  setTitle('工作台总览');
  $('view').innerHTML = loading();
  const [d, peopleStats] = await Promise.all([
    api('/dashboard'),
    api('/people/stats').catch(() => null),   // 通讯录是附加模块，取不到不影响总览
  ]);
  const ps = d.projects || [];
  const total = ps.reduce((s, p) => s + Number(p.activity_total || 0), 0);
  const done = ps.reduce((s, p) => s + Number(p.activity_complete || 0), 0);
  const pending = Math.max(0, total - done);
  const overallPct = total ? Math.round(done / total * 100) : 0;

  const cards = ps.map(p => {
    const t = Number(p.activity_total || 0);
    const c = Number(p.activity_complete || 0);
    const ap = Number(p.approved_count || 0);
    const pct = t ? Math.round(c / t * 100) : 0;
    const pillCls = pct === 100 && t > 0 ? 'ok' : pct >= 50 ? 'warn' : '';
    const budgetPart = p.budget_total != null ? ` · 预算 ¥${esc(String(p.budget_total))}` : '';
    const duePart = p.days_left != null
      ? (p.days_left < 0 ? ` · 超期 ${Math.abs(p.days_left)} 天` : ` · 剩 ${p.days_left} 天`)
      : '';
    return `<div class="proj-card-v2">
      <div class="proj-card-top">
        <div>
          <a class="name" href="#/project/${enc(p.name)}/activities">${esc(projectShort(p))}</a>
          <div class="meta">${esc(p.name)}${budgetPart}${duePart}</div>
        </div>
        <span class="pill ${pillCls}">${pct}%</span>
      </div>
      <div class="bar"><i style="width:${pct}%"></i></div>
      <div class="proj-card-foot">
        <span class="muted">完整 <b>${c}</b>/${t} · 督导通过 <b>${ap}</b></span>
        <div class="proj-card-links">
          <a class="btn ghost sm" href="#/project/${enc(p.name)}">概览</a>
          <a class="btn sm" href="#/project/${enc(p.name)}/activities">活动列表 →</a>
        </div>
      </div>
    </div>`;
  }).join('');

  const alerts = (d.alerts || []).slice(0, 8);
  const alertsHtml = alerts.length
    ? `<div class="card alert-card">
        <div class="card-head"><h3>履约与审阅预警</h3><span class="badge warn">${alerts.length} 条</span></div>
        <div class="alert-list">${alerts.map(a => {
          const href = a.activity
            ? `#/project/${enc(a.project)}/activity/${enc(a.activity)}`
            : `#/project/${enc(a.project)}`;
          const cls = a.level === 'high' ? 'err' : a.level === 'warn' ? 'warn' : 'muted';
          const tag = a.level === 'high' ? '紧急' : a.level === 'warn' ? '预警' : '待审';
          return `<a class="alert-row" href="${href}"><span class="badge ${cls}">${tag}</span><span>${esc(a.message)}</span></a>`;
        }).join('')}</div>
      </div>`
    : '';

  const pdue = peopleStats && peopleStats.follow_due !== undefined
    ? Number(peopleStats.follow_due || 0) : 0;
  const pstale = peopleStats && peopleStats.overdue !== undefined ? Number(peopleStats.overdue || 0) : 0;
  const peopleHtml = (pdue || pstale)
    ? `<div class="card alert-card"><div class="card-head"><h3>人员跟进提醒</h3><a class="btn sm" href="#/people">去通讯录 →</a></div>
        <div class="alert-list">
          ${pdue ? `<a class="alert-row" href="#/people"><span class="badge warn">待跟进</span><span>${pdue} 人到了约定的跟进日期</span></a>` : ''}
          ${pstale ? `<a class="alert-row" href="#/people"><span class="badge warn">久未联系</span><span>${pstale} 位居民超过 ${esc(String(peopleStats.overdue_days))} 天没有联系记录</span></a>` : ''}
        </div></div>`
    : '';

  const recent = (d.recent || []).slice(0, 8).map(r => `<a class="recent-item" href="#/project/${enc(r.project)}/activity/${enc(r.activity)}">
      <div class="t"><b>${esc(r.activity)}</b><span>${esc(projectShort(ps.find(p => p.name === r.project) || { name: r.project }))}</span></div>
      ${statusBadge(r.status)}
      <div class="when">${esc(fmtTime(r.mtime))}</div>
    </a>`).join('');

  $('view').innerHTML = `
    <div class="dash-hero card">
      <div>
        <div class="dash-kicker">今日工作台 · 社工项目材料</div>
        <h2>欢迎回来，${esc(me ? me.username : '')}</h2>
        <p class="muted">当前共管理 ${ps.length} 个项目、${total} 场活动，整体材料完备率 ${overallPct}%。</p>
      </div>
      <div class="dash-hero-actions">
        ${canWrite() ? '<button class="btn primary" data-act="open-newproject">+ 新建项目</button>' : ''}
        <a class="btn" href="#/kb">知识中心</a>
        <a class="btn" href="#/sync">自动化中心</a>
      </div>
    </div>

    <div class="kpi-strip">
      <div class="kpi-cell"><span class="k">在手项目</span><strong class="v">${ps.length}</strong></div>
      <div class="kpi-cell"><span class="k">活动总数</span><strong class="v">${total}</strong></div>
      <div class="kpi-cell"><span class="k">已完整活动</span><strong class="v ok">${done}<small style="font-size:13px;font-weight:500"> (${overallPct}%)</small></strong></div>
      <div class="kpi-cell"><span class="k">待完善活动</span><strong class="v ${pending ? 'warn' : ''}">${pending}</strong></div>
    </div>

    <div class="dash-grid">
      <div class="card">
        <div class="card-head">
          <h3>活跃项目与进度</h3>
          <span class="muted">点击项目进入活动材料工作台</span>
        </div>
        ${cards ? `<div class="proj-grid-v2">${cards}</div>` : empty('还没有项目')}
      </div>

      <div class="dash-side">
        ${alertsHtml}
        ${peopleHtml}
        <div class="card">
          <div class="card-head"><h3>最近活动动态</h3><span class="muted">最新修改</span></div>
          ${recent ? `<div class="recent-list">${recent}</div>` : empty('暂无改动记录')}
        </div>
      </div>
    </div>`;
}

/* ============================================================
 * 2. 项目概览
 * ============================================================ */
export async function pageProject(name) {
  setTitle('项目概览');
  $('view').innerHTML = loading();
  const [proj, acts, projCheck] = await Promise.all([
    api('/projects/' + enc(name)),
    api(`/projects/${enc(name)}/activities`),
    // 项目级核对失败不该拖垮整个项目页
    api(`/projects/${enc(name)}/check`).catch(() => null),
  ]);
  const d = proj.data || {};
  const p = d.project || {};
  const parties = d.parties || {};
  const staff = d.staff || {};
  const budget = d.budget || {};
  // period 在 project 下（项目 yaml 的 project.period.start/end），
  // 不是顶层 d.period —— 原来读错层级，项目周期恒显示「—」（E2E-3 发现）
  const period = p.period || d.period || {};
  const planned = acts.planned || [];
  const existing = acts.existing || [];
  const missing = acts.missing || [];
  const extra = acts.extra || [];

  const indicators = (d.indicators || []).map((ind, i) => `<tr>
      <td class="nowrap">${esc(ind.code || String(i + 1))}</td>
      <td>${esc(ind.strategy || '')}</td>
      <td>${esc(ind.name || '')}</td>
      <td>${esc(ind.target || '')}</td>
      <td class="num">${esc(ind.count || 1)}</td>
      <td class="num">${esc(ind.budget ?? '')}</td>
    </tr>`).join('');

  const kv = (k, v) => `<div class="kv-row"><span class="k">${esc(k)}</span><span class="v">${v}</span></div>`;

  $('view').innerHTML = `
    <div class="crumb"><a href="#/dashboard">仪表盘</a> / 项目</div>
    ${pageHead(projectShort(proj), esc(p.name || name), `
      <a class="btn" href="#/project/${enc(name)}/activities">活动列表</a>
      <button class="btn" data-act="export-proj-pack" data-project="${esc(name)}">📦 导出验收包</button>
      <button class="btn" data-act="open-projfile" data-project="${esc(name)}"
        ${canWrite() ? '' : 'disabled title="需 editor/admin"'}>上传项目资料</button>
      ${isAdmin() ? `<button class="btn ghost" data-act="open-perm-audit" data-project="${esc(name)}">🛡 权限审计</button>` : ''}
      <a class="btn primary" href="#/project/${enc(name)}/activities?view=plan">按指标建目录</a>`)}
    <div class="stats">
      <div class="stat"><div class="k">计划活动</div><div class="v">${planned.length}</div></div>
      <div class="stat"><div class="k">磁盘已有</div><div class="v">${existing.length}</div></div>
      <div class="stat"><div class="k">缺目录</div><div class="v">${missing.length}</div></div>
      <div class="stat"><div class="k">多出目录</div><div class="v">${extra.length}</div></div>
    </div>
    <div class="card">
      <div class="card-head"><h3>项目主数据</h3></div>
      <div class="kv">
        ${kv('目录名', `<span class="mono">${esc(name)}</span>`)}
        ${kv('项目简称', esc(p.short || name))}
        ${kv('项目类别', esc(p.category || '—'))}
        ${kv('项目级别', esc(p.level || '—'))}
        ${kv('项目周期', esc([period.start, period.end].filter(Boolean).join(' ～ ') || '—'))}
        ${kv('立项社区', esc((parties.funder || {}).name || '—'))}
        ${kv('执行机构', esc((parties.executer || {}).name || '—'))}
        ${kv('项目负责人', esc((staff.leader || {}).name || '—'))}
        ${kv('预算总额', esc(budget.total != null ? budget.total : '—'))}
        ${kv('项目编号规则', `<span class="mono">${esc(projectCodeHint(p))}</span>`)}
      </div>
    </div>
    <div class="card checklist pad0">
      <div class="card-head" style="padding:14px 14px 0"><h3>项目级核对</h3>
        <span class="muted">19 项 · 依据项目管理目录</span></div>
      <div>${projCheck ? renderChecklistHtml(projCheck) : empty('项目级核对不可用')}</div>
      <div class="check-sum">${projCheck ? checkSummary(projCheck) : ''}</div>
    </div>
    <div class="card pad0">
      <div class="card-head" style="padding:16px 16px 0"><h3>量化指标</h3><span class="muted">指标决定活动目录拆分</span></div>
      <div class="table-wrap">
        <table>
          <thead><tr><th>编号</th><th>策略</th><th>指标</th><th>目标</th><th class="num">期数</th><th class="num">预算</th></tr></thead>
          <tbody>${indicators || `<tr><td colspan="6">${empty('项目 yaml 里没有 indicators')}</td></tr>`}</tbody>
        </table>
      </div>
    </div>`;
}

/* ============================================================
 * 3. 活动列表
 * ============================================================ */
export async function pageActivities(name, params) {
  setTitle('活动列表');
  const view = ['plan', 'disk', 'diff'].includes(params.get('view')) ? params.get('view') : 'plan';
  $('view').innerHTML = loading();
  const data = await api(`/projects/${enc(name)}/activities`);
  const planned = data.planned || [];
  const existing = data.existing || [];
  const missing = data.missing || [];
  const extra = data.extra || [];

  // 每个已有目录取一次详情（编号 / 状态 / 核对）
  const details = {};
  await Promise.all(existing.map(async dir => {
    try { details[dir] = await api(`/projects/${enc(name)}/activities/${enc(dir)}`); }
    catch (e) { details[dir] = null; }
  }));

  const tabs = [['plan', '计划列表'], ['disk', '磁盘实际'], ['diff', '差异']].map(([k, label]) =>
    `<button data-act="act-view" data-view="${k}" class="${view === k ? 'active' : ''}">${label}</button>`).join('');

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
        ? `计划序号 ${planSeq}，磁盘沿用历史序号 ${diskSeq}` : '';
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
        checkDone: !!(det && det.check && det.check.passed === det.check.total && det.check.total > 0),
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
        driftTip: '磁盘目录（未在指标中配置）',
        det,
        code: (det && det.code) || '',
        status: det ? String(det.status || 'created') : '',
        checkDone: !!(det && det.check && det.check.passed === det.check.total && det.check.total > 0),
      });
    });

    const drift = planned.filter(i => i.existing && seqOf(i.existing) !== String(i.seq).padStart(2, '0')).length;
    const statusOpts = [...new Set(items.map(i => i.status).filter(Boolean))].sort();
    body = `
      <div class="toolbar" style="display:flex;flex-wrap:wrap;gap:8px;margin:10px 0 12px;align-items:center">
        <input id="act-filter-q" type="search" placeholder="搜索目录名或编号..." style="min-width:200px;flex:1" />
        <select id="act-filter-status">
          <option value="">全部状态</option>
          ${statusOpts.map(s => `<option value="${esc(s)}">${s === '__missing__' ? '未建目录' : esc(s)}</option>`).join('')}
        </select>
        <select id="act-filter-check">
          <option value="">全部核对</option>
          <option value="done">核对已齐</option>
          <option value="todo">待补齐</option>
        </select>
        <select id="act-sort">
          <option value="seq-asc" selected>按序号 ↑</option>
          <option value="seq-desc">按序号 ↓</option>
          <option value="plan">按指标顺序</option>
          <option value="code-asc">按活动编号 ↑</option>
        </select>
        <span id="act-filter-count" class="muted" style="font-size:12px"></span>
      </div>
      <div class="table-wrap"><table>
        <thead><tr><th class="num">序号</th><th>目录名</th><th>编号</th><th>状态</th><th>核对状态</th><th>操作</th></tr></thead>
        <tbody id="act-plan-tbody"></tbody>
      </table></div>
      ${drift ? `<div class="hint" style="padding:10px 12px">${drift} 项沿用了历史目录序号（与指标顺序不一致），已按活动名对齐；序号列显示磁盘实际编号。</div>` : ''}
      ${extra.length ? '<div class="hint" style="padding:10px 12px">带提示图标的序号为磁盘上多出的目录（指标中未配置）。</div>' : ''}`;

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
          <td>${it.exists ? `<a href="${href}">${esc(it.dir)}</a>` : esc(it.dir)}</td>
          <td class="mono">${it.code ? esc(it.code) : '—'}</td>
          <td>${it.det ? statusBadge(it.det.status) : '<span class="badge muted">未建目录</span>'}</td>
          <td>${it.det ? checkBadge(it.det.check) : '<span class="badge muted">—</span>'}</td>
          <td class="nowrap">${it.exists ? `<a class="btn sm" href="${href}">打开</a>` : '<span class="muted">未建目录</span>'}</td>
        </tr>`;
      }).join('') : `<tr><td colspan="6">${empty('没有匹配的活动')}</td></tr>`;
      const cntEl = $('act-filter-count');
      if (cntEl) cntEl.textContent = `显示 ${filtered.length} / ${items.length} 项`;
    };

    requestAnimationFrame(() => {
      renderPlanRows();
      ['act-filter-q', 'act-filter-status', 'act-filter-check', 'act-sort'].forEach(id => {
        const el = $(id);
        if (!el) return;
        el.addEventListener(id === 'act-filter-q' ? 'input' : 'change', renderPlanRows);
      });
    });
  } else if (view === 'disk') {
    const rows = existing.map((dir, i) => {
      const det = details[dir];
      const fileCount = det ? (det.files || []).length + (det.dirs || []).length : '—';
      return `<tr>
        <td class="num">${i + 1}</td>
        <td><a href="#/project/${enc(name)}/activity/${enc(dir)}">${esc(dir)}</a></td>
        <td class="mono">${det && det.code ? esc(det.code) : '—'}</td>
        <td>${det ? statusBadge(det.status) : '<span class="badge muted">—</span>'}</td>
        <td>${det ? checkBadge(det.check) : '<span class="badge muted">—</span>'}</td>
        <td class="num">${esc(fileCount)}</td>
        <td class="nowrap"><a class="btn sm" href="#/project/${enc(name)}/activity/${enc(dir)}">打开</a></td>
      </tr>`;
    }).join('');
    body = `<div class="table-wrap"><table>
      <thead><tr><th class="num">#</th><th>目录名</th><th>编号</th><th>状态</th><th>核对状态</th><th class="num">顶层条目</th><th>操作</th></tr></thead>
      <tbody>${rows || `<tr><td colspan="7">${empty('活动目录下还没有子目录')}</td></tr>`}</tbody>
    </table></div>`;
  } else {
    const list = (arr, cls, label) => arr.length
      ? `<div class="chips">${arr.map(d => `<a class="chip" href="#/project/${enc(name)}/activity/${enc(d)}">${esc(d)}</a>`).join('')}</div>`
      : `<div class="muted">无</div>`;
    body = `<div class="card">
        <div class="card-head"><h3>计划有、磁盘没有</h3><span class="badge warn">${missing.length} 项</span></div>
        ${list(missing)}
        <div class="hint" style="margin-top:8px">可点右上角「按指标建目录」补齐。</div>
      </div>
      <div class="card">
        <div class="card-head"><h3>磁盘有、计划没有</h3><span class="badge muted">${extra.length} 项</span></div>
        ${list(extra)}
        <div class="hint" style="margin-top:8px">这些目录不在 indicators 拆分结果里，请人工确认是否保留。</div>
      </div>`;
  }

  $('view').innerHTML = `
    <div class="crumb"><a href="#/dashboard">仪表盘</a> / <a href="#/project/${enc(name)}">${esc(name)}</a> / 活动</div>
    ${pageHead('活动列表', `项目：${esc(name)} · 计划 ${planned.length} 项 / 磁盘 ${existing.length} 项`,
      canWrite() ? `<button class="btn" data-act="open-create-act" data-project="${esc(name)}">+ 单场新建</button>
        <button class="btn ghost" data-act="do-backfill-code" data-project="${esc(name)}">编号批量回填</button>
        <button class="btn primary" data-act="open-split">按指标建目录</button>` : '')}
    <div class="card">
      <div class="tabs">${tabs}</div>
      ${body}
    </div>`;
}

export async function openSplitModal() {
  const name = (actCtx && actCtx.projectName) || parseHash().parts[1];
  if (!name) return;
  const pre = await api(`/projects/${enc(name)}/activities/split`, {
    method: 'POST', body: { dry_run: true },
  });
  const create = pre.would_create || [];
  const skip = pre.would_skip || [];
  const listHtml = (arr, cls) => arr.length
    ? `<div class="chips">${arr.map(d => `<span class="chip">${esc(d)}</span>`).join('')}</div>`
    : '<div class="muted">无</div>';
  openModal('按指标建目录 · 预演', `
    <div class="notice blue">预演不会写磁盘。确认后只创建缺失的目录，已存在的目录会跳过。</div>
    <div class="section-title">将新建（${create.length}）</div>${listHtml(create)}
    <div class="section-title">已存在，跳过（${skip.length}）</div>${listHtml(skip)}
  `, `<button class="btn" data-close-modal>取消</button>
      <button class="btn primary" data-act="split-create" data-project="${esc(name)}" ${create.length ? '' : 'disabled'}>
        ${create.length ? `确认创建 ${create.length} 个目录` : '无需创建'}
      </button>`);
}
