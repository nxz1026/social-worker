// 社工工作台 UI v5 · 活动工作台 activity.js（首屏直达清单与文件 + 3 页签切换）
import { WF_LABELS, computeActivityStage, renderFieldNotesCardHtml, renderStageGuideHtml } from './activity-stage.js';
import { mountActivityPeople } from './people-activity.js';
import { route } from './project-wizard.js';
import { canWrite, closeModal, errorState, openModal, setTitle } from './shell.js';
import { badge, dropdownMenu, fileTypeBadge, progressRing, segmentedTabs } from './ui.js';

/* ============================================================
 * 活动工作台（核心作业页）
 * ============================================================ */
export async function pageActivity(name, dirname, params) {
  const sub = params.get('sub') || '';
  const base = `/projects/${enc(name)}/activities/${enc(dirname)}`;
  setTitle(dirname, [
    { label: '今日工作台', href: '#/dashboard' },
    { label: name, href: `#/project/${enc(name)}/activities` },
    { label: dirname },
  ]);
  $('view').innerHTML = loading();

  const [detail, entries, proj, fieldNotes] = await Promise.all([
    api(base),
    api(base + '/files' + (sub ? '?sub=' + enc(sub) : '')),
    api('/projects/' + enc(name)),
    api(base + '/field-notes').catch(() => ({ items: [] })),
  ]);

  const keepCtx = actCtx && actCtx.projectName === name && actCtx.dirname === dirname;
  const keepLlm = keepCtx ? actCtx.llm : null;
  const keepSel = keepCtx ? actCtx.selected : 0;
  const keepTab = keepCtx ? (actCtx.wsTab || 'files') : 'files';
  const keepCkFilter = keepCtx ? (actCtx.ckFilter || 'all') : 'all';

  actCtx = {
    projectName: name,
    dirname,
    sub,
    detail,
    entries,
    project: proj,
    fieldNotes,
    selected: keepSel || 0,
    wsTab: keepTab,
    ckFilter: keepCkFilter,
  };
  if (keepLlm) actCtx.llm = keepLlm;

  const short = projectShort(proj);
  setTitle(dirname, [
    { label: '今日工作台', href: '#/dashboard' },
    { label: short, href: `#/project/${enc(name)}/activities` },
    { label: dirname },
  ]);

  const check = detail.check || { items: [], ok_count: 0, partial_count: 0, missing_count: 0, na_count: 0, complete: false };
  const notesArr = (fieldNotes && fieldNotes.items) || [];
  const wf = detail.workflow || { stage: 'draft', comment: '' };
  const wfMeta = WF_LABELS[wf.stage] || WF_LABELS.draft;
  const write = canWrite();
  const admin = isAdmin();
  const dis = write ? '' : 'disabled title="需 editor/admin"';

  const effOk = check.effective_ok_count != null
    ? Number(check.effective_ok_count)
    : Number(check.ok_count || 0) + Number(check.pending_upload_count || 0);
  const applicable = check.required_count != null
    ? Number(check.required_count)
    : (Number(check.ok_count || 0) + Number(check.partial_count || 0) + Number(check.missing_count || 0));
  const readyPct = applicable ? Math.round((effOk / applicable) * 100) : 0;
  const pendUpload = Number(check.pending_upload_count || 0);
  const ringLabel = pendUpload
    ? `材料完备度 ${readyPct}%（${effOk}/${applicable}，含 ${pendUpload} 项已签字待补扫描件）`
    : `材料完备度 ${readyPct}%（${effOk}/${applicable}）`;
  const { nextAction } = computeActivityStage(check, fieldNotes, wf);
  const ctaDisabled = (nextAction.adminOnly ? !admin : (!write && nextAction.act !== 'export-act-zip')) ? 'disabled' : '';

  const wfBtns = [];
  if (write && (wf.stage === 'draft' || wf.stage === 'changes_requested') && nextAction.act !== 'wf-submit') {
    wfBtns.push('<button class="btn sm" data-act="wf-submit">提交审阅</button>');
  }
  if (admin && wf.stage === 'submitted') {
    if (nextAction.act !== 'wf-approve') wfBtns.push('<button class="btn primary sm" data-act="wf-approve">督导通过</button>');
    wfBtns.push('<button class="btn danger sm" data-act="wf-reject-open">驳回批注</button>');
  }
  if (write && (wf.stage === 'approved' || wf.stage === 'submitted')) {
    wfBtns.push('<button class="btn ghost sm" data-act="wf-reopen">退回草稿</button>');
  }

  const toolboxHtml = `
    <div class="dd-group">
      <div class="dd-group-title">文书与 AI</div>
      <button class="dd-item" type="button" data-act="open-fill" ${dis}>✨ AI 生成材料</button>
      <button class="dd-item" type="button" data-act="open-ai-tone" ${dis}>一键去 AI 味</button>
      <button class="dd-item" type="button" data-act="open-caption" ${dis}>生成照片图注</button>
      <button class="dd-item" type="button" data-act="do-act-readme" ${dis}>生成目录 README</button>
    </div>
    <div class="dd-group">
      <div class="dd-group-title">照片与文件</div>
      <button class="dd-item" type="button" data-act="open-photo-upload" ${dis}>上传现场照片</button>
      <button class="dd-item" type="button" data-act="open-photo-zip" ${dis}>ZIP 批量传图</button>
      <button class="dd-item" type="button" data-act="do-images-fill" ${dis}>照片自动插表</button>
      <button class="dd-item" type="button" data-act="open-tidy" ${dis}>自动整理目录</button>
      <button class="dd-item" type="button" data-act="open-trash">回收站</button>
    </div>
    <div class="dd-group">
      <div class="dd-group-title">财务与归档</div>
      <button class="dd-item" type="button" data-act="open-invoice" ${dis}>报销三表校验</button>
      <button class="dd-item" type="button" data-act="open-sat" ${dis}>满意度统计</button>
      <button class="dd-item" type="button" data-act="do-check">重新核对 15 项</button>
      <button class="dd-item" type="button" data-act="export-act-zip">导出活动包 (.zip)</button>
      ${admin ? '<button class="dd-item" type="button" data-act="sync-feishu">同步至飞书</button>' : ''}
    </div>`;

  const paths = sub.split('/').filter(Boolean);
  const crumb = ['<a href="#" data-act="go-root">根目录</a>']
    .concat(paths.map((p, i) => `<a href="#" data-act="go-sub" data-sub="${esc(paths.slice(0, i + 1).join('/'))}">${esc(p)}</a>`))
    .join(' <span class="crumb-sep">/</span> ');

  const wsTabs = segmentedTabs([
    { key: 'files', label: '材料清单与文件', act: 'act-ws-tab' },
    { key: 'notes', label: '现场速记', count: notesArr.length, act: 'act-ws-tab' },
    { key: 'people', label: '参与人员', count: '—', act: 'act-ws-tab', attrs: ' id="actTabPeople"' },
  ], actCtx.wsTab, 'ws-tabs');

  const okC = Number(check.ok_count || 0);
  const partC = Number(check.partial_count || 0);
  const missC = Number(check.missing_count || 0);

  const filterBar = actCtx.selected && !sub
    ? `<div class="file-filter-banner">
        <span>正在查看清单 <b>第 ${actCtx.selected} 项</b> 对应文件</span>
        <button type="button" class="link-btn" data-act="clear-check-filter">显示全部文件</button>
      </div>`
    : '';

  $('view').innerHTML = `
    <section class="ws-head act-ws-head card pad0">
      <div class="ws-head-top">
        <div class="ws-head-info">
          <div class="ws-title-row">
            <h2>${esc(dirname)}</h2>
          </div>
          <div class="ws-meta-row">
            ${detail.code ? `<span class="meta-pill mono">${esc(detail.code)}</span>` : ''}
            ${statusBadge(detail.status)}
            ${badge(wfMeta.text, wfMeta.cls)}
            ${checkBadge(check)}
          </div>
        </div>
        <div class="ws-head-right">
          ${progressRing(readyPct, 46, 4.5, ringLabel)}
          <div class="ws-actions">
            <button class="btn primary sm" data-act="${esc(nextAction.act)}" ${ctaDisabled}>${esc(nextAction.label)}</button>
            ${wfBtns.join('')}
            ${dropdownMenu('工具箱', toolboxHtml)}
          </div>
        </div>
      </div>
      ${renderStageGuideHtml(check, fieldNotes, wf, write, admin)}
      <div class="ws-head-tabs">${wsTabs}</div>
    </section>

    <div class="act-pane${actCtx.wsTab === 'files' ? '' : ' hidden'}" data-ws-pane="files">
      <div class="act-split">
        <div class="card checklist pad0" id="checkCard">
          <div class="act-check-head">
            <div class="act-check-title">
              <h3>材料清单</h3>
              <span class="muted">${okC}/${applicable} 已齐</span>
            </div>
            <div class="filter-pills" data-filter-group="act-check">
              <button type="button" class="fp-btn${actCtx.ckFilter === 'all' ? ' active' : ''}" data-act="act-check-filter" data-filter="all">全部</button>
              <button type="button" class="fp-btn${actCtx.ckFilter === 'missing' ? ' active' : ''}" data-act="act-check-filter" data-filter="missing">缺 ${missC}</button>
              <button type="button" class="fp-btn${actCtx.ckFilter === 'partial' ? ' active' : ''}" data-act="act-check-filter" data-filter="partial">待补 ${partC}</button>
              <button type="button" class="fp-btn${actCtx.ckFilter === 'ok' ? ' active' : ''}" data-act="act-check-filter" data-filter="ok">已齐 ${okC}</button>
            </div>
          </div>
          <div id="checkList" class="act-check-scroll">${renderChecklistHtml(check)}</div>
          <div class="check-sum" id="checkSum">${checkSummary(check)}</div>
          <div class="check-sum" id="reviewSum">${reviewSummary(check)}</div>
        </div>

        <div class="card pad0 act-files-card">
          <div class="files-toolbar">
            <div class="path">${crumb}</div>
            <div class="files-quick-ops">
              ${sub ? '<button class="btn ghost sm" data-act="up-dir">↑ 上级</button>' : ''}
              ${write ? `<button class="btn sm primary" data-act="act-upload">+ 上传文件</button>
                <button class="btn sm" data-act="open-photo-upload">传照片</button>
                <button class="btn sm" data-act="open-fill">✨ 生成</button>` : ''}
              <a class="btn ghost sm" href="#/docs?project=${enc(name)}">归档</a>
              <button class="btn ghost sm" data-act="refresh-act" title="刷新">↻</button>
            </div>
          </div>
          ${filterBar}
          <div id="fileList" class="file-list-body">${renderFileRows(entries, sub, check)}</div>
        </div>
      </div>
    </div>

    <div class="act-pane${actCtx.wsTab === 'notes' ? '' : ' hidden'}" data-ws-pane="notes">
      ${renderFieldNotesCardHtml(fieldNotes, write)}
    </div>

    <div class="act-pane${actCtx.wsTab === 'people' ? '' : ' hidden'}" data-ws-pane="people">
      <div id="actPeople">${loading()}</div>
    </div>`;

  applyCheckFilter('#checkList', actCtx.ckFilter);
  bindChecklistRowClicks();
  bindFileDropZone();
  mountActivityPeople(name, dirname);
}

