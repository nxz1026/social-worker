export const API_BASE = '/sw-api/api';

/* 页面启动即清除地址栏残留口令参数（防止原生 GET 表单将凭证带入日志与历史）。 */
export function scrubCredsFromUrl(): void {
  try {
    const q = new URLSearchParams(location.search);
    let hit = false;
    for (const k of ['password', 'passwd', 'pwd', 'pass']) {
      if (q.has(k)) {
        q.delete(k);
        hit = true;
      }
    }
    if (!hit) return;
    q.delete('username');
    const qs = q.toString();
    history.replaceState(null, '', location.pathname + (qs ? '?' + qs : '') + location.hash);
  } catch {
    /* ignore */
  }
}

scrubCredsFromUrl();

export class ApiError extends Error {
  status: number;
  code: string;
  data: unknown;

  constructor(message: string, status: number, code = '', data: unknown = null) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
    this.data = data;
  }
}

export function getStoredToken(): string {
  try {
    return localStorage.getItem('sw_token') || '';
  } catch {
    return '';
  }
}

export function setStoredToken(tok: string): void {
  try {
    if (tok) localStorage.setItem('sw_token', tok);
    else localStorage.removeItem('sw_token');
  } catch {
    /* ignore */
  }
}

let onUnauthorized: (() => void) | null = null;
let unauthorizedInFlight = false;

export function registerUnauthorizedHandler(fn: () => void): void {
  onUnauthorized = fn;
}

export function triggerUnauthorized(): void {
  setStoredToken('');
  if (unauthorizedInFlight) return;
  unauthorizedInFlight = true;
  try {
    if (onUnauthorized) onUnauthorized();
  } finally {
    window.setTimeout(() => {
      unauthorizedInFlight = false;
    }, 300);
  }
}

export interface RequestOptions extends Omit<RequestInit, 'body'> {
  body?: unknown;
  noAuthRedirect?: boolean;
}

function normalizeHeaders(input?: HeadersInit): Headers {
  return new Headers(input);
}

function parseErrorMessage(data: unknown, status: number): { message: string; code: string } {
  if (data && typeof data === 'object') {
    const rec = data as Record<string, unknown>;
    if (rec.error && typeof rec.error === 'object') {
      const e = rec.error as Record<string, unknown>;
      return {
        message: String(e.message || `请求失败 (${status})`),
        code: String(e.code || ''),
      };
    }
    if (rec.detail && typeof rec.detail === 'object') {
      const d = rec.detail as Record<string, unknown>;
      return {
        message: String(d.message || `请求失败 (${status})`),
        code: String(d.code || ''),
      };
    }
    if (typeof rec.detail === 'string' && rec.detail) {
      return { message: rec.detail, code: String(rec.code || '') };
    }
    if (typeof rec.message === 'string' && rec.message) {
      return { message: rec.message, code: String(rec.code || '') };
    }
  }
  return { message: typeof data === 'string' && data ? data.slice(0, 200) : `请求失败 (${status})`, code: '' };
}

export async function apiFetch<T = Record<string, unknown>>(
  path: string,
  opts: RequestOptions = {},
): Promise<T> {
  const headers = normalizeHeaders(opts.headers);
  const tok = getStoredToken();
  if (tok && !headers.has('x-token')) {
    headers.set('x-token', tok);
  }

  let body: BodyInit | undefined;
  if (opts.body instanceof FormData) {
    body = opts.body;
  } else if (opts.body !== undefined) {
    headers.set('Content-Type', 'application/json');
    body = JSON.stringify(opts.body);
  }

  const res = await fetch(API_BASE + path, {
    ...opts,
    headers,
    body,
  });

  if (res.status === 401 && !opts.noAuthRedirect) {
    triggerUnauthorized();
    throw new ApiError('登录已失效，请重新登录', 401, 'UNAUTHORIZED');
  }

  const ct = res.headers.get('content-type') || '';
  const text = await res.text();
  let data: unknown = undefined;
  if (text) {
    if (ct.includes('application/json')) {
      try {
        data = JSON.parse(text);
      } catch {
        data = text;
      }
    } else {
      data = text;
    }
  }
  if (!res.ok) {
    const info = parseErrorMessage(data, res.status);
    throw new ApiError(info.message, res.status, info.code, data);
  }
  if (res.status === 204 || !text) {
    return undefined as T;
  }
  return data as T;
}

export async function apiFetchBlob(
  path: string,
  opts: RequestOptions = {},
): Promise<{ blob: Blob; filename: string; contentType: string; headers: Headers }> {
  const headers = normalizeHeaders(opts.headers);
  const tok = getStoredToken();
  if (tok && !headers.has('x-token')) {
    headers.set('x-token', tok);
  }

  let body: BodyInit | undefined;
  if (opts.body instanceof FormData) {
    body = opts.body;
  } else if (opts.body !== undefined) {
    headers.set('Content-Type', 'application/json');
    body = JSON.stringify(opts.body);
  }

  const res = await fetch(API_BASE + path, {
    ...opts,
    headers,
    body,
  });

  if (res.status === 401 && !opts.noAuthRedirect) {
    triggerUnauthorized();
    throw new ApiError('登录已失效，请重新登录', 401, 'UNAUTHORIZED');
  }

  if (!res.ok) {
    const ct = res.headers.get('content-type') || '';
    const text = await res.text();
    let data: unknown = text;
    if (text && ct.includes('application/json')) {
      try {
        data = JSON.parse(text);
      } catch {
        data = text;
      }
    }
    const info = parseErrorMessage(data, res.status);
    throw new ApiError(info.message, res.status, info.code, data);
  }

  const blob = await res.blob();
  const cd = res.headers.get('content-disposition') || '';
  let filename = '';
  const utf8Match = cd.match(/filename\*\s*=\s*UTF-8''([^;]+)/i);
  if (utf8Match?.[1]) {
    try {
      filename = decodeURIComponent(utf8Match[1].trim().replace(/^"|"$/g, ''));
    } catch {
      filename = utf8Match[1].trim();
    }
  }
  if (!filename) {
    const plainMatch = cd.match(/filename\s*=\s*"?([^";]+)"?/i);
    if (plainMatch?.[1]) {
      try {
        filename = decodeURIComponent(plainMatch[1].trim());
      } catch {
        filename = plainMatch[1].trim();
      }
    }
  }
  return {
    blob,
    filename,
    contentType: res.headers.get('content-type') || blob.type || '',
    headers: res.headers,
  };
}

export function downloadBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename || 'download';
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 60000);
}

export async function apiDownloadUrl(path: string, filename?: string): Promise<void> {
  const tok = getStoredToken();
  const res = await fetch(API_BASE + path, {
    headers: tok ? { 'x-token': tok } : {},
  });
  if (res.status === 401) {
    triggerUnauthorized();
    throw new ApiError('登录已失效，请重新登录', 401, 'UNAUTHORIZED');
  }
  if (!res.ok) throw new ApiError(`下载失败 (${res.status})`, res.status);
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename || 'download';
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 60000);
}
