// 社工管理界面 · 人员通讯录 people.js（原生 ES Module）
//
// 自带事件委托（data-pp 属性），不依赖 events.js。
// 权限与脱敏全部由后端决定：这里只负责按后端返回的字段是否存在来展示，
// 不在前端做任何"藏起来"式的权限判断（viewer 拿不到的字段后端根本不会返回）。
import { canWrite, closeModal, errorState, openModal, pageHead, setTitle } from './shell.js';

const PAGE = 30;
const CATS = [['', '全部类别'], ['resident', '居民'], ['staff', '工作人员'],
  ['volunteer', '志愿者'], ['partner', '合作单位']];
const STATUS_OPTS = [['active', '在册'], ['inactive', '已搬离/离职/归档'], ['all', '全部']];
const SET_STATUS = [['moved', '已搬离'], ['left', '已离职'], ['deceased', '已故'], ['archived', '已归档']];
const PRESETS = [
  ['active', '在册'], ['due', '待跟进'], ['stale', '超30天未联系'],
  ['mine', '我负责的'], ['new', '本周新增'], ['inactive', '已归档'],
];

const st = { q: '', category: '', status: 'active', preset: 'active', project: '', offset: 0,
  items: [], total: 0, stats: null, loadSeq: 0 };

let projectOptions = null;
const formState = { phoneLocked: false };

/* ---------------- 工具 ---------------- */
const D = s => (s ? String(s).slice(0, 10) : '');
function ago(iso) {
  if (!iso) return '从未联系';
  const d = Math.floor((new Date(todayIso()) - new Date(iso)) / 86400000);
  if (d <= 0) return '今天';
  if (d < 31) return `${d} 天前`;
  if (d < 365) return `${Math.floor(d / 30)} 个月前`;
  return `${Math.floor(d / 365)} 年前`;
}
function isDue(p) { return p.next_follow_at && p.next_follow_at <= todayIso(); }
function isStale(p) {
  if (p.category !== 'resident' || p.status !== 'active') return false;
  if (!p.last_contact_at) return true;
  return (new Date(todayIso()) - new Date(p.last_contact_at)) / 86400000 > 30;
}
async function writableProjects() {
  if (projectOptions) return projectOptions;
  let names = [];
  if (isAdmin()) {
    const list = await ensureProjectNames();
    names = list;
  } else {
    names = Object.entries(me.projects || {}).filter(([, a]) => a === 'write').map(([k]) => k);
  }
  projectOptions = names;
  return names;
}
async function ensureProjectNames() {
  try {
    const d = await api('/projects');
    return ((d && d.items) || []).map(p => p.name);
  } catch { return []; }
}
function errMsg(e) { return (e && e.message) || '操作失败'; }

/* ---------------- 列表页 ---------------- */
function presetParams() {
  const q = new URLSearchParams();
  const p = st.preset;
  q.set('status', p === 'inactive' ? 'inactive' : (p === 'active' ? st.status : 'active'));
  if (p === 'due') q.set('follow_due', 'true');
  if (p === 'stale') q.set('overdue', '30');
  if (p === 'mine') q.set('mine', 'true');
  if (p === 'new') q.set('sort', 'new');
  if (p === 'stale') q.set('sort', 'stale');
  if (p === 'due') q.set('sort', 'follow');
  if (st.q) q.set('q', st.q);
  if (st.category) q.set('category', st.category);
  if (st.project) q.set('project', st.project);
  q.set('limit', PAGE);
  q.set('offset', st.offset);
  return q;
}

export async function pagePeople(sub, params) {
  if (sub && /^\d+$/.test(sub)) return pagePerson(Number(sub));
  setTitle('人员通讯录');
  const seq = ++st.loadSeq;
  if (!document.getElementById('ppList')) {
    $('view').innerHTML = loading();
  }
  let stats = null;
  try { stats = await api('/people/stats'); } catch (e) { $('view').innerHTML = errorState(e); return; }
  if (seq !== st.loadSeq) return;
  st.stats = stats;
  renderShell();
  await loadList(true);
}

