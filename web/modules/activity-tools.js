// 社工管理界面 · 拆分模块 activity-tools.js（原生 ES Module）
import { canWrite, ensureTemplates, openModal } from './shell.js';
/* ============================================================
 * 4b. 报销校验 / 图注 / 满意度
 * ============================================================ */
function actBase() {
  return `/projects/${enc(actCtx.projectName)}/activities/${enc(actCtx.dirname)}`;
}

/* ---------------- 报销校验 ---------------- */
function invoiceCard(label, value, source, count) {
  return `<div class="money-card">
    <div class="label">${esc(label)}</div>
    <div class="value">${fmtMoney(value)}<span class="unit">元</span></div>
    <div class="muted">${esc(source || '')}${count != null ? ` · ${count} 张` : ''}</div>
  </div>`;
}

function renderInvoiceResult(r) {
  const inv = r['发票'] || {};
  const items = inv.items || [];
  const rows = items.map((it, i) => `<tr>
      <td class="num">${i + 1}</td>
      <td class="nowrap">${esc(it.date || '—')}</td>
      <td class="mono">${esc(it.invoice_no || '—')}</td>
      <td>${esc(it.merchant || '—')}</td>
      <td>${esc(it.item || '—')}</td>
      <td class="num">${fmtMoney(it.amount)}</td>
      <td>${it.parse_error ? `<span class="badge warn" title="${esc(it.parse_error)}">待核对</span>` : ''}</td>
    </tr>`).join('');
  const diffs = Object.entries(r.diff || {})
    .filter(([, v]) => v != null)
    .map(([k, v]) => `${k} ${v > 0 ? '+' : ''}${fmtMoney(v)}`)
    .join(' · ') || '—';
  const issues = (r.issues || []).map(x => `<li>${esc(x)}</li>`).join('');

  $('modalBody').innerHTML = `
    <div class="money-grid">
      ${invoiceCard('决算', (r['决算'] || {}).value, (r['决算'] || {}).source)}
      ${invoiceCard('报销', (r['报销'] || {}).value, (r['报销'] || {}).source)}
      ${invoiceCard('发票', (r['发票'] || {}).value, '', inv.count)}
    </div>
    <div class="row" style="margin:12px 0">
      ${r.consistent ? '<span class="badge ok">三表一致</span>' : '<span class="badge err">不一致</span>'}
      <span class="muted">差异：${esc(diffs)}</span>
    </div>
    ${issues ? `<div class="notice"><b>问题</b><ul class="plain-list">${issues}</ul></div>` : ''}
    <div class="section-title">发票明细（${items.length} 张）</div>
    ${items.length ? `<div class="table-wrap"><table>
      <thead><tr><th>#</th><th>日期</th><th>号码</th><th>商户</th><th>内容</th>
        <th class="num">金额</th><th></th></tr></thead>
      <tbody>${rows}</tbody></table></div>` : empty('12-发票/ 下没有票据')}
    <div id="invMsg" style="margin-top:12px"></div>`;
  $('modalFoot').innerHTML = `<button class="btn" data-close-modal>关闭</button>
    <button class="btn primary" data-act="invoice-report">生成发票明细表</button>`;
}

export async function openInvoiceModal() {
  if (!actCtx) return;
  if (!canWrite()) { toast('需 editor/admin 权限', 'warn'); return; }
  openModal('报销校验', '<div class="loading">扫描发票并比对三表…</div>',
    '<button class="btn" data-close-modal>关闭</button>', true);
  try {
    const r = await api(actBase() + '/invoice/scan', { method: 'POST' });
    actCtx.invoice = r;
    renderInvoiceResult(r);
  } catch (e) {
    $('modalBody').innerHTML = `<div class="notice">扫描失败：${esc(e.message)}</div>`;
    toast('扫描失败：' + e.message, 'err');
  }
}

export async function submitInvoiceReport() {
  if (!actCtx) return;
  el('#invMsg').innerHTML = '<span class="muted">生成中…</span>';
  try {
    const r = await api(actBase() + '/invoice/report', { method: 'POST', body: {} });
    el('#invMsg').innerHTML = `<div class="notice green">已生成 <b>${esc(r.path)}</b>
      （${r.count} 张，合计 ${fmtMoney(r.total)} 元）</div>`;
    toast('发票明细表已生成：' + r.path, 'ok');
  } catch (e) {
    el('#invMsg').innerHTML = `<div class="notice">生成失败：${esc(e.message)}</div>`;
    toast('生成失败：' + e.message, 'err');
  }
}

/* ---------------- 图注 ---------------- */
const CAPTION_SUB = '11-活动照片资料';

