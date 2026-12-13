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
    desc: '用于飞书云文档镜像与知识库扫描。',
    fields: [
      { id: 'app_id', label: 'App ID', placeholder: 'cli_xxxxxxxx' },
      { id: 'app_secret', label: 'App Secret', secret: true, placeholder: 'App Secret' },
    ],
  },
];

function sourceBadge(src, isAdminTarget) {
  if (src === 'user') {
    return isAdminTarget
      ? '<span class="pill ok">全局默认（admin）</span>'
      : '<span class="pill ok">已自定义覆盖</span>';
  }
  if (src === 'admin') {
    return '<span class="pill warn">继承 admin 默认</span>';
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
  setTitle('个人参数与凭据');
  const view = $('view');
  view.innerHTML = '<div class="card"><div class="muted">加载参数配置…</div></div>';

  const targetUid = isAdmin() && params && params.get('uid') ? params.get('uid') : '';
  const apiBase = targetUid ? `/admin/users/${encodeURIComponent(targetUid)}/credentials` : '/me/credentials';

  const [data, usersResp] = await Promise.all([
    api(apiBase),
    isAdmin() ? api('/admin/users').catch(() => null) : Promise.resolve(null),
  ]);

  const creds = data.credentials || {};
  const sources = data.sources || {};
  const isAdminTarget = data.role === 'admin';
  const users = (usersResp && usersResp.items) || [];

  const userSwitcher = isAdmin() && users.length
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

  view.innerHTML = `
    <div class="cred-page">
      <div class="card cred-banner">
        <div>
          <h2>${isAdminTarget ? '全局默认参数与凭据（admin）' : `个人参数与凭据 · ${esc(data.username || me.username)}`}</h2>
          <p class="muted" style="margin-top:4px">
            ${isAdminTarget
              ? '您正在编辑 admin 的全局默认参数：所有未单独配置的普通用户将自动继承这里的配置；凭据字段采用服务端加密存储。'
              : '系统默认继承 admin 的全局配置。您在此填写并保存任意模块后，将自动覆盖 admin 的对应参数；随时可点击「恢复继承 admin」清空回退。'}
          </p>
        </div>
        <div class="cred-banner-actions">
          ${userSwitcher}
          <button class="btn primary" type="button" id="btnSaveAllCreds">保存全部更改</button>
        </div>
      </div>
      <div class="cred-grid">${cardsHtml}</div>
    </div>
  `;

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
