// 社工管理界面 · 拆分模块 events.js（原生 ES Module）
import { addFieldNote, openImportMinutesModal, openWorkflowRejectModal, runWorkflowAction, submitImportMinutes, submitWorkflowReject } from './activity-stage.js';
import { applyCaptions, exportSatXlsx, fillSatSummary, generateCaptions, openCaptionModal, openInvoiceModal, openSatModal, openSatWpsExcel, refreshSatStats, saveScores, submitInvoiceReport, syncCapCount, triggerSatImportXlsx } from './activity-tools.js';
import { applyCheckFilter, applyLlm, applyTidy, clearChecklistFilter, clearReview, deleteActivityFile, doProjectFileUpload, downloadActivityFile, gotoSub, openActivityFileNative, openActivityPrintPdf, openActivityUploadModal, openFillModal, openPhotoUploadModal, openPreview, openProjectFileModal, openReviewModal, openTidyModal, openTrash, recheckActivity, refreshActivity, restoreFromTrash, runLlm, runPhotoPrecheck, sendActivityFileToFeishu, submitFill, submitReview, switchActivityWsTab, uploadActivityFile, uploadPhotos } from './activity.js';
import { toggleCopilotDock } from './copilot.js';
import { copyText, createUser, issueUserKey, keyLegacy, openUserEdit, openUserPerms, pageUsers, revealKey, saveUser, saveUserPerms } from './admin.js';
import { deleteDoc, loadDocsPane, pageDoc, runSearch, uploadDoc } from './docs.js';
import { kbSettingsRun, kbSettingsSave, kbSrcAdd, kbSrcDel, kbSrcRun, kbState, pageKb, runKbSearch } from './kb.js';
import { createProjectFromNewProj, newProjState, openNewProjectModal, parseHash, renderNewProjectModal, route, setNewProjState, uploadNewProjectDoc } from './project-wizard.js';
import { openSplitModal } from './projects.js';
import { closeModal, consumeFeishuBindFromSearch, currentSuite, logoutLocal, navFoldToggle, renderSidebar, setCurrentSuite, setTplSuiteCache, showApp, tplSuiteCache } from './shell.js';
import { pageSync, pageTemplates, runGenerate, startCogneeIndex, startFeishuSync, tplExpanded } from './templates-sync.js';
import { bindTopSpotlight, exportActivityZip, openAiToneModal, openCreateActivityModal, openKbUploadModal, openPermAuditModal, openPhotoZipModal, runActivityReadme, runBackfillCodes, runImagesFill, toggleCheckOverride } from './workbench-ext.js';
/* ============================================================
 * 9. 全局事件
 * ============================================================ */