function renderCaptionGrid() {
  const cap = actCtx.cap;
  const texts = new Map((cap.captions || []).map(c => [c.file, c.caption]));
  const tiles = cap.photos.map(p => {
    // 后端 write_captions 返回的是文件名；子目录里的照片用相对路径，兜底按 basename 匹配
    const text = texts.has(p.name) ? texts.get(p.name)
      : texts.get(p.name.split('/').pop());
    return `<div class="photo-tile${text != null ? ' has-cap' : ''}">
      <label class="photo-pick">
        <input type="checkbox" data-photo="${esc(p.name)}" ${p.picked ? 'checked' : ''}>
        <span class="ph-name" title="${esc(p.name)}">${esc(p.name)}</span>
      </label>
      ${p.thumb ? `<img src="${p.thumb}" alt="${esc(p.name)}" loading="lazy">`
                : '<div class="ph-noimg">无预览</div>'}
      ${text != null ? `<input class="cap-input" data-cap-file="${esc(p.name)}"
        value="${esc(text)}" title="${esc(text)}">` : ''}
    </div>`;
  }).join('');

  const tplOptions = (cap.tpls || []).map(t =>
    `<option value="${esc(t.name)}" ${t.name === cap.tpl ? 'selected' : ''}>${esc(t.name)}</option>`
  ).join('') || '<option value="">（模板库为空）</option>';

  $('modalBody').innerHTML = `
    <div class="form-grid">
      <label class="field"><span>文风</span>
        <select id="capStyle">${STYLES.map(s =>
          `<option value="${esc(s)}" ${s === cap.style ? 'selected' : ''}>${esc(s)}</option>`).join('')}</select>
      </label>
      <label class="field"><span>落盘模板</span><select id="capTpl">${tplOptions}</select></label>
    </div>
    <div class="notice blue">勾选要配图注的照片（默认程序按文件名挑好的）；生成后可逐条修改。</div>
    <div class="section-title">照片（${cap.photos.length} 张，已选 <span id="capCount">0</span> 张）</div>
    <div class="photo-grid" id="capGrid">${tiles || empty('照片目录为空')}</div>
    <div id="capMsg" style="margin-top:12px"></div>`;
  $('modalFoot').innerHTML = `<button class="btn" data-close-modal>关闭</button>
    <button class="btn" data-act="cap-generate">生成图注</button>
    <button class="btn primary" data-act="cap-apply">应用到模板</button>`;
  syncCapCount();
}

export function syncCapCount() {
  const box = el('#capCount');
  if (!box) return;
  box.textContent = els('[data-photo]').filter(x => x.checked).length;
}

export async function openCaptionModal() {
  if (!actCtx) return;
  if (!canWrite()) { toast('需 editor/admin 权限', 'warn'); return; }
  openModal('生成图注', '<div class="loading">读取照片…</div>',
    '<button class="btn" data-close-modal>关闭</button>', true);
  try {
    const [photos, tpls] = await Promise.all([
      api(`${actBase()}/photos?sub=${enc(CAPTION_SUB)}`),
      ensureTemplates().catch(() => []),
    ]);
    const docx = (tpls || []).filter(t => t.kind === 'docx');
    const preferred = docx.find(t => t.name.includes('简报')) || docx[0];
    actCtx.cap = {
      sub: CAPTION_SUB,
      photos: photos || [], captions: [], style: STYLES[0],
      tpls: docx, tpl: preferred ? preferred.name : '',
    };
    renderCaptionGrid();
  } catch (e) {
    $('modalBody').innerHTML = `<div class="notice">读取照片失败：${esc(e.message)}</div>`;
    toast('读取照片失败：' + e.message, 'err');
  }
}

export async function generateCaptions() {
  if (!actCtx || !actCtx.cap) return;
  const cap = actCtx.cap;
  cap.style = el('#capStyle') ? el('#capStyle').value : cap.style;
  cap.tpl = el('#capTpl') ? el('#capTpl').value : cap.tpl;
  const picked = els('[data-photo]').filter(x => x.checked).map(x => x.dataset.photo);
  if (!picked.length) { toast('至少勾选一张照片', 'warn'); return; }
  el('#capMsg').innerHTML = '<span class="muted">生成中，约需 1.5–4 分钟（LLM 生成 + 文风自检重写）…</span>';
  try {
    const r = await api(actBase() + '/captions', {
      method: 'POST', body: { sub: cap.sub || CAPTION_SUB, style: cap.style, picked },
    });
    cap.captions = r || [];
    const chosen = new Set(picked);
    cap.photos.forEach(p => { p.picked = chosen.has(p.name); });
    renderCaptionGrid();
    toast(`已生成 ${cap.captions.length} 条图注`, 'ok');
  } catch (e) {
    el('#capMsg').innerHTML = `<div class="notice">生成失败：${esc(e.message)}</div>`;
    toast('图注生成失败：' + e.message, 'err');
  }
}