function statCards(s) {
  const card = (k, v, preset, warn) =>
    `<button type="button" class="stat pp-stat${st.preset === preset ? ' on' : ''}${warn && v ? ' warn' : ''}" data-pp="preset" data-v="${preset}">
      <div class="k">${k}</div><div class="v">${v}</div></button>`;
  const hasContact = s.follow_due !== undefined;
  return `<div class="stats pp-stats">
    ${card('在册总数', s.active_total, 'active')}
    ${hasContact ? card('待跟进', s.follow_due, 'due', true) : ''}
    ${hasContact ? card(`超${s.overdue_days}天未联系`, s.overdue, 'stale', true) : ''}
    ${card('本周新增', s.new_this_week, 'new')}
    ${card('已归档', s.archived_total, 'inactive')}
  </div>`;
}

function renderShell() {
  const s = st.stats;
  const write = canWrite();
  const presets = PRESETS.filter(([k]) => (s.follow_due !== undefined) || !['due', 'stale', 'mine'].includes(k));
  $('view').innerHTML = `
    ${pageHead('人员通讯录', '居民 · 工作人员 · 志愿者 · 合作单位。电话默认脱敏，查看完整号码会留痕。',
      `${write ? '<button class="btn primary" data-pp="new">+ 新增</button> <button class="btn" data-pp="import">导入名单</button>' : ''}
       ${isAdmin() ? '<button class="btn" data-pp="export">导出</button>' : ''}`)}
    <div id="ppStats">${statCards(s)}</div>
    <div class="card pp-bar">
      <input id="ppQ" type="search" placeholder="搜姓名 / 楼栋 / 电话尾号 / 标签 / 单位…" value="${esc(st.q)}" autocomplete="off">
      <select id="ppCat">${CATS.map(([v, l]) => `<option value="${v}"${st.category === v ? ' selected' : ''}>${l}</option>`).join('')}</select>
      <select id="ppProj"><option value="">全部项目</option>${Object.keys(me.projects || {}).map(p => `<option value="${esc(p)}"${st.project === p ? ' selected' : ''}>${esc(p)}</option>`).join('')}</select>
    </div>
    <div class="pp-presets" id="ppPresets">${presets.map(([k, l]) => `<button type="button" class="pp-chip${st.preset === k ? ' on' : ''}" data-pp="preset" data-v="${k}">${l}</button>`).join('')}</div>
    <div id="ppList" class="pp-list">${loading()}</div>
    <div id="ppMore" class="pp-more"></div>`;
}

async function loadList(reset) {
  if (reset) st.offset = 0;
  const seq = ++st.loadSeq;
  let r;
  try { r = await api('/people?' + presetParams().toString()); } catch (e) {
    const box = document.getElementById('ppList');
    if (box) box.innerHTML = errorState(e);
    return;
  }
  if (seq !== st.loadSeq) return;
  st.items = reset ? r.items : st.items.concat(r.items);
  st.total = r.total;
  paintList();
}

function paintList() {
  const box = document.getElementById('ppList');
  if (!box) return;
  box.innerHTML = st.items.length
    ? st.items.map(personRow).join('')
    : empty(st.q ? '没有找到匹配的人' : '这里还没有人，点右上角「+ 新增」或「导入名单」');
  const more = document.getElementById('ppMore');
  if (more) {
    more.innerHTML = st.items.length < st.total
      ? `<button class="btn" data-pp="more">加载更多（${st.items.length}/${st.total}）</button>`
      : (st.total ? `<span class="muted">共 ${st.total} 人</span>` : '');
  }
}

function personRow(p) {
  const flags = [];
  if (p.status !== 'active') flags.push(`<span class="badge muted">${esc(p.status_label)}</span>`);
  if (isDue(p)) flags.push('<span class="badge warn">待跟进</span>');
  else if (isStale(p)) flags.push('<span class="badge warn">久未联系</span>');
  const sub = [p.address_building, p.org && (p.org + (p.position ? ' · ' + p.position : ''))]
    .filter(Boolean).map(esc).join(' · ');
  return `<a class="pp-row" href="#/people/${p.id}">
    <span class="pp-avatar cat-${esc(p.category)}">${esc((p.name || '?').slice(0, 1))}</span>
    <span class="pp-main">
      <span class="pp-name">${esc(p.name)} <span class="badge">${esc(p.category_label)}</span> ${flags.join(' ')}</span>
      <span class="pp-sub">${sub || '<span class="muted">未填楼栋/单位</span>'}</span>
      ${p.tags && p.tags.length ? `<span class="pp-tags">${p.tags.map(t => `<span class="pp-tag">${esc(t)}</span>`).join('')}</span>` : ''}
    </span>
    <span class="pp-side">
      <span class="pp-phone">${esc(p.phone_masked || '—')}</span>
      <span class="muted">${esc(ago(p.last_contact_at))}</span>
    </span>
  </a>`;
}

