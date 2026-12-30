<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue';
import { useRoute } from 'vue-router';
import { ApiError, apiDownloadUrl, downloadBlob } from '@/api/http';
import { fetchAuthenticatedPreviewUrl, revokeAllPreviewUrls, revokePreviewUrl } from '@/api/blobPreview';
import { UNIT_KIND_LABELS, WF_LABELS } from '@/api/constants';
import { exportUnitToLocal, hasSwHost, openDeliverableInWps } from '@/api/swHost';
import { aiToneApi, type AiToneDocType } from '@/api/aiTone';
import { v7Api, miscApi, type AssetItem, type AuditFinding, type CaseStage, type DeliverableItem, type UnitExpense, type UnitWorkspace } from '@/api/v7';
import { canReview, canWrite, session, toast, type WorkbenchStep } from '@/stores/session';
import { finishGenTask, isTaskRunning, startGenTask } from '@/stores/tasks';
import AuditLightsBar from '@/components/workbench/AuditLightsBar.vue';
import BaseModal from '@/components/BaseModal.vue';
import UnitInboxPanel from '@/components/workbench/UnitInboxPanel.vue';
import UnitFactsCard, { type FactsFormState } from '@/components/workbench/UnitFactsCard.vue';
import UnitDeliverablesPanel from '@/components/workbench/UnitDeliverablesPanel.vue';

const route = useRoute();
const ws = ref<UnitWorkspace | null>(null);
const loading = ref(true);
const busy = ref('');
const editingTitle = ref(false);
const titleDraft = ref('');
const previewAsset = ref<AssetItem | null>(null);
const previewUrls = ref<Record<string, string>>({});
const previewErrors = ref<Record<string, string>>({});
const factsCardRef = ref<InstanceType<typeof UnitFactsCard> | null>(null);
const step = ref<WorkbenchStep>('pre');
const stepInitializedFor = ref('');
const showExportMenu = ref(false);
const activeHighlight = ref('');
let highlightTimer: number | null = null;

const imageGenEnabled = ref(false);
const showAiImage = ref(false);
const aiImageBusy = ref(false);
const aiImageResult = ref<{ asset: AssetItem; previewUrl: string; model: string; size: string } | null>(null);
let aiImageSeq = 0;
let previewReqSeq = 0;
const aiImageForm = ref({
  scene: 'poster' as 'poster' | 'cover' | 'illustration',
  style: 'warm_community' as 'warm_community' | 'modern_poster' | 'paper_cut' | 'watercolor',
  size: '1024x1024' as '1024x1024' | '1024x1536' | '1536x1024',
  prompt: '',
});

function clearAiImageState() {
  aiImageSeq += 1;
  if (aiImageResult.value?.asset?.id) {
    revokePreviewUrl(aiImageResult.value.asset.id);
  }
  aiImageResult.value = null;
  showAiImage.value = false;
  aiImageBusy.value = false;
}

async function loadFeaturesFlag() {
  try {
    const f = await v7Api.getFeatures();
    imageGenEnabled.value = Boolean(f.image_gen_enabled);
  } catch {
    imageGenEnabled.value = false;
  }
}

async function generateAiImage() {
  if (!ws.value || aiImageBusy.value) return;
  const targetUnitId = ws.value.unit.id;
  const seq = ++aiImageSeq;
  aiImageBusy.value = true;
  try {
    const res = await v7Api.generateUnitImage(targetUnitId, {
      scene: aiImageForm.value.scene,
      style: aiImageForm.value.style,
      size: aiImageForm.value.size,
      prompt: aiImageForm.value.prompt.trim(),
    });
    if (seq !== aiImageSeq || unitId.value !== targetUnitId) return;
    let pUrl = '';
    try {
      pUrl = await fetchAuthenticatedPreviewUrl(res.asset.id);
    } catch {
      pUrl = '';
    }
    if (seq !== aiImageSeq || unitId.value !== targetUnitId) {
      revokePreviewUrl(res.asset.id);
      return;
    }
    if (aiImageResult.value?.asset?.id && aiImageResult.value.asset.id !== res.asset.id) {
      revokePreviewUrl(aiImageResult.value.asset.id);
    }
    aiImageResult.value = { asset: res.asset, previewUrl: pUrl, model: res.model, size: res.size };
    toast(`AI 配图已生成并归入「其他佐证」（${res.model}）`, 'ok');
    await load();
  } catch (err) {
    if (seq === aiImageSeq) toast(err instanceof Error ? err.message : '生成 AI 配图失败', 'err');
  } finally {
    if (seq === aiImageSeq) aiImageBusy.value = false;
  }
}

// 连续小组：新增节次与考勤矩阵
const showNewSession = ref(false);
const newSessionTitle = ref('');
const newSessionDate = ref('');
const addingSession = ref(false);
const exportingMatrix = ref(false);

function openNewSessionModal() {
  newSessionTitle.value = '';
  newSessionDate.value = '';
  showNewSession.value = true;
}

async function addGroupSession() {
  if (!ws.value || addingSession.value) return;
  addingSession.value = true;
  try {
    const body: { title?: string; occurred_date?: string } = {};
    if (newSessionTitle.value.trim()) body.title = newSessionTitle.value.trim();
    if (newSessionDate.value) body.occurred_date = newSessionDate.value;
    await v7Api.createUnitSession(ws.value.unit.id, body);
    toast('已新增小组节次，并同步固定组员名单', 'ok');
    showNewSession.value = false;
    await load();
  } catch (err) {
    toast(err instanceof Error ? err.message : '新增节次失败', 'err');
  } finally {
    addingSession.value = false;
  }
}

async function exportAttendanceMatrix() {
  if (!ws.value || exportingMatrix.value) return;
  exportingMatrix.value = true;
  try {
    const res = await v7Api.downloadAttendanceMatrix(ws.value.unit.id);
    const fallback = `${ws.value.unit.title || '连续小组'}-考勤矩阵.xlsx`;
    downloadBlob(res.blob, res.filename || fallback);
    toast('小组考勤矩阵已开始下载', 'ok');
  } catch (err) {
    toast(err instanceof Error ? err.message : '导出考勤矩阵失败', 'err');
  } finally {
    exportingMatrix.value = false;
  }
}

// 个案：6 阶段状态机
const CASE_STAGES: Array<{ value: CaseStage; label: string }> = [
  { value: 'intake', label: '接案' },
  { value: 'assessment', label: '预估' },
  { value: 'plan', label: '计划' },
  { value: 'intervention', label: '介入' },
  { value: 'evaluation', label: '评估' },
  { value: 'closed', label: '结案' },
];
const caseStageBusy = ref(false);
const currentCaseStageIndex = computed(() => {
  const cur = ws.value?.unit.case_stage || '';
  return CASE_STAGES.findIndex((s) => s.value === cur);
});

async function changeCaseStage(stage: CaseStage) {
  if (!ws.value || caseStageBusy.value) return;
  if ((ws.value.unit.case_stage || '') === stage) return;
  caseStageBusy.value = true;
  try {
    await v7Api.setCaseStage(ws.value.unit.id, stage);
    const label = CASE_STAGES.find((s) => s.value === stage)?.label || stage;
    toast(`个案阶段已切换为「${label}」`, 'ok');
    await load();
  } catch (err) {
    toast(err instanceof Error ? err.message : '切换个案阶段失败', 'err');
  } finally {
    caseStageBusy.value = false;
  }
}

