/// <reference types="vite/client" />

declare module '*.vue' {
  import type { DefineComponent } from 'vue';
  const component: DefineComponent<Record<string, unknown>, Record<string, unknown>, unknown>;
  export default component;
}

interface SwHostBridge {
  platform?: string;
  version?: string;
  capabilities?: string[];
  openFile?: (opts: Record<string, unknown>) => Promise<unknown>;
  openDeliverable?: (opts: Record<string, unknown>) => Promise<unknown>;
  openExcelSync?: (opts: Record<string, unknown>) => Promise<unknown>;
  openPrintPdf?: (opts: Record<string, unknown>) => Promise<unknown>;
  uploadLocalFile?: (opts: Record<string, unknown>) => Promise<unknown>;
  uploadToInbox?: (opts: Record<string, unknown>) => Promise<unknown>;
  exportUnitToLocalDir?: (opts: Record<string, unknown>) => Promise<unknown>;
  peekPendingFiles?: () => Promise<{ ok: boolean; paths: string[] }>;
  clearPendingFiles?: () => Promise<unknown>;
  pickFiles?: (opts?: Record<string, unknown>) => Promise<{ ok: boolean; files: Array<{ name: string; size: number; path: string }> }>;
  listLocalDir?: (opts: Record<string, unknown>) => Promise<Record<string, unknown>>;
  saveFileToLocal?: (opts: Record<string, unknown>) => Promise<Record<string, unknown>>;
  authorizeLocalDir?: (dirPath: string) => Promise<Record<string, unknown>>;
  revealInExplorer?: (opts: Record<string, unknown>) => Promise<unknown>;
  notify?: (opts: Record<string, unknown>) => Promise<unknown>;
  getActiveEdits?: () => Promise<Array<Record<string, unknown>>>;
  getServerConfig?: () => Promise<Record<string, unknown>>;
  setServerConfig?: (opts: Record<string, unknown>) => Promise<Record<string, unknown>>;
  uploadDiagnostics?: () => Promise<unknown>;
  checkUpdate?: () => Promise<unknown>;
  setPetState?: (state: 'idle' | 'thinking' | 'celebrate' | 'rescue' | 'scold', message?: string) => Promise<unknown>;
  setPetVisible?: (visible: boolean) => Promise<unknown>;
}

interface Window {
  SW_HOST?: SwHostBridge;
  __feishuLoginPromise?: Promise<string>;
  __feishuLoginNotice?: string;
}
