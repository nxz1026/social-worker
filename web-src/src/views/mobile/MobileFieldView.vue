<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, reactive, ref, watch } from 'vue';
import { useRoute } from 'vue-router';
import { fetchAuthenticatedPreviewUrl, revokePreviewUrl } from '@/api/blobPreview';
import { ApiError } from '@/api/http';
import {
  v7Api,
  type AssetItem,
  type AuditReport,
  type InboxItem,
  type ServiceUnit,
  type UnitWorkspace,
} from '@/api/v7';
import { canWrite, refreshProjects, session, toast } from '@/stores/session';
import {
  enqueueOfflineFile,
  enqueueOfflineNote,
  flushOfflineDrafts,
  listOfflineDrafts,
  removeOfflineDraft,
  type MobileOfflineDraft,
} from '@/utils/mobileOfflineQueue';

const CTX_KEY = 'sw_mobile_ctx_v7';
const FOUR_HOURS_MS = 4 * 3600 * 1000;

interface SavedMobileCtx {
  projectId: string;
  projectName: string;
  unitId: string;
  unitTitle: string;
  ts: number;
}

const route = useRoute();
const selectedProjectId = ref('');
const selectedUnitId = ref('');
const cachedProjectName = ref('');
const cachedUnitTitle = ref('');
const units = ref<ServiceUnit[]>([]);
const unitFilter = ref('');
const staleContext = ref(false);

const showNewUnit = ref(false);
const newUnitTitle = ref('');
const creatingUnit = ref(false);

const workspace = ref<UnitWorkspace | null>(null);
const audit = ref<AuditReport | null>(null);
const previewUrls = reactive<Record<string, string>>({});
const loadedPreviewIds = new Set<string>();

const noteText = ref('');
const uploading = ref(false);
const uploadProgressText = ref('');
const watermarkEnabled = ref(readWatermarkEnabled());
const previewPhoto = ref<AssetItem | null>(null);
const submittingNote = ref(false);
const recording = ref(false);
const lastReceipts = ref<InboxItem[]>([]);
const lastUploadedAssetIds = ref<string[]>([]);

const offlineDrafts = ref<MobileOfflineDraft[]>([]);
const offlineExpanded = ref(false);
const flushing = ref(false);

const factsExpanded = ref(false);
const savingFacts = ref(false);
const factsForm = reactive({
  occurred_date: '',
  location: '',
  actual_count: '' as string | number,
  volunteer_count: '' as string | number,
  questionnaire_count: '' as string | number,
});

const cameraInput = ref<HTMLInputElement | null>(null);
const albumInput = ref<HTMLInputElement | null>(null);
let mediaRecorder: MediaRecorder | null = null;
let audioChunks: Blob[] = [];
let activeStream: MediaStream | null = null;
let suppressNextUnitWatch = false;
let unitsLoadSeq = 0;
let workspaceLoadSeq = 0;

const currentProjectName = computed(() => {
  const hit = session.projects.find((p) => p.id === selectedProjectId.value);
  return hit ? (hit.short_name || hit.name) : cachedProjectName.value;
});

const currentUnit = computed(() => units.value.find((u) => u.id === selectedUnitId.value) || null);
const currentUnitTitle = computed(() => currentUnit.value?.title || cachedUnitTitle.value || workspace.value?.unit?.title || '');

const sortedFilteredUnits = computed(() => {
  const kw = unitFilter.value.trim().toLowerCase();
  const base = [...units.value].sort((a, b) => {
    const da = String(a.occurred_date || '');
    const db = String(b.occurred_date || '');
    if (da && db && da !== db) return db.localeCompare(da);
    if (da && !db) return -1;
    if (!da && db) return 1;
    return Number(b.seq_no || 0) - Number(a.seq_no || 0);
  });
  if (!kw) return base;
  return base.filter((u) =>
    `${u.seq_no} ${u.title} ${u.code || ''} ${u.occurred_date || ''}`.toLowerCase().includes(kw),
  );
});

const expenseTags = computed(() =>
  (workspace.value?.expenses || [])
    .filter((e) => !e.is_consumable && e.item_name && e.item_name.trim())
    .map((e) => e.item_name.trim()),
);

const photoAssets = computed(() =>
  (workspace.value?.assets || []).filter((a) => a.media_kind === 'photo'),
);

const lastUploadedAssets = computed(() => {
  if (!lastUploadedAssetIds.value.length) return [];
  const idSet = new Set(lastUploadedAssetIds.value);
  return (workspace.value?.assets || []).filter((a) => idSet.has(a.id) && a.media_kind === 'photo');
});

const signedOrInvoiceAssets = computed(() =>
  (workspace.value?.assets || []).filter(
    (a) => Boolean(a.extracted_meta?.signed_for) || Boolean(a.invoice_no),
  ),
);

const recentNotes = computed(() =>
  [...(workspace.value?.notes || [])]
    .sort((a, b) => String(b.created_at || '').localeCompare(String(a.created_at || '')))
    .slice(0, 10),
);

const factsSummaryText = computed(() => {
  const parts: string[] = [];
  if (factsForm.actual_count !== '' && factsForm.actual_count !== null) {
    parts.push(`实到 ${factsForm.actual_count} 人`);
  }
  if (factsForm.volunteer_count !== '' && factsForm.volunteer_count !== null) {
    parts.push(`志愿者 ${factsForm.volunteer_count} 人`);
  }
  if (factsForm.occurred_date) parts.push(factsForm.occurred_date);
  if (factsForm.location) parts.push(factsForm.location);
  return parts.length ? parts.join(' · ') : '点此快速填报人数/日期/地点';
});