function bindFileDropZone() {
  const zone = el('#fileList');
  if (!zone || zone.dataset.dropBound || !canWrite()) return;
  zone.dataset.dropBound = '1';
  zone.addEventListener('dragover', ev => {
    ev.preventDefault();
    zone.classList.add('drop-active');
  });
  zone.addEventListener('dragleave', ev => {
    if (!zone.contains(ev.relatedTarget)) zone.classList.remove('drop-active');
  });
  zone.addEventListener('drop', async ev => {
    ev.preventDefault();
    zone.classList.remove('drop-active');
    if (!actCtx) return;
    const files = Array.from((ev.dataTransfer && ev.dataTransfer.files) || []);
    if (!files.length) return;
    const { projectName, dirname, sub } = actCtx;
    let okCnt = 0;
    let failCnt = 0;
    toast(`正在上传归档 ${files.length} 个文件…`, 'info');
    for (const f of files) {
      const fd = new FormData();
      fd.append('file', f);
      const isImg = /\.(jpe?g|png|gif|bmp|webp|heic)$/i.test(f.name);
      fd.append('sub', sub || (isImg ? '11-活动照片资料' : ''));
      try {
        await api(`/projects/${enc(projectName)}/activities/${enc(dirname)}/upload`, {
          method: 'POST', body: fd,
        });
        okCnt += 1;
      } catch {
        failCnt += 1;
      }
    }
    toast(
      failCnt ? `已上传 ${okCnt} 个，失败 ${failCnt} 个（可能重名或格式不支持）` : `已归档 ${okCnt} 个文件`,
      failCnt ? 'warn' : 'ok',
    );
    await refreshActivity();
  });
}

