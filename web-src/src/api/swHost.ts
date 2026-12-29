import { API_BASE } from './http';
import { getStored, projectLocalDirKey } from '@/stores/storage';

export function hasSwHost(): boolean {
  return typeof window !== 'undefined' && Boolean(window.SW_HOST);
}

export function swHostVersion(): string {
  return typeof window !== 'undefined' && window.SW_HOST?.version ? String(window.SW_HOST.version) : '';
}

export function swHostCapabilities(): string[] {
  return Array.isArray(window.SW_HOST?.capabilities) ? window.SW_HOST!.capabilities! : [];
}

export function absApiUrl(path: string): string {
  const trimmed = String(path || '').trim();
  if (!trimmed) {
    throw new Error('已拒绝非受信任来源的下载地址');
  }
  if (/^(javascript|data|file):/i.test(trimmed)) {
    throw new Error('已拒绝非受信任来源的下载地址');
  }
  const isHttp = /^https?:\/\//i.test(trimmed);
  if (isHttp) {
    const parsed = new URL(trimmed);
    const origin = typeof window !== 'undefined' && window.location ? window.location.origin : location.origin;
    const pathname = parsed.pathname || '';
    if (parsed.origin !== origin || !(pathname.startsWith('/sw-api/') || pathname.startsWith('/api/'))) {
      throw new Error('已拒绝非受信任来源的下载地址');
    }
    return parsed.href;
  }
  const normalized = trimmed.startsWith('/') ? trimmed : `/${trimmed}`;
  const full = normalized.startsWith('/sw-api') ? normalized : `${API_BASE}${normalized}`;
  const origin = typeof window !== 'undefined' && window.location ? window.location.origin : location.origin;
  return `${origin}${full}`;
}

export function sanitizeDownloadFilename(raw: string): string {
  const cleaned = String(raw || '')
    .replace(/[/\\]/g, '')
    .replace(/\.\./g, '')
    .trim();
  return cleaned || 'file';
}

export async function openDeliverableInWps(opts: {
  unitId: string;
  projectId: string;
  deliverableKey: string;
  assetId: string;
  filename: string;
  expectedSha256?: string;
  activitySubdir?: string;
}): Promise<unknown> {
  const host = window.SW_HOST;
  const downloadUrl = absApiUrl(`/v7/assets/${encodeURIComponent(opts.assetId)}/download`);
  const syncUrl = absApiUrl(`/v7/units/${encodeURIComponent(opts.unitId)}/deliverables/${encodeURIComponent(opts.deliverableKey)}/wps-sync`);

  const localProjectDir = getStored(projectLocalDirKey(opts.projectId));

  if (host?.openDeliverable) {
    return host.openDeliverable({
      unitId: opts.unitId,
      projectId: opts.projectId,
      deliverableKey: opts.deliverableKey,
      assetId: opts.assetId,
      downloadUrl,
      syncUrl,
      filename: opts.filename,
      expectedSha256: opts.expectedSha256 || '',
      localProjectDir,
      activitySubdir: opts.activitySubdir || '',
    });
  }
  if (host) {
    throw new Error(`桌面客户端版本过旧（当前 v${host.version || '未知'}），请在系统托盘右键点击「检查更新」升级至最新版本`);
  }
  throw new Error('当前为浏览器模式，请点击「下载」或「预览」');
}

export async function exportUnitToLocal(unitId: string, destDir = 'desktop'): Promise<unknown> {
  const host = window.SW_HOST;
  const zipUrl = absApiUrl(`/v7/units/${encodeURIComponent(unitId)}/export-zip`);
  if (host?.exportUnitToLocalDir) {
    return host.exportUnitToLocalDir({ unitId, zipUrl, destDir });
  }
  if (host) {
    throw new Error(`桌面客户端版本过旧（当前 v${host.version || '未知'}），请在系统托盘右键点击「检查更新」升级至最新版本`);
  }
  throw new Error('桌面端未就绪，请直接使用「导出活动包 (.zip)」');
}

export interface HostDesktopEvent {
  id?: string;
  kind?: string;
  title?: string;
  body?: string;
  route?: string;
}

export function onHostDesktopEvent(handler: (ev: HostDesktopEvent) => void): () => void {
  if (typeof window === 'undefined') return () => undefined;
  const listener = (raw: Event) => {
    const detail = (raw as CustomEvent<HostDesktopEvent>).detail;
    if (!detail || typeof detail !== 'object') return;
    handler(detail);
  };
  window.addEventListener('sw-host:desktop-event', listener as EventListener);
  return () => window.removeEventListener('sw-host:desktop-event', listener as EventListener);
}

export async function uploadLocalPathsToInbox(opts: {
  projectId: string;
  unitId: string;
  localPaths: string[];
}): Promise<unknown> {
  const host = window.SW_HOST;
  if (host?.uploadToInbox) {
    return host.uploadToInbox({
      projectId: opts.projectId,
      unitId: opts.unitId,
      localPaths: opts.localPaths,
      inboxUrl: absApiUrl(`/v7/units/${encodeURIComponent(opts.unitId)}/inbox`),
    });
  }
  if (host) {
    throw new Error(`桌面客户端版本过旧（当前 v${host.version || '未知'}），请在系统托盘右键点击「检查更新」升级至最新版本`);
  }
  throw new Error('桌面端上传接口不可用');
}