/* ---------------- 详情页 ---------------- */
let cur = null;

async function pagePerson(id) {
  setTitle('人员详情');
  $('view').innerHTML = loading();
  let p;
  try { p = await api(`/people/${id}`); } catch (e) {
    $('view').innerHTML = errorState(e);
    return;
  }
  cur = p;
  renderPerson();
}

function kv(label, val) {
  return val ? `<div class="pp-kv"><span>${label}</span><b>${esc(val)}</b></div>` : '';
}

function renderPerson() {
  const p = cur;
  const write = canWrite() && p.can_write;
  const contact = p.traits !== undefined;       // 后端只对 editor 以上返回 L2 字段
  const acts = (p.activities || []).map(a =>
    `<a class="pp-act" href="#/project/${enc(a.project)}/activity/${enc(a.activity_dir)}">${esc(a.activity_dir)}<small>${esc(a.project)}${a.role === 'organizer' ? ' · 组织' : ''}</small></a>`).join('');
  const notes = (p.notes || []).map(n => `<div class="pp-note">
      <div class="pp-note-h"><b>${esc(D(n.noted_at))}</b><span class="muted">${esc(n.author_name || '')}${n.source && n.source !== 'web' ? ' · 来自飞书' : ''}</span>
        ${n.can_edit && write ? `<button class="link-btn" data-pp="note-edit" data-id="${n.id}">修改</button>` : ''}</div>
      <div class="pp-note-t" id="pn${n.id}">${esc(n.content)}</div></div>`).join('');
  $('view').innerHTML = `
    <a class="muted" href="#/people">← 返回通讯录</a>
    ${pageHead(p.name, `${esc(p.category_label)} · ${esc(p.status_label)}${p.status_reason ? '（' + esc(p.status_reason) + '）' : ''}`,
      write ? `<button class="btn" data-pp="edit">编辑</button>
        <button class="btn" data-pp="status">变动/归档</button>
        <button class="btn" data-pp="merge">合并重复</button>
        ${isAdmin() ? '<button class="btn danger" data-pp="delete">彻底删除</button>' : ''}` : '')}
    <div class="pp-grid">
      <div class="card">
        <div class="card-head"><h3>基本信息</h3></div>
        <div class="pp-kv"><span>电话</span><b id="ppPhone">${esc(p.phone_masked || '—')}</b>
          ${p.has_phone && contact && me ? '<button class="btn sm" data-pp="reveal">显示完整号码</button>' : ''}</div>
        ${kv('备用电话', p.phone2_masked)}
        ${kv('楼栋', p.address_building)}${kv('详细住址', p.address_detail)}
        ${kv('单位', p.org)}${kv('岗位', p.position)}
        ${kv('特征', p.traits)}
        ${p.tags && p.tags.length ? `<div class="pp-kv"><span>标签</span><b>${p.tags.map(t => `<span class="pp-tag">${esc(t)}</span>`).join('')}</b></div>` : ''}
        ${kv('所属项目', (p.projects || []).join('、') || '公共库（所有人可见）')}
        ${kv('最后联系', p.last_contact_at ? `${D(p.last_contact_at)}（${ago(p.last_contact_at)}）` : '从未联系')}
        ${contact ? kv('下次跟进', p.next_follow_at ? D(p.next_follow_at) : '') : ''}
        ${contact ? kv('跟进责任人', p.follow_owner_name) : ''}
        ${contact ? '' : '<div class="hint">你的账号是只读权限：看不到电话全号、详细住址和互动记录。</div>'}
      </div>
      <div class="card">
        <div class="card-head"><h3>参与的活动</h3></div>
        ${acts ? `<div class="pp-acts">${acts}</div>` : '<div class="muted">暂无关联活动（在活动详情页可把人加进来）</div>'}
      </div>
    </div>
    ${contact ? `<div class="card">
      <div class="card-head"><h3>互动记录</h3></div>
      ${write ? `<div class="pp-note-new">
        <textarea id="ppNoteText" rows="2" placeholder="这次聊了什么？一句话就行"></textarea>
        <div class="pp-note-ops">
          <label class="muted">日期 <input type="date" id="ppNoteDate" value="${todayIso()}"></label>
          <label class="muted">下次跟进 <input type="date" id="ppNoteNext" value="${p.next_follow_at ? D(p.next_follow_at) : ''}"></label>
          <button class="btn primary" data-pp="note-add">记一笔</button>
        </div></div>` : ''}
      ${notes || empty('还没有互动记录')}
    </div>` : ''}`;
}

