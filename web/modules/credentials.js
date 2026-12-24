// 社工管理界面 · 个人参数与凭据管理页（默认回退 admin，配置后覆盖 admin）
const PROVIDERS_META = [
  {
    key: 'llm',
    title: '主 LLM 模型',
    desc: '用于文书生成、AI 填充与去 AI 味改写。',
    fields: [
      { id: 'base_url', label: 'Base URL', placeholder: 'https://api.openai.com/v1' },
      { id: 'api_key', label: 'API Key', secret: true, placeholder: '留空不改或输入新 Key' },
      { id: 'model_id', label: 'Model ID', placeholder: '例如 deepseek-chat / gpt-4o' },
    ],
  },
  {
    key: 'decision_llm',
    title: '决策模型（Decision LLM）',
    desc: '结构化审核与风险评估；失效自动降级主 LLM / 纯规则。',
    fields: [
      { id: 'enabled', label: '启用决策模型', type: 'checkbox' },
      {
        id: 'protocol',
        label: '协议类型',
        type: 'select',
        options: [
          ['systemone', 'systemone（/v1/systemone）'],
          ['openai', 'openai（/v1/chat/completions JSON）'],
        ],
      },
      { id: 'base_url', label: 'Base URL', placeholder: 'http://127.0.0.1:4001/v1' },
      { id: 'api_key', label: 'API Key', secret: true, placeholder: '留空不改或输入新 Key' },
      { id: 'model_id', label: 'Model ID', placeholder: '例如 decision-model-preview' },
    ],
  },
  {
    key: 'embedding',
    title: '向量模型（Embedding）',
    desc: '用于语义知识检索；失效自动降级关键词检索。',
    fields: [
      {
        id: 'backend',
        label: '检索后端',
        type: 'select',
        options: [
          ['auto', 'auto（自动）'],
          ['pgvector', 'pgvector（轻量向量库）'],
          ['cognee', 'cognee（图谱知识库）'],
          ['keyword', 'keyword（仅关键词兜底）'],
        ],
      },
      { id: 'base_url', label: 'Base URL', placeholder: 'https://api.openai.com/v1' },
      { id: 'api_key', label: 'API Key', secret: true, placeholder: '留空不改或输入新 Key' },
      { id: 'model_id', label: 'Model ID', placeholder: '例如 nvidia-embed-8b / bge-m3' },
      { id: 'dimensions', label: '向量维度', type: 'number', placeholder: '例如 1024 或 4096' },
    ],
  },
  {
    key: 'ima',
    title: 'IMA 凭据',
    desc: '用于文档单向同步备份至个人 IMA 知识库。',
    fields: [
      { id: 'client_id', label: 'Client ID', placeholder: 'IMA Client ID' },
      { id: 'api_key', label: 'API Key', secret: true, placeholder: 'IMA API Key' },
    ],
  },
  {
    key: 'feishu',
    title: '飞书应用凭据',
    desc: '用于 Web/桌面端直连飞书 OpenAPI（发到飞书、审批卡片、语音识别等；定时云盘镜像与机器人独立走 lark-cli 密钥链）。',
    fields: [
      { id: 'app_id', label: 'App ID', placeholder: 'cli_xxxxxxxx' },
      { id: 'app_secret', label: 'App Secret', secret: true, placeholder: 'App Secret' },
    ],
  },
];

function sourceBadge(src, isAdminTarget) {
  if (src === 'user') {
    return isAdminTarget
      ? '<span class="pill ok">全局默认（Web 已覆盖）</span>'
      : '<span class="pill ok">已自定义覆盖</span>';
  }
  if (src === 'admin') {
    return '<span class="pill warn">继承 admin 默认</span>';
  }
  if (src === 'env') {
    return '<span class="pill ok">服务端配置生效（env / yaml）</span>';
  }
  return '<span class="pill">未配置</span>';
}

