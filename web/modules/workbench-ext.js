// 社工管理界面 · v3 扩展能力模块 workbench-ext.js（原生 ES Module）
// 收纳所有新接入的前端高价值能力：去 AI 味、照片插表、ZIP 批量传图、单活动导出/新建、
// 清单人工覆盖、编号回填、系统备份、批处理任务、飞书绑定口令、API Key 吊销、AI 运维看板。
import { openModal, closeModal } from './shell.js';
import { route } from './project-wizard.js';

/* ---------------- 顶栏 Spotlight 全局检索 + `/` 快捷键 ---------------- */
export function bindTopSpotlight() {
  const form = $('topSearchForm');
  const inp = $('topSearchInput');
  if (form && inp && !form.dataset.bound) {
    form.dataset.bound = '1';
    form.addEventListener('submit', e => {
      e.preventDefault();
      const q = (inp.value || '').trim();
      location.hash = q ? '#/search?q=' + enc(q) : '#/kb';
    });
    document.addEventListener('keydown', e => {
      if (e.key === '/' && !/INPUT|TEXTAREA|SELECT/.test((document.activeElement || {}).tagName)) {
        if ($('appShell') && !$('appShell').classList.contains('hidden')) {
          e.preventDefault();
          inp.focus();
        }
      }
    });
  }
}

/* ---------------- 活动：去 AI 味工坊（检测 + 改写对比 + 采纳） ---------------- */
export function openAiToneModal() {
  openModal(
    '去 AI 味工坊（检测与改写）',
    `<div class="field">
       <span>粘贴需要去 AI 味的活动文书/总结段落</span>
       <textarea id="toneSrc" rows="6" placeholder="粘贴需要检测或改写的文本…"></textarea>
     </div>
     <div class="row" style="gap:8px;margin-top:8px">
       <button class="btn sm" id="btnToneDetect" type="button">🔍 仅检测痕迹</button>
       <button class="btn primary sm" id="btnToneRewrite" type="button">✨ 一键改写对比</button>
       <span class="muted" id="toneScore"></span>
     </div>
     <div id="toneResult"></div>`,
    '<button class="btn" type="button" data-close-modal>关闭</button>',
    true
  );

  const srcEl = $('toneSrc');
  const resEl = $('toneResult');
  const scoreEl = $('toneScore');
  let lastRewrite = null;

  $('btnToneDetect').onclick = async () => {
    const text = (srcEl.value || '').trim();
    if (!text) { toast('请先输入文本', 'warn'); return; }
    scoreEl.textContent = '检测中…';
    try {
      const d = await api('/materials/ai-tone/detect', { method: 'POST', body: { text } });
      const hits = (d.hits || d.signals || []).map(h =>
        typeof h === 'string' ? h : (h.phrase || h.pattern || JSON.stringify(h))
      );
      scoreEl.textContent = `AI 味指数：${d.score ?? d.ai_score ?? '—'}`;
      resEl.innerHTML = hits.length
        ? `<div class="hint" style="margin-top:10px">命中的 AI 腔表达：${hits.map(x => `<span class="pill warn" style="margin:2px">${esc(x)}</span>`).join('')}</div>`
        : '<div class="hint" style="margin-top:10px">未检出明显 AI 腔痕迹。</div>';
    } catch (e) {
      scoreEl.textContent = '';
      toast('检测失败：' + e.message, 'err');
    }
  };

  $('btnToneRewrite').onclick = async () => {
    const text = (srcEl.value || '').trim();
    if (!text) { toast('请先输入文本', 'warn'); return; }
    scoreEl.textContent = 'AI 改写中…';
    try {
      const d = await api('/materials/ai-tone/rewrite', { method: 'POST', body: { text } });
      const rewritten = d.rewritten || d.text || d.result || '';
      lastRewrite = { original: text, rewritten, meta: d };
      scoreEl.textContent = d.score_after != null ? `改写后指数：${d.score_after}` : '改写完成';
      resEl.innerHTML = `
        <div class="tone-diff">
          <div class="tone-pane"><h4>原文</h4>${esc(text)}</div>
          <div class="tone-pane"><h4>去 AI 味改写</h4>${esc(rewritten)}</div>
        </div>
        <div class="row" style="gap:8px;margin-top:10px">
          <button class="btn primary sm" id="btnToneAdopt" type="button">✓ 采纳并复制</button>
        </div>`;
      $('btnToneAdopt').onclick = async () => {
        if (!lastRewrite) return;
        try {
          if (navigator.clipboard) await navigator.clipboard.writeText(lastRewrite.rewritten);
          await api('/materials/ai-tone/adopt', {
            method: 'POST',
            body: { original: lastRewrite.original, rewritten: lastRewrite.rewritten, adopted: true },
          }).catch(() => null);
          toast('已复制改写结果并记录采纳反馈', 'ok');
        } catch (e) {
          toast('采纳失败：' + e.message, 'err');
        }
      };
    } catch (e) {
      scoreEl.textContent = '';
      toast('改写失败：' + e.message, 'err');
    }
  };
}