export function switchActivityWsTab(tab) {
  if (!actCtx) return;
  actCtx.wsTab = tab || 'files';
  els('[data-act="act-ws-tab"]').forEach(b => {
    const on = b.dataset.tab === actCtx.wsTab;
    b.classList.toggle('active', on);
    b.setAttribute('aria-selected', on ? 'true' : 'false');
  });
  els('[data-ws-pane]').forEach(p => {
    p.classList.toggle('hidden', p.dataset.wsPane !== actCtx.wsTab);
  });
}

export function applyCheckFilter(selector, mode = 'all') {
  els(`${selector} .check-item`).forEach(row => {
    const st = row.dataset.status || '';
    const show = mode === 'all' || st === mode;
    row.classList.toggle('hidden', !show);
  });
}

export function clearChecklistFilter() {
  if (!actCtx) return;
  actCtx.selected = 0;
  els('#checkList .check-item').forEach(x => x.classList.remove('active'));
  renderFilesPanel();
  const banner = el('.file-filter-banner');
  if (banner) banner.remove();
}

function bindChecklistRowClicks() {
  els('#checkList .check-item').forEach(node => {
    if (node.dataset.no === String(actCtx && actCtx.selected)) node.classList.add('active');
    node.addEventListener('click', ev => {
      if (ev.target.closest('button')) return;
      const no = Number(node.dataset.no);
      actCtx.selected = actCtx.selected === no ? 0 : no;
      els('#checkList .check-item').forEach(x => x.classList.toggle('active', Number(x.dataset.no) === actCtx.selected));
      renderFilesPanel();
      const oldBanner = el('.file-filter-banner');
      if (oldBanner) oldBanner.remove();
      if (actCtx.selected && !actCtx.sub) {
        const listEl = el('#fileList');
        if (listEl) {
          listEl.insertAdjacentHTML('beforebegin', `<div class="file-filter-banner">
            <span>正在查看清单 <b>第 ${actCtx.selected} 项</b> 对应文件</span>
            <button type="button" class="link-btn" data-act="clear-check-filter">显示全部文件</button>
          </div>`);
        }
      }
    });
  });
}

export function renderChecklistHtml(check) {
  const marks = { ok: '✓', partial: '◐', missing: '✗', na: '—' };
  const labels = { ok: '已齐', partial: '待补（缺签字扫描件）', missing: '缺失', na: '不适用' };
  const write = canWrite();
  return (check.items || []).map(it => {
    const reviewed = !!it.review;
    const review = reviewed
      ? `<span class="badge ${it.signed ? 'ok' : 'muted'}">${reviewText(it)}</span>`
      : '';
    const pend = it.pending_upload
      ? ' <span class="badge warn" title="已人工签字确认，文件待上传">待补文件</span>'
      : '';
    const nextOv = it.status === 'na' ? 'missing' : 'na';
    const ovLabel = it.status === 'na' ? '恢复' : '不适用';
    const ops = write ? `<span class="ops">
        <button class="btn-mini" data-act="rev-review" data-no="${it.no}">${reviewed ? '改核' : '核对'}</button>
        <button class="btn-mini" data-act="rev-sign" data-no="${it.no}" ${it.signed ? 'disabled' : ''}>签字</button>
        <button class="btn-mini ghost" data-act="toggle-check-na" data-item="${esc(it.key || String(it.no))}" data-next="${nextOv}">${ovLabel}</button>
        ${reviewed ? `<button class="btn-mini danger" data-act="rev-clear" data-no="${it.no}" title="撤销核对">撤销</button>` : ''}
      </span>` : '';
    return `<div class="check-item st-${esc(it.status)}${reviewed ? ' reviewed' : ''}" data-no="${it.no}" data-status="${esc(it.status)}">
      <span class="mark ${esc(it.status)}" title="${esc(labels[it.status] || '')}">${marks[it.status] || '—'}</span>
      <div class="body">
        <div class="name-line">
          <span class="no">${it.no}.</span>
          <span class="name">${esc(it.name)}</span>
        </div>
        <div class="detail" title="${esc(it.detail || '')}">${esc(it.detail || '')}</div>
        ${(review || pend || (it.review && it.review.reviewed_note)) ? `<div class="review">${review}${pend}${it.review && it.review.reviewed_note ? ` <span class="muted">${esc(it.review.reviewed_note)}</span>` : ''}</div>` : ''}
      </div>
      ${ops}
    </div>`;
  }).join('');
}