/* ---------------- 表单 ---------------- */
async function personForm(p) {
  const projs = await writableProjects();
  const sel = new Set(p ? (p.projects || []) : (st.project ? [st.project] : []));
  let phoneVal = '', phone2Val = '';
  formState.phoneLocked = false;
  if (p && (p.has_phone || p.phone2_masked)) {
    try { const r = await api(`/people/${p.id}/reveal`, { method: 'POST' }); phoneVal = r.phone || ''; phone2Val = r.phone2 || ''; }
    catch { formState.phoneLocked = true; /* 看不到就不改电话 */ }
  }
  const f = (id, label, val = '', extra = '') =>
    `<label class="field"><span>${label}</span><input id="${id}" value="${esc(val)}" ${extra}></label>`;
  openModal(p ? '编辑人员' : '新增人员', `
    <div class="pp-form">
      ${f('pfName', '姓名 *', p ? p.name : '', 'maxlength="50" required')}
      <label class="field"><span>类别</span><select id="pfCat">${CATS.slice(1).map(([v, l]) =>
        `<option value="${v}"${(p ? p.category : 'resident') === v ? ' selected' : ''}>${l}</option>`).join('')}</select></label>
      ${f('pfPhone', '电话', phoneVal, 'inputmode="tel"')}
      ${f('pfPhone2', '备用电话', phone2Val, 'inputmode="tel"')}
      ${f('pfBuilding', '楼栋门牌', p ? p.address_building : '', 'placeholder="如 3栋502"')}
      ${f('pfDetail', '详细住址', p ? p.address_detail : '')}
      ${f('pfOrg', '单位（工作人员/合作单位）', p ? p.org : '')}
      ${f('pfPos', '岗位', p ? p.position : '')}
      ${f('pfTags', '标签（逗号分隔）', p ? (p.tags || []).join('，') : '', 'placeholder="如 独居老人，高龄"')}
      ${f('pfTraits', '特征备注', p ? p.traits : '', 'placeholder="如 戴眼镜、常在楼下下棋"')}
      <label class="field"><span>下次跟进</span><input type="date" id="pfNext" value="${p && p.next_follow_at ? D(p.next_follow_at) : ''}"></label>
      <div class="field"><span>所属项目（决定谁能看到；都不选 = 公共库）</span>
        <div class="pp-checks">${projs.map(n => `<label><input type="checkbox" name="pfProj" value="${esc(n)}"${sel.has(n) ? ' checked' : ''}> ${esc(n)}</label>`).join('') || '<span class="muted">你没有可写的项目，将放入公共库</span>'}</div></div>
      <div class="err" id="pfErr"></div>
    </div>`,
  `<button class="btn" data-close-modal>取消</button> <button class="btn primary" data-pp="form-save" data-id="${p ? p.id : ''}">保存</button>`, true);
}

function readForm() {
  const v = id => document.getElementById(id).value.trim();
  return {
    name: v('pfName'), category: v('pfCat'), phone: v('pfPhone'), phone2: v('pfPhone2'),
    address_building: v('pfBuilding'), address_detail: v('pfDetail'), org: v('pfOrg'),
    position: v('pfPos'), tags: v('pfTags'), traits: v('pfTraits'),
    next_follow_at: v('pfNext') || null,
    projects: els('input[name=pfProj]:checked').map(x => x.value),
  };
}

async function saveForm(id, force) {
  const body = readForm();
  const err = document.getElementById('pfErr');
  err.textContent = '';
  if (!body.name) { err.textContent = '姓名必填'; return; }
  try {
    let r;
    if (id) {
      if (formState.phoneLocked) { delete body.phone; delete body.phone2; }
      r = await api(`/people/${id}`, { method: 'PATCH', body });
    } else {
      r = await api('/people', { method: 'POST', body: { ...body, force: !!force } });
    }
    closeModal();
    toast(id ? '已保存' : '已新增', 'ok');
    projectOptions = null;
    location.hash = `#/people/${r.id}`;
    if (id) { cur = r; renderPerson(); }
  } catch (e) {
    if (e.status === 409 && e.data && e.data.code === 'DUPLICATE') {
      const dups = e.data.duplicates || [];
      err.innerHTML = `<div class="pp-dup"><b>可能已经有这个人了：</b>
        ${dups.map(d => `<a href="#/people/${d.id}" target="_blank">${esc(d.name)} · ${esc(d.address_building || '')} ${esc(d.phone_masked || '')}</a>`).join('<br>')}
        <div style="margin-top:8px"><button class="btn sm" data-pp="form-save" data-id="" data-force="1">确实是另一个人，仍然新增</button></div></div>`;
      return;
    }
    err.textContent = errMsg(e);
  }
}

