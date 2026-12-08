/* 管理员专用：用户级凭据配置弹窗（LLM / IMA / 飞书），非 admin 不可见 */
(function () {
  'use strict';

  function escHtml(s) {
    return String(s ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  async function openCredsModal(apiBase, title) {
    const modalTitle = document.getElementById('modalTitle');
    const modalBody = document.getElementById('modalBody');
    const modalFoot = document.getElementById('modalFoot');
    const modal = document.getElementById('modal');

    modalTitle.textContent = title;
    modalBody.innerHTML = '<div class="muted">加载中…</div>';
    modalFoot.innerHTML = '<button class="btn ghost" type="button" data-close-modal>关闭</button>';
    modal.classList.remove('hidden');

    let data;
    try {
      data = await api(apiBase);
    } catch (err) {
      modalBody.innerHTML = `<div class="err">${escHtml(err.message || '加载失败')}</div>`;
      return;
    }

    const c = data.credentials || {};
    const llm = c.llm || {};
    const ima = c.ima || {};
    const fs = c.feishu || {};
    const isAdminUser = data.role === 'admin';
    const hint = isAdminUser
      ? '当前编辑的是 admin 凭据：其他未单独配置的用户将默认回退使用此套配置。'
      : '留空或清空某项后，该用户将自动回退使用 admin 的对应配置。';

    modalBody.innerHTML = `
      <p class="muted" style="margin:0 0 12px">${escHtml(hint)}</p>
      <div class="creds-section" style="display:grid;gap:14px">
        <fieldset style="border:1px solid var(--border,#e5e7eb);border-radius:8px;padding:12px">
          <legend style="padding:0 6px;font-weight:600">LLM 配置</legend>
          <label class="field"><span>Base URL</span>
            <input id="ucLlmBase" value="${escHtml(llm.base_url || '')}" placeholder="https://api.openai.com/v1">
          </label>
          <label class="field"><span>API Key ${llm.has_api_key ? '<small class="muted">(已配置)</small>' : ''}</span>
            <input id="ucLlmKey" type="password" value="${escHtml(llm.api_key || '')}" placeholder="留空不改或输入新 Key">
          </label>
          <label class="field"><span>Model ID</span>
            <input id="ucLlmModel" value="${escHtml(llm.model_id || '')}" placeholder="例如 deepseek-chat / gpt-4o">
          </label>
          <button class="btn ghost sm" type="button" data-clear-prov="llm">清空 LLM（回退默认）</button>
        </fieldset>

        <fieldset style="border:1px solid var(--border,#e5e7eb);border-radius:8px;padding:12px">
          <legend style="padding:0 6px;font-weight:600">IMA 凭据（文档同步）</legend>
          <label class="field"><span>Client ID</span>
            <input id="ucImaId" value="${escHtml(ima.client_id || '')}" placeholder="IMA Client ID">
          </label>
          <label class="field"><span>API Key ${ima.has_api_key ? '<small class="muted">(已配置)</small>' : ''}</span>
            <input id="ucImaKey" type="password" value="${escHtml(ima.api_key || '')}" placeholder="IMA API Key">
          </label>
          <button class="btn ghost sm" type="button" data-clear-prov="ima">清空 IMA（回退默认）</button>
        </fieldset>

        <fieldset style="border:1px solid var(--border,#e5e7eb);border-radius:8px;padding:12px">
          <legend style="padding:0 6px;font-weight:600">飞书凭据（文档同步）</legend>
          <label class="field"><span>App ID</span>
            <input id="ucFsId" value="${escHtml(fs.app_id || '')}" placeholder="cli_xxxxxxxx">
          </label>
          <label class="field"><span>App Secret ${fs.has_app_secret ? '<small class="muted">(已配置)</small>' : ''}</span>
            <input id="ucFsSecret" type="password" value="${escHtml(fs.app_secret || '')}" placeholder="App Secret">
          </label>
          <button class="btn ghost sm" type="button" data-clear-prov="feishu">清空飞书（回退默认）</button>
        </fieldset>
      </div>
      <div class="err" id="ucErr" style="margin-top:8px"></div>
    `;

    modalFoot.innerHTML = `
      <button class="btn ghost" type="button" data-close-modal>取消</button>
      <button class="btn primary" type="button" id="ucSaveBtn">保存凭据</button>
    `;

    modalBody.querySelectorAll('[data-clear-prov]').forEach(btn => {
      btn.addEventListener('click', async () => {
        const prov = btn.dataset.clearProv;
        try {
          await api(`${apiBase}/${prov}`, { method: 'DELETE' });
          if (typeof toast === 'function') toast(`已清空 ${prov} 凭据`, 'ok');
          await openCredsModal(apiBase, title);
        } catch (err) {
          document.getElementById('ucErr').textContent = err.message || '清空失败';
        }
      });
    });

    document.getElementById('ucSaveBtn').addEventListener('click', async () => {
      const saveBtn = document.getElementById('ucSaveBtn');
      const errEl = document.getElementById('ucErr');
      errEl.textContent = '';
      saveBtn.disabled = true;
      try {
        await api(apiBase, {
          method: 'PUT',
          body: {
            llm: {
              base_url: document.getElementById('ucLlmBase').value.trim(),
              api_key: document.getElementById('ucLlmKey').value.trim(),
              model_id: document.getElementById('ucLlmModel').value.trim(),
            },
            ima: {
              client_id: document.getElementById('ucImaId').value.trim(),
              api_key: document.getElementById('ucImaKey').value.trim(),
            },
            feishu: {
              app_id: document.getElementById('ucFsId').value.trim(),
              app_secret: document.getElementById('ucFsSecret').value.trim(),
            },
          },
        });
        if (typeof toast === 'function') toast('凭据已保存', 'ok');
        modal.classList.add('hidden');
      } catch (err) {
        errEl.textContent = err.message || '保存失败';
      } finally {
        saveBtn.disabled = false;
      }
    });
  }

  window.openUserCredsModal = function (uid, username) {
    if (typeof me === 'undefined' || !me || me.role !== 'admin') return;
    return openCredsModal(`/admin/users/${uid}/credentials`, `凭据配置 · ${username || ('#' + uid)}`);
  };

  window.openMyCredsModal = function () {
    if (typeof me === 'undefined' || !me) return;
    return openCredsModal('/me/credentials', `个人凭据 · ${me.username || ''}`);
  };

  const btnMyCreds = document.getElementById('btnMyCreds');
  if (btnMyCreds) {
    btnMyCreds.addEventListener('click', () => {
      window.openMyCredsModal();
    });
  }
})();