const inboxHint = computed(() => {
  if (step.value === 'post') return '拖入现场照片、签到照，或记两句实到人数和居民反馈';
  if (step.value === 'finance') return '拖入电子发票 PDF 或报销单，自动识别金额与品名';
  return '拖入照片、发票、签字照或录音，会自动帮你整理归类';
});

function setSpotlight(key: string) {
  activeHighlight.value = key;
  if (highlightTimer != null) window.clearTimeout(highlightTimer);
  if (key) {
    highlightTimer = window.setTimeout(() => {
      activeHighlight.value = '';
    }, 3200);
  }
}

function autoSelectStep(data: UnitWorkspace) {
  if (data.unit.unit_kind === 'case') {
    step.value = 'all';
    return;
  }
  const map: Record<string, DeliverableItem> = {};
  for (const d of data.deliverables || []) map[d.deliverable_key] = d;
  if (!map.plan?.current_asset_id && !map.notice?.current_asset_id) step.value = 'pre';
  else if (!map.brief?.current_asset_id) step.value = 'post';
  else step.value = 'finance';
}

function onExportMenuOutside(ev: MouseEvent) {
  const t = ev.target as HTMLElement | null;
  if (!t?.closest('.more-menu-wrap')) showExportMenu.value = false;
}

const factsForm = ref<FactsFormState>({
  occurred_date: '', time_range: '', location: '', target_audience: '',
  expected_count: '', actual_count: '', volunteer_count: '',
  questionnaire_count: '', satisfaction_score: '', planned_budget: '', settled_amount: '',
});
const expensesDraft = ref<UnitExpense[]>([]);
const rejectComment = ref('');
const showReject = ref(false);
const newComment = ref('');
const postingComment = ref(false);

const participantsExpanded = ref(true);
const peopleQuery = ref('');
const peopleOptions = ref<Array<Record<string, unknown>>>([]);
const peopleLoading = ref(false);
const participantBusy = ref('');
const participantNames = ref<Record<number, string>>({});

async function loadPeopleOptions(keyword = '') {
  peopleLoading.value = true;
  try {
    const res = await miscApi.peopleList(keyword.trim(), '');
    const list = res.items || [];
    peopleOptions.value = list;
    const nextNames = { ...participantNames.value };
    for (const p of list) {
      const id = Number(p.id);
      if (Number.isFinite(id) && p.name) nextNames[id] = String(p.name);
    }
    participantNames.value = nextNames;
  } catch {
    /* 通讯录加载失败不影响工作台 */
  } finally {
    peopleLoading.value = false;
  }
}

function participantName(pid: number): string {
  return participantNames.value[pid] || `居民 #${pid}`;
}

function isParticipantAdded(pid: number): boolean {
  return (ws.value?.participants || []).some((p) => Number(p.person_id) === pid);
}

async function addParticipant(p: Record<string, unknown>) {
  if (!ws.value) return;
  const pid = Number(p.id);
  if (!Number.isFinite(pid)) return;
  if (isParticipantAdded(pid)) {
    toast('该人员已在名单中', 'info');
    return;
  }
  participantBusy.value = `add:${pid}`;
  try {
    await v7Api.putParticipants(ws.value.unit.id, [{ person_id: pid, role: 'participant', attended: true }]);
    participantNames.value = { ...participantNames.value, [pid]: String(p.name || '') };
    toast(`已添加 ${String(p.name || '人员')} 到参与名单`, 'ok');
    await load();
  } catch (err) {
    toast(err instanceof Error ? err.message : '添加参与人员失败', 'err');
  } finally {
    participantBusy.value = '';
  }
}

async function removeParticipant(pid: number) {
  if (!ws.value) return;
  participantBusy.value = `del:${pid}`;
  try {
    await v7Api.removeParticipant(ws.value.unit.id, pid);
    toast('已从参与名单移除', 'ok');
    await load();
  } catch (err) {
    toast(err instanceof Error ? err.message : '移除参与人员失败', 'err');
  } finally {
    participantBusy.value = '';
  }
}

const unitId = computed(() => String(route.params.unitId || ''));
const photos = computed(() => (ws.value?.assets || []).filter((a) => a.media_kind === 'photo'));
const dlvByKey = computed(() => {
  const m: Record<string, DeliverableItem> = {};
  for (const d of ws.value?.deliverables || []) m[d.deliverable_key] = d;
  return m;
});
const assetById = computed(() => {
  const m: Record<string, AssetItem> = {};
  for (const a of ws.value?.assets || []) m[a.id] = a;
  return m;
});
const unitSpecs = computed(() =>
  (ws.value?.profile?.deliverables || []).filter((s) => s.kind !== 'asset_collection'),
);

const FACTS_FORM_KEYS: Array<keyof FactsFormState> = [
  'occurred_date', 'time_range', 'location', 'target_audience',
  'expected_count', 'actual_count', 'volunteer_count', 'questionnaire_count',
  'satisfaction_score', 'planned_budget', 'settled_amount',
];

function normField(v: unknown): string {
  return v === null || v === undefined ? '' : String(v);
}

const factsDirty = computed(() => {
  if (!ws.value) return false;
  const saved = ws.value.facts as unknown as Record<string, unknown>;
  const form = factsForm.value as unknown as Record<string, unknown>;
  for (const k of FACTS_FORM_KEYS) {
    if (normField(saved[k]) !== normField(form[k])) return true;
  }
  return false;
});

function expenseSig(e: UnitExpense): string {
  return JSON.stringify([
    e.id || '',
    e.budget_category || '',
    e.item_name || '',
    e.spec || '',
    Number(e.quantity || 0),
    Number(e.unit_price || 0),
    Number(e.amount || 0),
    e.merchant || '',
    e.invoice_no || '',
    e.invoice_date || '',
    Boolean(e.is_consumable),
  ]);
}

const expensesDirty = computed(() => {
  if (!ws.value) return false;
  const saved = (ws.value.expenses || []).filter((e) => (e.item_name || '').trim()).map(expenseSig);
  const cur = expensesDraft.value.filter((e) => (e.item_name || '').trim()).map(expenseSig);
  return JSON.stringify(saved) !== JSON.stringify(cur);
});

const hasUnsavedChanges = computed(() => factsDirty.value || expensesDirty.value);

async function ensurePreviewUrl(aid: string) {
  if (!aid || previewUrls.value[aid]) return;
  const reqSeq = previewReqSeq;
  if (previewErrors.value[aid]) {
    const next = { ...previewErrors.value };
    delete next[aid];
    previewErrors.value = next;
  }
  try {
    const url = await fetchAuthenticatedPreviewUrl(aid);
    if (!url) return;
    if (reqSeq !== previewReqSeq) {
      revokePreviewUrl(aid);
      return;
    }
    previewUrls.value = { ...previewUrls.value, [aid]: url };
  } catch (err) {
    if (reqSeq !== previewReqSeq) return;
    previewErrors.value = {
      ...previewErrors.value,
      [aid]: err instanceof Error ? err.message : '预览加载失败',
    };
  }
}