/* ---------------- 导入 ---------------- */
function openImport() {
  writableProjects().then(projs => {
    openModal('导入名单', `
      <p class="muted">支持 CSV / Excel(.xlsx)。第一行是表头，至少要有「姓名」列；可选列：类别、电话、楼栋、详细住址、单位、岗位、标签、备注、项目。
        <a href="#" data-pp="tpl">下载模板</a></p>
      <label class="field"><span>文件</span><input type="file" id="piFile" accept=".csv,.xlsx,.xlsm"></label>
      <div class="field"><span>默认归属项目（表里没写项目的行用这个；都不选 = 公共库）</span>
        <div class="pp-checks">${projs.map(n => `<label><input type="checkbox" name="piProj" value="${esc(n)}"> ${esc(n)}</label>`).join('')}</div></div>
      <label class="field"><span>遇到重复的人</span><select id="piDup"><option value="skip">跳过</option><option value="create">仍然新增</option></select></label>
      <div id="piOut"></div>`,
    '<button class="btn" data-close-modal>关闭</button> <button class="btn" data-pp="import-run" data-dry="1">先预览</button> <button class="btn primary hidden" id="piGo" data-pp="import-run" data-dry="0">确认导入</button>', true);
  });
}

async function runImport(dry) {
  const f = document.getElementById('piFile').files[0];
  const out = document.getElementById('piOut');
  if (!f) { out.innerHTML = '<div class="err">请先选择文件</div>'; return; }
  const fd = new FormData();
  fd.append('file', f);
  fd.append('projects', els('input[name=piProj]:checked').map(x => x.value).join(','));
  fd.append('dry_run', dry ? 'true' : 'false');
  fd.append('on_duplicate', document.getElementById('piDup').value);
  out.innerHTML = loading();
  try {
    const r = await api('/people/import', { method: 'POST', body: fd });
    const errs = (r.errors || []).map(e => `<li>第 ${e.row} 行 ${esc(e.name)}：${esc(e.message)}</li>`).join('');
    if (dry) {
      out.innerHTML = `<div class="hint">共 ${r.total} 行：可导入 <b>${r.created}</b>，重复跳过 ${r.skipped}，有问题 ${r.errors.length}</div>
        ${(r.preview || []).length ? `<div class="table-wrap"><table class="table"><tr><th>行</th><th>姓名</th><th>类别</th><th>电话</th><th>楼栋</th></tr>
        ${r.preview.map(x => `<tr><td>${x.row}</td><td>${esc(x.name)}</td><td>${esc(x.category)}</td><td>${esc(x.phone_masked)}</td><td>${esc(x.building)}</td></tr>`).join('')}</table></div>` : ''}
        ${errs ? `<ul class="err">${errs}</ul>` : ''}`;
      document.getElementById('piGo').classList.toggle('hidden', !r.created);
    } else {
      closeModal();
      toast(`已导入 ${r.created} 人，跳过 ${r.skipped}，失败 ${r.errors.length}`, r.errors.length ? 'info' : 'ok');
      projectOptions = null;
      await pagePeople();
    }
  } catch (e) { out.innerHTML = `<div class="err">${esc(errMsg(e))}</div>`; }
}

function downloadTemplate() {
  const csv = '\ufeff姓名,类别,电话,楼栋,详细住址,单位,岗位,标签,备注,项目\n'
    + '张秀英,居民,13800000001,3栋502,,,,独居老人,戴眼镜,\n'
    + '李明,工作人员,13900000002,,,街道办,社区干事,,,\n';
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob([csv], { type: 'text/csv' }));
  a.download = '人员导入模板.csv';
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 2000);
}

async function doExport() {
  try {
    const res = await fetch(API + '/people/export?status=all', { headers: { 'x-token': token } });
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || '导出失败');
    const blob = await res.blob();
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = `人员通讯录-${todayIso()}.csv`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 2000);
    toast('已导出（本次操作已记入审计）', 'ok');
  } catch (e) { toast(errMsg(e), 'err'); }
}