/* ---------------- 活动：照片自动插表 ---------------- */
export async function runImagesFill() {
  if (!actCtx) return;
  const base = `/projects/${enc(actCtx.projectName)}/activities/${enc(actCtx.dirname)}`;
  toast('正在将活动照片自动排入记录表…', 'info');
  try {
    const r = await api(base + '/images/fill', { method: 'POST', body: {} });
    toast(r.message || `照片插表完成（${r.inserted ?? r.count ?? '已更新'}）`, 'ok');
    await route();
  } catch (e) {
    toast('照片插表失败：' + e.message, 'err');
  }
}

/* ---------------- 活动：ZIP 压缩包批量传照片 ---------------- */
export function openPhotoZipModal() {
  if (!actCtx) return;
  openModal(
    'ZIP 压缩包批量上传照片',
    `<p class="muted">将现场照片打包为 <code>.zip</code> 后一次性上传，后端自动解压校验并归类。</p>
     <div class="field" style="margin-top:10px">
       <span>选择照片压缩包（.zip）</span>
       <input id="photoZipFile" type="file" accept=".zip,application/zip">
     </div>`,
    '<button class="btn" type="button" data-close-modal>取消</button>'
      + '<button class="btn primary" id="btnDoPhotoZip" type="button">上传并解压</button>'
  );
  $('btnDoPhotoZip').onclick = async () => {
    const f = $('photoZipFile').files && $('photoZipFile').files[0];
    if (!f) { toast('请选择 .zip 文件', 'warn'); return; }
    const fd = new FormData();
    fd.append('file', f);
    fd.append('project', actCtx.projectName);
    fd.append('activity', actCtx.dirname);
    try {
      const r = await api('/sw/photos/upload-archive', { method: 'POST', body: fd });
      closeModal();
      toast(r.message || `已上传解压 ${r.saved || r.count || ''} 张照片`, 'ok');
      await route();
    } catch (e) {
      toast('压缩包上传失败：' + e.message, 'err');
    }
  };
}

/* ---------------- 活动：单活动打包导出 ZIP ---------------- */
export async function exportActivityZip() {
  if (!actCtx) return;
  const url = `${API}/projects/${enc(actCtx.projectName)}/activities/${enc(actCtx.dirname)}/export`;
  toast('正在打包当前活动材料…', 'info');
  try {
    const resp = await fetch(url, { headers: token ? { 'x-token': token, Authorization: 'Bearer ' + token } : {} });
    if (!resp.ok) throw new Error('HTTP ' + resp.status);
    const blob = await resp.blob();
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = `${actCtx.dirname}.zip`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 5000);
    toast('活动导出包已开始下载', 'ok');
  } catch (e) {
    toast('导出失败：' + e.message, 'err');
  }
}

/* ---------------- 活动：生成 README & 人工覆盖清单项 ---------------- */
export async function runActivityReadme() {
  if (!actCtx) return;
  const base = `/projects/${enc(actCtx.projectName)}/activities/${enc(actCtx.dirname)}`;
  try {
    await api(base + '/readme', { method: 'POST', body: {} });
    toast('已生成活动 README', 'ok');
    await route();
  } catch (e) {
    toast('生成失败：' + e.message, 'err');
  }
}

export async function toggleCheckOverride(itemKey, nextStatus) {
  if (!actCtx) return;
  const base = `/projects/${enc(actCtx.projectName)}/activities/${enc(actCtx.dirname)}`;
  try {
    await api(base + '/check', { method: 'PATCH', body: { item: itemKey, status: nextStatus } });
    toast(`已标记「${itemKey}」为 ${nextStatus}`, 'ok');
    await route();
  } catch (e) {
    toast('更新清单状态失败：' + e.message, 'err');
  }
}

