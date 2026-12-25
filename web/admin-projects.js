/* ============================================================
 * 项目管理（仅 admin）：#/admin/projects
 *
 * 新建沿用「上传项目书」向导（app.js 的 openNewProjectModal）；
 * 本页负责：项目列表 + 按类别分组筛选 + 修改 yaml 关键字段 + 删除。
 *
 * 删除是「移到 <root>/.trash/projects/」不是物理删除，恢复方式是把
 * 目录移回 projects/（yaml 一起搬走）。改名不在本页做：改目录名会
 * 连带改 Cognee 数据集名，风险大。
 * ============================================================ */
let apCache = null;      // 归一化后的行：[{raw,name,short,category,...}]

function apRows(d) {
  return ((d && d.items) || [])
    .filter(it => it.name && !it.name.startsWith('.'))
    .map(it => {
      const y = (it && it.data) || {};
      const p = y.project || {}, party = y.parties || {};
      const staff = y.staff || {};
      const leader = staff.leader || {};
      const sw = staff.social_worker || {};
      const period = p.period || {};
      return {
        raw: it, name: it.name, has_config: !!it.has_config,
        short: p.short || it.name,
        category: p.category || '',
        level: p.level || '',
        funder: (party.funder || {}).name || '',
        executer: (party.executer || {}).name || '',
        leader: leader.name || '', phone: leader.phone || '',
        social_worker: sw.name || '',
        start: period.start || '', end: period.end || '',
        budget: (y.budget || {}).total ?? '',
      };
    });
}

async function pageAdminProjects(params) {
  setTitle('项目管理');
  if (!isAdmin()) { $('view').innerHTML = empty('需要 admin 权限'); return; }
  const cat = (params && params.get && params.get('cat')) || '';
  $('view').innerHTML = loading();
  const d = await api('/projects');
  apCache = apRows(d);

  const cats = [...new Set(apCache.map(x => x.category).filter(Boolean))].sort();
  const noneCount = apCache.filter(x => !x.category).length;
  const shown = cat === '__none' ? apCache.filter(x => !x.category)
              : cat ? apCache.filter(x => x.category === cat) : apCache;

  const chip = (label, key, n) => `<a class="chip${cat === key ? ' on' : ''}"
      href="#/admin/projects${key ? '?cat=' + enc(key) : ''}">${esc(label)} <b>${n}</b></a>`;
  const chips = [
    chip('全部', '', apCache.length),
    ...cats.map(c => chip(c, c, apCache.filter(x => x.category === c).length)),
    noneCount ? chip('未分类', '__none', noneCount) : '',
  ].join('');

  const rows = shown.map(r => `<tr>
      <td>
        <a href="#/project/${enc(r.name)}/activities"><b>${esc(r.short)}</b></a>
        <div class="muted mono" style="font-size:12px">${esc(r.name)}</div>
      </td>
      <td>${r.category ? `<span class="badge info">${esc(r.category)}</span>` : '<span class="badge muted">未分类</span>'}
        <div class="muted" style="font-size:12px">${esc(r.level || '—')}</div></td>
      <td>${esc(r.start || '—')} ～ ${esc(r.end || '—')}</td>
      <td>${esc(r.leader || '—')}${r.phone ? `<div class="muted mono" style="font-size:12px">${esc(r.phone)}</div>` : ''}${r.social_worker ? `<div class="muted" style="font-size:12px">执行：${esc(r.social_worker)}</div>` : ''}</td>
      <td class="nowrap">
        <button class="btn sm" data-act="ap-edit" data-name="${esc(r.name)}">编辑</button>
        <a class="btn sm" href="#/admin/users?grant=${enc(r.name)}">授权</a>
        <button class="btn sm danger" data-act="ap-del" data-name="${esc(r.name)}">删除</button>
      </td>
    </tr>`).join('');

  $('view').innerHTML = `
    ${pageHead('系统管理', `${apCache.length} 个项目 · 仅 admin 可见`,
      '<button class="btn primary" data-act="open-newproject">+ 新建项目</button>')}
    <div class="ws-tabs admin-tabs" role="tablist">
      <a class="ws-tab active" href="#/admin/projects" role="tab" aria-selected="true">项目管理</a>
      <a class="ws-tab" href="#/admin/users" role="tab" aria-selected="false">用户与权限</a>
      <a class="ws-tab" href="#/admin/audit" role="tab" aria-selected="false">AI 看板与审计</a>
    </div>
    <div class="card">
      <div class="card-head"><h3>按类别筛选</h3><span class="muted">点类别只看该分类</span></div>
      <div class="chips">${chips}</div>
      <div class="hint" style="margin-top:8px">新建走「上传项目书」向导（自动解析立项单位/负责人/指标）。
        修改只动 yaml 的展示字段，不改目录名、不动活动与原件。删除是移到 .trash，可人工恢复。</div>
    </div>
    <div class="card pad0">
      <div class="card-head" style="padding:16px 16px 0"><h3>项目列表</h3>
        <span class="muted">${shown.length} / ${apCache.length}</span></div>
      <div class="table-wrap"><table>
        <thead><tr><th>项目 / 目录</th><th>类别 / 级别</th><th>周期</th><th>负责人 / 执行社工</th><th>操作</th></tr></thead>
        <tbody>${rows || `<tr><td colspan="5">${empty('没有符合条件的项目')}</td></tr>`}</tbody>
      </table></div>
    </div>`;
}

function apField(id, label, value, ph = '') {
  return `<div class="field"><span>${esc(label)}</span>
    <input id="${id}" value="${esc(value == null ? '' : String(value))}" placeholder="${esc(ph)}"></div>`;
}