function isLikelyNetworkError(err: unknown): boolean {
  if (typeof navigator !== 'undefined' && !navigator.onLine) return true;
  if (err instanceof ApiError) return err.status >= 502 && err.status <= 504;
  return err instanceof TypeError;
}

function kindLabel(kind: string): string {
  switch (kind) {
    case 'photo_activity': return '现场照';
    case 'photo_material': return '物资照';
    case 'signed_scan': return '签字扫描件';
    case 'invoice': return '发票票据';
    case 'voice_note': return '语音/文字速记';
    case 'doc': return '文档';
    default: return kind || '已归档';
  }
}

function assetKindBadge(a: AssetItem): string {
  if (a.invoice_no) return '发票';
  if (a.extracted_meta?.signed_for) return '签字件';
  if (a.extracted_meta?.collection_key === 'photos_material') return '物资照';
  return '现场照';
}

function receiptDetail(item: InboxItem): string {
  const pa = item.proposed_action || {};
  if (item.detected_kind === 'invoice') {
    const exp = pa.expense_row as Record<string, unknown> | undefined;
    if (exp) {
      const amt = exp.amount !== undefined && exp.amount !== null ? `¥${Number(exp.amount).toFixed(2)}` : '';
      const name = String(exp.item_name || '').trim();
      return [name, amt].filter(Boolean).join(' · ') || '已识别并入账';
    }
    return '已识别发票并入账';
  }
  if (item.detected_kind === 'signed_scan') {
    const sig = pa.bind_signed as Record<string, unknown> | undefined;
    const key = String(sig?.deliverable_key || '');
    const map: Record<string, string> = {
      signin: '已绑定签到表',
      satisfaction_raw: '已绑定满意度表',
      supervision: '已绑定监督记录',
    };
    return map[key] || '已绑定签字扫描件';
  }
  if (item.detected_kind === 'photo_material') {
    const items = (pa.matched_items as string[] | undefined) || [];
    return items.length ? `匹配物资：${items.join('、')}` : '已归入物资照';
  }
  if (item.detected_kind === 'photo_activity') return '已归入现场照';
  if (item.detected_kind === 'voice_note') {
    return item.raw_text ? item.raw_text.slice(0, 48) : '速记已入账';
  }
  return item.raw_text ? item.raw_text.slice(0, 48) : '已入收件箱';
}

function fmtShortTime(iso?: string): string {
  if (!iso) return '';
  try {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso.slice(0, 16);
    const mm = String(d.getMonth() + 1).padStart(2, '0');
    const dd = String(d.getDate()).padStart(2, '0');
    const hh = String(d.getHours()).padStart(2, '0');
    const mi = String(d.getMinutes()).padStart(2, '0');
    return `${mm}-${dd} ${hh}:${mi}`;
  } catch {
    return iso.slice(0, 16);
  }
}

function saveCtx() {
  if (!selectedProjectId.value || !selectedUnitId.value) return;
  const payload: SavedMobileCtx = {
    projectId: selectedProjectId.value,
    projectName: currentProjectName.value,
    unitId: selectedUnitId.value,
    unitTitle: currentUnitTitle.value,
    ts: Date.now(),
  };
  cachedProjectName.value = payload.projectName;
  cachedUnitTitle.value = payload.unitTitle;
  try {
    localStorage.setItem(CTX_KEY, JSON.stringify(payload));
    staleContext.value = false;
  } catch {
    /* ignore */
  }
}

function confirmContextOk() {
  saveCtx();
  toast('已确认当前活动', 'ok');
}

async function refreshOffline() {
  offlineDrafts.value = await listOfflineDrafts();
}

async function loadPhotoPreviews(assets: AssetItem[]) {
  const photos = assets.filter((a) => a.media_kind === 'photo');
  await Promise.all(
    photos.map(async (a) => {
      if (previewUrls[a.id]) return;
      try {
        const url = await fetchAuthenticatedPreviewUrl(a.id);
        previewUrls[a.id] = url;
        loadedPreviewIds.add(a.id);
      } catch {
        /* ignore single preview error */
      }
    }),
  );
}

function syncFactsForm(ws: UnitWorkspace) {
  const f = ws.facts;
  factsForm.occurred_date = f.occurred_date || '';
  factsForm.location = f.location || '';
  factsForm.actual_count = f.actual_count ?? '';
  factsForm.volunteer_count = f.volunteer_count ?? '';
  factsForm.questionnaire_count = f.questionnaire_count ?? '';
}

async function loadUnitWorkspace(uid: string) {
  const seq = ++workspaceLoadSeq;
  if (!uid) {
    workspace.value = null;
    audit.value = null;
    return;
  }
  try {
    const ws = await v7Api.getUnit(uid);
    if (seq !== workspaceLoadSeq) return;
    workspace.value = ws;
    audit.value = ws.audit || null;
    cachedProjectName.value = ws.project.short_name || ws.project.name;
    cachedUnitTitle.value = ws.unit.title;
    session.activeUnitId = uid;
    syncFactsForm(ws);
    await loadPhotoPreviews(ws.assets || []);
  } catch {
    /* 弱网保留缓存标题，允许继续离线采集 */
  }
}

