import { API_BASE, getStoredToken, setStoredToken } from './http';

export interface FeishuInitResult {
  tokenFromTicket: string;
  notice: string;
}

/** 处理 `?feishu_login=<ticket>` 一键免登与 `?feishu_bind=<token>` 绑定。 */
export async function handleFeishuParams(onToast?: (msg: string, kind: 'ok' | 'err') => void): Promise<FeishuInitResult> {
  const qs = new URLSearchParams(location.search);
  let tokenFromTicket = '';
  let notice = '';

  const loginTok = (qs.get('feishu_login') || '').trim();
  if (loginTok) {
    qs.delete('feishu_login');
    const rest = qs.toString();
    try {
      history.replaceState(null, '', location.pathname + (rest ? '?' + rest : '') + location.hash);
    } catch {
      /* ignore */
    }
    try {
      const r = await fetch(`${API_BASE}/feishu/login-by-token`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ token: loginTok }),
      });
      const d = (await r.json()) as Record<string, unknown>;
      if (r.ok && d.ok && typeof d.token === 'string' && d.token) {
        tokenFromTicket = d.token;
        setStoredToken(d.token);
      } else {
        notice = String(d.detail || d.message || '免登链接已过期，请使用账号密码登录');
      }
    } catch {
      notice = '免登链接校验失败，请使用账号密码登录';
    }
  }

  const bindTok = (qs.get('feishu_bind') || '').trim();
  if (bindTok) {
    // 立即从地址栏移除绑定口令，避免 token 长期滞留。
    qs.delete('feishu_bind');
    const rest = qs.toString();
    try {
      history.replaceState(null, '', location.pathname + (rest ? '?' + rest : '') + location.hash);
    } catch {
      /* ignore */
    }

    const maxAttempts = 100; // 最多等待 60s（600ms * 100）
    let attempts = 0;
    let stopped = false;

    const poll = () => {
      if (stopped) return;
      attempts += 1;
      if (attempts > maxAttempts) return;
      const swTok = getStoredToken();
      if (!swTok) {
        window.setTimeout(poll, 600);
        return;
      }
      if (!window.confirm('确认将当前登录账号绑定到该飞书账号？')) {
        stopped = true;
        return;
      }
      stopped = true;
      void (async () => {
        try {
          const r = await fetch(`${API_BASE}/feishu/bind`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'x-token': swTok },
            body: JSON.stringify({ token: bindTok }),
          });
          const ct = r.headers.get('content-type') || '';
          if (!ct.includes('application/json')) {
            onToast?.('飞书账号绑定失败，请重试', 'err');
            return;
          }
          const d = (await r.json()) as Record<string, unknown>;
          if (r.ok && d.ok) {
            onToast?.('飞书账号绑定成功！', 'ok');
            location.hash = '#/settings';
          } else {
            onToast?.(String(d.detail || d.message || '飞书账号绑定失败'), 'err');
          }
        } catch {
          onToast?.('飞书账号绑定失败，请重试', 'err');
        }
      })();
    };
    window.setTimeout(poll, 600);
  }

  return { tokenFromTicket, notice };
}