export async function applyCaptions() {
  if (!actCtx || !actCtx.cap) return;
  const captions = els('[data-cap-file]').map(inp => ({
    file: inp.dataset.capFile, caption: inp.value.trim(),
  })).filter(c => c.caption);
  if (!captions.length) { toast('还没有图注，先点「生成图注」', 'warn'); return; }
  const tpl = el('#capTpl') ? el('#capTpl').value : '';
  if (!tpl) { toast('请先选择落盘模板（弹窗顶部「落盘模板」）', 'warn'); return; }
  el('#capMsg').innerHTML = '<span class="muted">落盘中…</span>';
  try {
    // picked 用图注的顺序，照片与图注才会一张对一条（后端按序插图）
    const picked = captions.map(c => c.file);
    const r = await api(actBase() + '/captions/fill', {
      method: 'POST', body: { captions, template: tpl, picked },
    });
    const missing = r.missing || [];
    el('#capMsg').innerHTML = `<div class="notice green">已落盘 <b>${esc(r.path)}</b>，
      填充 ${r.filled} 处，插图 ${r.images || 0} 张${missing.length ? `；缺 ${missing.length} 个占位符：${esc(missing.join('、'))}` : ''}</div>`;
    toast('图注已应用：' + r.path, 'ok');
  } catch (e) {
    el('#capMsg').innerHTML = `<div class="notice">落盘失败：${esc(e.message)}</div>`;
    toast('落盘失败：' + e.message, 'err');
  }
}

/* ---------------- 满意度 ---------------- */
function satRow(entry, index) {
  const score = entry.score == null ? '' : entry.score;
  const checked = entry.satisfied === true
    || (entry.satisfied == null && score !== '' && Number(score) >= 80);
  return `<tr data-sat-row data-file="${esc(entry.file)}">
    <td class="num">${index + 1}</td>
    <td class="mono">${esc(entry.file)}</td>
    <td><input type="number" min="0" max="100" step="1" class="sat-score"
      data-sat-score value="${esc(score)}" placeholder="0-100"></td>
    <td><input type="checkbox" data-sat-ok ${checked ? 'checked' : ''}></td>
    <td><button class="btn sm danger" data-act="sat-del">删除</button></td>
  </tr>`;
}

function renderSatTable() {
  const rows = actCtx.sat || [];
  $('modalBody').innerHTML = `
    <div class="sat-stats" id="satStats"></div>
    <div class="notice blue">按问卷照片逐张录分；分数 ≥80 时「三题满意」自动勾上，可手动改。</div>
    ${rows.length ? `<div class="table-wrap"><table>
      <thead><tr><th>#</th><th>文件名</th><th class="num">分数</th><th>三题满意</th><th></th></tr></thead>
      <tbody>${rows.map(satRow).join('')}</tbody></table></div>`
    : empty('04-满意度调查表资料/ 下没有问卷照片')}
    <div id="satMsg" style="margin-top:12px"></div>`;
  const hasExcelSync = Boolean(window.SW_HOST && typeof window.SW_HOST.openExcelSync === 'function');
  $('modalFoot').innerHTML = `<button class="btn" data-close-modal>关闭</button>
    ${hasExcelSync ? '<button class="btn" data-act="sat-wps-excel">用 WPS 表格编辑</button>' : '<button class="btn" data-act="sat-export-xlsx">导出 Excel</button><button class="btn" data-act="sat-import-xlsx">导入 Excel</button>'}
    <button class="btn" data-act="sat-save">保存分数</button>
    <button class="btn primary" data-act="sat-fill">生成汇总表</button>`;
  refreshSatStats();
}

export async function openSatWpsExcel() {
  if (!actCtx) return;
  const { projectName, dirname } = actCtx;
  const base = `${API}/projects/${enc(projectName)}/activities/${enc(dirname)}/satisfaction`;
  try {
    const res = await window.SW_HOST.openExcelSync({
      downloadUrl: `${base}/export-xlsx`,
      importUrl: `${base}/import-xlsx`,
      filename: `${dirname}-满意度录分.xlsx`,
      project: projectName,
      activity: dirname,
      kind: 'satisfaction',
    });
    if (res && res.ok) toast('已打开 WPS 表格，填完 Ctrl+S 即自动回传刷新', 'ok');
    else toast((res && res.message) || '打开 WPS 表格失败', 'err');
  } catch (err) {
    toast((err && err.message) || '打开 WPS 表格失败', 'err');
  }
}

