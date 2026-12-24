// 社工管理界面 · 活动详情页「参与人员」挂件 people-activity.js（原生 ES Module）
import { canWrite, openModal } from './shell.js';

let qTimer = null;
function errMsg(e) { return (e && e.message) || '操作失败'; }

/* ---------------- 活动联动：活动详情页的「参与人员」 ---------------- */
const actCtx2 = { project: '', dir: '', canLink: false };

export async function mountActivityPeople(project, dirname) {
  const host = document.getElementById('actPeople');
  if (!host) return;
  let r;
  try { r = await api(`/people/by-activity?project=${enc(project)}&activity=${enc(dirname)}`); }
  catch {
    host.innerHTML = '<div class="card"><div class="empty">当前账号无权限查看参与人员</div></div>';
    const tabCnt = document.querySelector('#actTabPeople .tab-count');
    if (tabCnt) tabCnt.textContent = '0';
    return;
  }
  Object.assign(actCtx2, { project, dir: dirname });
  actCtx2.canLink = canWrite() && (isAdmin() || (me.projects || {})[project] === 'write');
  const items = r.items || [];
  const tabCnt = document.querySelector('#actTabPeople .tab-count');
  if (tabCnt) tabCnt.textContent = String(items.length);
  const hasExcelSync = Boolean(window.SW_HOST && typeof window.SW_HOST.openExcelSync === 'function');
  host.innerHTML = `<div class="card">
    <div class="card-head"><h3>参与人员 <span class="muted">${items.length} 人</span></h3>
      ${actCtx2.canLink ? `<span class="row" style="gap:6px">
        ${hasExcelSync ? '<button class="btn sm" data-pp="act-wps-excel">用 WPS 表格编辑名单</button>' : '<button class="btn sm" data-pp="act-export-xlsx">导出名单</button><button class="btn sm" data-pp="act-import-xlsx">导入名单</button>'}
        <button class="btn sm" data-pp="act-bulk">批量粘贴名单</button>
        <button class="btn sm primary" data-pp="act-add">+ 添加</button>
      </span>` : ''}</div>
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
    else if (act === 'act-wps-excel') {
      const base = `${API}/projects/${enc(actCtx2.project)}/activities/${enc(actCtx2.dir)}/people`;
      const res = await window.SW_HOST.openExcelSync({
        downloadUrl: `${base}/export-xlsx`,
        importUrl: `${base}/import-xlsx`,
        filename: `${actCtx2.dir}-参与人员名单.xlsx`,
        project: actCtx2.project,
        activity: actCtx2.dir,
        kind: 'people',
      });
      if (res && res.ok) toast('已打开 WPS 表格，填完 Ctrl+S 即自动回传关联', 'ok');
      else toast((res && res.message) || '打开失败', 'err');
    } else if (act === 'act-export-xlsx') {
      const url = `${API}/projects/${enc(actCtx2.project)}/activities/${enc(actCtx2.dir)}/people/export-xlsx`;
      const r = await fetch(url, { headers: token ? { 'x-token': token } : {} });
      if (!r.ok) throw new Error('导出失败');
      const blob = await r.blob();
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = `${actCtx2.dir}-参与人员名单.xlsx`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 2000);
    } else if (act === 'act-import-xlsx') {
      const inp = document.createElement('input');
      inp.type = 'file';
      inp.accept = '.xlsx,.xlsm';
      inp.onchange = async () => {
        const f = inp.files && inp.files[0];
        if (!f) return;
        const fd = new FormData();
        fd.append('file', f);
        try {
          const r = await api(`/projects/${enc(actCtx2.project)}/activities/${enc(actCtx2.dir)}/people/import-xlsx`, { method: 'POST', body: fd });
          toast(`已导入：关联 ${r.linked} 人，新建 ${r.created} 人`, 'ok');
          await mountActivityPeople(actCtx2.project, actCtx2.dir);
        } catch (e) { toast(errMsg(e), 'err'); }
      };
      inp.click();
    }
  } catch (err) {
    toast(err.status === 409 ? '通讯录里已有同名的人，请从搜索结果里选择' : errMsg(err), 'err');
  }
});
