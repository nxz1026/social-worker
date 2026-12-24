// 社工管理界面 · 拆分模块 project-wizard.js（原生 ES Module）
import { pageActivity } from './activity.js';
import { pageAudit, pageUsers } from './admin.js';
import { setCopilotDockOpen, syncCopilotDock } from './copilot.js';
import { pageCredentials } from './credentials.js';
import { pageDoc, pageSearch } from './docs.js';
import { pageKb } from './kb.js';
import { pagePeople } from './people.js';
import { pageActivities, pageDashboard, pageProject } from './projects.js';
import { canWrite, closeModal, currentSuite, errorState, logoutLocal, openModal, setCurrentSuite, updateActiveNav } from './shell.js';
import { pageSync, pageTemplates } from './templates-sync.js';
/* ============================================================
 * 新建项目：上传项目书 → 解析预览 → 确认建项目
 *
 * 后端 POST /api/projects/from-docx 是唯一入口（必须传项目书）。
 * 三步向导写在同一个弹窗里，用 newProjState 暂存解析结果：
 *   pick    选文件 → 上传解析
 *   preview 展示解析字段 + warnings（缺关键字段时给补填框）
 *   done    创建成功 → 直接跳到新项目，并提示去授权（创建者自己已有 write）
 * ============================================================ */
const NEWPROJ_ACCEPT = '.docx,.pdf,.md';
export let newProjState = null;

// 其他模块只能读 live binding，赋值必须走 setter（ESM 导入绑定是只读的）
export function setNewProjState(v) { newProjState = v; }

export function openNewProjectModal() {
  if (!canWrite()) { toast('需 editor/admin 权限才能新建项目', 'warn'); return; }
  newProjState = { file: null, step: 'pick' };
  renderNewProjectModal();
}