async function collectActivityScans(base, rel = '', depth = 0, acc = []) {
  const entries = await api(base + '/files' + (rel ? '?sub=' + enc(rel) : ''));
  for (const e of entries) {
    const path = rel ? `${rel}/${e.name}` : e.name;
    if (e.is_dir) {
      if (depth < 2) await collectActivityScans(base, path, depth + 1, acc);
    } else if (/\.(jpe?g|png|gif|bmp|webp|pdf)$/i.test(e.name)) {
      acc.push(path);
    }
  }
  return acc;
}

function checkItemName(check, no) {
  const it = (check.items || []).find(x => Number(x.no) === Number(no));
  return it ? `${it.no} · ${it.name}` : `第 ${no} 项`;
}

export async function openReviewModal(no, mode) {
  if (!actCtx) return;
  if (!canWrite()) { toast('需 editor/admin 权限', 'warn'); return; }
  const { projectName, dirname } = actCtx;
  const base = `/projects/${enc(projectName)}/activities/${enc(dirname)}`;
  const name = checkItemName(actCtx.detail.check, no);
  const it = (actCtx.detail.check.items || []).find(x => Number(x.no) === Number(no)) || {};
  let scans = [];
  try { scans = await collectActivityScans(base); } catch { /* ignore */ }
  const scanOpts = ['<option value="">不上传扫描件（人工确认，扫描件后补）</option>']
    .concat(scans.map(p => `<option value="${esc(p)}"${it.scan === p ? ' selected' : ''}>${esc(p)}</option>`))
    .join('');
  openModal(`${mode === 'sign' ? '签字确认' : '核对确认'}：${esc(name)}`, `
    <div class="form-grid">
      <label class="field full"><span>备注（可选）</span>
        <textarea id="revNote" placeholder="例如：金额与人数已核对">${esc(it.review && it.review.reviewed_note || '')}</textarea></label>
      <label class="field full"><span>扫描件（可选，仅图片 / PDF）</span>
        <select id="revScan">${scanOpts}</select></label>
    </div>
    <div class="hint" style="margin-top:8px">签字不强制扫描件：现场点击确认即记为已签字，扫描件可后补。</div>
    <div id="revMsg" style="margin-top:10px"></div>
  `, `<button class="btn" data-close-modal>取消</button>
     <button class="btn primary" data-act="rev-submit" data-no="${no}" data-mode="${mode}">确认</button>`);
}

export async function submitReview(node) {
  if (!actCtx) return;
  const no = node.dataset.no;
  const mode = node.dataset.mode;
  const body = {
    item: Number(no),
    note: el('#revNote').value.trim(),
    signed: mode === 'sign',
    scan: el('#revScan').value,
  };
  node.disabled = true;
  el('#revMsg').innerHTML = '<span class="muted">提交中…</span>';
  try {
    await api(`/projects/${enc(actCtx.projectName)}/activities/${enc(actCtx.dirname)}/review`, {
      method: 'POST', body,
    });
    closeModal();
    toast(mode === 'sign' ? `已标记第 ${no} 项为已签字` : `已核对第 ${no} 项`, 'ok');
    await recheckActivity();
  } catch (e) {
    el('#revMsg').innerHTML = `<div class="notice">保存失败：${esc(e.message)}</div>`;
    node.disabled = false;
  }
}

export async function clearReview(no) {
  if (!actCtx) return;
  if (!confirm(`撤销第 ${no} 项的核对记录？`)) return;
  try {
    await api(`/projects/${enc(actCtx.projectName)}/activities/${enc(actCtx.dirname)}/review`, {
      method: 'POST', body: { item: Number(no), clear: true },
    });
    toast(`已撤销第 ${no} 项`, 'ok');
    await recheckActivity();
  } catch (e) {
    toast('撤销失败：' + e.message, 'err');
  }
}