async function downloadPreviewAsset(asset: AssetItem) {
  try {
    await apiDownloadUrl(`/v7/assets/${encodeURIComponent(asset.id)}/download`, asset.orig_filename || 'file');
  } catch (err) {
    toast(err instanceof Error ? err.message : '下载失败', 'err');
  }
}

function syncFormsFromWs(data: UnitWorkspace) {
  titleDraft.value = data.unit.title;
  const f = data.facts;
  factsForm.value = {
    occurred_date: f.occurred_date || '', time_range: f.time_range || '',
    location: f.location || '', target_audience: f.target_audience || '',
    expected_count: f.expected_count ?? '', actual_count: f.actual_count ?? '',
    volunteer_count: f.volunteer_count ?? '', questionnaire_count: f.questionnaire_count ?? '',
    satisfaction_score: f.satisfaction_score ?? '', planned_budget: f.planned_budget ?? '',
    settled_amount: f.settled_amount ?? '',
  };
  expensesDraft.value = (data.expenses || []).map((e) => ({ ...e }));
  factsCardRef.value?.setCollapsed(data.unit.workflow_stage === 'approved');
}

let loadSeq = 0;

function revokeCurrentPreviewUrls() {
  previewReqSeq += 1;
  const ids = new Set<string>([
    ...Object.keys(previewUrls.value),
    ...(ws.value?.assets || []).map((a) => a.id),
  ]);
  for (const id of ids) revokePreviewUrl(id);
  previewUrls.value = {};
  previewErrors.value = {};
}

async function load() {
  const seq = ++loadSeq;
  if (!unitId.value) return;
  loading.value = true;
  try {
    const data = await v7Api.getUnit(unitId.value);
    if (seq !== loadSeq) return;
    ws.value = data;
    session.activeUnitId = data.unit.id;
    syncFormsFromWs(data);
    for (const a of data.assets || []) {
      if (a.media_kind === 'photo') ensurePreviewUrl(a.id);
    }
  } catch (err) {
    if (seq !== loadSeq) return;
    toast(err instanceof Error ? err.message : '加载工作台失败', 'err');
  } finally {
    if (seq === loadSeq) loading.value = false;
  }
}

async function saveTitle() {
  if (!ws.value || !titleDraft.value.trim()) { editingTitle.value = false; return; }
  try {
    await v7Api.updateUnit(ws.value.unit.id, { title: titleDraft.value.trim() });
    editingTitle.value = false;
    toast('标题已更新（编号与关联不断链）', 'ok');
    await load();
  } catch (err) {
    toast(err instanceof Error ? err.message : '改名失败', 'err');
  }
}

async function saveFacts(opts: { silent?: boolean } = {}): Promise<boolean> {
  if (!ws.value) return false;
  busy.value = 'facts';
  try {
    const toNum = (v: string | number) => (v === '' || v == null ? null : Number(v));
    await v7Api.patchFacts(ws.value.unit.id, {
      occurred_date: factsForm.value.occurred_date, time_range: factsForm.value.time_range,
      location: factsForm.value.location, target_audience: factsForm.value.target_audience,
      expected_count: toNum(factsForm.value.expected_count), actual_count: toNum(factsForm.value.actual_count),
      volunteer_count: toNum(factsForm.value.volunteer_count), questionnaire_count: toNum(factsForm.value.questionnaire_count),
      satisfaction_score: toNum(factsForm.value.satisfaction_score), planned_budget: toNum(factsForm.value.planned_budget),
      settled_amount: toNum(factsForm.value.settled_amount),
      expenses: expensesDraft.value.filter((e) => e.item_name.trim()),
    });
    if (!opts.silent) toast('事实卡与支出明细已保存', 'ok');
    await load();
    return true;
  } catch (err) {
    toast(err instanceof Error ? err.message : '保存失败', 'err');
    return false;
  } finally {
    busy.value = '';
  }
}

function addExpenseRow() {
  expensesDraft.value.push({ budget_category: '活动物资费', item_name: '', spec: '', quantity: 1, unit_price: 0, amount: 0, is_consumable: false });
}

async function submitNote(text: string) {
  if (!ws.value) return;
  try {
    await v7Api.uploadInbox(ws.value.unit.id, [], text, false);
    toast('已投喂至收件箱，请确认采纳', 'ok');
    await load();
  } catch (err) {
    toast(err instanceof Error ? err.message : '录入失败', 'err');
  }
}

async function handleFiles(files: File[]) {
  if (!ws.value || !files.length) return;
  busy.value = 'inbox';
  try {
    const res = await v7Api.uploadInbox(ws.value.unit.id, files, '', false);
    toast(`已分拣 ${res.items.length} 项到收件箱`, 'ok');
    await load();
  } catch (err) {
    toast(err instanceof Error ? err.message : '上传分拣失败', 'err');
  } finally {
    busy.value = '';
  }
}

async function resolveInbox(inboxId: string, decision: 'apply' | 'dismiss') {
  try {
    await v7Api.resolveInbox(inboxId, decision);
    toast(decision === 'apply' ? '已采纳入账' : '已忽略', 'ok');
    await load();
  } catch (err) {
    toast(err instanceof Error ? err.message : '操作失败', 'err');
  }
}

async function batchResolveAllInbox() {
  if (!ws.value) return;
  busy.value = 'inbox-batch';
  try {
    const res = await v7Api.batchResolveInbox(ws.value.unit.id, 'apply');
    toast(`已一键确认填入 ${res.resolved_count} 项`, 'ok');
    await load();
  } catch (err) {
    toast(err instanceof Error ? err.message : '一键确认失败', 'err');
  } finally {
    busy.value = '';
  }
}

async function uploadDeliverable(key: string, file: File, slot: 'primary' | 'signed') {
  if (!ws.value) return;
  busy.value = `upload:${key}`;
  try {
    await v7Api.uploadUnitDeliverable(ws.value.unit.id, key, file, slot);
    toast(slot === 'signed' ? '签字件已上传' : '原件已上传', 'ok');
    await load();
  } catch (err) {
    toast(err instanceof Error ? err.message : '上传交付物失败', 'err');
  } finally {
    busy.value = '';
  }
}

async function setDeliverableStatus(key: string, status: 'active' | 'na') {
  if (!ws.value) return;
  busy.value = `status:${key}`;
  try {
    await v7Api.setUnitDeliverableStatus(ws.value.unit.id, key, status);
    toast(status === 'na' ? '已标为不适用' : '已恢复适用', 'ok');
    await load();
  } catch (err) {
    toast(err instanceof Error ? err.message : '更新交付物状态失败', 'err');
  } finally {
    busy.value = '';
  }
}

const AI_TONE_DOC_TYPE_BY_KEY: Record<string, AiToneDocType> = {
  plan: 'plan',
  brief: 'brief',
  summary: 'summary',
  supervision: 'supervision',
  notice: 'notice',
};

async function aiToneRewrite(key: string) {
  if (!ws.value) return;
  busy.value = `ai:${key}`;
  try {
    const docType = AI_TONE_DOC_TYPE_BY_KEY[key] || 'brief';
    const res = await aiToneApi.rewriteDocx(ws.value.unit.id, key, docType);
    toast(
      res.guardrail_reverted
        ? '已完成去 AI 味润色（部分语句因事实约束已回退）'
        : '已完成去 AI 味润色并生成新版本',
      'ok',
    );
    await load();
  } catch (err) {
    toast(err instanceof Error ? err.message : '去 AI 味润色失败', 'err');
  } finally {
    busy.value = '';
  }
}