export function renderNewProjectModal() {
  const st = newProjState || {};
  if (st.step === 'preview' || st.step === 'missing') {
    const r = st.result || {};
    const p = r.parsed || {};
    const missing = st.missing || [];
    const nameMissing = missing.includes('project_name');
    const unitMissing = missing.filter(m => m !== 'project_name');
    const warnRows = (st.warnings || []).map(w => `<li>${esc(w)}</li>`).join('');
    openModal('新建项目 · 确认', `
      <div class="notice blue">已解析项目书，下面是识别结果。确认后创建项目目录骨架并写入项目 yaml。</div>
      ${nameMissing ? `<div class="notice" style="border-color:#f3c6c6;background:#fff2f2;color:#8a2020">
        <b>项目书里没识别到项目名称</b>，请补上（会同时作为目录名）：</div>
        <div class="field" style="margin-top:8px"><span>项目名称</span>
          <input id="npNameFix" placeholder="如：花都社区微网实格项目"></div>` : ''}
      ${unitMissing.length ? `<div class="notice" style="border-color:#f3c6c6;background:#fff2f2;color:#8a2020">
        项目书里缺关键字段：<b>${esc(unitMissing.join('、'))}</b>。
        这两个字段只能来自项目书本身，系统不会替你编 —— 请换一份带「立项单位 / 申报单位」栏目的申报书，
        或先用「按地址栏手填」的方式建好项目目录再补 yaml。</div>` : ''}
      <div class="kv" style="margin-top:8px">
        <div class="kv-row"><span class="k">项目名称</span><span class="v">${esc(p.project_name || '—（未解析到）')}</span></div>
        <div class="kv-row"><span class="k">项目简称 short</span><span class="v mono">${esc(st.short || '—')}</span></div>
        <div class="kv-row"><span class="k">立项单位</span><span class="v">${esc(p.funder || '—（未解析到）')}</span></div>
        <div class="kv-row"><span class="k">申报单位</span><span class="v">${esc(p.executer || '—（未解析到）')}</span></div>
        <div class="kv-row"><span class="k">项目负责人</span><span class="v">${esc((p.leader_name || '—') + (p.leader_phone ? ' ' + p.leader_phone : ''))}</span></div>
        <div class="kv-row"><span class="k">项目类别 / 级别</span><span class="v">${esc(p.category || '—')} / ${esc(p.level || '—')}</span></div>
        <div class="kv-row"><span class="k">项目周期</span><span class="v">${esc([p.period_start, p.period_end].filter(Boolean).join(' ～ ') || '—（未解析到）')}</span></div>
        <div class="kv-row"><span class="k">量化指标 / 活动类型</span><span class="v">${esc(p.indicator_count ?? 0)} 条 / ${esc(p.act_type_count ?? 0)} 类</span></div>
      </div>
      ${warnRows ? `<div class="section-title">解析提示（${(st.warnings || []).length} 条，缺的字段留空，不猜）</div>
        <ul class="muted" style="margin:0 0 0 18px;font-size:13px">${warnRows}</ul>` : '<div class="muted" style="margin-top:8px">无解析提示</div>'}
      ${st.yamlPreview ? `<details style="margin-top:10px"><summary class="muted">查看将写入的项目 yaml</summary>
        <pre class="mono" style="max-height:240px;overflow:auto;background:#fafafa;padding:10px;border-radius:8px">${esc(st.yamlPreview)}</pre></details>` : ''}
      <div class="hint" style="margin-top:10px">名字填错要改？点「重新选文件」，弹窗顶部就能先改名字/简称。
        建好之后再改名会连带改目录名与知识库数据集名，风险大，所以这一步是最佳时机。</div>
    `, `<button class="btn" data-act="np-restart">重新选文件</button>
        <button class="btn primary" data-act="np-create" ${unitMissing.length ? 'disabled title="缺立项单位/申报单位，不能建"' : ''}>确认创建</button>`, true);
    return;
  }
  if (st.step === 'done') {
    const r = st.result || {};
    const warnRows = (r.warnings || []).map(w => `<li>${esc(w)}</li>`).join('');
    openModal('新建项目 · 完成', `
      <div class="notice green">项目已创建：<b>${esc(r.project)}</b></div>
      <div class="kv" style="margin-top:10px">
        <div class="kv-row"><span class="k">简称</span><span class="v mono">${esc(r.short)}</span></div>
        <div class="kv-row"><span class="k">目录</span><span class="v mono">${esc(r.dir)}</span></div>
        <div class="kv-row"><span class="k">项目书</span><span class="v mono">${esc(r.doc)}</span></div>
      </div>
      ${warnRows ? `<div class="section-title">解析提示</div><ul class="muted" style="margin:0 0 0 18px">${warnRows}</ul>` : ''}
      <div class="notice" style="margin-top:12px">
        <b>下一步：给同事配项目读写权限。</b>你（创建者）已自动获得该项目读写权限，
        其他账号默认没有任何权限，${isAdmin()
          ? '请到「用户管理」里分配只读 / 读写。'
          : '需要的话让管理员在「用户管理」里给他们分配只读 / 读写。'}
        ${isAdmin() ? `
        <div style="margin-top:8px">
          <button class="btn sm" data-act="np-goto-perms" data-project="${esc(r.project)}">去用户管理授权</button>
        </div>` : ''}
      </div>
    `, `<button class="btn" data-close-modal>关闭</button>
        <button class="btn primary" data-act="np-open">查看新项目</button>`, true);
    return;
  }
  // pick
  openModal('新建项目', `
    <div class="notice blue">必须上传项目书（.docx / .pdf / .md）。系统会转成 Markdown 后抽取
      项目名称、类别、立项单位、申报单位、负责人、周期、指标，再据此建目录与项目 yaml；
      解析不到的一律留空并给出提示，不会填假值。</div>
    <div class="field" style="margin-top:12px">
      <span>项目书文件</span>
      <input id="npFile" type="file" accept="${NEWPROJ_ACCEPT}">
    </div>
    <div class="form-grid">
      <label class="field"><span>项目名称（留空 = 用项目书里的名字）</span>
        <input id="npName" placeholder="如：花都社区微网实格项目"></label>
      <label class="field"><span>项目简称 short（留空 = 同上；目录名 / 数据集名，必须唯一）</span>
        <input id="npShort" placeholder="如：花都社区保障资金项目"></label>
    </div>
    <div class="row">
      <button class="btn primary" data-act="np-upload">上传并解析</button>
      <span class="hint" id="npMsg"></span>
    </div>
  `, `<button class="btn" data-close-modal>取消</button>`, true);
}