async function loadUnits(pid: string, keepUnitId = '') {
  const seq = ++unitsLoadSeq;
  if (!pid) {
    units.value = [];
    return;
  }
  try {
    const res = await v7Api.getProject(pid);
    if (seq !== unitsLoadSeq) return;
    units.value = res.units || [];
    cachedProjectName.value = res.project.short_name || res.project.name;
    if (keepUnitId && units.value.some((u) => u.id === keepUnitId)) {
      selectedUnitId.value = keepUnitId;
    } else if (!selectedUnitId.value && units.value.length) {
      const sorted = sortedFilteredUnits.value;
      selectedUnitId.value = (sorted[0] || units.value[0]).id;
    }
    if (selectedUnitId.value) {
      await loadUnitWorkspace(selectedUnitId.value);
    }
  } catch {
    /* 弱网下保留原上下文 */
  }
}

async function onCreateUnit() {
  const title = newUnitTitle.value.trim();
  if (!selectedProjectId.value || !title) {
    toast('请先选择项目并输入活动名称', 'warn');
    return;
  }
  creatingUnit.value = true;
  try {
    const res = await v7Api.createUnit(selectedProjectId.value, { title, unit_kind: 'activity' });
    const created = res.unit;
    newUnitTitle.value = '';
    showNewUnit.value = false;
    if (created?.id) {
      suppressNextUnitWatch = true;
      try {
        await loadUnits(selectedProjectId.value, created.id);
        selectedUnitId.value = created.id;
        await loadUnitWorkspace(created.id);
        saveCtx();
        toast(`已新建并切换到「${created.title}」`, 'ok');
      } finally {
        await nextTick();
        suppressNextUnitWatch = false;
      }
    } else {
      await loadUnits(selectedProjectId.value, '');
    }
  } catch (err) {
    toast(err instanceof Error ? err.message : '新建活动失败', 'err');
  } finally {
    creatingUnit.value = false;
  }
}

const WATERMARK_KEY = 'sw_mobile_watermark';

function readWatermarkEnabled(): boolean {
  try {
    return localStorage.getItem('sw_mobile_watermark') !== '0';
  } catch {
    return true;
  }
}

function pad2(n: number): string {
  return String(n).padStart(2, '0');
}

function formatWatermarkTime(d: Date): string {
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
}

function loadImageFromFile(file: File): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(file);
    const img = new Image();
    img.onload = () => {
      URL.revokeObjectURL(url);
      resolve(img);
    };
    img.onerror = () => {
      URL.revokeObjectURL(url);
      reject(new Error('图片解码失败'));
    };
    img.src = url;
  });
}

async function processImageFile(file: File): Promise<File> {
  if (!file.type.startsWith('image/')) return file;
  try {
    const img = await loadImageFromFile(file);
    const srcW = img.naturalWidth || img.width;
    const srcH = img.naturalHeight || img.height;
    const maxSide = 1600;
    const ratio = Math.min(1, maxSide / Math.max(srcW, srcH));
    const w = Math.max(1, Math.round(srcW * ratio));
    const h = Math.max(1, Math.round(srcH * ratio));
    const canvas = document.createElement('canvas');
    canvas.width = w;
    canvas.height = h;
    const ctx = canvas.getContext('2d');
    if (!ctx) return file;
    ctx.fillStyle = '#ffffff';
    ctx.fillRect(0, 0, w, h);
    ctx.drawImage(img, 0, 0, w, h);

    if (watermarkEnabled.value) {
      const unitTitle = currentUnitTitle.value || '活动现场';
      const loc = String(workspace.value?.facts?.location || factsForm.location || '').trim();
      const text = `${unitTitle} · ${formatWatermarkTime(new Date())}${loc ? ` · ${loc}` : ''}`;
      const fontSize = Math.max(14, Math.round(w * 0.032));
      ctx.font = `600 ${fontSize}px -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif`;
      const padding = Math.round(fontSize * 0.5);
      const metrics = ctx.measureText(text);
      const barW = Math.min(w - padding * 2, Math.ceil(metrics.width) + padding * 2);
      const barH = fontSize + padding * 2;
      const x = padding;
      const y = Math.max(padding, h - barH - padding);
      ctx.fillStyle = 'rgba(0, 0, 0, 0.42)';
      ctx.fillRect(x, y, barW, barH);
      ctx.fillStyle = 'rgba(255, 255, 255, 0.94)';
      ctx.textBaseline = 'middle';
      ctx.fillText(text, x + padding, y + barH / 2, Math.max(10, barW - padding * 2));
    }

    const blob = await new Promise<Blob | null>((resolve) => {
      canvas.toBlob((b) => resolve(b), 'image/jpeg', 0.82);
    });
    if (!blob) return file;
    const base = file.name.replace(/\.[^.]+$/, '') || 'photo';
    return new File([blob], `${base}.jpg`, { type: 'image/jpeg', lastModified: Date.now() });
  } catch {
    return file;
  }
}

function openPhotoPreview(asset: AssetItem) {
  previewPhoto.value = asset;
}