async function addReviewComment() {
  if (!ws.value || postingComment.value) return;
  const content = newComment.value.trim();
  if (!content) {
    toast('请输入审阅留言内容', 'warn');
    return;
  }
  postingComment.value = true;
  try {
    const res = await v7Api.addReviewComment(ws.value.unit.id, content);
    ws.value.review_comments = res.review_comments || [];
    newComment.value = '';
    toast('审阅留言已提交', 'ok');
  } catch (err) {
    toast(err instanceof Error ? err.message : '提交留言失败', 'err');
  } finally {
    postingComment.value = false;
  }
}

const REVIEW_ACTION_LABELS: Record<string, string> = {
  submit: '提交审阅',
  approve: '审阅通过',
  reject: '驳回修改',
  reopen: '退回修改',
  comment: '留言',
};

function jumpToLight(light: AuditFinding) {
  const code = String(light.rule_code || '');
  let nextStep: WorkbenchStep = 'post';
  let key = 'facts';
  if (code.startsWith('FINANCE_THREE_TABLE_MISMATCH')) {
    nextStep = 'finance';
    key = 'settlement';
  } else if (code.startsWith('DUPLICATE_INVOICE_NO')) {
    nextStep = 'finance';
    key = 'facts';
  } else if (code.startsWith('DUPLICATE_PHOTO_CROSS_UNIT') || code.startsWith('SIMILAR_PHOTO_CROSS_UNIT')) {
    nextStep = 'post';
    key = 'photos';
  } else if (code.startsWith('EXPENSE_MISSING_IN_BRIEF')) {
    nextStep = 'post';
    key = 'brief';
  } else if (code.startsWith('HEADCOUNT_MISMATCH')) {
    nextStep = 'post';
    key = 'facts';
  } else if (code.startsWith('DATE_SEQUENCE_WARN')) {
    nextStep = 'finance';
    key = 'facts';
  } else if (code.startsWith('DATE_OUT_OF_CONTRACT')) {
    nextStep = 'pre';
    key = 'facts';
  } else if (code.startsWith('DELIVERABLE_OUT_OF_SYNC:')) {
    const dkey = code.split(':')[1] || 'brief';
    key = dkey;
    if (['plan', 'notice', 'signin', 'satisfaction_raw'].includes(dkey)) nextStep = 'pre';
    else if (['brief', 'supervision', 'summary'].includes(dkey)) nextStep = 'post';
    else nextStep = 'finance';
  }
  if (ws.value?.unit.unit_kind === 'case') nextStep = 'all';
  step.value = nextStep;
  setSpotlight(key);
  nextTick(() => {
    const el = document.querySelector(`[data-jump-key="${key}"]`) || document.querySelector(`[data-guide-key="${key}"]`);
    if (el) el.scrollIntoView({ behavior: 'smooth', block: 'center' });
  });
}

const hasPostContentOrPhotos = computed(() => {
  if (!ws.value) return false;
  const f = ws.value.facts;
  const hasContent = Boolean(
    f.actual_count
    || f.questionnaire_count
    || f.satisfaction_score
    || (f.highlights || []).some((x) => String(x || '').trim())
    || (ws.value.notes || []).length > 0,
  );
  const hasPhotos = (ws.value.assets || []).some(
    (a) => a.media_kind === 'photo' && (a.extracted_meta?.collection_key || 'photos_activity') !== 'photos_material',
  );
  return hasContent || hasPhotos;
});

async function runPack(packKind: string, style = '务实', keys?: string[]) {
  if (!ws.value) return;
  const taskKey = keys?.length === 1 ? `doc:${ws.value.unit.id}:${keys[0]}` : `pack:${ws.value.unit.id}:${packKind}`;
  if (busy.value || isTaskRunning(taskKey)) {
    toast('当前正在生成中，请等待完成后再试', 'warn');
    return;
  }
  if (hasUnsavedChanges.value && canWrite.value) {
    toast('检测到未保存改动，正在先自动保存…', 'info');
    const savedOk = await saveFacts({ silent: true });
    if (!savedOk || !ws.value) return;
  }
  if (packKind === 'post_pack' && (!keys || keys.some((k) => k === 'brief' || k === 'summary')) && !hasPostContentOrPhotos.value) {
    toast('活动后缺少有效内容和活动照片，请先录入实到人数/随手记或上传照片后再生成简报和总结', 'warn');
    return;
  }
  const label = keys?.length === 1 ? `${ws.value.unit.title} · ${keys[0]}` : `${ws.value.unit.title} · ${packKind}`;
  const tid = startGenTask(`文档：${label}`, taskKey);
  busy.value = keys?.length === 1 ? keys[0] : packKind;
  try {
    const res = await v7Api.runPack(ws.value.unit.id, packKind, {
      de_ai: true,
      style,
      ...(keys?.length ? { keys } : {}),
    });
    const skipped = (res.result.skipped_wps_edited as string[]) || [];
    const doneMsg = skipped.length ? `已生成，跳过保护定稿：${skipped.join('、')}` : (keys?.length === 1 ? '已单独重新生成，可在材料清单打开' : '材料已同源生成完成');
    finishGenTask(tid, { status: 'done', message: doneMsg });
    toast(doneMsg, skipped.length ? 'warn' : 'ok');
    await load();
  } catch (err) {
    const msg = err instanceof Error ? err.message : '生成失败';
    finishGenTask(tid, { status: 'error', message: msg });
    toast(msg, 'err');
  } finally {
    busy.value = '';
  }
}

async function generateCatalog(force = false) {
  if (!ws.value) return;
  if (hasUnsavedChanges.value && canWrite.value) {
    toast('检测到未保存改动，正在先自动保存…', 'info');
    const savedOk = await saveFacts({ silent: true });
    if (!savedOk || !ws.value) return;
  }
  busy.value = 'catalog';
  try {
    await v7Api.generateUnitCatalog(ws.value.unit.id, { force, save_as_deliverable: true });
    toast('活动目录.docx 已生成（15 项归档清单）', 'ok');
    await load();
  } catch (err) {
    if (err instanceof ApiError && err.status === 409 && err.code === 'WPS_LOCK_CONFLICT') {
      const ok = window.confirm('当前活动目录为 WPS 人工精修稿，确认覆盖并重新生成 15 项归档清单吗？（原稿会保留在历史版本中）');
      if (ok) {
        busy.value = '';
        await generateCatalog(true);
        return;
      }
    } else {
      toast(err instanceof Error ? err.message : '生成活动目录失败', 'err');
    }
  } finally {
    busy.value = '';
  }
}

async function downloadCatalog() {
  if (!ws.value) return;
  try {
    await apiDownloadUrl(`/v7/units/${encodeURIComponent(ws.value.unit.id)}/catalog`, '活动目录.docx');
    toast('活动目录.docx 已开始下载', 'ok');
  } catch (err) {
    toast(err instanceof Error ? err.message : '下载活动目录失败', 'err');
  }
}

async function runSingle(packKind: string, docKey: string, style = '务实') {
  if (docKey === 'catalog' || packKind === 'catalog') {
    await generateCatalog(false);
    return;
  }
  await runPack(packKind, style, [docKey]);
}

