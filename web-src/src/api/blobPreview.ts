import { API_BASE, getStoredToken } from './http';

const blobUrlCache = new Map<string, string>();
const inflightMap = new Map<string, Promise<string>>();

const ALLOWED_PREVIEW_MIMES = new Set([
  'image/jpeg',
  'image/png',
  'image/gif',
  'image/webp',
  'image/bmp',
  'application/pdf',
]);

/** 通过带 x-token 请求头的 fetch 拉取受鉴权资产预览并生成本地 Blob URL（杜绝 ?token= 泄露进 URL/日志）。 */
export async function fetchAuthenticatedPreviewUrl(assetId: string): Promise<string> {
  const id = String(assetId || '').trim();
  if (!id) return '';
  const cached = blobUrlCache.get(id);
  if (cached) return cached;
  const inflight = inflightMap.get(id);
  if (inflight) return inflight;

  const p = (async () => {
    const tok = getStoredToken();
    const res = await fetch(`${API_BASE}/v7/assets/${encodeURIComponent(id)}/preview`, {
      headers: tok ? { 'x-token': tok } : {},
    });
    if (!res.ok) {
      throw new Error(`预览加载失败 (${res.status})`);
    }
    const contentType = String(res.headers.get('Content-Type') || '')
      .split(';')[0]
      .trim()
      .toLowerCase();
    if (!ALLOWED_PREVIEW_MIMES.has(contentType)) {
      throw new Error('不支持内联预览此文件类型，请下载后查看');
    }
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    blobUrlCache.set(id, url);
    return url;
  })();

  inflightMap.set(id, p);
  try {
    return await p;
  } finally {
    inflightMap.delete(id);
  }
}

export function getCachedPreviewUrl(assetId: string): string {
  return blobUrlCache.get(String(assetId || '').trim()) || '';
}

export function revokePreviewUrl(assetId: string): void {
  const id = String(assetId || '').trim();
  const url = blobUrlCache.get(id);
  if (url) {
    URL.revokeObjectURL(url);
    blobUrlCache.delete(id);
  }
}

export function revokeAllPreviewUrls(): void {
  for (const url of blobUrlCache.values()) {
    URL.revokeObjectURL(url);
  }
  blobUrlCache.clear();
}