function renderFileRows(entries, sub) {
  const selected = actCtx ? actCtx.selected : 0;
  let list = entries || [];
  if (selected && !sub) {
    const prefixes = CHECK_PREFIX[selected] || [];
    list = prefixes.length
      ? list.filter(e => prefixes.some(p => String(e.name).startsWith(p)))
      : [];
  }
  const HIDDEN_NAMES = new Set(['activity.yaml', 'scores.json', 'thumbs.db', 'desktop.ini']);
  const HIDDEN_DIRS = new Set(['__pycache__']);
  const visible = list.filter(e => {
    if (!e || !e.name) return false;
    const name = String(e.name);
    const low = name.toLowerCase();
    if (name.startsWith('.') || name.startsWith('_')) return false;
    if (e.is_dir) return !HIDDEN_DIRS.has(low);
    if (HIDDEN_NAMES.has(low) || name.startsWith('~$')) return false;
    if (low.endsWith('.md') || low.endsWith('.markdown') || low.endsWith('.tmp') || low.endsWith('.bak')) return false;
    if (low.includes('.bak-') || low.includes('.bak.')) return false;
    return true;
  });

  if (!visible.length) {
    return `<div class="empty">${selected && !sub ? '该清单项下暂无对应文件' : '当前目录为空，可点击上方「+ 上传文件」添加材料'}</div>`;
  }
  return visible.map(item => {
    const path = sub ? `${sub}/${item.name}` : item.name;
    const isDir = !!item.is_dir;
    const ext = fileExt(item.name);
    const isOffice = !isDir && PREVIEW_OFFICE.includes(ext);
    const activeEdits = Array.isArray(window.__swActiveEdits) ? window.__swActiveEdits : [];
    const isEditingNow = !isDir && actCtx && activeEdits.some(ed =>
      ed.project === actCtx.projectName && ed.activity === actCtx.dirname && ed.relPath === path && ed.locked
    );
    const nameHtml = isDir
      ? `<a class="file-link" href="#" data-act="enter-dir" data-path="${esc(path)}">${esc(item.name)}</a>`
      : `<a class="file-link" href="#" data-act="preview" data-path="${esc(path)}">${esc(item.name)}</a>`;
    return `<div class="file-row${isDir ? ' dir' : ''}${isEditingNow ? ' editing' : ''}">
      ${fileTypeBadge(item.name, isDir)}
      <div class="file-main">
        <div class="file-title-line">${nameHtml}${isEditingNow ? '<span class="badge warn edit-live-badge">WPS 编辑中</span>' : ''}</div>
        <div class="file-meta">${isDir ? '文件夹' : esc(fmtBytes(item.size))} · ${esc(fmtTime(item.mtime))}</div>
      </div>
      <div class="file-op">
        ${!isDir && hasNativeOpenFile() ? `<button class="btn primary sm" data-act="open-native" data-path="${esc(path)}">用 WPS/Word 打开</button>` : ''}
        ${isOffice ? `<button class="btn ghost sm" data-act="print-pdf" data-path="${esc(path)}" title="转换并预览/打印 PDF">打印 PDF</button>` : ''}
        ${!isDir ? `<button class="btn ghost sm" data-act="send-feishu" data-path="${esc(path)}" title="发送该文件到我绑定的飞书">发到飞书</button>` : ''}
        ${isDir ? '' : `<button class="btn ghost sm" data-act="download" data-path="${esc(path)}">下载</button>`}
        ${canWrite() ? `<button class="btn ghost sm danger-text" data-act="del-file" data-path="${esc(path)}">删除</button>` : ''}
      </div>
    </div>`;
  }).join('');
}

export function refreshActiveEditBadges() {
  renderFilesPanel();
}

export async function openActivityPrintPdf(path) {
  if (!actCtx) return;
  const { projectName, dirname } = actCtx;
  const url = `${API}/projects/${enc(projectName)}/activities/${enc(dirname)}/preview?path=${enc(path)}`;
  const filename = (String(path).split('/').pop() || 'document').replace(/\.[^.]+$/, '') + '.pdf';
  if (window.SW_HOST && typeof window.SW_HOST.openPrintPdf === 'function') {
    toast('正在转换打印版 PDF…', 'info');
    try {
      const res = await window.SW_HOST.openPrintPdf({ url, filename });
      if (res && res.ok) toast('已打开 PDF，可直接 Ctrl+P 打印', 'ok');
      else toast((res && res.message) || '打开 PDF 失败', 'err');
    } catch (err) {
      toast((err && err.message) || '打开 PDF 失败', 'err');
    }
    return;
  }
  await openPreview(path);
}

export async function sendActivityFileToFeishu(path) {
  if (!actCtx) return;
  const { projectName, dirname } = actCtx;
  const fname = String(path).split('/').pop() || path;
  toast(`正在发送《${fname}》到飞书…`, 'info');
  try {
    const r = await api(`/projects/${enc(projectName)}/activities/${enc(dirname)}/send-feishu`, {
      method: 'POST',
      body: { path },
    });
    toast(`已发送到飞书：${r.filename || fname}`, 'ok');
  } catch (err) {
    toast((err && err.message) || '发送到飞书失败', 'err');
  }
}

function renderFilesPanel() {
  if (!actCtx) return;
  const box = el('#fileList');
  if (!box) return;
  box.innerHTML = renderFileRows(actCtx.entries, actCtx.sub);
}

export async function refreshActivity() {
  if (!actCtx) return;
  const { projectName, dirname, sub } = actCtx;
  const hash = `#/project/${enc(projectName)}/activity/${enc(dirname)}` + (sub ? `?sub=${enc(sub)}` : '');
  if (location.hash === hash) await route(); else location.hash = hash;
}

export async function gotoSub(path) {
  if (!actCtx) return;
  const { projectName, dirname } = actCtx;
  location.hash = `#/project/${enc(projectName)}/activity/${enc(dirname)}?sub=${enc(path)}`;
}

function hasNativeOpenFile() {
  return Boolean(window.SW_HOST && typeof window.SW_HOST.openFile === 'function');
}