/* 从表单里取名字/简称。项目书里的名字常带全角引号（“…”）和书名号，
 * 直接当目录名又长又难认；用户能在建之前就改掉，比建完再改名安全得多。 */
function _npFormName() {
  const nameEl = el('#npName'), shortEl = el('#npShort');
  return { name: nameEl ? nameEl.value.trim() : '', short: shortEl ? shortEl.value.trim() : '' };
}

/* 把「文件 + 名字/简称」发给 from-docx。dry_run=1 只解析不落盘（预览用），
 * 否则真的建项目。统一一个出口，避免预览与创建两处参数不一致。 */
async function _postFromDocx(file, want, dryRun) {
  const fd = new FormData();
  fd.append('file', file);
  const qs = new URLSearchParams();
  if (want.name) qs.set('project_name', want.name);
  if (want.short) qs.set('short', want.short);
  if (dryRun) qs.set('dry_run', '1');
  const headers = {};
  if (token) headers['x-token'] = token;
  const r = await fetch(`${API}/projects/from-docx?${qs}`, { method: 'POST', headers, body: fd });
  const text = await r.text();
  let data;
  try { data = text ? JSON.parse(text) : null; } catch { data = text; }
  return { status: r.status, data };
}

export async function uploadNewProjectDoc() {
  const input = el('#npFile');
  const file = input && input.files && input.files[0];
  if (!file) { toast('请先选择项目书文件', 'warn'); return; }
  const want = _npFormName();
  // 前端先挡一次非法简称：省一次 1MB 文档上传，也给即时反馈
  const bad = validateShortClient(want.short || want.name || '项目');
  if (bad) { toast(bad, 'err'); return; }
  const msg = el('#npMsg');
  if (msg) msg.textContent = '解析中…';

  // dry_run 预演：只解析、不建目录，用户确认后才真正写盘
  const { status, data } = await _postFromDocx(file, want, true);
  if (status === 401) { logoutLocal(); return; }
  if (status !== 200) {
    const detail = (data && data.detail) || data;
    // 只缺项目名称：进预览页让人在弹窗里补，不用重新选文件
    if (status === 400 && detail && detail.missing
        && detail.missing.every(m => m === 'project_name')) {
      newProjState = { file, step: 'missing', want,
                       result: { parsed: detail.parsed || {} },
                       missing: detail.missing || [], warnings: detail.warnings || [] };
      renderNewProjectModal();
      return;
    }
    const m = detail && detail.message ? detail.message
      : (typeof detail === 'string' ? detail : JSON.stringify(detail));
    if (msg) msg.innerHTML = `<span class="err">${esc(m)}</span>`;
    toast('解析失败：' + m, 'err');
    return;
  }
  newProjState = { file, step: 'preview', want, result: data,
                   warnings: data.warnings || [], yamlPreview: data.yaml_preview || '',
                   missing: [] };
  renderNewProjectModal();
}

export async function createProjectFromNewProj() {
  const st = newProjState;
  if (!st || !st.file) { toast('没有项目书，请重新选择', 'err'); return; }
  // 补填页（项目书里没有项目名称）时，名字以输入框为准
  const fixEl = el('#npNameFix');
  const want = Object.assign({}, st.want || {});
  if (fixEl && fixEl.value.trim()) want.name = fixEl.value.trim();
  const bad = validateShortClient(want.short || want.name || '项目');
  if (bad) { toast(bad, 'err'); return; }

  const { status, data } = await _postFromDocx(st.file, want, false);
  if (status === 401) { logoutLocal(); return; }
  if (status !== 200) {
    const detail = (data && data.detail) || data;
    const m = detail && detail.message ? detail.message
      : (typeof detail === 'string' ? detail : JSON.stringify(detail));
    toast('创建失败：' + m, 'err');
    return;
  }
  // 新项目已落盘：项目缓存必须清掉，否则列表 / 用户管理的项目下拉还是旧的
  projectsCache = null; projectsPromise = null;
  newProjState = { step: 'done', result: data };
  renderNewProjectModal();
  toast('项目已创建', 'ok');
}