async function handlePickedFiles(ev: Event) {
  const input = ev.target as HTMLInputElement;
  const files = input.files ? Array.from(input.files) : [];
  input.value = '';
  if (!files.length) return;
  if (!selectedUnitId.value) {
    toast('请先选择活动', 'warn');
    return;
  }
  uploading.value = true;
  const unitId = selectedUnitId.value;
  const unitTitle = currentUnitTitle.value;
  const total = files.length;
  let okCount = 0;
  let queuedCount = 0;
  let failCount = 0;
  const receipts: InboxItem[] = [];
  const uploadedIds: string[] = [];
  try {
    for (let i = 0; i < total; i += 1) {
      const rawFile = files[i];
      uploadProgressText.value = `正在上传 ${i + 1}/${total}…`;
      let processed: File = rawFile;
      try {
        processed = await processImageFile(rawFile);
      } catch {
        processed = rawFile;
      }
      try {
        if (typeof navigator !== 'undefined' && !navigator.onLine) {
          throw new TypeError('offline');
        }
        const res = await v7Api.uploadInbox(unitId, [processed], '', true);
        receipts.push(...(res.items || []));
        uploadedIds.push(...(res.items || []).map((it) => it.asset_id || '').filter(Boolean));
        audit.value = res.audit || audit.value;
        okCount += 1;
      } catch (err) {
        if (isLikelyNetworkError(err)) {
          const msg = err instanceof Error ? err.message : '网络不可用';
          await enqueueOfflineFile({
            projectId: selectedProjectId.value,
            unitId,
            unitTitle,
            file: processed,
            lastError: msg,
          });
          queuedCount += 1;
        } else {
          failCount += 1;
          toast(`${rawFile.name || '文件'}：${err instanceof Error ? err.message : '上传失败'}`, 'err');
        }
      }
    }
    if (receipts.length) {
      lastReceipts.value = receipts;
      lastUploadedAssetIds.value = Array.from(new Set(uploadedIds));
    }
    if (okCount > 0) {
      await loadUnitWorkspace(unitId);
      saveCtx();
    }
    if (queuedCount > 0) {
      await refreshOffline();
      offlineExpanded.value = true;
      saveCtx();
    }
    if (okCount > 0 || queuedCount > 0 || failCount > 0) {
      const parts: string[] = [];
      if (okCount) parts.push(`已上传 ${okCount} 张`);
      if (queuedCount) parts.push(`离线暂存 ${queuedCount} 张`);
      if (failCount) parts.push(`失败 ${failCount} 张`);
      toast(parts.join('，'), queuedCount || failCount ? 'warn' : 'ok');
    }
  } finally {
    uploading.value = false;
    uploadProgressText.value = '';
  }
}

async function toggleTag(asset: AssetItem, tag: string) {
  const cur = new Set(asset.extracted_meta?.matched_items || []);
  if (cur.has(tag)) cur.delete(tag);
  else cur.add(tag);
  try {
    const upd = await v7Api.updateAssetTags(asset.id, Array.from(cur));
    asset.extracted_meta = upd.extracted_meta;
    if (workspace.value) {
      const target = workspace.value.assets.find((a) => a.id === asset.id);
      if (target) target.extracted_meta = upd.extracted_meta;
    }
    toast('已更新物资标签', 'ok');
  } catch (err) {
    toast(err instanceof Error ? err.message : '更新标签失败', 'err');
  }
}

async function removeAsset(asset: AssetItem) {
  if (!selectedUnitId.value) return;
  if (!window.confirm(`确定从本活动移除「${asset.orig_filename}」？`)) return;
  try {
    const res = await v7Api.deleteUnitAsset(selectedUnitId.value, asset.id);
    audit.value = res.audit || audit.value;
    lastUploadedAssetIds.value = lastUploadedAssetIds.value.filter((id) => id !== asset.id);
    if (workspace.value) {
      workspace.value.assets = workspace.value.assets.filter((a) => a.id !== asset.id);
    }
    toast('已移除', 'ok');
  } catch (err) {
    toast(err instanceof Error ? err.message : '移除失败', 'err');
  }
}

async function submitNote() {
  const text = noteText.value.trim();
  if (!selectedUnitId.value || !text) return;
  submittingNote.value = true;
  try {
    if (typeof navigator !== 'undefined' && !navigator.onLine) {
      throw new TypeError('offline');
    }
    const res = await v7Api.uploadInbox(selectedUnitId.value, [], text, true);
    noteText.value = '';
    lastReceipts.value = [...(res.items || []), ...lastReceipts.value].slice(0, 6);
    audit.value = res.audit || audit.value;
    await loadUnitWorkspace(selectedUnitId.value);
    saveCtx();
    toast('现场速记已入账', 'ok');
  } catch (err) {
    if (isLikelyNetworkError(err)) {
      await enqueueOfflineNote({
        projectId: selectedProjectId.value,
        unitId: selectedUnitId.value,
        unitTitle: currentUnitTitle.value,
        rawText: text,
        lastError: err instanceof Error ? err.message : '网络不可用',
      });
      noteText.value = '';
      await refreshOffline();
      offlineExpanded.value = true;
      saveCtx();
      toast('网络不佳，速记已存离线队列', 'warn');
    } else {
      toast(err instanceof Error ? err.message : '提交速记失败', 'err');
    }
  } finally {
    submittingNote.value = false;
  }
}

function stopMediaStream() {
  if (activeStream) {
    activeStream.getTracks().forEach((t) => t.stop());
    activeStream = null;
  }
}