bindTopSpotlight();
document.addEventListener('click', async e => {
  // 点击下拉菜单外部或选中某项后自动收起 <details class="sw-dropdown">
  document.querySelectorAll('details.sw-dropdown[open]').forEach(dd => {
    if (!dd.contains(e.target) || e.target.closest('.dd-item')) {
      dd.removeAttribute('open');
    }
  });
  const closer = e.target.closest('[data-close-modal]');
  if (closer) {
    const created = newProjState && newProjState.step === 'done';
    closeModal();
    if (created) {
      // 新建项目成功后关弹窗：项目列表已经变了，但 location.hash 仍是 #/dashboard，
      // 设同一个 hash 不会触发 hashchange —— 不主动重渲染，用户就会看到
      // 「提示建好了、列表里却没有」。
      setNewProjState(null);
      projectsCache = null; projectsPromise = null;
      const parts = parseHash().parts;
      if (!parts.length || parts[0] === 'dashboard') await route();
    }
    return;
  }
  const node = e.target.closest('[data-act]');
  if (!node) return;
  const act = node.dataset.act;
  try {
    if (act === 'reload') { await route(); return; }
    if (act === 'act-view') {
      const name = parseHash().parts[1];
      location.hash = `#/project/${enc(name)}/activities?view=${node.dataset.view}`;
      return;
    }
    if (act === 'act-ws-tab') {
      switchActivityWsTab(node.dataset.tab || 'files');
      return;
    }
    if (act === 'act-check-filter') {
      const mode = node.dataset.filter || 'all';
      if (actCtx) actCtx.ckFilter = mode;
      els('[data-filter-group="act-check"] .fp-btn').forEach(b => b.classList.toggle('active', b.dataset.filter === mode));
      applyCheckFilter('#checkList', mode);
      return;
    }
    if (act === 'proj-check-filter') {
      const mode = node.dataset.filter || 'all';
      els('[data-filter-group="proj-check"] .fp-btn').forEach(b => b.classList.toggle('active', b.dataset.filter === mode));
      applyCheckFilter('#projCheckList', mode);
      return;
    }
    if (act === 'clear-check-filter') {
      clearChecklistFilter();
      return;
    }
    if (act === 'open-split') { await openSplitModal(); return; }
    if (act === 'split-create') {
      const name = node.dataset.project;
      node.disabled = true;
      const r = await api(`/projects/${enc(name)}/activities/split`, {
        method: 'POST', body: { dry_run: false },
      });
      closeModal();
      toast(`已创建 ${(r.created || []).length} 个目录`, 'ok');
      await route();
      return;
    }
    if (act === 'enter-dir') {
      e.preventDefault();
      await gotoSub(node.dataset.path);
      return;
    }
    if (act === 'go-root') {
      e.preventDefault();
      if (actCtx) location.hash = `#/project/${enc(actCtx.projectName)}/activity/${enc(actCtx.dirname)}`;
      return;
    }
    if (act === 'go-sub') {
      e.preventDefault();
      await gotoSub(node.dataset.sub);
      return;
    }
    if (act === 'up-dir') {
      e.preventDefault();
      if (!actCtx) return;
      const parts = actCtx.sub.split('/').filter(Boolean);
      parts.pop();
      if (parts.length) await gotoSub(parts.join('/'));
      else location.hash = `#/project/${enc(actCtx.projectName)}/activity/${enc(actCtx.dirname)}`;
      return;
    }
    if (act === 'open-native') { e.preventDefault(); await openActivityFileNative(node.dataset.path); return; }
    if (act === 'print-pdf') { e.preventDefault(); await openActivityPrintPdf(node.dataset.path); return; }
    if (act === 'send-feishu') { e.preventDefault(); await sendActivityFileToFeishu(node.dataset.path); return; }
    if (act === 'download') { e.preventDefault(); await downloadActivityFile(node.dataset.path); return; }
    if (act === 'preview') { e.preventDefault(); await openPreview(node.dataset.path); return; }
    if (act === 'preview-open-native') { await openActivityFileNative(node.dataset.path); return; }
    if (act === 'preview-download') { await downloadActivityFile(node.dataset.path); return; }
    if (act === 'del-file') { await deleteActivityFile(node.dataset.path); return; }
    if (act === 'open-trash') { await openTrash(); return; }
    if (act === 'restore-file') { await restoreFromTrash(node.dataset.trash); return; }
    if (act === 'do-check') { await recheckActivity(); return; }
    if (act === 'rev-review') { await openReviewModal(node.dataset.no, 'review'); return; }
    if (act === 'rev-sign') { await openReviewModal(node.dataset.no, 'sign'); return; }
    if (act === 'rev-clear') { await clearReview(node.dataset.no); return; }
    if (act === 'rev-submit') { await submitReview(node); return; }
    if (act === 'fn-add') {
      if (actCtx) await addFieldNote(actCtx.projectName, actCtx.dirname, refreshActivity);
      return;
    }
    if (act === 'fn-import-minutes') {
      if (actCtx) openImportMinutesModal();
      return;
    }
    if (act === 'fn-import-minutes-submit') {
      if (actCtx) await submitImportMinutes(actCtx.projectName, actCtx.dirname, refreshActivity);
      return;
    }
    if (act === 'wf-submit') {
      if (actCtx) await runWorkflowAction(actCtx.projectName, actCtx.dirname, 'submit', '', refreshActivity);
      return;
    }
    if (act === 'wf-approve') {
      if (actCtx) await runWorkflowAction(actCtx.projectName, actCtx.dirname, 'approve', '', refreshActivity);
      return;
    }
    if (act === 'wf-reopen') {
      if (actCtx) await runWorkflowAction(actCtx.projectName, actCtx.dirname, 'reopen', '', refreshActivity);
      return;
    }
    if (act === 'wf-reject-open') {
      if (actCtx) openWorkflowRejectModal();
      return;
    }
    if (act === 'wf-reject-submit') {
      if (actCtx) await submitWorkflowReject(actCtx.projectName, actCtx.dirname, refreshActivity);
      return;
    }
    if (act === 'refresh-act') { await refreshActivity(); return; }
    if (act === 'sync-feishu') {
      if (!actCtx) return;
      if (!isAdmin()) { toast('需 admin 权限', 'warn'); return; }
      const r = await api('/sync/feishu', { method: 'POST', body: { project: actCtx.projectName } });
      toast(r.task || '飞书同步已在后台开始', 'ok');
      return;
    }
    if (act === 'open-fill') { await openFillModal(); return; }
    if (act === 'open-ai-tone') { openAiToneModal(); return; }
    if (act === 'do-images-fill') { await runImagesFill(); return; }
    if (act === 'open-photo-zip') { openPhotoZipModal(); return; }
    if (act === 'export-act-zip') { await exportActivityZip(); return; }
    if (act === 'do-act-readme') { await runActivityReadme(); return; }
    if (act === 'toggle-check-na') { await toggleCheckOverride(node.dataset.item, node.dataset.next); return; }
    if (act === 'open-create-act') { openCreateActivityModal(node.dataset.project || parseHash().parts[1] || ''); return; }
    if (act === 'do-backfill-code') { await runBackfillCodes(node.dataset.project || parseHash().parts[1] || ''); return; }
    if (act === 'open-perm-audit') { await openPermAuditModal(node.dataset.project || parseHash().parts[1] || ''); return; }
    if (act === 'open-kb-upload') { openKbUploadModal(); return; }
    if (act === 'act-upload') { await openActivityUploadModal(); return; }
    if (act === 'act-upload-run') { await uploadActivityFile(); return; }
    if (act === 'open-photo-upload') { await openPhotoUploadModal(); return; }
    if (act === 'open-newproject') { openNewProjectModal(); return; }
    if (act === 'np-upload') { await uploadNewProjectDoc(); return; }
    if (act === 'np-create') { await createProjectFromNewProj(); return; }
    if (act === 'np-restart') { setNewProjState({ step: 'pick' }); renderNewProjectModal(); return; }
    if (act === 'np-open') {
      const name = (newProjState && newProjState.result && newProjState.result.project) || '';
      setNewProjState(null);
      closeModal();
      if (name) location.hash = `#/project/${enc(name)}`;
      return;
    }
    if (act === 'np-goto-perms') {
      const proj = node.dataset.project || '';
      closeModal();
      // 带上 ?grant=<项目>，用户管理页会高亮新项目并默认选「读写」
      location.hash = `#/admin/users${proj ? '?grant=' + enc(proj) : ''}`;
      return;
    }
    if (act === 'open-projfile') { await openProjectFileModal(node.dataset.project || parseHash().parts[1] || ''); return; }
    if (act === 'export-proj-pack') {
      const pname = node.dataset.project || parseHash().parts[1] || '';
      if (!pname) return;
      toast('正在打包项目验收包（含自评报告）…', 'info');
      const res = await fetch(`${API}/projects/${enc(pname)}/export-pack`, {
        headers: token ? { 'x-token': token } : {},
      });
      if (!res.ok) throw new Error(`导出失败（HTTP ${res.status}）`);
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `${pname}-验收包.zip`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
      toast('项目验收包已开始下载', 'ok');
      return;
    }
    if (act === 'pf-upload') { await doProjectFileUpload(); return; }
    if (act === 'photo-pick') { e.preventDefault(); el('#photoFiles').click(); return; }
    if (act === 'photo-precheck') { await runPhotoPrecheck(); return; }
    if (act === 'photo-upload') { await uploadPhotos(); return; }
    if (act === 'photo-done') { closeModal(); await refreshActivity(); return; }
    if (act === 'fill-submit') { await submitFill(); return; }
    if (act === 'close-refresh') { closeModal(); await refreshActivity(); return; }
    if (act === 'open-tidy') { await openTidyModal(); return; }
    if (act === 'tidy-apply') { await applyTidy(); return; }
    if (act === 'nav-fold') {
      e.preventDefault(); e.stopPropagation();
      const key = node.dataset.fold;
      navFoldToggle(key);
      // 三类折叠目标的 class 不同：项目 .nav-project、社区 .nav-community、
      // 一级分组 .nav-group。按 fold key 前缀 + DOM 祖先定位。
      const wrap = node.closest('.nav-project, .nav-community, .nav-group');
      if (!wrap) return;
      const open = !wrap.classList.contains('open');
      wrap.classList.toggle('open', open);
      const arrow = node.classList.contains('nav-fold') ? node
        : (node.querySelector(':scope > .nav-fold') || node.querySelector(':scope > .nav-fold-ico'));
      if (arrow) arrow.textContent = open ? '▾' : '▸';
      const label = open ? '收起' : '展开';
      if (node.title !== undefined) node.title = label;
      if (arrow) arrow.title = label;
      return;
    }
    if (act === 'tpl-suite-create') {
      const name = ($('newSuiteName')?.value || '').trim();
      if (!name) { toast('请输入新模板套名称', 'warn'); return; }
      await api('/template-suites', { method: 'POST', body: { name } });
      setCurrentSuite(name);
      setTplSuiteCache(null);
      tplCache = null;
      toast(`已创建模板套「${name}」`, 'ok');
      await pageTemplates(parseHash().params);
      return;
    }
    if (act === 'tpl-upload') {
      const input = $('tplUploadFile');
      const file = input && input.files && input.files[0];
      if (!file) { toast('请先选择 .docx 或 .xlsx 模板文件', 'warn'); return; }
      const fd = new FormData();
      fd.append('file', file);
      await api('/template-suites/' + encodeURIComponent(currentSuite) + '/templates', {
        method: 'POST', body: fd,
      });
      tplCache = null;
      toast(`已上传到「${currentSuite}」`, 'ok');
      await pageTemplates(parseHash().params);
      return;
    }
    if (act === 'llm-run') { await runLlm(); return; }
    if (act === 'llm-apply') { await applyLlm(); return; }
    if (act === 'open-invoice') { await openInvoiceModal(); return; }
    if (act === 'invoice-report') { await submitInvoiceReport(); return; }
    if (act === 'open-caption') { await openCaptionModal(); return; }
    if (act === 'cap-generate') { await generateCaptions(); return; }
    if (act === 'cap-apply') { await applyCaptions(); return; }
    if (act === 'open-sat') { await openSatModal(); return; }
    if (act === 'sat-wps-excel') { await openSatWpsExcel(); return; }
    if (act === 'sat-export-xlsx') { await exportSatXlsx(); return; }
    if (act === 'sat-import-xlsx') { triggerSatImportXlsx(); return; }
    if (act === 'sat-save') { await saveScores(); return; }
    if (act === 'sat-fill') { await fillSatSummary(); return; }
    if (act === 'sat-del') {
      const tr = node.closest('[data-sat-row]');
      if (tr) tr.remove();
      refreshSatStats();
      return;
    }
    if (act === 'tpl-tab') {
      location.hash = node.dataset.tab === 'generate' ? '#/templates?tab=generate' : '#/templates';
      return;
    }
    if (act === 'tpl-toggle') {
      const name = node.dataset.name;
      if (tplExpanded.has(name)) tplExpanded.delete(name); else tplExpanded.add(name);
      await pageTemplates(parseHash().params);
      return;
    }
    if (act === 'gen-run') { await runGenerate(); return; }
    if (act === 'sync-run') { await startFeishuSync(); return; }
    if (act === 'index-run') { await startCogneeIndex(); return; }
    if (act === 'ds-refresh') { await pageSync(); return; }
    if (act === 'search-tab') {
      location.hash = node.dataset.tab === 'docs' ? '#/search?tab=docs' : '#/search';
      return;
    }
    if (act === 'search-run') { await runSearch(); return; }
    if (act === 'kb-tab') {
      const t = node.dataset.tab;
      location.hash = t === 'docs' ? '#/kb/docs'
        : t === 'search' ? '#/kb/search'
        : t === 'src' ? '#/kb/src'
        : t === 'settings' ? '#/kb/settings' : '#/kb';
      return;
    }
    if (act === 'kb-src-add') { await kbSrcAdd(); return; }
    if (act === 'kb-src-del') { await kbSrcDel(node.dataset.url); return; }
    if (act === 'kb-src-run') { await kbSrcRun(node); return; }
    if (act === 'kb-settings-save') { await kbSettingsSave(); return; }
    if (act === 'kb-settings-run') { await kbSettingsRun(); return; }
    if (act === 'kb-search') {
      const q = el('#kbQ');
      kbState.q = q ? q.value.trim() : '';
      kbState.offset = 0;
      await pageKb('docs');
      return;
    }
    if (act === 'kb-semantic-search') {
      await runKbSearch();
      return;
    }
    if (act === 'kb-page') {
      kbState.offset = Number(node.dataset.offset) || 0;
      await pageKb('docs');
      return;
    }
    if (act === 'docs-filter') { await loadDocsPane(); return; }
    if (act === 'upload-run') { await uploadDoc(); return; }
    if (act === 'doc-del') { await deleteDoc(node.dataset.token, node.dataset.name); return; }
    if (act === 'doc-source') { await downloadDocSource(); return; }
    if (act === 'doc-edit') {
      el('#docEditor').value = actCtx.docContent;
      el('#docView').classList.add('hidden');
      el('#docEditor').classList.remove('hidden');
      el('#docEditBar').classList.remove('hidden');
      return;
    }
    if (act === 'doc-cancel') {
      el('#docEditor').classList.add('hidden');
      el('#docView').classList.remove('hidden');
      el('#docEditBar').classList.add('hidden');
      return;
    }
    if (act === 'doc-save') {
      const r = await api('/docs/' + enc(actCtx.docToken), {
        method: 'PATCH', body: { content: el('#docEditor').value },
      });
      toast(r.reconcile && r.reconcile.warning ? '已保存；索引重建：' + r.reconcile.warning : '已保存', 'ok');
      await pageDoc(actCtx.docToken);
      return;
    }
    if (act === 'doc-delete') {
      if (!confirm('确认删除（移入回收站）？')) return;
      await api('/docs/' + enc(actCtx.docToken), { method: 'DELETE' });
      toast('已删除', 'ok');
      location.hash = '#/search?tab=docs';
      return;
    }
    if (act === 'key-show') {
      const id = node.dataset.keyid, uid = node.dataset.uid;
      try {
        const secret = await revealKey(id);
        const span = $('keysec-' + id);
        const shown = node.dataset.shown === '1';
        if (span) span.textContent = shown ? maskSecret(secret) : secret;
        node.dataset.shown = shown ? '0' : '1';
        node.textContent = shown ? '显示' : '隐藏';
      } catch (e) {
        if (e.status === 409) keyLegacy(id, uid, e.message);
        else toast('显示失败：' + e.message, 'err');
      }
      return;
    }
    if (act === 'key-copy') {
      const id = node.dataset.keyid, uid = node.dataset.uid;
      try {
        await copyText(await revealKey(id));
      } catch (e) {
        if (e.status === 409) keyLegacy(id, uid, e.message);
        else toast('复制失败：' + e.message, 'err');
      }
      return;
    }
    if (act === 'user-key-issue') { await issueUserKey(node.dataset.uid); return; }
    if (act === 'user-create') { await createUser(); return; }
    if (act === 'user-edit') { await openUserEdit(node.dataset.uid); return; }
    if (act === 'user-creds') { if (window.openUserCredsModal) await window.openUserCredsModal(node.dataset.uid, node.dataset.name); return; }
    if (act === 'user-perms') { await openUserPerms(node.dataset.uid); return; }
    if (act === 'user-perms-save') { await saveUserPerms(node.dataset.uid); return; }
    if (act === 'user-save') { await saveUser(node.dataset.uid); return; }
    if (act === 'user-del') {
      if (!confirm(`硬删除用户「${node.dataset.name}」？其 API Key 和会话会一并删除，不可恢复。`)) return;
      await api('/admin/users/' + node.dataset.uid, { method: 'DELETE' });
      toast('用户已删除', 'ok');
      await pageUsers();
      return;
    }
    if (act === 'user-toggle') {
      const uid = node.dataset.uid;
      await api('/admin/users/' + uid, {
        method: 'PATCH', body: { enabled: node.dataset.enabled !== '1' },
      });
      toast('状态已更新', 'ok');
      await pageUsers();
      return;
    }
    if (act === 'user-pass') {
      const pw = prompt(`给「${node.dataset.name}」设置新密码：`);
      if (!pw) return;
      await api('/admin/users/' + node.dataset.uid, { method: 'PATCH', body: { password: pw } });
      toast('密码已重置，该账号旧会话已失效', 'ok');
      return;
    }
    if (act === 'user-kick') {
      if (!confirm(`踢掉「${node.dataset.name}」的全部会话？`)) return;
      const r = await api(`/admin/users/${node.dataset.uid}/sessions`, { method: 'DELETE' });
      toast(`已踢下线（${r.removed || 0} 个会话）`, 'ok');
      return;
    }
    if (act === 'key-revoke') {
      if (!confirm('确认吊销该 API Key？吊销后立即失效。')) return;
      await api('/sw/keys/' + enc(node.dataset.keyid), { method: 'DELETE' });
      toast('API Key 已吊销', 'ok');
      await pageUsers();
      return;
    }
  } catch (err) {
    toast(err.message || '操作失败', 'err');
  }
});