function collectProviderPayload(card, meta) {
  const out = {};
  for (const f of meta.fields) {
    const el = card.querySelector(`[data-field="${f.id}"]`);
    if (!el) continue;
    if (f.type === 'checkbox') {
      out[f.id] = el.checked ? 'true' : 'false';
    } else {
      out[f.id] = (el.value || '').trim();
    }
  }
  return out;
}

export async function pageCredentials(params) {
  const admin = isAdmin();
  setTitle(admin ? '个人参数与凭据' : '个人账号与飞书绑定');
  const view = $('view');
  view.innerHTML = '<div class="card"><div class="muted">加载参数配置…</div></div>';

  const targetUid = admin && params && params.get('uid') ? params.get('uid') : '';
  const isEditingOther = Boolean(targetUid && String(targetUid) !== String(me.id));
  const apiBase = targetUid ? `/admin/users/${encodeURIComponent(targetUid)}/credentials` : '/me/credentials';

  const [data, usersResp, myKeysRes] = await Promise.all([
    admin
      ? api(apiBase)
      : Promise.resolve({ username: me.username, role: me.role, credentials: {}, sources: {} }),
    admin ? api('/admin/users').catch(() => null) : Promise.resolve(null),
    admin ? Promise.resolve(null) : api('/sw/keys').catch(() => ({ items: [] })),
  ]);

  const creds = data.credentials || {};
  const sources = data.sources || {};
  const isAdminTarget = data.role === 'admin';
  const users = (usersResp && usersResp.items) || [];
  const myKeys = (myKeysRes && myKeysRes.items) || [];

  const userSwitcher = admin && users.length
    ? `<label class="cred-user-switch">
         <span class="muted">切换编辑对象：</span>
         <select id="credUserSelect">
           <option value="">本人（${esc(me.username)} · ${esc(me.role)}）</option>
           ${users
             .filter(u => String(u.id) !== String(me.id))
             .map(u => `<option value="${u.id}" ${String(u.id) === String(targetUid) ? 'selected' : ''}>${esc(u.username)}（${esc(u.role)}）</option>`)
             .join('')}
         </select>
       </label>`
    : '';

  const cardsHtml = PROVIDERS_META.map(meta => {
    const cfg = creds[meta.key] || {};
    const src = sources[meta.key] || 'empty';
    const fieldsHtml = meta.fields.map(f => {
      const val = cfg[f.id] || '';
      if (f.type === 'checkbox') {
        const checked = String(val).toLowerCase() === 'true' || val === '1';
        return `<label class="field field-check">
          <input type="checkbox" data-field="${f.id}" ${checked ? 'checked' : ''}>
          <span>${esc(f.label)}</span>
        </label>`;
      }
      if (f.type === 'select') {
        const cur = val || f.options[0][0];
        return `<label class="field">
          <span>${esc(f.label)}</span>
          <select data-field="${f.id}">
            ${f.options.map(([ov, ol]) => `<option value="${ov}" ${cur === ov ? 'selected' : ''}>${esc(ol)}</option>`).join('')}
          </select>
        </label>`;
      }
      if (f.secret) {
        const hasFlag = cfg[`has_${f.id}`];
        return `<label class="field">
          <span>${esc(f.label)} ${hasFlag ? '<small class="muted">（已加密存储）</small>' : ''}</span>
          <div class="secret-input-wrap">
            <input type="password" data-field="${f.id}" value="${esc(val)}" placeholder="${esc(f.placeholder || '')}" autocomplete="off">
            <button class="btn ghost sm" type="button" data-toggle-secret title="显示/隐藏">👁</button>
          </div>
        </label>`;
      }
      return `<label class="field">
        <span>${esc(f.label)}</span>
        <input type="${f.type || 'text'}" data-field="${f.id}" value="${esc(val)}" placeholder="${esc(f.placeholder || '')}">
      </label>`;
    }).join('');

    return `<section class="card cred-card" data-prov="${meta.key}">
      <div class="cred-card-head">
        <div>
          <h3>${esc(meta.title)}</h3>
          <p class="muted">${esc(meta.desc)}</p>
        </div>
        ${sourceBadge(src, isAdminTarget)}
      </div>
      <div class="cred-fields">${fieldsHtml}</div>
      <div class="cred-card-foot">
        <button class="btn ghost sm" type="button" data-clear-prov="${meta.key}">
          ${isAdminTarget ? '清空此项' : '恢复继承 admin'}
        </button>
        <button class="btn primary sm" type="button" data-save-prov="${meta.key}">保存此项</button>
      </div>
    </section>`;
  }).join('');

  const feishuBindTok = (params && params.get('feishu_bind')) || '';
  const feishuBindingRes = !isEditingOther
    ? await api('/feishu/binding').catch(() => ({ items: [] }))
    : { items: [] };
  const boundList = (feishuBindingRes && feishuBindingRes.items) || [];
  const feishuBindCard = isEditingOther ? '' : `
    <section class="card cred-card" id="feishuBindCard">
      <div class="cred-card-head">
        <div>
          <h3>飞书现场采集账号绑定</h3>
          <p class="muted">绑定后在飞书机器人发图、发语音速记或点按钮出简报时，将自动按本账号的真实身份与项目权限执行。</p>
        </div>
        <span class="pill ${boundList.length ? 'ok' : ''}">${boundList.length ? `已绑定 ${boundList.length} 个` : '未绑定'}</span>
      </div>
      <div class="hint" style="margin-bottom:10px">
        绑定引导：在飞书机器人对话中发送「绑定」获取绑定链接或扫码入口；也可打开带
        <code>?feishu_bind=&lt;口令&gt;</code> 的链接，或用下方「生成绑定口令」后发给机器人完成绑定。
      </div>
      ${feishuBindTok ? `<div class="stage-nba" style="margin-bottom:10px">
        <span>检测到来自飞书的账号绑定请求，点击右侧按钮立即完成绑定。</span>
        <button class="btn primary sm" type="button" id="btnConfirmFeishuTok">确认绑定飞书账号</button>
      </div>` : ''}
      <div class="cred-fields">
        ${boundList.length
          ? boundList.map(b => `<div class="kv-row" style="display:flex;justify-content:space-between;align-items:center;gap:8px">
              <span class="mono">${esc(b.open_id)}</span>
              <button class="btn ghost sm" type="button" data-unbind-feishu="${esc(b.open_id)}">解绑</button>
            </div>`).join('')
          : '<div class="muted" style="font-size:13px">暂未绑定飞书 open_id。</div>'}
        <div class="fn-form" style="margin-top:8px">
          <input id="manualFeishuOid" type="text" placeholder="或手动输入飞书 open_id（如 ou_xxxxxxxx）">
          <button class="btn sm" type="button" id="btnManualFeishuBind">绑定</button>
          <button class="btn ghost sm" type="button" id="btnGenFeishuTok">🔑 生成绑定口令</button>
        </div>
        <div id="feishuTokOut" class="muted" style="margin-top:6px;font-size:12px"></div>
      </div>
    </section>
  `;

  const personalKeysCard = admin ? '' : `
    <section class="card cred-card" id="personalAccountCard">
      <div class="cred-card-head">
        <div>
          <h3>修改密码 / 个人 API Key</h3>
          <p class="muted">修改登录密码请联系管理员在「系统管理 → 用户与权限」中重置；新签发 API Key 也需管理员操作。您可在此查看、显示或吊销自己的 API Key。</p>
        </div>
        <span class="pill">${esc(me.username)}</span>
      </div>
      <div class="cred-fields">
        <div class="kv-row" style="display:flex;justify-content:space-between;align-items:center;gap:8px">
          <span>修改密码</span>
          <span class="muted">请联系管理员重置密码</span>
        </div>
        ${myKeys.length
          ? myKeys.map(k => `<div class="kv-row" style="display:flex;justify-content:space-between;align-items:center;gap:8px">
              <span class="mono">${esc(k.name || '未命名')} · ${esc(k.prefix || '')}${k.revoked ? '（已吊销）' : (k.active === false ? '（已失效）' : '')}</span>
              <span>
                ${k.active ? `<button class="btn sm" type="button" data-reveal-key="${k.id}">显示</button>` : ''}
                ${!k.revoked ? `<button class="btn ghost sm" type="button" data-revoke-key="${k.id}">吊销</button>` : ''}
              </span>
            </div>`).join('')
          : '<div class="muted" style="font-size:13px">暂无个人 API Key。</div>'}
        <div id="keyRevealOut" class="muted" style="margin-top:6px;font-size:12px"></div>
      </div>
    </section>
  `;

  view.innerHTML = `
    <div class="cred-page">
      <div class="card cred-banner">
        <div>
          <h2>${admin
            ? (isAdminTarget ? '全局默认参数与凭据（admin）' : `个人参数与凭据 · ${esc(data.username || me.username)}`)
            : '个人账号与飞书绑定'}</h2>
          <p class="muted" style="margin-top:4px">
            ${admin
              ? (isAdminTarget
                ? '您正在编辑 admin 的全局默认参数：所有未单独配置的普通用户将自动继承这里的配置；凭据字段采用服务端加密存储。'
                : '系统默认继承 admin 的全局配置。您在此填写并保存任意模块后，将自动覆盖 admin 的对应参数；随时可点击「恢复继承 admin」清空回退。')
              : '管理您的飞书账号绑定与个人 API Key；系统模型与工程密钥由管理员统一维护。'}
          </p>
        </div>
        <div class="cred-banner-actions">
          ${userSwitcher}
          ${admin ? '<button class="btn primary" type="button" id="btnSaveAllCreds">保存全部更改</button>' : ''}
        </div>
      </div>
      ${feishuBindCard}
      ${personalKeysCard}
      ${admin ? `<div class="cred-grid">${cardsHtml}</div>` : ''}
    </div>
  `;

  const btnTok = $('btnConfirmFeishuTok');
  if (btnTok && feishuBindTok) {
    btnTok.addEventListener('click', async () => {
      btnTok.disabled = true;
      try {
        await api('/feishu/bind', { method: 'POST', body: { token: feishuBindTok } });
        toast('飞书账号绑定成功！', 'ok');
        location.hash = '#/settings/credentials';
        await pageCredentials(new URLSearchParams());
      } catch (e) {
        toast(e.message || '绑定失败', 'err');
      } finally {
        btnTok.disabled = false;
      }
    });
  }

  const btnManual = $('btnManualFeishuBind');
  if (btnManual) {
    btnManual.addEventListener('click', async () => {
      const oid = ($('manualFeishuOid') && $('manualFeishuOid').value || '').trim();
      if (!oid) { toast('请输入飞书 open_id', 'warn'); return; }
      btnManual.disabled = true;
      try {
        await api('/feishu/bind', { method: 'POST', body: { open_id: oid } });
        toast('飞书账号已绑定', 'ok');
        await pageCredentials(params);
      } catch (e) {
        toast(e.message || '绑定失败', 'err');
      } finally {
        btnManual.disabled = false;
      }
    });
  }

  const btnGenTok = $('btnGenFeishuTok');
  if (btnGenTok) {
    btnGenTok.addEventListener('click', async () => {
      btnGenTok.disabled = true;
      try {
        const r = await api('/sw/feishu/bind-token', { method: 'POST', body: {} });
        const tok = r.token || r.bind_token || r.code || JSON.stringify(r);
        const out = $('feishuTokOut');
        if (out) out.innerHTML = `一次性绑定口令：<code class="mono">${esc(tok)}</code>（请在飞书机器人对话中发送或打开绑定链接）`;
        if (navigator.clipboard) navigator.clipboard.writeText(tok).catch(() => {});
        toast('绑定口令已生成并复制', 'ok');
      } catch (e) {
        toast('生成口令失败：' + e.message, 'err');
      } finally {
        btnGenTok.disabled = false;
      }
    });
  }

  view.querySelectorAll('[data-unbind-feishu]').forEach(btn => {
    btn.addEventListener('click', async () => {
      const oid = btn.dataset.unbindFeishu;
      btn.disabled = true;
      try {
        await api(`/feishu/binding?open_id=${enc(oid)}`, { method: 'DELETE' });
        toast('已解绑飞书账号', 'ok');
        await pageCredentials(params);
      } catch (e) {
        toast(e.message || '解绑失败', 'err');
      } finally {
        btn.disabled = false;
      }
    });
  });

  view.querySelectorAll('[data-reveal-key]').forEach(btn => {
    btn.addEventListener('click', async () => {
      const id = btn.dataset.revealKey;
      btn.disabled = true;
      try {
        const r = await api(`/sw/keys/${enc(id)}/reveal`, { method: 'POST' });
        const out = $('keyRevealOut');
        if (out) out.innerHTML = `API Key 明文：<code class="mono">${esc(r.key || '')}</code>`;
        if (navigator.clipboard && r.key) navigator.clipboard.writeText(r.key).catch(() => {});
        toast('已显示并复制 API Key', 'ok');
      } catch (e) {
        toast(e.message || '查看失败', 'err');
      } finally {
        btn.disabled = false;
      }
    });
  });

  view.querySelectorAll('[data-revoke-key]').forEach(btn => {
    btn.addEventListener('click', async () => {
      const id = btn.dataset.revokeKey;
      if (!confirm('确认吊销该 API Key？吊销后立即失效。')) return;
      btn.disabled = true;
      try {
        await api(`/sw/keys/${enc(id)}`, { method: 'DELETE' });
        toast('API Key 已吊销', 'ok');
        await pageCredentials(params);
      } catch (e) {
        toast(e.message || '吊销失败', 'err');
      } finally {
        btn.disabled = false;
      }
    });
  });

  const sel = $('credUserSelect');
  if (sel) {
    sel.addEventListener('change', () => {
      const uid = sel.value;
      location.hash = uid ? `#/settings/credentials?uid=${encodeURIComponent(uid)}` : '#/settings/credentials';
    });
  }

  view.querySelectorAll('[data-toggle-secret]').forEach(btn => {
    btn.addEventListener('click', () => {
      const inp = btn.previousElementSibling;
      if (!inp) return;
      inp.type = inp.type === 'password' ? 'text' : 'password';
    });
  });

  view.querySelectorAll('[data-clear-prov]').forEach(btn => {
    btn.addEventListener('click', async () => {
      const prov = btn.dataset.clearProv;
      btn.disabled = true;
      try {
        await api(`${apiBase}/${prov}`, { method: 'DELETE' });
        toast(`已清空 ${prov}，恢复默认继承`, 'ok');
        await pageCredentials(params);
      } catch (e) {
        toast(e.message || '清空失败', 'err');
      } finally {
        btn.disabled = false;
      }
    });
  });

  view.querySelectorAll('[data-save-prov]').forEach(btn => {
    btn.addEventListener('click', async () => {
      const prov = btn.dataset.saveProv;
      const card = view.querySelector(`.cred-card[data-prov="${prov}"]`);
      const meta = PROVIDERS_META.find(m => m.key === prov);
      if (!card || !meta) return;
      btn.disabled = true;
      try {
        await api(apiBase, { method: 'PUT', body: { [prov]: collectProviderPayload(card, meta) } });
        toast(`${meta.title} 已保存`, 'ok');
        await pageCredentials(params);
      } catch (e) {
        toast(e.message || '保存失败', 'err');
      } finally {
        btn.disabled = false;
      }
    });
  });

  const saveAll = $('btnSaveAllCreds');
  if (saveAll) {
    saveAll.addEventListener('click', async () => {
      saveAll.disabled = true;
      try {
        const body = {};
        for (const meta of PROVIDERS_META) {
          const card = view.querySelector(`.cred-card[data-prov="${meta.key}"]`);
          if (card) body[meta.key] = collectProviderPayload(card, meta);
        }
        await api(apiBase, { method: 'PUT', body });
        toast('全部参数与凭据已保存', 'ok');
        await pageCredentials(params);
      } catch (e) {
        toast(e.message || '保存失败', 'err');
      } finally {
        saveAll.disabled = false;
      }
    });
  }
}