async function toggleVoice() {
  if (recording.value && mediaRecorder) {
    mediaRecorder.stop();
    recording.value = false;
    return;
  }
  if (typeof navigator === 'undefined' || !navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === 'undefined') {
    toast('当前浏览器不支持录音，请直接输入文字', 'warn');
    return;
  }
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    activeStream = stream;
    audioChunks = [];
    mediaRecorder = new MediaRecorder(stream);
    mediaRecorder.ondataavailable = (e) => {
      if (e.data.size > 0) audioChunks.push(e.data);
    };
    mediaRecorder.onstop = async () => {
      stopMediaStream();
      const blob = new Blob(audioChunks, { type: 'audio/webm' });
      if (!blob.size) return;
      try {
        const res = await v7Api.transcribeAudio(blob, 'field.webm');
        if (res.text) {
          noteText.value = (noteText.value ? noteText.value + '\n' : '') + res.text;
          toast('语音已转写，请核对后提交', 'ok');
        } else {
          toast('未识别到清晰语音', 'warn');
        }
      } catch (err) {
        toast(err instanceof Error ? err.message : '语音转写暂不可用', 'warn');
      }
    };
    mediaRecorder.start();
    recording.value = true;
  } catch {
    stopMediaStream();
    toast('无法访问麦克风，请检查浏览器或飞书权限', 'warn');
  }
}

async function saveFacts() {
  if (!selectedUnitId.value) return;
  savingFacts.value = true;
  try {
    const patch: Record<string, unknown> = {
      occurred_date: factsForm.occurred_date.trim(),
      location: factsForm.location.trim(),
      actual_count: factsForm.actual_count === '' ? null : Number(factsForm.actual_count),
      volunteer_count: factsForm.volunteer_count === '' ? null : Number(factsForm.volunteer_count),
      questionnaire_count: factsForm.questionnaire_count === '' ? null : Number(factsForm.questionnaire_count),
    };
    const res = await v7Api.patchFacts(selectedUnitId.value, patch);
    audit.value = res.audit || audit.value;
    if (workspace.value) {
      workspace.value.facts = res.facts;
    }
    factsExpanded.value = false;
    saveCtx();
    toast('现场信息已保存', 'ok');
  } catch (err) {
    toast(err instanceof Error ? err.message : '保存失败', 'err');
  } finally {
    savingFacts.value = false;
  }
}

async function flushQueue() {
  if (flushing.value) return;
  flushing.value = true;
  try {
    const res = await flushOfflineDrafts(async (d) => {
      if (d.kind === 'file' && d.blob) {
        const f = new File([d.blob], d.fileName || 'offline.jpg', { type: d.fileType || 'image/jpeg' });
        await v7Api.uploadInbox(d.unitId, [f], '', true);
      } else if (d.kind === 'note' && d.rawText) {
        await v7Api.uploadInbox(d.unitId, [], d.rawText, true);
      }
    });
    await refreshOffline();
    if (selectedUnitId.value) await loadUnitWorkspace(selectedUnitId.value);
    toast(
      `已续传 ${res.sent} 项${res.failed ? `，失败 ${res.failed} 项` : ''}`,
      res.failed ? 'warn' : 'ok',
    );
  } finally {
    flushing.value = false;
  }
}

async function deleteDraft(id: string) {
  await removeOfflineDraft(id);
  await refreshOffline();
  toast('已移除离线草稿', 'info');
}

watch(selectedProjectId, (pid) => {
  if (suppressNextUnitWatch) return;
  selectedUnitId.value = '';
  workspace.value = null;
  audit.value = null;
  lastReceipts.value = [];
  lastUploadedAssetIds.value = [];
  if (pid) loadUnits(pid);
});

watch(selectedUnitId, (uid) => {
  if (suppressNextUnitWatch) return;
  lastReceipts.value = [];
  lastUploadedAssetIds.value = [];
  if (uid) {
    loadUnitWorkspace(uid);
    saveCtx();
  }
});

watch(watermarkEnabled, (on) => {
  try {
    localStorage.setItem(WATERMARK_KEY, on ? '1' : '0');
  } catch {
    /* ignore */
  }
});

onMounted(async () => {
  await refreshOffline();
  if (!session.projects.length) await refreshProjects();
  const routeUid = String(route.params.unitId || route.query.unit || '');
  suppressNextUnitWatch = true;
  try {
    if (routeUid) {
      try {
        const ws = await v7Api.getUnit(routeUid);
        selectedProjectId.value = ws.project.id;
        await loadUnits(ws.project.id, routeUid);
        selectedUnitId.value = routeUid;
        saveCtx();
        return;
      } catch {
        /* fallback to saved ctx */
      }
    }
    try {
      const raw = JSON.parse(localStorage.getItem(CTX_KEY) || '{}') as Partial<SavedMobileCtx>;
      if (raw.projectId) {
        cachedProjectName.value = raw.projectName || '';
        cachedUnitTitle.value = raw.unitTitle || '';
        selectedProjectId.value = raw.projectId;
        selectedUnitId.value = raw.unitId || '';
        await loadUnits(raw.projectId, raw.unitId || '');
        if (raw.ts && Date.now() - Number(raw.ts) > FOUR_HOURS_MS) {
          staleContext.value = true;
        }
        return;
      }
    } catch {
      /* ignore */
    }
    if (session.projects.length) {
      selectedProjectId.value = session.projects[0].id;
    }
  } finally {
    await nextTick();
    suppressNextUnitWatch = false;
  }
});

onUnmounted(() => {
  if (mediaRecorder) {
    mediaRecorder.onstop = null;
    if (recording.value) {
      try {
        mediaRecorder.stop();
      } catch {
        /* ignore */
      }
    }
    mediaRecorder = null;
  }
  recording.value = false;
  stopMediaStream();
  for (const aid of loadedPreviewIds) {
    revokePreviewUrl(aid);
  }
  loadedPreviewIds.clear();
});
</script>