async function uploadOverride(docKey: string, file: File) {
  if (!ws.value) return;
  busy.value = docKey;
  try {
    await v7Api.uploadDeliverableOverride(ws.value.unit.id, docKey, file);
    toast('已上传覆盖并标记为手动定稿', 'ok');
    await load();
  } catch (err) {
    toast(err instanceof Error ? err.message : '上传覆盖失败', 'err');
  } finally {
    busy.value = '';
  }
}

async function togglePhotoTag(asset: AssetItem, tag: string) {
  const cur = new Set(asset.extracted_meta?.matched_items || []);
  if (cur.has(tag)) cur.delete(tag); else cur.add(tag);
  try { await v7Api.updateAssetTags(asset.id, Array.from(cur)); await load(); }
  catch (err) { toast(err instanceof Error ? err.message : '更新标签失败', 'err'); }
}

async function deleteAsset(aid: string) {
  if (!ws.value) return;
  try {
    await v7Api.deleteUnitAsset(ws.value.unit.id, aid);
    revokePreviewUrl(aid);
    if (previewUrls.value[aid]) {
      const next = { ...previewUrls.value };
      delete next[aid];
      previewUrls.value = next;
    }
    if (aiImageResult.value?.asset?.id === aid) aiImageResult.value = null;
    if (previewAsset.value?.id === aid) previewAsset.value = null;
    toast('已移除该文件，核对提醒已更新', 'ok');
    await load();
  } catch (err) { toast(err instanceof Error ? err.message : '移除资产失败', 'err'); }
}

async function dismissAmber(ruleCode: string, fp = '') {
  if (!ws.value) return;
  try { await v7Api.dismissAudit(ws.value.unit.id, ruleCode, fp, '已核实无误'); toast('已忽略该黄灯提醒', 'ok'); await load(); }
  catch (err) { toast(err instanceof Error ? err.message : '忽略失败', 'err'); }
}

async function doWorkflow(action: 'submit' | 'approve' | 'reject' | 'reopen', comment = '') {
  if (!ws.value) return;
  if (action === 'submit' && (ws.value.audit?.red_lights || []).length > 0) {
    toast('提交前还有几处需要核对的小项，处理完就可以啦', 'warn');
    return;
  }
  try {
    await v7Api.workflow(ws.value.unit.id, action, comment);
    showReject.value = false; rejectComment.value = '';
    toast('状态已更新', 'ok');
    await load();
  } catch (err) {
    toast(err instanceof Error ? err.message : '流转失败', 'err');
  }
}