export async function openActivityFileNative(path) {
  if (!actCtx || !hasNativeOpenFile()) return;
  const { projectName, dirname } = actCtx;
  const url = `${API}/projects/${enc(projectName)}/activities/${enc(dirname)}/download?path=${enc(path)}`;
  const filename = String(path).split('/').pop() || 'file';
  try {
    const res = await window.SW_HOST.openFile({
      url,
      filename,
      project: projectName,
      activity: dirname,
      relPath: path,
      watchForSync: true,
    });
    if (res && res.ok) toast('已打开本地文档，保存后将提示同步回工作台', 'ok');
    else toast((res && res.message) || '打开失败', 'err');
  } catch (err) {
    toast((err && err.message) || '调用本地程序失败', 'err');
  }
}

export async function downloadActivityFile(path) {
  if (!actCtx) return;
  const { projectName, dirname } = actCtx;
  const url = `${API}/projects/${enc(projectName)}/activities/${enc(dirname)}/download?path=${enc(path)}`;
  const r = await fetch(url, { headers: token ? { 'x-token': token } : {} });
  if (!r.ok) {
    let msg = r.status + '';
    try { const d = await r.json(); msg = d.detail || msg; } catch { /* ignore */ }
    toast('下载失败：' + msg, 'err');
    return;
  }
  const blob = await r.blob();
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = path.split('/').pop() || 'file';
  document.body.appendChild(a);
  a.click();
  setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 800);
}

/* ---------------- 文件预览 ---------------- */
const PREVIEW_IMG = ['jpg', 'jpeg', 'png', 'gif', 'bmp', 'webp'];
const PREVIEW_ARCHIVE = ['zip', 'rar', '7z'];
const PREVIEW_OFFICE = ['docx', 'xlsx', 'doc', 'xls', 'ppt', 'pptx', 'odt', 'ods'];

function fileExt(path) {
  const base = String(path).split('/').pop() || '';
  const i = base.lastIndexOf('.');
  return i > 0 ? base.slice(i + 1).toLowerCase() : '';
}