<template>
  <div class="stack" style="gap: 12px;">
    <!-- 1. 防传串强提醒 -->
    <div v-if="staleContext" class="light-box amber">
      <div class="row" style="justify-content: space-between; align-items: flex-start; gap: 8px;">
        <div>
          <strong>⚠️ 已超过 4 小时未确认归属活动</strong>
          <div class="muted" style="font-size: 12px;">请先核对下方项目与活动名称，避免把现场照片传串。</div>
        </div>
        <button class="btn sm" type="button" @click="confirmContextOk">确认无误</button>
      </div>
    </div>

    <!-- 2. 离线待传条 -->
    <section v-if="offlineDrafts.length" class="light-box amber" style="gap: 8px;">
      <div class="row" style="justify-content: space-between; gap: 8px;">
        <button
          class="btn ghost sm"
          type="button"
          style="padding: 0; font-weight: 650; color: var(--warn);"
          @click="offlineExpanded = !offlineExpanded"
        >
          📤 离线待传：{{ offlineDrafts.length }} 项 {{ offlineExpanded ? '▲' : '▼' }}
        </button>
        <button class="btn primary sm" type="button" :disabled="flushing" @click="flushQueue">
          {{ flushing ? '续传中…' : '一键续传' }}
        </button>
      </div>
      <div v-if="offlineExpanded" class="stack" style="gap: 6px;">
        <div
          v-for="d in offlineDrafts"
          :key="d.id"
          class="row"
          style="justify-content: space-between; gap: 8px; padding: 6px 8px; border-radius: 8px; background: var(--surface); border: 1px solid var(--border);"
        >
          <div style="min-width: 0; flex: 1;">
            <div class="nav-ellipsis" style="font-size: 12.5px; font-weight: 600;">
              {{ d.kind === 'file' ? `📷 ${d.fileName || '图片'}` : `📝 ${(d.rawText || '').slice(0, 26)}` }}
            </div>
            <div class="muted nav-ellipsis" style="font-size: 11px;">
              {{ d.unitTitle || d.unitId }}<span v-if="d.lastError"> · {{ d.lastError }}</span>
            </div>
          </div>
          <button class="btn ghost sm" type="button" style="color: var(--err);" @click="deleteDraft(d.id)">删</button>
        </div>
      </div>
    </section>

    <!-- 3. 当前项目 / 活动上下文 -->
    <section class="card stack" style="gap: 10px; padding: 14px;">
      <label class="field">
        <span>当前项目</span>
        <select v-model="selectedProjectId">
          <option v-if="selectedProjectId && !session.projects.some((p) => p.id === selectedProjectId)" :value="selectedProjectId">
            {{ cachedProjectName || selectedProjectId }}（离线缓存）
          </option>
          <option v-for="p in session.projects" :key="p.id" :value="p.id">{{ p.short_name || p.name }}</option>
        </select>
      </label>

      <div class="stack" style="gap: 6px;">
        <div class="row" style="justify-content: space-between;">
          <span style="font-size: 12px; color: var(--muted); font-weight: 600;">当前活动 / 服务单元</span>
          <button v-if="canWrite && selectedProjectId" class="btn ghost sm" type="button" style="padding: 2px 6px;" @click="showNewUnit = !showNewUnit">
            {{ showNewUnit ? '收起' : '＋ 临时新建' }}
          </button>
        </div>
        <input
          v-if="units.length > 8"
          v-model="unitFilter"
          placeholder="输入关键词快速筛选活动…"
          style="font-size: 12.5px;"
        />
        <select v-model="selectedUnitId">
          <option v-if="selectedUnitId && !units.some((u) => u.id === selectedUnitId)" :value="selectedUnitId">
            {{ cachedUnitTitle || selectedUnitId }}（离线缓存）
          </option>
          <option v-for="u in sortedFilteredUnits" :key="u.id" :value="u.id">
            {{ String(u.seq_no).padStart(2, '0') }} · {{ u.title }}{{ u.occurred_date ? `（${u.occurred_date}）` : '' }}
          </option>
        </select>

        <div v-if="showNewUnit" class="row" style="gap: 6px; padding-top: 2px;">
          <input v-model="newUnitTitle" style="flex: 1;" placeholder="输入临时活动标题…" @keyup.enter="onCreateUnit" />
          <button class="btn primary sm" type="button" :disabled="creatingUnit || !newUnitTitle.trim()" @click="onCreateUnit">
            {{ creatingUnit ? '创建中…' : '创建' }}
          </button>
        </div>
      </div>
    </section>

    <!-- 4. 红黄灯即时体检条 -->
    <section v-if="audit && audit.red_lights.length" class="light-box red">
      <strong>🔴 红灯提醒（{{ audit.red_lights.length }} 项 · 建议现场立即处理）</strong>
      <div v-for="(f, idx) in audit.red_lights" :key="idx" style="font-size: 12.5px;">
        <b>{{ f.title }}</b>：<span class="muted">{{ f.detail }}</span>
      </div>
    </section>
    <section v-if="audit && audit.amber_lights.length" class="light-box amber">
      <strong>🟡 物资/材料提醒（{{ audit.amber_lights.length }} 项）</strong>
      <div v-for="(f, idx) in audit.amber_lights" :key="idx" style="font-size: 12.5px;">
        <b>{{ f.title }}</b>：<span class="muted">{{ f.detail }}</span>
      </div>
    </section>

    <!-- 5. 双入口大按钮采集区 -->
    <section class="card stack" style="gap: 10px; padding: 14px;">
      <input ref="cameraInput" type="file" accept="image/*" capture="environment" hidden @change="handlePickedFiles" />
      <input ref="albumInput" type="file" accept="image/*,application/pdf" multiple hidden @change="handlePickedFiles" />

      <div class="mobile-capture-grid">
        <button
          class="btn primary mobile-capture-btn"
          type="button"
          :disabled="uploading || !selectedUnitId"
          @click="cameraInput?.click()"
        >
          <span class="mobile-capture-btn-ico">📷</span>
          <span>{{ uploading ? (uploadProgressText || '正在整理…') : '现场拍照' }}</span>
        </button>
        <button
          class="btn mobile-capture-btn secondary"
          type="button"
          :disabled="uploading || !selectedUnitId"
          @click="albumInput?.click()"
        >
          <span class="mobile-capture-btn-ico">🖼</span>
          <span>相册多选 / 票据</span>
        </button>
      </div>
      <label class="row" style="gap: 6px; font-size: 12px; cursor: pointer;">
        <input v-model="watermarkEnabled" type="checkbox" style="width: auto;" />
        <span>活动水印（活动名称 · 时间 · 地点）</span>
      </label>
      <div v-if="uploading && uploadProgressText" class="muted" style="font-size: 12px;">{{ uploadProgressText }}</div>
      <div class="muted" style="font-size: 12px;">
        自动压缩转正、{{ watermarkEnabled ? '叠加活动水印、' : '' }}OCR 识别横幅/票据/签到表并归入「{{ currentUnitTitle || '当前活动' }}」；弱网自动暂存不丢料。
      </div>

      <!-- 本次分拣回执 -->
      <div v-if="lastReceipts.length" class="stack" style="gap: 6px; padding-top: 4px;">
        <div class="row" style="justify-content: space-between;">
          <strong style="font-size: 13px;">本次已整理回执（{{ lastReceipts.length }} 项）</strong>
          <button class="btn ghost sm" type="button" style="padding: 0 4px;" @click="lastReceipts = []; lastUploadedAssetIds = []">收起</button>
        </div>
        <div v-for="it in lastReceipts" :key="it.id" class="mobile-receipt-row">
          <div class="row" style="gap: 6px; flex-wrap: wrap;">
            <span class="badge ok">{{ kindLabel(it.detected_kind) }}</span>
            <span style="font-size: 12.5px;">{{ receiptDetail(it) }}</span>
          </div>
        </div>
      </div>

      <!-- 刚传照片 1 秒打报销物资标 -->
      <div v-if="lastUploadedAssets.length && expenseTags.length" class="stack" style="gap: 6px; padding-top: 4px;">
        <strong style="font-size: 13px;">顺手标报销物资（1 秒点选）</strong>
        <div
          v-for="a in lastUploadedAssets"
          :key="a.id"
          class="row"
          style="justify-content: space-between; gap: 6px; flex-wrap: wrap; border-bottom: 1px solid var(--border); padding-bottom: 6px;"
        >
          <span class="nav-ellipsis" style="max-width: 130px; font-size: 12px;">{{ a.orig_filename }}</span>
          <div class="row" style="gap: 4px; flex-wrap: wrap;">
            <button
              v-for="tag in expenseTags"
              :key="tag"
              type="button"
              class="pill-toggle"
              :class="{ active: (a.extracted_meta?.matched_items || []).includes(tag) }"
              @click="toggleTag(a, tag)"
            >
              {{ tag }}
            </button>
          </div>
        </div>
      </div>
    </section>

    <!-- 6. 现场速记（文字 / 语音） -->
    <section class="card stack" style="gap: 10px; padding: 14px;">
      <strong>现场速记（文字 / 语音）</strong>
      <textarea v-model="noteText" rows="3" placeholder="例如：今天实到 28 位居民，志愿者 3 位，张阿姨觉得手工特别解压…" />
      <div class="row" style="justify-content: space-between; gap: 8px;">
        <button class="btn sm" :class="{ danger: recording }" type="button" @click="toggleVoice">
          {{ recording ? '⏹ 停止并转写' : '🎤 语音转写' }}
        </button>
        <button class="btn primary sm" type="button" :disabled="submittingNote || !selectedUnitId || !noteText.trim()" @click="submitNote">
          {{ submittingNote ? '提交中…' : '提交速记' }}
        </button>
      </div>
    </section>

    <!-- 7. 现场轻量事实速填（折叠卡） -->
    <section class="card stack" style="gap: 10px; padding: 14px;">
      <div class="row" style="justify-content: space-between; gap: 8px;" @click="factsExpanded = !factsExpanded">
        <div style="min-width: 0; flex: 1;">
          <strong>现场信息速填</strong>
          <div class="muted nav-ellipsis" style="font-size: 12px;">{{ factsSummaryText }}</div>
        </div>
        <button class="btn ghost sm" type="button">{{ factsExpanded ? '收起 ▲' : '填写 ▼' }}</button>
      </div>

      <template v-if="factsExpanded">
        <div class="mobile-kv-grid">
          <label class="field">
            <span>实到人数</span>
            <input v-model="factsForm.actual_count" type="number" inputmode="numeric" placeholder="0" />
          </label>
          <label class="field">
            <span>志愿者数</span>
            <input v-model="factsForm.volunteer_count" type="number" inputmode="numeric" placeholder="0" />
          </label>
          <label class="field">
            <span>举办日期</span>
            <input v-model="factsForm.occurred_date" type="date" />
          </label>
          <label class="field">
            <span>满意度份数</span>
            <input v-model="factsForm.questionnaire_count" type="number" inputmode="numeric" placeholder="0" />
          </label>
        </div>
        <label class="field">
          <span>活动地点</span>
          <input v-model="factsForm.location" placeholder="如：社区活动室" />
        </label>
        <button
          v-if="canWrite"
          class="btn primary sm block"
          type="button"
          :disabled="savingFacts || !selectedUnitId"
          @click="saveFacts"
        >
          {{ savingFacts ? '保存中…' : '保存现场信息' }}
        </button>
      </template>
    </section>

    <!-- 8. 本活动已采素材回看 -->
    <section v-if="workspace && (photoAssets.length || signedOrInvoiceAssets.length || recentNotes.length)" class="card stack" style="gap: 12px; padding: 14px;">
      <div class="row" style="justify-content: space-between;">
        <strong>本活动已采素材</strong>
        <span class="muted" style="font-size: 12px;">照片 {{ photoAssets.length }} · 速记 {{ recentNotes.length }}</span>
      </div>

      <div v-if="signedOrInvoiceAssets.length" class="stack" style="gap: 6px;">
        <div class="muted" style="font-size: 12px; font-weight: 600;">已识别票据与签字件</div>
        <div
          v-for="a in signedOrInvoiceAssets"
          :key="a.id"
          class="row"
          style="justify-content: space-between; gap: 8px; padding: 6px 8px; border-radius: 8px; background: var(--surface-2);"
        >
          <div class="row" style="gap: 6px; min-width: 0; flex: 1;">
            <span class="badge brand">{{ a.invoice_no ? '发票' : '签字件' }}</span>
            <span class="nav-ellipsis" style="font-size: 12px;">{{ a.orig_filename }}</span>
          </div>
          <button v-if="canWrite" class="btn ghost sm" type="button" style="color: var(--err); padding: 0 4px;" @click="removeAsset(a)">删</button>
        </div>
      </div>

      <div v-if="photoAssets.length" class="mobile-photo-grid">
        <div v-for="ph in photoAssets" :key="ph.id" class="mobile-photo-card">
          <img
            class="mobile-photo-thumb"
            :src="previewUrls[ph.id] || ''"
            :alt="ph.orig_filename"
            style="cursor: zoom-in;"
            @click="openPhotoPreview(ph)"
          />
          <button
            v-if="canWrite"
            class="mobile-photo-del"
            type="button"
            title="移除"
            @click="removeAsset(ph)"
          >
            ×
          </button>
          <div class="mobile-photo-body">
            <div class="row" style="justify-content: space-between; gap: 4px;">
              <span class="badge" :class="ph.extracted_meta?.collection_key === 'photos_material' ? 'warn' : 'muted'" style="font-size: 10.5px;">
                {{ assetKindBadge(ph) }}
              </span>
              <span class="muted nav-ellipsis" style="font-size: 10.5px; max-width: 78px;">{{ ph.orig_filename }}</span>
            </div>
            <div v-if="expenseTags.length" class="row" style="gap: 3px; flex-wrap: wrap;">
              <button
                v-for="tag in expenseTags"
                :key="tag"
                type="button"
                class="pill-toggle"
                :class="{ active: (ph.extracted_meta?.matched_items || []).includes(tag) }"
                @click="toggleTag(ph, tag)"
              >
                {{ tag }}
              </button>
            </div>
          </div>
        </div>
      </div>

      <div v-if="recentNotes.length" class="stack" style="gap: 6px;">
        <div class="muted" style="font-size: 12px; font-weight: 600;">最近现场速记</div>
        <div
          v-for="n in recentNotes"
          :key="n.id"
          style="padding: 8px 10px; border-left: 3px solid var(--brand); background: var(--surface-2); border-radius: 6px;"
        >
          <div style="font-size: 13px; white-space: pre-wrap;">{{ n.content }}</div>
          <div class="muted" style="font-size: 11px; margin-top: 2px;">{{ fmtShortTime(n.created_at) }}</div>
        </div>
      </div>
    </section>

    <!-- 全屏照片预览 -->
    <div v-if="previewPhoto" class="mobile-photo-preview-mask" @click.self="previewPhoto = null">
      <button class="mobile-photo-preview-close" type="button" @click="previewPhoto = null">×</button>
      <img
        class="mobile-photo-preview-img"
        :src="previewUrls[previewPhoto.id] || ''"
        :alt="previewPhoto.orig_filename"
      />
      <div class="mobile-photo-preview-caption">{{ previewPhoto.orig_filename }}</div>
    </div>
  </div>
</template>

<style scoped>
.mobile-photo-preview-mask {
  position: fixed;
  inset: 0;
  z-index: 90;
  background: rgba(8, 12, 11, 0.92);
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  padding: 20px;
  gap: 12px;
}
.mobile-photo-preview-img {
  max-width: 100%;
  max-height: 82vh;
  object-fit: contain;
  border-radius: 10px;
  box-shadow: 0 12px 40px rgba(0, 0, 0, 0.5);
}
.mobile-photo-preview-caption {
  color: rgba(255, 255, 255, 0.82);
  font-size: 12px;
  max-width: 90vw;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.mobile-photo-preview-close {
  position: absolute;
  top: 14px;
  right: 16px;
  width: 36px;
  height: 36px;
  border-radius: 999px;
  border: 1px solid rgba(255, 255, 255, 0.35);
  background: rgba(255, 255, 255, 0.12);
  color: #fff;
  font-size: 20px;
  line-height: 1;
  cursor: pointer;
}
</style>