/* ---------------- 项目：单场新建活动 & 编号批量回填 ---------------- */
export function openCreateActivityModal(projName) {
  openModal(
    '新建单场活动',
    `<div class="field"><span>活动目录名（如 2026-12-20_长者防诈骗讲座）</span>
       <input id="newActName" placeholder="YYYY-MM-DD_活动主题"></div>
     <div class="field"><span>活动编号（选填，留空自动分配）</span>
       <input id="newActCode" placeholder="如 HD-2026-01"></div>`,
    '<button class="btn" type="button" data-close-modal>取消</button>'
      + '<button class="btn primary" id="btnDoCreateAct" type="button">创建</button>'
  );
  $('btnDoCreateAct').onclick = async () => {
    const dirname = ($('newActName').value || '').trim();
    const code = ($('newActCode').value || '').trim();
    if (!dirname) { toast('请填写活动目录名', 'warn'); return; }
    try {
      await api(`/projects/${enc(projName)}/activities`, {
        method: 'POST',
        body: code ? { dirname, code } : { dirname },
      });
      closeModal();
      toast('活动已创建', 'ok');
      location.hash = `#/project/${enc(projName)}/activity/${enc(dirname)}`;
    } catch (e) {
      toast('创建失败：' + e.message, 'err');
    }
  };
}

export async function runBackfillCodes(projName) {
  try {
    const r = await api(`/projects/${enc(projName)}/activities/backfill-code`, { method: 'POST', body: {} });
    toast(r.message || `编号回填完成（更新 ${r.updated ?? 0} 场）`, 'ok');
    await route();
  } catch (e) {
    toast('编号回填失败：' + e.message, 'err');
  }
}

/* ---------------- 项目：权限审计弹窗（Admin） ---------------- */
export async function openPermAuditModal(projName) {
  openModal('项目权限审计 · ' + projName, loading(), '<button class="btn" type="button" data-close-modal>关闭</button>', true);
  try {
    const d = await api(`/projects/${enc(projName)}/permissions-audit`);
    const rows = (d.items || d.users || d.grants || []).map(u => `<tr>
      <td><b>${esc(u.username || u.user || '—')}</b></td>
      <td>${esc(u.role || '—')}</td>
      <td><span class="badge ${u.level === 'write' ? 'ok' : 'muted'}">${esc(u.level || u.perm || '—')}</span></td>
      <td class="muted">${esc(u.source || u.note || '')}</td>
    </tr>`).join('');
    $('modalBody').innerHTML = rows
      ? `<div class="table-wrap"><table class="tbl"><thead><tr><th>用户</th><th>角色</th><th>权限</th><th>来源/说明</th></tr></thead><tbody>${rows}</tbody></table></div>`
      : `<pre class="mono" style="white-space:pre-wrap;font-size:12px">${esc(JSON.stringify(d, null, 2))}</pre>`;
  } catch (e) {
    $('modalBody').innerHTML = `<div class="notice">获取权限审计失败：${esc(e.message)}</div>`;
  }
}

/* ---------------- 自动化中心：系统备份卡片 & 批处理任务卡片 ---------------- */
export async function renderBackupAndBatchHtml() {
  const [st, runs] = await Promise.all([
    api('/backup/status').catch(() => null),
    api('/backup/runs').catch(() => ({ items: [] })),
  ]);
  const runRows = ((runs && (runs.items || runs.runs)) || []).slice(0, 6).map(r => `<tr>
      <td class="mono">${esc(r.started_at || r.time || r.id || '—')}</td>
      <td>${esc(r.status || (r.ok ? '成功' : '失败'))}</td>
      <td class="muted">${esc(r.summary || r.detail || '')}</td>
    </tr>`).join('');
  const stTxt = st
    ? `${st.status || (st.ok ? '正常' : '异常')} · 最近：${st.last_run || st.updated_at || '—'}`
    : '备份状态暂不可用';

  return `
    <div class="card">
      <div class="card-head">
        <h3>异地备份（Google Drive / Rclone）</h3>
        <button class="btn primary sm" id="btnRunBackup" type="button">▶ 立即触发备份</button>
      </div>
      <p class="muted" style="margin-bottom:10px">${esc(stTxt)}</p>
      ${runRows
        ? `<table class="tbl"><thead><tr><th>时间</th><th>状态</th><th>摘要</th></tr></thead><tbody>${runRows}</tbody></table>`
        : '<div class="muted">暂无备份记录</div>'}
    </div>
    <div class="card">
      <div class="card-head">
        <h3>批量任务中心（Agent Batch）</h3>
      </div>
      <p class="muted" style="margin-bottom:10px">对单个项目下多场活动一键批量核对或生成，并实时轮询后台任务进度。</p>
      <div class="row" style="gap:8px;flex-wrap:wrap">
        <input id="batchProjInput" placeholder="输入项目名（如 2026-huadu）" style="flex:1;min-width:160px">
        <select id="batchActionSel">
          <option value="check">批量核对 15 项清单</option>
          <option value="readme">批量生成 README</option>
        </select>
        <button class="btn primary sm" id="btnStartBatch" type="button">提交批处理</button>
      </div>
      <div id="batchStatus" class="muted" style="margin-top:10px"></div>
    </div>`;
}

