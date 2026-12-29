import { ref } from 'vue';

export interface MobileOfflineDraft {
  id: string;
  ownerUserId?: number;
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
let openingPromise: Promise<IDBDatabase> | null = null;
let activeOwnerUserId: number | null = null;

export function setOfflineOwnerUserId(userId: number | null | undefined): void {
  const n = Number(userId);
  activeOwnerUserId = Number.isFinite(n) && n > 0 ? n : null;
}

function genId(): string {
  return Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 10);
}

function resolveOwner(ownerUserId?: number | null): number | null {
  if (ownerUserId !== undefined) {
    const n = Number(ownerUserId);
    return Number.isFinite(n) && n > 0 ? n : null;
  }
  return activeOwnerUserId;
}

function belongsToOwner(d: MobileOfflineDraft, owner: number | null): boolean {
  if (owner === null) return false;
  return Number(d.ownerUserId) === owner;
}

function openDB(): Promise<IDBDatabase> {
  if (dbInstance) return Promise.resolve(dbInstance);
  if (openingPromise) return openingPromise;
  if (typeof indexedDB === 'undefined') {
    return Promise.reject(new Error('indexedDB not available'));
  }
  openingPromise = new Promise<IDBDatabase>((resolve, reject) => {
    const req = indexedDB.open(DB_NAME, DB_VERSION);
    req.onupgradeneeded = () => {
      const db = req.result;
      if (!db.objectStoreNames.contains(STORE_NAME)) {
        db.createObjectStore(STORE_NAME, { keyPath: 'id' });
      }
    };
    req.onblocked = () => {
      reject(new Error('indexedDB blocked'));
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
  }).finally(() => {
    openingPromise = null;
  });
  return openingPromise;
}

function ensureDB(): Promise<IDBDatabase> {
  return openDB().catch(() => {
    return Promise.reject(new Error('fallback to memory'));
  });
}

export async function refreshOfflineCount(ownerUserId?: number | null): Promise<number> {
  const owner = resolveOwner(ownerUserId);
  if (owner === null) {
    mobileOfflineCount.value = 0;
    return 0;
  }
  try {
    const drafts = await listOfflineDrafts(owner);
    mobileOfflineCount.value = drafts.length;
    return drafts.length;
  } catch {
    const cnt = memoryDrafts.filter((d) => belongsToOwner(d, owner)).length;
    mobileOfflineCount.value = cnt;
    return cnt;
  }
}

export async function listOfflineDrafts(ownerUserId?: number | null): Promise<MobileOfflineDraft[]> {
  const owner = resolveOwner(ownerUserId);
  if (owner === null) return [];
  const merged = new Map<string, MobileOfflineDraft>();
  try {
    const db = await ensureDB();
    const idbDrafts = await new Promise<MobileOfflineDraft[]>((resolve, reject) => {
      const tx = db.transaction(STORE_NAME, 'readonly');
      const store = tx.objectStore(STORE_NAME);
      const req = store.getAll();
      req.onsuccess = () => resolve((req.result as MobileOfflineDraft[]) || []);
      req.onerror = () => reject(req.error);
    });
    for (const d of idbDrafts) {
      if (belongsToOwner(d, owner)) merged.set(d.id, d);
    }
  } catch {
    /* ignore idb read failure and merge memory drafts */
  }
  for (const d of memoryDrafts) {
    if (belongsToOwner(d, owner)) merged.set(d.id, d);
  }
  return Array.from(merged.values()).sort((a, b) => a.createdAt - b.createdAt);
}

export async function enqueueOfflineFile(params: {
  ownerUserId?: number;
  projectId: string;
  unitId: string;
  unitTitle: string;
  file: File;
  lastError?: string;
}): Promise<MobileOfflineDraft> {
  const owner = resolveOwner(params.ownerUserId);
  if (owner === null) {
    throw new Error('未登录账号无法暂存离线材料');
  }
  const draft: MobileOfflineDraft = {
    id: genId(),
    ownerUserId: owner,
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
  ownerUserId?: number;
  projectId: string;
  unitId: string;
  unitTitle: string;
  rawText: string;
  lastError?: string;
}): Promise<MobileOfflineDraft> {
  const owner = resolveOwner(params.ownerUserId);
  if (owner === null) {
    throw new Error('未登录账号无法暂存离线速记');
  }
  const draft: MobileOfflineDraft = {
    id: genId(),
    ownerUserId: owner,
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

export async function removeOfflineDraft(id: string, ownerUserId?: number | null): Promise<void> {
  const owner = resolveOwner(ownerUserId);
  try {
    const db = await ensureDB();
    await new Promise<void>((resolve, reject) => {
      const tx = db.transaction(STORE_NAME, 'readwrite');
      const store = tx.objectStore(STORE_NAME);
      const getReq = store.get(id);
      getReq.onsuccess = () => {
        const existing = getReq.result as MobileOfflineDraft | undefined;
        if (!existing || (owner !== null && !belongsToOwner(existing, owner))) return;
        store.delete(id);
      };
      getReq.onerror = () => reject(getReq.error);
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
      tx.onabort = () => reject(tx.error || new Error('transaction aborted'));
    });
  } catch {
    /* ignore and clean memory fallback */
  }
  const idx = memoryDrafts.findIndex((d) => d.id === id && (owner === null || belongsToOwner(d, owner)));
  if (idx >= 0) memoryDrafts.splice(idx, 1);
  await refreshOfflineCount(owner);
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
  ownerUserId?: number | null,
): Promise<{ sent: number; failed: number; remaining: number }> {
  const owner = resolveOwner(ownerUserId);
  if (owner === null) return Promise.resolve({ sent: 0, failed: 0, remaining: 0 });
  if (flushPromise) return flushPromise;
  flushPromise = (async () => {
    const drafts = await listOfflineDrafts(owner);
    let sent = 0;
    let failed = 0;
    for (const draft of drafts) {
      try {
        await uploader(draft);
        await removeOfflineDraft(draft.id, owner);
        sent++;
      } catch (err) {
        draft.lastError = err instanceof Error ? err.message : String(err);
        await updateDraft(draft);
        failed++;
        if (isAuthOrOfflineError(err)) break;
      }
    }
    const remaining = await refreshOfflineCount(owner);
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
      store.put(draft);
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
      tx.onabort = () => reject(tx.error || new Error('transaction aborted'));
    });
  } catch {
    const idx = memoryDrafts.findIndex((d) => d.id === draft.id);
    if (idx >= 0) memoryDrafts[idx] = draft;
    else memoryDrafts.push(draft);
  }
  await refreshOfflineCount(draft.ownerUserId ?? null);
}

async function updateDraft(draft: MobileOfflineDraft): Promise<void> {
  try {
    const db = await ensureDB();
    await new Promise<void>((resolve, reject) => {
      const tx = db.transaction(STORE_NAME, 'readwrite');
      const store = tx.objectStore(STORE_NAME);
      store.put(draft);
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
      tx.onabort = () => reject(tx.error || new Error('transaction aborted'));
    });
  } catch {
    const idx = memoryDrafts.findIndex((d) => d.id === draft.id);
    if (idx >= 0) memoryDrafts[idx] = draft;
    else memoryDrafts.push(draft);
  }
}