/* ---------------- 变动 / 合并 ---------------- */
function openStatus() {
  const active = cur.status !== 'active';
  openModal('人员变动', `
    <p>当前状态：<b>${esc(cur.status_label)}</b>。不会删除，只是默认隐藏，历史记录仍可查。</p>
    ${active ? '' : `<label class="field"><span>变动类型</span><select id="psSt">${SET_STATUS.map(([v, l]) => `<option value="${v}">${l}</option>`).join('')}</select></label>`}
    <label class="field"><span>原因（选填）</span><input id="psReason" maxlength="200" placeholder="如 搬去外地与子女同住"></label>`,
  active ? '<button class="btn" data-close-modal>取消</button> <button class="btn primary" data-pp="status-save" data-to="active">恢复为在册</button>'
    : '<button class="btn" data-close-modal>取消</button> <button class="btn primary" data-pp="status-save">确认</button>');
}

async function saveStatus(to) {
  const status = to || document.getElementById('psSt').value;
  const reason = document.getElementById('psReason').value;
  try {
    cur = await api(`/people/${cur.id}/status`, { method: 'POST', body: { status, reason } });
    closeModal(); toast('已更新', 'ok'); renderPerson();
  } catch (e) { toast(errMsg(e), 'err'); }
}

function openMerge() {
  openModal('合并重复记录', `
    <p>把另一条重复记录并入 <b>${esc(cur.name)}</b>：互动记录、活动、标签都会合并过来，被合并的那条会标为「已合并」，不再显示。<b>此操作不能撤销。</b></p>
    <label class="field"><span>搜索要并入的重复记录</span><input id="pmQ" placeholder="输入姓名"></label>
    <div id="pmList" class="pp-list"></div>`,
  '<button class="btn" data-close-modal>取消</button>');
}

async function mergeSearch() {
  const q = document.getElementById('pmQ').value.trim();
  const box = document.getElementById('pmList');
  if (!q) { box.innerHTML = ''; return; }
  const r = await api('/people?status=all&limit=10&q=' + enc(q)).catch(() => ({ items: [] }));
  box.innerHTML = r.items.filter(x => x.id !== cur.id).map(x =>
    `<div class="pp-row"><span class="pp-main"><span class="pp-name">${esc(x.name)} <span class="badge">${esc(x.category_label)}</span></span>
      <span class="pp-sub">${esc(x.address_building || '')} ${esc(x.phone_masked || '')}</span></span>
      <button class="btn sm danger" data-pp="merge-do" data-id="${x.id}">并入当前这条</button></div>`).join('') || empty('没有找到');
}

/* ---------------- 事件 ---------------- */
let qTimer = null;
document.addEventListener('input', e => {
  if (e.target.id === 'ppQ') {
    st.q = e.target.value.trim();
    clearTimeout(qTimer);
    qTimer = setTimeout(() => loadList(true), 250);
  } else if (e.target.id === 'pmQ') {
    clearTimeout(qTimer);
    qTimer = setTimeout(mergeSearch, 250);
  }
});
document.addEventListener('change', e => {
  if (e.target.id === 'ppCat') { st.category = e.target.value; loadList(true); }
  if (e.target.id === 'ppProj') { st.project = e.target.value; loadList(true); }
});