async function openWps(key: string) {
  if (!ws.value) return;
  const aid = dlvByKey.value[key]?.current_asset_id;
  if (!aid) { toast('该材料尚未生成，请先点击上方一键生成按钮', 'warn'); return; }
  const asset = assetById.value[aid];
  const seqPrefix = ws.value.unit.seq_no ? String(ws.value.unit.seq_no).padStart(2, '0') + '-' : '';
  const activitySubdir = `${seqPrefix}${ws.value.unit.title || ws.value.unit.id}`.replace(/[\\/:*?"<>|]/g, '_');
  try {
    await openDeliverableInWps({ unitId: ws.value.unit.id, projectId: ws.value.project.id, deliverableKey: key, assetId: aid, filename: asset?.orig_filename || `${key}.docx`, expectedSha256: asset?.sha256, activitySubdir });
    toast('已拉起本地 WPS（保存后自动回传并上精修锁）', 'ok');
  } catch (err) { toast(err instanceof Error ? err.message : '当前为浏览器模式，可点预览或下载', 'warn'); }
}

async function rollback(key: string) {
  if (!ws.value) return;
  try {
    await v7Api.rollbackDeliverable(ws.value.unit.id, key);
    toast('已回滚至上一版本', 'ok');
    await load();
  } catch (err) {
    if (err instanceof ApiError && err.status === 409 && err.code === 'WPS_LOCK_ROLLBACK') {
      const ok = window.confirm('当前版本为 WPS 人工精修稿，强制回滚将切换回上一版本（原精修稿保留在历史中）。确定继续回滚吗？');
      if (!ok) return;
      try {
        await v7Api.rollbackDeliverable(ws.value.unit.id, key, {
          force: true,
          reason: '用户在工作台确认回滚 WPS 精修稿',
        });
        toast('已强制回滚至上一版本（原精修稿已留存历史）', 'ok');
        await load();
      } catch (err2) {
        toast(err2 instanceof Error ? err2.message : '回滚失败', 'err');
      }
      return;
    }
    toast(err instanceof Error ? err.message : '回滚失败', 'err');
  }
}

async function exportZip() {
  if (!ws.value) return;
  try { await apiDownloadUrl(`/v7/units/${encodeURIComponent(ws.value.unit.id)}/export-zip`, `${ws.value.unit.title}.zip`); toast('活动包已开始下载', 'ok'); }
  catch (err) { toast(err instanceof Error ? err.message : '导出失败', 'err'); }
}

async function exportLocal() {
  if (!ws.value) return;
  try { await exportUnitToLocal(ws.value.unit.id, 'desktop'); toast('已导出标准目录到本地桌面', 'ok'); }
  catch (err) { toast(err instanceof Error ? err.message : '导出失败', 'warn'); }
}

function onHostAutoSynced() { toast('WPS 文档已自动同步回工作台，正在刷新版本…', 'ok'); load(); }
function onHostDeliverableConflict(ev: Event) {
  const detail = (ev as CustomEvent<{ filename?: string; message?: string }>).detail;
  toast(`《${detail?.filename || '文档'}》存在远端冲突：${detail?.message || '已暂停自动回传'}`, 'err');
}

watch(previewAsset, (a) => { if (a?.id) ensurePreviewUrl(a.id); });
watch(unitId, () => {
  clearAiImageState();
  revokeCurrentPreviewUrls();
  previewAsset.value = null;
  load();
});
watch(() => session.unitRefreshTick, () => { if (session.unitRefreshTarget === unitId.value) load(); });
watch(
  () => session.navGuide.tick,
  () => {
    if (session.navGuide.step) step.value = session.navGuide.step;
    if (session.navGuide.highlightKey) setSpotlight(session.navGuide.highlightKey);
    session.navGuide.step = undefined;
    session.navGuide.highlightKey = '';
  },
);
watch(ws, (data) => {
  if (data && stepInitializedFor.value !== data.unit.id) {
    stepInitializedFor.value = data.unit.id;
    if (session.navGuide.step) {
      step.value = session.navGuide.step;
      session.navGuide.step = undefined;
    } else {
      autoSelectStep(data);
    }
    if (session.navGuide.highlightKey) {
      setSpotlight(session.navGuide.highlightKey);
      session.navGuide.highlightKey = '';
    }
  }
});
onMounted(() => {
  load();
  loadPeopleOptions();
  loadFeaturesFlag();
  window.addEventListener('click', onExportMenuOutside);
  window.addEventListener('sw-host:file-auto-synced', onHostAutoSynced);
  window.addEventListener('sw-host:deliverable-conflict', onHostDeliverableConflict);
});
onUnmounted(() => {
  clearAiImageState();
  previewReqSeq += 1;
  if (highlightTimer != null) window.clearTimeout(highlightTimer);
  if (session.activeUnitId === unitId.value) session.activeUnitId = '';
  window.removeEventListener('click', onExportMenuOutside);
  window.removeEventListener('sw-host:file-auto-synced', onHostAutoSynced);
  window.removeEventListener('sw-host:deliverable-conflict', onHostDeliverableConflict);
  revokeAllPreviewUrls();
  previewUrls.value = {};
});
</script>

<template>
  <div v-if="loading && !ws" class="muted" style="padding: 32px; text-align: center;">正在加载活动工作台…</div>
  <div v-else-if="ws" class="stack">
    <section class="card stack" style="gap: 10px;">
      <div class="row" style="justify-content: space-between;">
        <div style="min-width: 0;">
          <div class="muted" style="margin-bottom: 4px;">
            <router-link :to="`/projects/${encodeURIComponent(ws.project.id)}`">← {{ ws.project.short_name || ws.project.name }}</router-link>
          </div>
          <div class="row" style="gap: 8px;">
            <template v-if="editingTitle">
              <input v-model="titleDraft" style="max-width: 320px;" @keyup.enter="saveTitle" />
              <button class="btn primary sm" type="button" @click="saveTitle">保存</button>
              <button class="btn sm" type="button" @click="editingTitle = false">取消</button>
            </template>
            <template v-else>
              <h2 style="margin: 0; font-size: 20px; cursor: pointer;" title="点击直接改名" @click="canWrite && (editingTitle = true)">{{ ws.unit.title }}</h2>
            </template>
            <span class="badge brand">{{ UNIT_KIND_LABELS[ws.unit.unit_kind] || ws.unit.unit_kind }}</span>
            <span v-if="ws.unit.code" class="badge mono">{{ ws.unit.code }}</span>
            <span class="badge" :class="WF_LABELS[ws.unit.workflow_stage]?.tone || 'muted'">{{ WF_LABELS[ws.unit.workflow_stage]?.text || ws.unit.workflow_stage }}</span>
          </div>
        </div>

        <div class="row">
          <button
            v-if="canWrite && (ws.unit.workflow_stage === 'draft' || ws.unit.workflow_stage === 'changes_requested')"
            class="btn primary sm"
            :class="{ 'guide-spotlight': activeHighlight === 'submit' }"
            type="button"
            @click="doWorkflow('submit')"
          >
            提交督导审阅
          </button>
          <template v-if="canReview && ws.unit.workflow_stage === 'submitted'">
            <button class="btn primary sm" type="button" @click="doWorkflow('approve')">督导通过</button>
            <button class="btn danger sm" type="button" @click="showReject = true">驳回批注</button>
          </template>
          <button v-if="canWrite && (ws.unit.workflow_stage === 'approved' || ws.unit.workflow_stage === 'submitted')" class="btn ghost sm" type="button" @click="doWorkflow('reopen')">退回修改</button>

          <button
            v-if="canWrite && imageGenEnabled"
            class="btn sm"
            type="button"
            @click="showAiImage = true"
          >
            🎨 AI 海报/配图
          </button>
          <template v-if="ws.unit.unit_kind === 'group'">
            <button class="btn sm" type="button" @click="openNewSessionModal">+ 新增节次</button>
            <button class="btn sm" type="button" :disabled="exportingMatrix" @click="exportAttendanceMatrix">
              {{ exportingMatrix ? '导出中…' : '📊 导出小组考勤矩阵' }}
            </button>
          </template>

          <div v-if="hasSwHost()" class="more-menu-wrap" :class="{ 'guide-spotlight': activeHighlight === 'export' }">
            <button class="btn sm" type="button" style="border-top-right-radius: 0; border-bottom-right-radius: 0;" @click="exportLocal">导出到桌面</button>
            <button class="btn sm" type="button" style="border-left: none; border-top-left-radius: 0; border-bottom-left-radius: 0; padding: 5px 7px;" title="更多导出方式" @click.stop="showExportMenu = !showExportMenu">▾</button>
            <div v-if="showExportMenu" class="more-menu-pop">
              <button class="more-menu-item" type="button" @click="showExportMenu = false; exportLocal()">导出到桌面文件夹</button>
              <button class="more-menu-item" type="button" @click="showExportMenu = false; exportZip()">导出压缩包 (.zip)</button>
              <button v-if="ws.unit.unit_kind !== 'case'" class="more-menu-item" type="button" @click="showExportMenu = false; downloadCatalog()">下载活动目录 (.docx)</button>
            </div>
          </div>
          <template v-else>
            <button
              v-if="ws.unit.unit_kind !== 'case'"
              class="btn sm"
              type="button"
              @click="downloadCatalog"
            >
              活动目录 (.docx)
            </button>
            <button
              class="btn sm"
              :class="{ 'guide-spotlight': activeHighlight === 'export' }"
              type="button"
              @click="exportZip"
            >
              导出活动包 (.zip)
            </button>
          </template>
        </div>
      </div>

      <div v-if="ws.unit.unit_kind === 'case'" class="case-stage-bar">
        <template v-for="(st, idx) in CASE_STAGES" :key="st.value">
          <button
            class="case-stage-btn"
            :class="{ active: ws.unit.case_stage === st.value, done: idx < currentCaseStageIndex }"
            type="button"
            :disabled="!canWrite || caseStageBusy"
            @click="changeCaseStage(st.value)"
          >
            <span class="case-stage-index">{{ idx + 1 }}</span>
            <span>{{ st.label }}</span>
          </button>
          <span v-if="idx < CASE_STAGES.length - 1" class="case-stage-sep">→</span>
        </template>
      </div>

      <div v-if="ws.unit.unit_kind !== 'case'" class="stepper-bar">
        <button class="stepper-btn" :class="{ active: step === 'pre' }" type="button" @click="step = 'pre'">
          <span>① 活动前准备</span>
          <span class="step-dot">计划 / 签到</span>
        </button>
        <span class="stepper-sep">→</span>
        <button class="stepper-btn" :class="{ active: step === 'post' }" type="button" @click="step = 'post'">
          <span>② 活动后写简报</span>
          <span class="step-dot">照片 / 简报</span>
        </button>
        <span class="stepper-sep">→</span>
        <button class="stepper-btn" :class="{ active: step === 'finance' }" type="button" @click="step = 'finance'">
          <span>③ 报账与交差</span>
          <span class="step-dot">发票 / 决算</span>
        </button>
        <button
          class="btn ghost sm"
          style="margin-left: auto;"
          type="button"
          @click="step = step === 'all' ? 'post' : 'all'"
        >
          {{ step === 'all' ? '切回分步引导' : '全部展开' }}
        </button>
      </div>

      <div v-if="ws.unit.workflow_stage === 'changes_requested' && ws.unit.workflow_note" class="light-box red">
        <div><b>督导批注（{{ ws.unit.workflow_by || '督导' }}）：</b>{{ ws.unit.workflow_note }}</div>
      </div>

    </section>

    <div class="wb-grid">
      <div class="wb-left stack">
        <UnitInboxPanel
          v-if="canWrite"
          data-jump-key="inbox"
          :unit-id="ws.unit.id"
          :pending="ws.inbox_pending"
          :asset-by-id="assetById"
          :preview-urls="previewUrls"
          :busy="busy"
          :hint="inboxHint"
          @submit-note="submitNote"
          @upload-files="handleFiles"
          @resolve="resolveInbox"
          @batch-resolve="batchResolveAllInbox"
        />

        <UnitFactsCard
          ref="factsCardRef"
          :facts-rev="ws.facts.facts_rev"
          :facts-form="factsForm"
          :expenses-draft="expensesDraft"
          :photos="photos"
          :notes="ws.notes"
          :preview-urls="previewUrls"
          :can-write="canWrite"
          :busy="busy"
          :stage="step"
          :highlight-key="activeHighlight"
          :initially-collapsed="ws.unit.workflow_stage === 'approved'"
          @save-facts="saveFacts()"
          @add-expense="addExpenseRow"
          @remove-expense="(i) => expensesDraft.splice(i, 1)"
          @preview="(a) => previewAsset = a"
          @delete-asset="deleteAsset"
          @toggle-tag="togglePhotoTag"
        />

        <section class="card stack" style="gap: 10px;">
          <div class="row" style="justify-content: space-between; gap: 8px; cursor: pointer;" @click="participantsExpanded = !participantsExpanded">
            <div>
              <strong>参与人员 / 出勤名单</strong>
              <span class="muted" style="margin-left: 6px; font-size: 12px;">
                {{ (ws.participants || []).length }} 人 · 出勤 {{ (ws.participants || []).filter((p) => p.attended).length }} 人
              </span>
            </div>
            <button class="btn ghost sm" type="button">{{ participantsExpanded ? '收起 ▲' : '展开 ▼' }}</button>
          </div>
          <template v-if="participantsExpanded">
            <div v-if="!(ws.participants || []).length" class="muted" style="font-size: 12px;">尚未添加参与人员，可从通讯录搜索选择。</div>
            <div v-else class="stack" style="gap: 6px;">
              <div
                v-for="pt in ws.participants"
                :key="pt.person_id"
                class="row"
                style="justify-content: space-between; gap: 8px; padding: 6px 8px; border-radius: 8px; background: var(--surface-2);"
              >
                <div class="row" style="gap: 6px; min-width: 0; flex: 1;">
                  <span class="nav-ellipsis" style="font-size: 12.5px; font-weight: 600;">{{ participantName(Number(pt.person_id)) }}</span>
                  <span class="badge" :class="pt.attended ? 'ok' : 'muted'" style="font-size: 10.5px;">
                    {{ pt.attended ? '已出勤' : '未出勤' }}
                  </span>
                  <span v-if="pt.role && pt.role !== 'participant'" class="badge" style="font-size: 10.5px;">{{ pt.role }}</span>
                </div>
                <button
                  v-if="canWrite"
                  class="btn ghost sm"
                  type="button"
                  style="color: var(--err);"
                  :disabled="participantBusy === `del:${pt.person_id}`"
                  @click="removeParticipant(Number(pt.person_id))"
                >
                  移除
                </button>
              </div>
            </div>
            <div v-if="canWrite" class="stack" style="gap: 6px; border-top: 1px solid var(--border); padding-top: 8px;">
              <div class="row" style="gap: 6px;">
                <input
                  v-model="peopleQuery"
                  style="flex: 1;"
                  placeholder="搜索通讯录姓名 / 楼栋 / 电话尾号…"
                  @keyup.enter="loadPeopleOptions(peopleQuery)"
                />
                <button class="btn sm" type="button" :disabled="peopleLoading" @click="loadPeopleOptions(peopleQuery)">
                  {{ peopleLoading ? '搜索中…' : '搜索' }}
                </button>
              </div>
              <div v-if="peopleOptions.length" class="stack" style="gap: 4px; max-height: 180px; overflow-y: auto;">
                <div
                  v-for="p in peopleOptions.slice(0, 12)"
                  :key="String(p.id)"
                  class="row"
                  style="justify-content: space-between; gap: 8px; padding: 4px 6px; border-radius: 6px; border: 1px solid var(--border);"
                >
                  <span class="nav-ellipsis" style="font-size: 12px;">
                    {{ p.name }} · {{ p.category_label || p.category || '居民' }} · {{ p.address_building || '—' }}
                  </span>
                  <button
                    class="btn sm"
                    :class="isParticipantAdded(Number(p.id)) ? 'ghost' : 'primary'"
                    type="button"
                    :disabled="isParticipantAdded(Number(p.id)) || participantBusy === `add:${p.id}`"
                    @click="addParticipant(p)"
                  >
                    {{ isParticipantAdded(Number(p.id)) ? '已添加' : '添加' }}
                  </button>
                </div>
              </div>
              <div v-else-if="!peopleLoading" class="muted" style="font-size: 12px;">没有匹配的人员</div>
            </div>
          </template>
        </section>
      </div>

      <div class="wb-right stack">
        <AuditLightsBar
          :red-lights="ws.audit.red_lights"
          :amber-lights="ws.audit.amber_lights"
          :busy="busy"
          @open-wps="openWps"
          @dismiss="dismissAmber"
          @jump="jumpToLight"
        />

        <UnitDeliverablesPanel
          :unit-id="ws.unit.id"
          :unit-kind="ws.unit.unit_kind"
          :case-pseudonym="ws.unit.case_pseudonym"
          :facts-rev="ws.facts.facts_rev"
          :unit-specs="unitSpecs"
          :dlv-by-key="dlvByKey"
          :asset-by-id="assetById"
          :can-write="canWrite"
          :busy="busy"
          :stage="step"
          :highlight-key="activeHighlight"
          :can-generate-post="hasPostContentOrPhotos"
          post-block-reason="请先录入活动内容或上传活动照片"
          :na-keys="ws.unit.na_deliverables || []"
          @run-pack="runPack"
          @run-single="runSingle"
          @upload-override="uploadOverride"
          @preview="(a) => previewAsset = a"
          @open-wps="openWps"
          @rollback="rollback"
          @upload-deliverable="uploadDeliverable"
          @set-status="setDeliverableStatus"
          @ai-tone="aiToneRewrite"
        />

        <section class="card stack" style="gap: 10px;">
          <div class="card-head" style="margin: 0;">
            <h3 class="card-title">督导审阅轨迹 ({{ (ws.review_comments || []).length }})</h3>
          </div>
          <div v-if="!(ws.review_comments || []).length" class="muted">暂无审阅记录或留言</div>
          <div v-else class="stack" style="gap: 8px; max-height: 280px; overflow-y: auto;">
            <div
              v-for="c in ws.review_comments"
              :key="c.id"
              style="padding: 7px 10px; border-left: 3px solid var(--brand); background: var(--surface-2); border-radius: 6px;"
            >
              <div class="row" style="justify-content: space-between; gap: 6px;">
                <span class="muted">
                  <strong>{{ c.author_name || '督导' }}</strong>
                  · {{ REVIEW_ACTION_LABELS[c.action] || c.action || '留言' }}
                  <span v-if="c.deliverable_key" class="badge" style="margin-left: 4px;">{{ c.deliverable_key }}</span>
                </span>
                <span class="muted mono">{{ String(c.created_at || '').slice(0, 16).replace('T', ' ') }}</span>
              </div>
              <div style="white-space: pre-wrap; margin-top: 2px;">{{ c.content }}</div>
            </div>
          </div>
          <div v-if="canWrite" class="row" style="gap: 6px;">
            <input
              v-model="newComment"
              style="flex: 1;"
              placeholder="追加审阅留言…"
              @keyup.enter="addReviewComment"
            />
            <button class="btn primary sm" type="button" :disabled="postingComment" @click="addReviewComment">
              {{ postingComment ? '提交中…' : '发送' }}
            </button>
          </div>
        </section>
      </div>
    </div>

    <BaseModal :open="showAiImage" title="🎨 AI 海报 / 活动配图" max-width="620px" @close="showAiImage = false">
      <div class="muted" style="font-size: 12px;">
        根据当前活动信息生成宣传海报底图、推文封面或主题插画。生成图将自动标记为 AI 产物并归入「其他佐证」，不会混入真实活动现场照。
      </div>
      <div class="form-grid">
        <label class="field">
          <span>使用场景</span>
          <select v-model="aiImageForm.scene">
            <option value="poster">宣传海报底图</option>
            <option value="cover">推文 / 汇报封面</option>
            <option value="illustration">活动主题插画</option>
          </select>
        </label>
        <label class="field">
          <span>视觉风格</span>
          <select v-model="aiImageForm.style">
            <option value="warm_community">暖心社区插画</option>
            <option value="modern_poster">简洁海报底图</option>
            <option value="paper_cut">节庆剪纸风格</option>
            <option value="watercolor">清新水彩手绘</option>
          </select>
        </label>
        <label class="field">
          <span>图片比例</span>
          <select v-model="aiImageForm.size">
            <option value="1024x1024">方形 1:1（推文配图）</option>
            <option value="1024x1536">竖版 2:3（活动海报）</option>
            <option value="1536x1024">横版 3:2（汇报封面）</option>
          </select>
        </label>
      </div>
      <label class="field">
        <span>补充描述（可选，留空自动按活动主题生成）</span>
        <textarea v-model="aiImageForm.prompt" rows="2" placeholder="例如：阳光洒在社区小花园，几位长者一起包香囊…" />
      </label>
      <div v-if="aiImageResult" class="stack" style="gap: 8px; padding-top: 6px; border-top: 1px solid var(--border);">
        <div class="row" style="justify-content: space-between; font-size: 12px;">
          <span class="badge ok">已归入「其他佐证」</span>
          <span class="muted">{{ aiImageResult.model }} · {{ aiImageResult.size }}</span>
        </div>
        <img
          v-if="aiImageResult.previewUrl"
          :src="aiImageResult.previewUrl"
          referrerpolicy="no-referrer"
          style="max-width: 100%; max-height: 360px; object-fit: contain; border-radius: 10px; border: 1px solid var(--border);"
        />
        <div class="row" style="justify-content: flex-end; gap: 8px;">
          <a class="btn sm" href="#" @click.prevent="downloadPreviewAsset(aiImageResult.asset)">下载原图</a>
        </div>
      </div>
      <template #footer>
        <button class="btn" type="button" @click="showAiImage = false">关闭</button>
        <button class="btn primary" type="button" :disabled="aiImageBusy" @click="generateAiImage">
          {{ aiImageBusy ? '正在生成（约 15-40 秒）…' : (aiImageResult ? '重新生成' : '立即生成') }}
        </button>
      </template>
    </BaseModal>

    <BaseModal :open="showNewSession" title="新增小组节次" @close="showNewSession = false">
      <div class="muted">将自动生成下一节小组分节，并把固定组员同步到新节次。</div>
      <label class="field">
        <span>节次标题（可选）</span>
        <input v-model="newSessionTitle" placeholder="留空自动命名为「小组·第N节」" />
      </label>
      <label class="field">
        <span>开展日期（可选）</span>
        <input v-model="newSessionDate" type="date" />
      </label>
      <template #footer>
        <button class="btn" type="button" @click="showNewSession = false">取消</button>
        <button class="btn primary" type="button" :disabled="addingSession" @click="addGroupSession">
          {{ addingSession ? '提交中…' : '新增节次' }}
        </button>
      </template>
    </BaseModal>

    <BaseModal :open="showReject" title="督导驳回批注" @close="showReject = false">
      <textarea v-model="rejectComment" rows="4" placeholder="说明需补充或修改的具体问题…" />
      <template #footer>
        <button class="btn" type="button" @click="showReject = false">取消</button>
        <button class="btn danger" type="button" @click="doWorkflow('reject', rejectComment)">确认驳回</button>
      </template>
    </BaseModal>

    <BaseModal
      :open="Boolean(previewAsset)"
      :title="previewAsset?.orig_filename || ''"
      max-width="780px"
      @close="previewAsset = null"
    >
      <template v-if="previewAsset">
        <img v-if="previewAsset.media_kind === 'photo' && previewUrls[previewAsset.id]" :src="previewUrls[previewAsset.id]" referrerpolicy="no-referrer" loading="lazy" style="max-width: 100%; border-radius: 8px;" />
        <iframe v-else-if="previewUrls[previewAsset.id]" :src="previewUrls[previewAsset.id]" referrerpolicy="no-referrer" loading="lazy" title="文件预览" style="width: 100%; height: 65vh; border: 1px solid var(--border); border-radius: 8px;" />
        <div v-else-if="previewErrors[previewAsset.id]" class="muted" style="padding: 24px; text-align: center;">{{ previewErrors[previewAsset.id] }}</div>
        <div v-else class="muted" style="padding: 24px; text-align: center;">正在加载预览…</div>
      </template>
      <template v-if="previewAsset" #footer>
        <a class="btn sm" href="#" @click.prevent="downloadPreviewAsset(previewAsset)">下载文件</a>
      </template>
    </BaseModal>
  </div>
</template>

<style scoped>
.case-stage-bar {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  padding: 8px 10px;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--surface-2);
}
.case-stage-btn {
  display: flex;
  align-items: center;
  gap: 5px;
  padding: 5px 10px;
  border: 1px solid var(--border);
  border-radius: 999px;
  background: var(--surface);
  color: var(--text);
  font-size: 12px;
  cursor: pointer;
}
.case-stage-btn:hover:not(:disabled) { border-color: rgba(47, 125, 109, 0.35); }
.case-stage-btn:disabled { opacity: 0.6; cursor: not-allowed; }
.case-stage-btn.done { color: var(--brand); border-color: rgba(47, 125, 109, 0.3); }
.case-stage-btn.active {
  background: var(--brand);
  border-color: var(--brand);
  color: #fff;
  font-weight: 650;
}
.case-stage-index {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 16px;
  height: 16px;
  border-radius: 50%;
  background: rgba(0, 0, 0, 0.08);
  font-size: 10px;
}
.case-stage-btn.active .case-stage-index { background: rgba(255, 255, 255, 0.25); }
.case-stage-sep { color: var(--muted); opacity: 0.6; font-size: 12px; }

.wb-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 14px;
  align-items: start;
}
.wb-left,
.wb-right {
  display: flex;
  flex-direction: column;
  gap: 14px;
  min-width: 0;
}
@media (min-width: 1200px) {
  .wb-grid {
    grid-template-columns: minmax(0, 1.02fr) minmax(0, 0.98fr);
  }
  .wb-right {
    position: sticky;
    top: 12px;
    align-self: start;
    max-height: calc(100vh - 88px);
    overflow-y: auto;
    padding-right: 2px;
  }
}
</style>