/* 图注勾选计数 / 满意度分数与满意勾选联动 */
document.addEventListener('change', e => {
  if (e.target.closest('[data-photo]')) { syncCapCount(); return; }
  const ok = e.target.closest('[data-sat-ok]');
  if (ok) {
    ok.dataset.touched = '1';
    refreshSatStats();
  }
});
document.addEventListener('input', e => {
  const score = e.target.closest('[data-sat-score]');
  if (!score) return;
  const tr = score.closest('[data-sat-row]');
  const ok = tr && tr.querySelector('[data-sat-ok]');
  // 用户没手动勾过「三题满意」时，按分数 ≥80 自动带出，与后端默认口径一致
  if (ok && ok.dataset.touched !== '1') {
    const raw = score.value.trim();
    ok.checked = raw !== '' && Number(raw) >= 80;
  }
  refreshSatStats();
});

export async function downloadDocSource() {
  if (!actCtx || !actCtx.docToken) return;
  const r = await fetch(`${API}/docs/${enc(actCtx.docToken)}/source`, {
    headers: token ? { 'x-token': token } : {},
  });
  if (!r.ok) {
    let msg = r.status + '';
    try { const d = await r.json(); msg = d.detail || msg; } catch { /* ignore */ }
    toast('下载失败：' + msg, 'err');
    return;
  }
  const blob = await r.blob();
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = actCtx.docName || 'source';
  document.body.appendChild(a);
  a.click();
  setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 800);
}