document.addEventListener('click', async e => {
  const node = e.target.closest('[data-pp]');
  if (!node) return;
  const act = node.dataset.pp;
  try {
    if (act === 'preset') {
      st.preset = node.dataset.v; st.status = 'active';
      els('[data-pp=preset]').forEach(b => b.classList.toggle('on', b.dataset.v === st.preset));
      await loadList(true);
    } else if (act === 'more') { st.offset = st.items.length; await loadList(false); }
    else if (act === 'new') await personForm(null);
    else if (act === 'edit') await personForm(cur);
    else if (act === 'form-save') await saveForm(node.dataset.id, node.dataset.force === '1');
    else if (act === 'import') openImport();
    else if (act === 'import-run') await runImport(node.dataset.dry === '1');
    else if (act === 'tpl') { e.preventDefault(); downloadTemplate(); }
    else if (act === 'export') await doExport();
    else if (act === 'status') openStatus();
    else if (act === 'status-save') await saveStatus(node.dataset.to);
    else if (act === 'merge') openMerge();
    else if (act === 'merge-do') {
      if (!confirm('确定合并？合并后不能撤销。')) return;
      cur = await api('/people/merge', { method: 'POST', body: { target_id: cur.id, source_ids: [Number(node.dataset.id)] } });
      closeModal(); toast('已合并', 'ok'); renderPerson();
    } else if (act === 'delete') {
      if (!confirm(`彻底删除「${cur.name}」及其全部互动记录？不可恢复。\n（一般建议用「变动/归档」）`)) return;
      await api(`/people/${cur.id}?confirm=yes`, { method: 'DELETE' });
      toast('已彻底删除', 'ok'); location.hash = '#/people';
    } else if (act === 'reveal') {
      const r = await api(`/people/${cur.id}/reveal`, { method: 'POST' });
      const box = document.getElementById('ppPhone');
      box.innerHTML = `<a href="tel:${esc(r.phone)}">${esc(r.phone)}</a>${r.phone2 ? ' / <a href="tel:' + esc(r.phone2) + '">' + esc(r.phone2) + '</a>' : ''}`;
      node.remove();
      setTimeout(() => { if (document.getElementById('ppPhone')) document.getElementById('ppPhone').textContent = cur.phone_masked || '—'; }, 30000);
    } else if (act === 'note-add') {
      const text = document.getElementById('ppNoteText').value.trim();
      if (!text) { toast('先写点内容', 'err'); return; }
      await api(`/people/${cur.id}/notes`, { method: 'POST', body: {
        content: text, noted_at: document.getElementById('ppNoteDate').value || null,
        next_follow_at: document.getElementById('ppNoteNext').value || null } });
      toast('已记录', 'ok');
      await pagePerson(cur.id);
    } else if (act === 'note-edit') {
      const id = node.dataset.id;
      const old = document.getElementById('pn' + id).textContent;
      const nv = prompt('修改这条记录', old);
      if (nv && nv.trim() && nv !== old) {
        await api(`/people/${cur.id}/notes/${id}`, { method: 'PATCH', body: { content: nv.trim() } });
        await pagePerson(cur.id);
      }
    }
  } catch (err) { toast(errMsg(err), 'err'); }
});

/* ---------------- 活动联动：活动详情页的「参与人员」 ---------------- */
const actCtx2 = { project: '', dir: '', canLink: false };

export async function mountActivityPeople(project, dirname) {
  const host = document.getElementById('actPeople');
  if (!host) return;
  let r;
  try { r = await api(`/people/by-activity?project=${enc(project)}&activity=${enc(dirname)}`); }
  catch { host.innerHTML = ''; return; }          // 没权限 / 没开通：静默不显示
  Object.assign(actCtx2, { project, dir: dirname });
  actCtx2.canLink = canWrite() && (isAdmin() || (me.projects || {})[project] === 'write');
  const items = r.items || [];
  host.innerHTML = `<div class="card">
    <div class="card-head"><h3>参与人员 <span class="muted">${items.length} 人</span></h3>
      ${actCtx2.canLink ? '<span><button class="btn sm" data-pp="act-bulk">批量加入（粘贴名单）</button> <button class="btn sm primary" data-pp="act-add">+ 添加</button></span>' : ''}</div>
    ${items.length ? `<div class="pp-list">${items.map(p => `<div class="pp-row">
        <a class="pp-main" href="#/people/${p.id}"><span class="pp-name">${esc(p.name)} <span class="badge">${esc(p.category_label)}</span>${p.activity_role === 'organizer' ? ' <span class="badge">组织者</span>' : ''}</span>
          <span class="pp-sub">${esc(p.address_building || p.org || '')} ${esc(p.phone_masked || '')}</span></a>
        ${actCtx2.canLink ? `<button class="link-btn" data-pp="act-unlink" data-id="${p.id}">移除</button>` : ''}</div>`).join('')}</div>`
      : '<div class="muted" style="padding:6px 0">还没有关联人员。把参加的居民加进来，之后在人员详情里就能看到他参加过哪些活动。</div>'}
  </div>`;
}

function openActAdd() {
  openModal('添加参与人员', `
    <label class="field"><span>搜索通讯录</span><input id="paQ" placeholder="姓名 / 楼栋 / 电话尾号" autocomplete="off"></label>
    <div id="paList" class="pp-list"></div>
    <div id="paNew"></div>`, '<button class="btn" data-close-modal>关闭</button>');
}