function apEditModal(name) {
  const it = (apCache || []).find(x => x.name === name);
  if (!it) return;
  openModal(`编辑项目 · ${it.short}`, `
    <div class="notice blue">只改项目 yaml 的展示字段；保存会整体重写 yaml（不保留注释与字段顺序）。
      改名/改目录不在本页做（目录名同时是数据集名）。</div>
    <div class="form-grid">
      ${apField('apShort', '项目简称（目录名/数据集名）', it.short)}
      ${apField('apCat', '项目类别', it.category, '如：小区、院落（网格）营建')}
      ${apField('apLevel', '项目级别', it.level, '如：小区（院落）、网格级')}
      ${apField('apFunder', '立项单位', it.funder)}
      ${apField('apExecuter', '申报单位', it.executer)}
      ${apField('apLeader', '项目负责人', it.leader)}
      ${apField('apSocialWorker', '默认执行社工', it.social_worker, '活动未单独指定时使用')}
      ${apField('apPhone', '联系电话', it.phone)}
      ${apField('apStart', '周期开始', it.start, '2026-07-01')}
      ${apField('apEnd', '周期结束', it.end, '2027-02-28')}
      ${apField('apBudget', '预算总额（元）', it.budget)}
    </div>
    <div class="hint" style="margin-top:10px">简称全站唯一；改了简称不影响已有活动，但 Cognee 数据集会按新简称重建。</div>
  `, `<button class="btn" data-close-modal>取消</button>
      <button class="btn primary" data-act="ap-save" data-name="${esc(name)}">保存</button>`, true);
}

async function apSave(name) {
  const it = (apCache || []).find(x => x.name === name);
  if (!it) return;
  const data = JSON.parse(JSON.stringify(it.raw.data || {}));
  const short = ($('apShort') || {}).value.trim();
  if (!short) { toast('简称不能为空', 'warn'); return; }
  const dup = (apCache || []).find(x => x.name !== name && x.short === short);
  if (dup) { toast(`简称「${short}」已被项目「${dup.name}」占用`, 'warn'); return; }

  data.project = data.project || {};
  data.project.short = short;
  data.project.category = ($('apCat') || {}).value.trim();
  data.project.level = ($('apLevel') || {}).value.trim();
  data.project.period = Object.assign({}, data.project.period || {}, {
    start: ($('apStart') || {}).value.trim(),
    end: ($('apEnd') || {}).value.trim(),
  });
  data.parties = data.parties || {};
  data.parties.funder = Object.assign({}, data.parties.funder || {},
    { name: ($('apFunder') || {}).value.trim() });
  data.parties.executer = Object.assign({}, data.parties.executer || {},
    { name: ($('apExecuter') || {}).value.trim() });
  data.staff = data.staff || {};
  data.staff.leader = Object.assign({}, data.staff.leader || {},
    { name: ($('apLeader') || {}).value.trim(), phone: ($('apPhone') || {}).value.trim() });
  const swName = ($('apSocialWorker') || {}).value.trim();
  if (swName) {
    data.staff.social_worker = Object.assign({}, data.staff.social_worker || {},
      { name: swName, role: (data.staff.social_worker && data.staff.social_worker.role) || '执行社工' });
  } else if (data.staff.social_worker) {
    data.staff.social_worker.name = '';
  }
  const budget = ($('apBudget') || {}).value.trim();
  data.budget = data.budget || {};
  if (budget !== '') {
    const n = Number(budget);
    if (!isFinite(n)) { toast('预算总额必须是数字', 'warn'); return; }
    data.budget.total = n;
  }

  await api('/projects/' + encodeURIComponent(name), { method: 'PUT', body: data });
  toast('项目已保存', 'ok');
  closeModal();
  await route();
}

function apDeleteModal(name) {
  const it = (apCache || []).find(x => x.name === name);
  if (!it) return;
  openModal('删除项目 · 确认', `
    <div class="notice" style="border-color:#f3c6c6;background:#fff2f2;color:#8a2020">
      <b>即将删除「${esc(it.short)}」。</b>目录会移到 .trash/projects/，可人工恢复；
      该项目下的活动、原件、索引一起搬走，恢复后继续可用。授权记录保留。
    </div>
    <div class="field" style="margin-top:12px"><span>输入项目目录名确认：<code class="mono">${esc(name)}</code></span>
      <input id="apDelName" placeholder="${esc(name)}" autocomplete="off"></div>
  `, `<button class="btn" data-close-modal>取消</button>
      <button class="btn danger" data-act="ap-del-go" data-name="${esc(name)}">确认删除</button>`);
}

async function apDelete(name) {
  const typed = (($('apDelName') || {}).value || '').trim();
  if (typed !== name) { toast('输入的目录名不一致，未删除', 'warn'); return; }
  const r = await api('/projects/' + encodeURIComponent(name) + '?confirm=' + encodeURIComponent(name),
    { method: 'DELETE' });
  closeModal();
  toast(`已移到 ${r.moved_to || '.trash'}`, 'ok');
  projectsCache = null; projectsPromise = null;
  await route();
}

document.addEventListener('click', async e => {
  const node = e.target.closest('[data-act]');
  if (!node) return;
  const act = node.dataset.act || '';
  if (!act.startsWith('ap-')) return;
  e.preventDefault();
  try {
    if (act === 'ap-edit') { apEditModal(node.dataset.name); return; }
    if (act === 'ap-del') { apDeleteModal(node.dataset.name); return; }
    if (act === 'ap-del-go') { await apDelete(node.dataset.name); return; }
    if (act === 'ap-save') { await apSave(node.dataset.name); return; }
  } catch (err) {
    toast(err.message || '操作失败', 'err');
  }
});