/* 回车 / 覆盖层关闭 */
$('modal').addEventListener('click', e => {
  if (e.target === $('modal')) closeModal();
});
document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && !$('modal').classList.contains('hidden')) closeModal();
});

/* 登录 */
$('loginForm').addEventListener('submit', async e => {
  e.preventDefault();
  $('loginErr').textContent = '';
  const btn = $('btnLogin');
  btn.disabled = true;
  try {
    const d = await api('/login', {
      method: 'POST',
      body: { username: $('loginUser').value.trim(), password: $('loginPass').value },
    });
    token = d.token;
    localStorage.setItem('sw_token', token);
    me = await api('/me');
    showApp();
    await renderSidebar();
    await consumeFeishuBindFromSearch();
    if (!location.hash || location.hash === '#/') location.hash = '#/dashboard';
    await route();
  } catch (err) {
    $('loginErr').textContent = err.message || '登录失败';
    // 登录失败必须回到登录页：哪怕此时已有别的路径把主界面打开了
    logoutLocal();
  } finally {
    btn.disabled = false;
  }
});

$('btnLogout').addEventListener('click', async () => {
  try { await api('/logout', { method: 'POST' }); } catch { /* 会话可能已失效 */ }
  logoutLocal();
  history.replaceState(null, '', location.pathname + location.search);
});

$('btnToggleSidebar').addEventListener('click', () => {
  $('appShell').classList.toggle('collapsed');
});

const _cpToggleBtn = $('btnToggleCopilot');
if (_cpToggleBtn) _cpToggleBtn.addEventListener('click', () => toggleCopilotDock());

window.addEventListener('hashchange', () => { route(); });