async function actSearch() {
  const q = document.getElementById('paQ').value.trim();
  const box = document.getElementById('paList');
  const neu = document.getElementById('paNew');
  if (!q) { box.innerHTML = ''; neu.innerHTML = ''; return; }
  const r = await api('/people?limit=10&q=' + enc(q)).catch(() => ({ items: [] }));
  box.innerHTML = r.items.map(x => `<div class="pp-row"><span class="pp-main"><span class="pp-name">${esc(x.name)} <span class="badge">${esc(x.category_label)}</span></span>
      <span class="pp-sub">${esc(x.address_building || x.org || '')} ${esc(x.phone_masked || '')}</span></span>
      <button class="btn sm" data-pp="act-link" data-id="${x.id}">加入</button></div>`).join('') || empty('通讯录里没有');
  neu.innerHTML = `<button class="btn sm" data-pp="act-newlink" data-name="${esc(q)}">没有？新建「${esc(q)}」并加入</button>`;
}

async function actLink(id) {
  await api(`/people/${id}/activities`, { method: 'POST', body: { project: actCtx2.project, activity_dir: actCtx2.dir } });
  toast('已加入', 'ok');
  await mountActivityPeople(actCtx2.project, actCtx2.dir);
}

function openActBulk() {
  openModal('批量加入（粘贴名单）', `
    <p class="muted">每行或用逗号分隔一个姓名（可以直接从签到表复制）。通讯录里<b>只有一个</b>同名的人会直接关联；没有的会新建；有<b>多个同名</b>的会跳过，请手动选。</p>
    <textarea id="pbText" rows="8" style="width:100%;box-sizing:border-box" placeholder="张秀英\n李明\n王建国"></textarea>
    <div id="pbOut"></div>`,
  '<button class="btn" data-close-modal>关闭</button> <button class="btn primary" data-pp="act-bulk-run">开始</button>');
}

async function runActBulk() {
  const names = [...new Set(document.getElementById('pbText').value.split(/[\n,，、;；\s]+/).map(x => x.trim()).filter(Boolean))].slice(0, 200);
  const out = document.getElementById('pbOut');
  const rep = { linked: [], created: [], ambiguous: [], failed: [] };
  out.innerHTML = loading();
  for (const name of names) {
    try {
      const r = await api('/people?status=active&limit=50&q=' + enc(name));
      const exact = r.items.filter(x => x.name === name);
      if (exact.length > 1) { rep.ambiguous.push(name); continue; }
      let id;
      if (exact.length === 1) { id = exact[0].id; rep.linked.push(name); }
      else {
        const c = await api('/people', { method: 'POST', body: { name, category: 'resident', projects: [actCtx2.project] } });
        id = c.id; rep.created.push(name);
      }
      await api(`/people/${id}/activities`, { method: 'POST', body: { project: actCtx2.project, activity_dir: actCtx2.dir } });
    } catch (e) { rep.failed.push(`${name}（${errMsg(e)}）`); }
  }
  out.innerHTML = `<div class="hint">关联已有 ${rep.linked.length} 人 · 新建 ${rep.created.length} 人
    ${rep.ambiguous.length ? `<br>同名不止一个，已跳过：${esc(rep.ambiguous.join('、'))}` : ''}
    ${rep.failed.length ? `<br class="err">失败：${esc(rep.failed.join('；'))}` : ''}</div>`;
  await mountActivityPeople(actCtx2.project, actCtx2.dir);
}

document.addEventListener('input', e => {
  if (e.target.id === 'paQ') { clearTimeout(qTimer); qTimer = setTimeout(actSearch, 250); }
});
document.addEventListener('click', async e => {
  const node = e.target.closest('[data-pp^="act-"]');
  if (!node) return;
  const act = node.dataset.pp;
  try {
    if (act === 'act-add') openActAdd();
    else if (act === 'act-link') await actLink(node.dataset.id);
    else if (act === 'act-newlink') {
      const c = await api('/people', { method: 'POST', body: { name: node.dataset.name, category: 'resident', projects: [actCtx2.project] } });
      await actLink(c.id);
    } else if (act === 'act-unlink') {
      await api(`/people/${node.dataset.id}/activities?project=${enc(actCtx2.project)}&activity_dir=${enc(actCtx2.dir)}`, { method: 'DELETE' });
      await mountActivityPeople(actCtx2.project, actCtx2.dir);
    } else if (act === 'act-bulk') openActBulk();
    else if (act === 'act-bulk-run') await runActBulk();
  } catch (err) {
    toast(err.status === 409 ? '通讯录里已有同名的人，请从搜索结果里选择' : errMsg(err), 'err');
  }
});