export function renderSimpleMd(text) {
  const lines = String(text).replace(/\r\n?/g, '\n').split('\n');
  const out = [];
  let inCode = false;
  let inList = false;
  const closeList = () => { if (inList) { out.push('</ul>'); inList = false; } };
  for (const raw of lines) {
    if (/^```/.test(raw)) {
      if (inCode) { out.push('</code></pre>'); inCode = false; }
      else { closeList(); out.push('<pre class="preview-code"><code>'); inCode = true; }
      continue;
    }
    if (inCode) { out.push(esc(raw)); continue; }
    if (!raw.trim()) { closeList(); out.push(''); continue; }
    const h = raw.match(/^(#{1,6})\s+(.*)$/);
    if (h) {
      closeList();
      out.push(`<h${h[1].length}>${inlineMd(h[2])}</h${h[1].length}>`);
      continue;
    }
    const li = raw.match(/^\s*(?:[-*+]|\d+\.)\s+(.*)$/);
    if (li) {
      if (!inList) { out.push('<ul>'); inList = true; }
      out.push(`<li>${inlineMd(li[1])}</li>`);
      continue;
    }
    closeList();
    out.push(`<p>${inlineMd(raw)}</p>`);
  }
  if (inCode) out.push('</code></pre>');
  closeList();
  return `<div class="preview-md">${out.join('\n')}</div>`;
}

function inlineMd(s) {
  return esc(s)
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
}

function previewFoot(path) {
  const nativeBtn = hasNativeOpenFile()
    ? `<button class="btn primary" data-act="preview-open-native" data-path="${esc(path)}">用 WPS/Word 打开</button>`
    : '';
  return `${nativeBtn}<button class="btn${nativeBtn ? '' : ' primary'}" data-act="preview-download" data-path="${esc(path)}">下载</button>
    <button class="btn" data-close-modal>关闭</button>`;
}

function previewMeta(path) {
  const sub = actCtx ? actCtx.sub : '';
  const full = sub ? `${sub}/${path.split('/').pop()}` : path;
  const item = (actCtx && actCtx.entries || []).find(e => (sub ? `${sub}/${e.name}` : e.name) === full)
    || (actCtx && actCtx.entries || []).find(e => e.name === path.split('/').pop());
  return item
    ? `大小 ${esc(fmtBytes(item.size || 0))} · 修改于 ${esc(fmtTime(item.mtime))}`
    : '';
}

export async function openPreview(path) {
  if (!actCtx) return;
  const name = String(path).split('/').pop() || path;
  const ext = fileExt(path);
  if (PREVIEW_ARCHIVE.includes(ext)) {
    await downloadActivityFile(path);
    return;
  }
  if (previewUrl) { URL.revokeObjectURL(previewUrl); previewUrl = ''; }
  openModal('预览 · ' + name, loading(), previewFoot(path), true);
  const foot = previewFoot(path);

  const { projectName, dirname } = actCtx;
  const base = `/projects/${enc(projectName)}/activities/${enc(dirname)}`;
  const isOffice = PREVIEW_OFFICE.includes(ext);
  const url = isOffice
    ? `${API}${base}/preview?path=${enc(path)}`
    : `${API}${base}/download?path=${enc(path)}`;
  if (isOffice) {
    $('modalBody').innerHTML = `<div class="preview-tip">
      <div class="preview-tip-title">${esc(name)}</div>
      <p class="muted">正在转换为 PDF 预览…</p>
      <p class="muted">${previewMeta(path)}</p>
    </div>`;
  }

  const wantText = ext === 'md' || ext === 'markdown' || ext === 'txt';
  try {
    const r = await fetch(url, { headers: token ? { 'x-token': token } : {} });
    if (!r.ok) {
      let msg = String(r.status);
      try { const d = await r.json(); msg = d.detail || msg; } catch { /* ignore */ }
      throw new Error(msg);
    }
    if ($('modal').classList.contains('hidden')) return;

    if (PREVIEW_IMG.includes(ext)) {
      const blob = await r.blob();
      previewUrl = URL.createObjectURL(blob);
      $('modalBody').innerHTML = `<div class="preview-img-wrap"><img src="${previewUrl}" alt="${esc(name)}"></div>`;
    } else if (ext === 'pdf' || isOffice) {
      const blob = await r.blob();
      previewUrl = URL.createObjectURL(blob);
      const note = isOffice
        ? '<div class="preview-note">由服务端转换预览，版式与原件一致；点击「用 WPS/Word 打开」或「下载」可编辑原件</div>'
        : '';
      $('modalBody').innerHTML = note + `<iframe class="preview-frame" src="${previewUrl}" title="${esc(name)}"></iframe>`;
    } else if (wantText) {
      const text = await r.text();
      $('modalBody').innerHTML = ext === 'txt' ? `<pre class="preview-pre">${esc(text)}</pre>` : renderSimpleMd(text);
    } else {
      $('modalBody').innerHTML = `<div class="preview-tip">
        <div class="preview-tip-title">${esc(name)}</div>
        <p>该格式暂不支持在线预览，请下载后打开。</p>
        <p class="muted">${previewMeta(path)}</p>
      </div>`;
    }
  } catch (e) {
    if ($('modal').classList.contains('hidden')) return;
    $('modalBody').innerHTML = `<div class="notice">预览失败：${esc(e.message)}</div>`;
  }
  $('modalFoot').innerHTML = foot;
}

export async function deleteActivityFile(path) {
  if (!actCtx) return;
  const { projectName, dirname } = actCtx;
  if (!confirm(`删除「${path}」？\n会移到回收站，可在活动工作台「工具箱 → 回收站」里恢复。`)) return;
  await api(`/projects/${enc(projectName)}/activities/${enc(dirname)}/files`, {
    method: 'DELETE', body: { path },
  });
  toast('已移入回收站', 'ok');
  await refreshActivity();
}

export async function openTrash() {
  if (!actCtx) return;
  const { projectName, dirname } = actCtx;
  const base = `/projects/${enc(projectName)}/activities/${enc(dirname)}`;
  openModal('回收站', loading());
  let items = [];
  try {
    const res = await api(base + '/trash');
    items = res.items || [];
  } catch (e) {
    $('modalBody').innerHTML = errorState(e.message || '读取回收站失败');
    return;
  }
  const rows = items.map(it => `<tr>
      <td>${esc(it.deleted_at || '—')}</td>
      <td class="mono">${esc(it.original || '')}</td>
      <td>${fmtBytes(it.size || 0)}</td>
      <td>${canWrite() ? `<button class="btn sm" data-act="restore-file" data-trash="${esc(it.trash)}">恢复</button>` : '—'}</td>
    </tr>`).join('');
  $('modalBody').innerHTML = items.length
    ? `<table class="tbl"><thead><tr><th>删除时间</th><th>原路径</th><th>大小</th><th></th></tr></thead>
       <tbody>${rows}</tbody></table>
       <p class="muted" style="margin-top:8px">恢复后回到原位置；原位置已有同名文件会提示冲突。</p>`
    : empty('回收站是空的');
  $('modalFoot').innerHTML = '<button class="btn" data-close-modal>关闭</button>';
}

export async function restoreFromTrash(trashPath) {
  if (!actCtx) return;
  const { projectName, dirname } = actCtx;
  const base = `/projects/${enc(projectName)}/activities/${enc(dirname)}`;
  try {
    await api(base + '/trash/restore', { method: 'POST', body: { trash: trashPath } });
    toast('已恢复', 'ok');
    await openTrash();
    await refreshActivity();
  } catch (e) {
    toast(e.message || '恢复失败', 'err');
  }
}

export async function recheckActivity() {
  if (!actCtx) return;
  const { projectName, dirname } = actCtx;
  const check = await api(`/projects/${enc(projectName)}/activities/${enc(dirname)}/check`);
  actCtx.detail.check = check;
  const list = el('#checkList');
  if (list) {
    list.innerHTML = renderChecklistHtml(check);
    applyCheckFilter('#checkList', actCtx.ckFilter || 'all');
    bindChecklistRowClicks();
  }
  const sum = el('#checkSum');
  if (sum) sum.innerHTML = checkSummary(check);
  const rsum = el('#reviewSum');
  if (rsum) rsum.innerHTML = reviewSummary(check);
  const partial = Number(check.partial_count || 0);
  const missing = Number(check.missing_count || 0);
  if (check.complete) toast('核对完成：材料齐全', 'ok');
  else if (!missing && partial) toast(`核对完成：${partial} 项待补签字件`, 'warn');
  else toast(`核对完成：还缺 ${missing} 项`, 'warn');
}

/* ---------------- 活动目录上传 ---------------- */
async function collectActivityDirs(base, rel = '', depth = 0, acc = []) {
  const entries = await api(base + '/files' + (rel ? '?sub=' + enc(rel) : ''));
  for (const e of entries) {
    if (!e.is_dir) continue;
    const path = rel ? `${rel}/${e.name}` : e.name;
    acc.push(path);
    if (depth < 1) await collectActivityDirs(base, path, depth + 1, acc);
  }
  return acc;
}

export async function openActivityUploadModal() {
  if (!actCtx) return;
  if (!canWrite()) { toast('需 editor/admin 权限', 'warn'); return; }
  const { projectName, dirname } = actCtx;
  const base = `/projects/${enc(projectName)}/activities/${enc(dirname)}`;
  openModal('上传文件到活动目录', `
    <div class="form-grid">
      <label class="field"><span>目标子目录</span>
        <select id="actUpSub"><option value="">活动根目录</option></select></label>
      <label class="field"><span>文件（≤50MB）</span><input type="file" id="actUpFile"></label>
    </div>
    <div class="hint" style="margin-top:8px">同名文件不会覆盖；扩展名限 docx / xlsx / doc / xls / pdf / 图片 / txt / md / zip / 7z。</div>
    <div id="actUpMsg" style="margin-top:10px"></div>
  `, `<button class="btn" data-close-modal>取消</button>
      <button class="btn primary" data-act="act-upload-run">上传</button>`);

  const sel = el('#actUpSub');
  try {
    const dirs = await collectActivityDirs(base);
    sel.innerHTML += dirs.map(d => `<option value="${esc(d)}">${esc(d)}</option>`).join('');
    if (actCtx.sub) sel.value = actCtx.sub;
  } catch (e) {
    toast('子目录列表加载失败：' + e.message, 'warn');
  }
}

export async function uploadActivityFile() {
  if (!actCtx) return;
  const input = el('#actUpFile');
  const f = input && input.files[0];
  if (!f) { toast('请选择文件', 'warn'); return; }
  const { projectName, dirname } = actCtx;
  const sub = el('#actUpSub').value;
  const fd = new FormData();
  fd.append('file', f);
  fd.append('sub', sub);
  el('#actUpMsg').innerHTML = '<span class="muted">上传中…</span>';
  try {
    const d = await api(`/projects/${enc(projectName)}/activities/${enc(dirname)}/upload`, {
      method: 'POST', body: fd,
    });
    closeModal();
    if (d.warning) toast('已上传；' + d.warning, 'warn');
    else toast(`已上传：${d.path}`, 'ok');
    await refreshActivity();
  } catch (e) {
    el('#actUpMsg').innerHTML = `<div class="notice">上传失败：${esc(e.message)}</div>`;
    toast('上传失败：' + e.message, 'err');
  }
}

/* 项目级资料上传 */
export async function openProjectFileModal(project) {
  if (!canWrite()) { toast('需 editor/admin 权限', 'warn'); return; }
  openModal('上传项目资料', `
    <div class="form-grid">
      <label class="field"><span>项目</span>
        <input type="text" id="pfProject" value="${esc(project)}" readonly></label>
      <label class="field"><span>文件</span>
        <input type="file" id="pfFile" accept=".docx,.xlsx,.doc,.xls,.pdf,.zip,.7z">
      </label>
    </div>
    <div class="hint" style="margin-top:10px">
      命中文档清单（19 项）的文件自动归到对应项，落在 <code>报告/</code>；
      认不出的落在 <code>其他/</code>，返回规范命名建议。
    </div>
    <div id="pfMsg" class="hint" style="margin-top:8px"></div>
    <div id="pfResult"></div>
  `, `<button class="btn" data-close-modal>取消</button>
      <button class="btn primary" data-act="pf-upload" id="pfUploadBtn">上传</button>`);
}

export async function doProjectFileUpload() {
  const project = el('#pfProject')?.value || '';
  const input = el('#pfFile');
  const file = input?.files && input.files[0];
  const msg = el('#pfMsg');
  const btn = el('#pfUploadBtn');
  if (!file) { msg.textContent = '请先选择文件'; return; }
  btn.disabled = true;
  msg.textContent = '上传中…';
  try {
    const fd = new FormData();
    fd.append('project', project);
    fd.append('file', file);
    const r = await api('/sw/project-files/upload', { method: 'POST', body: fd });
    const m = r.matched;
    const sug = r.suggestion;
    el('#pfResult').innerHTML = `
      <div class="card" style="margin-top:10px">
        <div class="kv-row"><span class="k">已保存</span><span class="v mono">${esc(r.stored)}</span></div>
        <div class="kv-row"><span class="k">大小</span><span class="v">${(r.size / 1024 / 1024).toFixed(2)} MB</span></div>
        <div class="kv-row"><span class="k">归属</span>
          <span class="v">${m ? `清单第 ${m.item} 项：${esc(m.name)}` : '未命中清单，已放入 其他/'}</span></div>
        ${sug && sug.rename_to ? `
        <div class="kv-row"><span class="k">建议命名</span><span class="v mono">${esc(sug.rename_to)}</span></div>
        <div class="hint">${esc(sug.hint || ('改名为上面这个，就能自动归到第 ' + (sug.item || '?') + ' 项'))}</div>` : ''}
      </div>`;
    msg.textContent = '';
  } catch (e) {
    msg.textContent = '上传失败：' + e.message;
  } finally {
    btn.disabled = false;
  }
}

export {
  applyLlm,
  applyTidy,
  openFillModal,
  openPhotoUploadModal,
  openTidyModal,
  runLlm,
  runPhotoPrecheck,
  submitFill,
  uploadPhotos,
} from './activity-modals.js';