/* 简称前端预校验：与 engine/projects.validate_short 同规则（后端仍会再校验一次） */
const SHORT_MAX_LEN = 40;          // 与 engine/projects.py 的 SHORT_MAX_LEN 保持一致
function validateShortClient(short) {
  const raw = String(short || '').trim();
  if (!raw) return '项目简称不能为空';
  if (raw === '.' || raw === '..') return '项目简称非法';
  if (raw.startsWith('.')) return '项目简称不能以「.」开头';
  const bad = Array.from(raw).filter(ch => '/\\:*?"<>|'.includes(ch));
  if (bad.length) return `项目简称不能包含字符：${bad.join('')}`;
  if (raw.length > SHORT_MAX_LEN) return `项目简称最多 ${SHORT_MAX_LEN} 个字符，当前 ${raw.length} 个`;
  return '';
}

document.addEventListener('change', async e => {
  if (e.target && e.target.id === 'tplSuiteSel') {
    setCurrentSuite(e.target.value);
    tplCache = null;
    await pageTemplates(parseHash().params);
  }
});
export function parseHash() {
  const raw = location.hash.replace(/^#\/?/, '');
  const [path, qs] = raw.split('?');
  const parts = path.split('/').filter(Boolean).map(p => {
    try { return decodeURIComponent(p); } catch { return p; }
  });
  return { parts, params: new URLSearchParams(qs || '') };
}

export async function route() {
  if (!me) return;
  const seq = ++routeSeq;
  const { parts, params } = parseHash();
  actCtx = null;
  updateActiveNav(parts);
  syncCopilotDock(parts);
  closeModal();
  try {
    if (!parts.length) {
      history.replaceState(null, '', '#/dashboard');
      await pageDashboard();
      return;
    }
    if (parts[0] === 'copilot') {
      history.replaceState(null, '', '#/dashboard');
      setCopilotDockOpen(true);
      await pageDashboard();
      return;
    }
    if (parts[0] === 'dashboard') { await pageDashboard(); return; }
    if (parts[0] === 'project' && parts[1] && parts[2] === 'activities') {
      await pageActivities(parts[1], params); return;
    }
    if (parts[0] === 'project' && parts[1] && parts[2] === 'activity' && parts[3]) {
      await pageActivity(parts[1], parts[3], params); return;
    }
    if (parts[0] === 'project' && parts[1]) { await pageProject(parts[1], params); return; }
    if (parts[0] === 'templates') { await pageTemplates(params); return; }
    if (parts[0] === 'sync') { await pageSync(); return; }
    if (parts[0] === 'search') { await pageSearch(params); return; }
    if (parts[0] === 'docs') { await pageSearch(new URLSearchParams('tab=docs')); return; }
    if (parts[0] === 'doc' && parts[1]) { await pageDoc(parts[1]); return; }
    if (parts[0] === 'kb') { await pageKb(parts[1], parts[2]); return; }
    if (parts[0] === 'people') { await pagePeople(parts[1], params); return; }
    if (parts[0] === 'settings' && parts[1] === 'credentials') { await pageCredentials(params); return; }
    if (parts[0] === 'admin' && parts[1] === 'projects') { await pageAdminProjects(params); return; }
    if (parts[0] === 'admin' && parts[1] === 'users') { await pageUsers(params); return; }
    if (parts[0] === 'admin' && parts[1] === 'audit') { await pageAudit(); return; }
    history.replaceState(null, '', '#/dashboard');
    await pageDashboard();
  } catch (e) {
    if (seq !== routeSeq) return;
    $('view').innerHTML = errorState(e);
    toast(e.message || '加载失败', 'err');
  }
}
