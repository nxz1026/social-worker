import { ref } from 'vue';

export interface MobileOfflineDraft {
  id: string;
  kind: 'file' | 'note';
  projectId: string;
  unitId: string;
  unitTitle: string;
  createdAt: number;
  lastError: string;
  rawText?: string;
  fileName?: string;
  fileType?: string;
  blob?: Blob;
}

export const mobileOfflineCount = ref(0);

const DB_NAME = 'sw_mobile_offline_v1';
const DB_VERSION = 1;
const STORE_NAME = 'drafts';

const memoryDrafts: MobileOfflineDraft[] = [];
let dbInstance: IDBDatabase | null = null;

function genId(): string {
  return Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 10);
}

function openDB(): Promise<IDBDatabase> {
  if (dbInstance) return Promise.resolve(dbInstance);
  if (typeof indexedDB === 'undefined') {
    return Promise.reject(new Error('indexedDB not available'));
  }
  return new Promise((resolve, reject) => {
    const req = indexedDB.open(DB_NAME, DB_VERSION);
    req.onupgradeneeded = () => {
      const db = req.result;
      if (!db.objectStoreNames.contains(STORE_NAME)) {
        db.createObjectStore(STORE_NAME, { keyPath: 'id' });
      }
    };
    req.onsuccess = () => {
      const db = req.result;
      db.onclose = () => {
        if (dbInstance === db) dbInstance = null;
      };
      db.onversionchange = () => {
        db.close();
        if (dbInstance === db) dbInstance = null;
      };
      dbInstance = db;
      resolve(db);
    };
    req.onerror = () => {
      reject(req.error);
    };
  });
}

function ensureDB(): Promise<IDBDatabase> {
  return openDB().catch(() => {
    return Promise.reject(new Error('fallback to memory'));
  });
}

export async function refreshOfflineCount(): Promise<number> {
  try {
    const drafts = await listOfflineDrafts();
    mobileOfflineCount.value = drafts.length;
    return drafts.length;
  } catch {
    mobileOfflineCount.value = memoryDrafts.length;
    return memoryDrafts.length;
  }
}

export async function listOfflineDrafts(): Promise<MobileOfflineDraft[]> {
  try {
    const db = await ensureDB();
    return new Promise((resolve, reject) => {
      const tx = db.transaction(STORE_NAME, 'readonly');
      const store = tx.objectStore(STORE_NAME);
      const req = store.getAll();
      req.onsuccess = () => {
        const drafts = (req.result as MobileOfflineDraft[]).sort((a, b) => a.createdAt - b.createdAt);
        resolve(drafts);
      };
      req.onerror = () => reject(req.error);
    });
  } catch {
    return [...memoryDrafts].sort((a, b) => a.createdAt - b.createdAt);
  }
}

export async function enqueueOfflineFile(params: {
  projectId: string;
  unitId: string;
  unitTitle: string;
  file: File;
  lastError?: string;
}): Promise<MobileOfflineDraft> {
  const draft: MobileOfflineDraft = {
    id: genId(),
    kind: 'file',
    projectId: params.projectId,
    unitId: params.unitId,
    unitTitle: params.unitTitle,
    createdAt: Date.now(),
    lastError: params.lastError || '',
    fileName: params.file.name,
    fileType: params.file.type,
    blob: params.file,
  };
  await saveDraft(draft);
  return draft;
}

export async function enqueueOfflineNote(params: {
  projectId: string;
  unitId: string;
  unitTitle: string;
  rawText: string;
  lastError?: string;
}): Promise<MobileOfflineDraft> {
  const draft: MobileOfflineDraft = {
    id: genId(),
    kind: 'note',
    projectId: params.projectId,
    unitId: params.unitId,
    unitTitle: params.unitTitle,
    createdAt: Date.now(),
    lastError: params.lastError || '',
    rawText: params.rawText,
  };
  await saveDraft(draft);
  return draft;
}

export async function removeOfflineDraft(id: string): Promise<void> {
  try {
    const db = await ensureDB();
    await new Promise<void>((resolve, reject) => {
      const tx = db.transaction(STORE_NAME, 'readwrite');
      const store = tx.objectStore(STORE_NAME);
      const req = store.delete(id);
      req.onsuccess = () => resolve();
      req.onerror = () => reject(req.error);
    });
  } catch {
    const idx = memoryDrafts.findIndex(d => d.id === id);
    if (idx >= 0) memoryDrafts.splice(idx, 1);
  }
  await refreshOfflineCount();
}

let flushPromise: Promise<{ sent: number; failed: number; remaining: number }> | null = null;

function isAuthOrOfflineError(err: unknown): boolean {
  if (typeof navigator !== 'undefined' && !navigator.onLine) return true;
  if (err && typeof err === 'object' && 'status' in err) {
    const status = Number((err as { status?: unknown }).status);
    if (status === 401 || status === 403) return true;
  }
  if (err instanceof TypeError) return true;
  const msg = err instanceof Error ? err.message : String(err || '');
  return /offline|network|failed to fetch|网络/i.test(msg);
}

export function flushOfflineDrafts(
  uploader: (d: MobileOfflineDraft) => Promise<void>,
): Promise<{ sent: number; failed: number; remaining: number }> {
  if (flushPromise) return flushPromise;
  flushPromise = (async () => {
    const drafts = await listOfflineDrafts();
    let sent = 0;
    let failed = 0;
    for (const draft of drafts) {
      try {
        await uploader(draft);
        await removeOfflineDraft(draft.id);
        sent++;
      } catch (err) {
        draft.lastError = err instanceof Error ? err.message : String(err);
        await updateDraft(draft);
        failed++;
        if (isAuthOrOfflineError(err)) break;
      }
    }
    const remaining = await refreshOfflineCount();
    return { sent, failed, remaining };
  })().finally(() => {
    flushPromise = null;
  });
  return flushPromise;
}

async function saveDraft(draft: MobileOfflineDraft): Promise<void> {
  try {
    const db = await ensureDB();
    await new Promise<void>((resolve, reject) => {
      const tx = db.transaction(STORE_NAME, 'readwrite');
      const store = tx.objectStore(STORE_NAME);
      const req = store.put(draft);
      req.onsuccess = () => resolve();
      req.onerror = () => reject(req.error);
    });
  } catch {
    memoryDrafts.push(draft);
  }
  await refreshOfflineCount();
}

async function updateDraft(draft: MobileOfflineDraft): Promise<void> {
  try {
    const db = await ensureDB();
    await new Promise<void>((resolve, reject) => {
      const tx = db.transaction(STORE_NAME, 'readwrite');
      const store = tx.objectStore(STORE_NAME);
      const req = store.put(draft);
      req.onsuccess = () => resolve();
      req.onerror = () => reject(req.error);
    });
  } catch {
    const idx = memoryDrafts.findIndex(d => d.id === draft.id);
    if (idx >= 0) memoryDrafts[idx] = draft;
    else memoryDrafts.push(draft);
  }
}