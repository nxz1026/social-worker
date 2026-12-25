import { API_BASE } from './http';

export function hasSwHost(): boolean {
  return typeof window !== 'undefined' && Boolean(window.SW_HOST);
}

export function swHostCapabilities(): string[] {
  return Array.isArray(window.SW_HOST?.capabilities) ? window.SW_HOST!.capabilities! : [];
}

export function absApiUrl(path: string): string {
  const full = path.startsWith('http') ? path : `${API_BASE}${path}`;
  if (full.startsWith('http')) return full;
  return `${location.origin}${full}`;
}

export async function openDeliverableInWps(opts: {
  unitId: string;
  projectId: string;
  deliverableKey: string;
  assetId: string;
  filename: string;
  expectedSha256?: string;
}): Promise<unknown> {
  const host = window.SW_HOST;
  const downloadUrl = absApiUrl(`/v7/assets/${encodeURIComponent(opts.assetId)}/download`);
  const syncUrl = absApiUrl(`/v7/units/${encodeURIComponent(opts.unitId)}/deliverables/${encodeURIComponent(opts.deliverableKey)}/wps-sync`);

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
    });
  }
  if (host?.openFile) {
    return host.openFile({
      url: downloadUrl,
      filename: opts.filename,
      project: opts.projectId,
      activity: opts.unitId,
      relPath: opts.deliverableKey,
      watchForSync: true,
    });
  }
  throw new Error('当前为浏览器模式，请点击「下载」或「预览」');
}

export async function exportUnitToLocal(unitId: string, destDir = 'desktop'): Promise<unknown> {
  const host = window.SW_HOST;
  const zipUrl = absApiUrl(`/v7/units/${encodeURIComponent(unitId)}/export-zip`);
  if (host?.exportUnitToLocalDir) {
    return host.exportUnitToLocalDir({ unitId, zipUrl, destDir });
  }
  throw new Error('桌面端未就绪，请直接使用「导出活动包 (.zip)」');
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
  throw new Error('桌面端上传接口不可用');
}