export function bindBackupAndBatchEvents() {
  const btnBk = $('btnRunBackup');
  if (btnBk) {
    btnBk.onclick = async () => {
      btnBk.disabled = true;
      try {
        const r = await api('/backup/run', { method: 'POST', body: {} });
        toast(r.message || '备份任务已触发', 'ok');
      } catch (e) {
        toast('触发失败：' + e.message, 'err');
      } finally {
        btnBk.disabled = false;
      }
    };
  }
  const btnBatch = $('btnStartBatch');
  if (btnBatch) {
    btnBatch.onclick = async () => {
      const project = ($('batchProjInput').value || '').trim();
      const action = $('batchActionSel').value;
      const box = $('batchStatus');
      if (!project) { toast('请填写项目名', 'warn'); return; }
      box.textContent = '提交中…';
      try {
        const r = await api('/sw/batch', { method: 'POST', body: { project, action } });
        const tid = r.task_id || r.id;
        box.textContent = tid ? `任务已受理（ID: ${tid}），正在查询状态…` : '批处理已提交';
        if (tid) {
          const poll = async (n) => {
            if (n <= 0) return;
            const st = await api('/sw/tasks/' + enc(tid)).catch(() => null);
            if (!st) return;
            box.textContent = `任务 ${tid}：${st.status || st.state || '运行中'} ${st.progress || ''}`;
            if (st.status === 'done' || st.status === 'completed' || st.status === 'failed') return;
            setTimeout(() => poll(n - 1), 2500);
          };
          poll(12);
        }
      } catch (e) {
        box.textContent = '提交失败：' + e.message;
      }
    };
  }
}

/* ---------------- 公共知识库：手动上传弹窗 ---------------- */
export function openKbUploadModal() {
  openModal(
    '上传文档至公共知识库',
    `<div class="field"><span>选择文件（PDF / DOCX / MD / TXT）</span>
       <input id="kbUpFile" type="file"></div>
     <div class="field"><span>分类标签（选填，如 政策 / 案例 / 模板）</span>
       <input id="kbUpCat" placeholder="政策"></div>`,
    '<button class="btn" type="button" data-close-modal>取消</button>'
      + '<button class="btn primary" id="btnDoKbUp" type="button">上传入库</button>'
  );
  $('btnDoKbUp').onclick = async () => {
    const f = $('kbUpFile').files && $('kbUpFile').files[0];
    if (!f) { toast('请选择文件', 'warn'); return; }
    const fd = new FormData();
    fd.append('file', f);
    const cat = ($('kbUpCat').value || '').trim();
    if (cat) fd.append('category', cat);
    try {
      await api('/kb/public/upload', { method: 'POST', body: fd });
      closeModal();
      toast('已上传至公共知识库', 'ok');
      await route();
    } catch (e) {
      toast('上传失败：' + e.message, 'err');
    }
  };
}

/* ---------------- 系统管理：AI 运维监控看板（LLM Metrics + AI-Tone 采纳率） ---------------- */
export async function renderAiOpsBoardHtml() {
  const [llm, tone] = await Promise.all([
    api('/admin/llm-metrics').catch(() => null),
    api('/admin/ai-tone/feedback').catch(() => null),
  ]);
  const calls = llm ? (llm.total_calls ?? llm.calls ?? '—') : '—';
  const okRate = llm && llm.success_rate != null ? `${llm.success_rate}%` : '—';
  const avgMs = llm && llm.avg_latency_ms != null ? `${llm.avg_latency_ms}ms` : '—';
  const adoptCnt = tone ? (tone.adopted ?? tone.total ?? '—') : '—';
  return `
    <div class="kpi-strip" style="margin-bottom:18px">
      <div class="kpi-cell"><span class="k">LLM 总调用</span><strong class="v">${esc(String(calls))}</strong></div>
      <div class="kpi-cell"><span class="k">调用成功率</span><strong class="v ok">${esc(String(okRate))}</strong></div>
      <div class="kpi-cell"><span class="k">平均耗时</span><strong class="v">${esc(String(avgMs))}</strong></div>
      <div class="kpi-cell"><span class="k">去 AI 味采纳</span><strong class="v">${esc(String(adoptCnt))}</strong></div>
    </div>`;
}