export async function exportSatXlsx() {
  if (!actCtx) return;
  const url = `${API}${actBase()}/satisfaction/export-xlsx`;
  const r = await fetch(url, { headers: token ? { 'x-token': token } : {} });
  if (!r.ok) { toast('导出失败', 'err'); return; }
  const blob = await r.blob();
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `${actCtx.dirname}-满意度录分.xlsx`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 2000);
}

export function triggerSatImportXlsx() {
  if (!actCtx) return;
  const inp = document.createElement('input');
  inp.type = 'file';
  inp.accept = '.xlsx,.xlsm';
  inp.onchange = async () => {
    const f = inp.files && inp.files[0];
    if (!f) return;
    const fd = new FormData();
    fd.append('file', f);
    try {
      const r = await api(actBase() + '/satisfaction/import-xlsx', { method: 'POST', body: fd });
      toast(`已导入 ${r.count} 条评分`, 'ok');
      await openSatModal();
    } catch (e) {
      toast('导入失败：' + e.message, 'err');
    }
  };
  inp.click();
}

export function refreshSatStats() {
  const box = el('#satStats');
  if (!box) return;
  let count = 0, total = 0, hit = 0;
  for (const tr of els('[data-sat-row]')) {
    const raw = tr.querySelector('[data-sat-score]').value.trim();
    const score = Number(raw);
    if (raw === '' || isNaN(score)) continue;
    count += 1;
    total += score;
    if (tr.querySelector('[data-sat-ok]').checked) hit += 1;
  }
  const avg = count ? total / count : null;
  const rate = count ? `${Math.round(hit / count * 100)}%（${hit}/${count}）` : '—';
  box.innerHTML = `
    <span>份数 <b>${count}</b></span>
    <span>总得分 <b>${count ? fmtMoney(total).replace(/\.00$/, '') : '—'}</b></span>
    <span>平均分 <b>${avg == null ? '—' : avg.toFixed(2)}</b></span>
    <span>满意率 <b>${rate}</b></span>
    <span>等级 <b>${SAT_GRADE(avg) || '—'}</b></span>`;
}

function satPayload() {
  return els('[data-sat-row]').map(tr => {
    const raw = tr.querySelector('[data-sat-score]').value.trim();
    return {
      file: tr.dataset.file,
      score: raw === '' ? null : Number(raw),
      satisfied: tr.querySelector('[data-sat-ok]').checked,
    };
  });
}

export async function openSatModal() {
  if (!actCtx) return;
  if (!canWrite()) { toast('需 editor/admin 权限', 'warn'); return; }
  openModal('满意度统计', '<div class="loading">读取问卷清单…</div>',
    '<button class="btn" data-close-modal>关闭</button>', true);
  try {
    let rows = await api(actBase() + '/satisfaction');
    if (!rows || !rows.length) {
      rows = await api(actBase() + '/satisfaction/list', { method: 'POST' });
    }
    actCtx.sat = rows || [];
    renderSatTable();
  } catch (e) {
    $('modalBody').innerHTML = `<div class="notice">读取失败：${esc(e.message)}</div>`;
    toast('读取失败：' + e.message, 'err');
  }
}

export async function saveScores(quiet = false) {
  try {
    const r = await api(actBase() + '/satisfaction', {
      method: 'PUT', body: { scores: satPayload() },
    });
    if (!quiet) {
      el('#satMsg').innerHTML = `<div class="notice green">已保存 ${r.count} 条分数到
        <b>${esc(r.path)}</b></div>`;
      toast('分数已保存', 'ok');
    }
    return r;
  } catch (e) {
    el('#satMsg').innerHTML = `<div class="notice">保存失败：${esc(e.message)}</div>`;
    toast('保存失败：' + e.message, 'err');
    throw e;
  }
}

export async function fillSatSummary() {
  if (!actCtx) return;
  el('#satMsg').innerHTML = '<span class="muted">保存并生成中…</span>';
  try {
    await saveScores(true);
  } catch {
    return;
  }
  try {
    const r = await api(actBase() + '/satisfaction/fill', { method: 'POST' });
    el('#satMsg').innerHTML = `<div class="notice green">
      已生成 <b>${esc(r.path)}</b>：${r.份数} 份 · 总得分 ${r.总得分} · 平均
      ${r.平均分} · 满意率 ${esc(r.满意率)} · ${esc(r.评定等级)}</div>`;
    toast('汇总表已生成：' + r.path, 'ok');
  } catch (e) {
    el('#satMsg').innerHTML = `<div class="notice">生成失败：${esc(e.message)}</div>`;
    toast('生成失败：' + e.message, 'err');
  }
}
