<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { apiDownloadUrl, downloadBlob } from '@/api/http';
import { UNIT_KIND_LABELS, WF_LABELS } from '@/api/constants';
import { hasSwHost } from '@/api/swHost';
import {
  miscApi,
  v7Api,
  type AssetItem,
  type BudgetLine,
  type ExportPackJob,
  type GenerateReportBody,
  type IndicatorItem,
  type ProjectDeliverableChecklistItem,
  type ProjectExpenseItem,
  type ProjectExpensesResponse,
  type ProjectLedger,
  type ProjectSummary,
  type ReportKind,
  type ServiceUnit,
} from '@/api/v7';
import { canReview, canWrite, toast } from '@/stores/session';
import { getStored, projectLocalDirKey, setStored } from '@/stores/storage';
import { isTaskRunning } from '@/stores/tasks';
import ProjectPptModal from '@/components/ProjectPptModal.vue';

type UnitFilter = 'all' | 'red' | 'pending' | 'approved' | 'trash';
type ReimbStatus = 'unclaimed' | 'submitted' | 'paid';

const route = useRoute();
const router = useRouter();
const tab = ref<'units' | 'docs' | 'ledger' | 'expenses'>('units');
const project = ref<ProjectSummary | null>(null);
const units = ref<ServiceUnit[]>([]);
const budgetLines = ref<BudgetLine[]>([]);
const indicators = ref<IndicatorItem[]>([]);
const projDocs = ref<ProjectDeliverableChecklistItem[]>([]);
const ledger = ref<ProjectLedger | null>(null);
const expenses = ref<ProjectExpensesResponse | null>(null);
const expandedGroups = ref<Record<string, boolean>>({});

const unitFilter = ref<UnitFilter>('all');
const selectedIds = ref<string[]>([]);
const batchBusy = ref(false);

const showNewUnit = ref(false);
const proposalInput = ref<HTMLInputElement | null>(null);
const uploadingProposal = ref(false);
const nuKind = ref<'activity' | 'group' | 'case'>('activity');
const nuTitle = ref('');
const nuSessions = ref(5);
const nuDate = ref('');
const nuPseudo = ref('');
const nuIndicator = ref('');
const nuPeopleQuery = ref('');
const nuPeopleOptions = ref<Array<Record<string, unknown>>>([]);
const nuPeopleLoading = ref(false);
const nuSelectedMembers = ref<Array<{ id: number; name: string }>>([]);
const nuCasePerson = ref<{ id: number; name: string } | null>(null);

const pptEnabled = ref(true);

// 导出阶段验收包
const showExportModal = ref(false);
const exportBusy = ref(false);
const exportForm = reactive({
  date_start: '',
  date_end: '',
});

// 起草阶段汇报
const REPORT_KIND_OPTIONS: Array<{ value: ReportKind; label: string; ext: string }> = [
  { value: 'quarterly', label: '季度汇报', ext: 'docx' },
  { value: 'midterm', label: '中期自评', ext: 'docx' },
  { value: 'final', label: '结项自评', ext: 'docx' },
  { value: 'progress_table', label: '进度管理表', ext: 'xlsx' },
  { value: 'media_list', label: '媒体宣传清单', ext: 'xlsx' },
];
const showReportModal = ref(false);
const reportBusy = ref(false);
const reportForm = reactive({
  report_kind: 'quarterly' as ReportKind,
  date_start: '',
  date_end: '',
  title: '',
  save_as_deliverable: true,
});

function openReportModal() {
  reportForm.report_kind = 'quarterly';
  reportForm.date_start = '';
  reportForm.date_end = '';
  reportForm.title = '';
  reportForm.save_as_deliverable = true;
  showReportModal.value = true;
}

async function generateReport() {
  if (!project.value || reportBusy.value) return;
  reportBusy.value = true;
  try {
    const body: GenerateReportBody = {
      report_kind: reportForm.report_kind,
      save_as_deliverable: reportForm.save_as_deliverable,
    };
    if (reportForm.date_start) body.date_start = reportForm.date_start;
    if (reportForm.date_end) body.date_end = reportForm.date_end;
    if (reportForm.title.trim()) body.title = reportForm.title.trim();
    const res = await v7Api.generateProjectReport(project.value.id, body);
    const opt = REPORT_KIND_OPTIONS.find((o) => o.value === reportForm.report_kind);
    const fallback = `${project.value.short_name || project.value.slug || '项目'}-${opt?.label || '阶段汇报'}.${opt?.ext || 'docx'}`;
    downloadBlob(res.blob, res.filename || fallback);
    toast('阶段汇报已生成并开始下载', 'ok');
    showReportModal.value = false;
    if (reportForm.save_as_deliverable) await load();
  } catch (err) {
    toast(err instanceof Error ? err.message : '生成阶段汇报失败', 'err');
  } finally {
    reportBusy.value = false;
  }
}

// 编辑项目
const showEditProject = ref(false);
const savingProject = ref(false);
const editForm = reactive({
  name: '',
  short_name: '',
  period_start: '',
  period_end: '',
  total_budget: 0 as string | number,
  status: 'active',
});
const PROJECT_STATUS_OPTIONS = [
  { value: 'active', label: '进行中' },
  { value: 'paused', label: '暂停' },
  { value: 'closed', label: '已结项' },
  { value: 'archived', label: '已归档' },
];
const statusOptions = computed(() => {
  const opts = [...PROJECT_STATUS_OPTIONS];
  if (editForm.status && !opts.some((o) => o.value === editForm.status)) {
    opts.push({ value: editForm.status, label: editForm.status });
  }
  return opts;
});

// 项目级档案上传
const docUploadInput = ref<HTMLInputElement | null>(null);
const docUploadKey = ref('');

// 财务总台账
const REIMB_STATUS_LABELS: Record<string, string> = {
  unclaimed: '未报销',
  submitted: '已提单',
  paid: '已打款',
};
const PROJECT_EXPENSE_CATEGORIES = ['薪酬', '管理费', '税费', '督导费', '办公费'];
const showExpenseModal = ref(false);
const expenseSaving = ref(false);
const expenseForm = reactive({
  item_name: '',
  budget_category: '薪酬',
  amount: '' as string | number,
  incurred_date: '',
  reimbursement_status: 'unclaimed' as ReimbStatus,
  note: '',
});

const topLevelUnits = computed(() => {
  const list = units.value.filter((u) => !u.parent_unit_id);
  if (unitFilter.value === 'trash') return list.filter((u) => Boolean(u.deleted_at));
  const active = list.filter((u) => !u.deleted_at);
  if (unitFilter.value === 'red') return active.filter((u) => (u.red_count || 0) > 0);
  if (unitFilter.value === 'pending') return active.filter((u) => u.workflow_stage === 'submitted');
  if (unitFilter.value === 'approved') return active.filter((u) => u.workflow_stage === 'approved');
  return active;
});

const isTrashView = computed(() => unitFilter.value === 'trash');

const filterChips = computed(() => {
  const list = units.value.filter((u) => !u.parent_unit_id);
  const active = list.filter((u) => !u.deleted_at);
  return [
    { key: 'all' as UnitFilter, label: '全部', count: active.length },
    { key: 'red' as UnitFilter, label: '有红灯', count: active.filter((u) => (u.red_count || 0) > 0).length },
    { key: 'pending' as UnitFilter, label: '待审阅', count: active.filter((u) => u.workflow_stage === 'submitted').length },
    { key: 'approved' as UnitFilter, label: '已通过', count: active.filter((u) => u.workflow_stage === 'approved').length },
    { key: 'trash' as UnitFilter, label: '回收站', count: list.filter((u) => Boolean(u.deleted_at)).length },
  ];
});

const selectableUnits = computed(() => topLevelUnits.value.filter((u) => !u.deleted_at));
const allSelected = computed(
  () => selectableUnits.value.length > 0 && selectableUnits.value.every((u) => selectedIds.value.includes(u.id)),
);

const budgetRate = computed(() => ledger.value?.budget_execution_rate ?? project.value?.budget_execution_rate ?? 0);
const totalBudget = computed(() => ledger.value?.total_budget ?? project.value?.total_budget ?? 0);
const totalSpent = computed(() => ledger.value?.total_spent ?? project.value?.total_spent ?? 0);
const indicatorSummary = computed(() => {
  const inds = ledger.value?.indicators || [];
  return {
    total: inds.length,
    created: inds.reduce((acc, i) => acc + Number(i.created_units || 0), 0),
    target: inds.reduce((acc, i) => acc + Number(i.target_units || 0), 0),
    approved: inds.reduce((acc, i) => acc + Number(i.approved_units || 0), 0),
  };
});

const sessionsByParent = computed(() => {
  const m: Record<string, ServiceUnit[]> = {};
  for (const u of units.value) {
    if (u.parent_unit_id) {
      if (!m[u.parent_unit_id]) m[u.parent_unit_id] = [];
      m[u.parent_unit_id].push(u);
    }
  }
  return m;
});

async function load() {
  const pid = String(route.params.projectId || '');
  if (!pid) return;
  try {
    const [res, unitsRes, expRes] = await Promise.all([
      v7Api.getProject(pid),
      v7Api.listUnits(pid, true).catch(() => null),
      v7Api.listProjectExpenses(pid).catch(() => null),
    ]);
    project.value = res.project;
    units.value = unitsRes?.items || res.units || [];
    budgetLines.value = res.budget_lines || [];
    indicators.value = res.indicators || [];
    projDocs.value = (res.project_deliverables || []) as unknown as ProjectDeliverableChecklistItem[];
    ledger.value = res.ledger;
    expenses.value = expRes;
    const validIds = new Set(units.value.map((u) => u.id));
    selectedIds.value = selectedIds.value.filter((id) => validIds.has(id));
  } catch (err) {
    toast(err instanceof Error ? err.message : '加载项目失败', 'err');
  }
}

function toggleSelect(id: string) {
  if (selectedIds.value.includes(id)) selectedIds.value = selectedIds.value.filter((x) => x !== id);
  else selectedIds.value = [...selectedIds.value, id];
}

function toggleSelectAll() {
  if (allSelected.value) selectedIds.value = [];
  else selectedIds.value = selectableUnits.value.map((u) => u.id);
}

watch(unitFilter, () => {
  selectedIds.value = [];
});

async function batchAction(action: 'submit' | 'approve') {
  if (!project.value || !selectedIds.value.length || batchBusy.value) return;
  if (action === 'approve' && !canReview.value) {
    toast('仅管理员或项目督导可批量通过', 'warn');
    return;
  }
  batchBusy.value = true;
  try {
    const res = await v7Api.batchWorkflow(project.value.id, selectedIds.value, action);
    const okCnt = (res.succeeded || []).length;
    const failed = res.failed || [];
    if (failed.length) {
      toast(`成功 ${okCnt} 项，失败 ${failed.length} 项：${failed[0]?.error || ''}`, 'warn');
    } else {
      toast(`已${action === 'submit' ? '批量提交' : '批量通过'} ${okCnt} 项`, 'ok');
    }
    selectedIds.value = [];
    await load();
  } catch (err) {
    toast(err instanceof Error ? err.message : '批量操作失败', 'err');
  } finally {
    batchBusy.value = false;
  }
}

async function softDeleteUnit(u: ServiceUnit) {
  if (!project.value) return;
  if (!window.confirm(`确定将「${u.title}」移入回收站？可随时在回收站恢复。`)) return;
  try {
    await v7Api.deleteUnit(u.id);
    toast('已移入回收站', 'ok');
    await load();
  } catch (err) {
    toast(err instanceof Error ? err.message : '移入回收站失败', 'err');
  }
}

async function restoreUnitRow(u: ServiceUnit) {
  if (!project.value) return;
  if (!window.confirm(`确定恢复「${u.title}」？`)) return;
  try {
    await v7Api.restoreUnit(u.id);
    toast('已从回收站恢复', 'ok');
    await load();
  } catch (err) {
    toast(err instanceof Error ? err.message : '恢复失败', 'err');
  }
}

async function searchNuPeople() {
  nuPeopleLoading.value = true;
  try {
    const res = await miscApi.peopleList(nuPeopleQuery.value.trim(), '');
    nuPeopleOptions.value = res.items || [];
  } catch (err) {
    toast(err instanceof Error ? err.message : '搜索通讯录失败', 'err');
  } finally {
    nuPeopleLoading.value = false;
  }
}

function openNewUnitModal() {
  nuTitle.value = '';
  nuDate.value = '';
  nuPseudo.value = '';
  nuIndicator.value = '';
  nuPeopleQuery.value = '';
  nuPeopleOptions.value = [];
  nuSelectedMembers.value = [];
  nuCasePerson.value = null;
  showNewUnit.value = true;
  void searchNuPeople();
}

function closeNewUnitModal() {
  showNewUnit.value = false;
}

function isNuMemberSelected(id: number): boolean {
  return nuSelectedMembers.value.some((m) => m.id === id);
}

function pickNuPerson(p: Record<string, unknown>) {
  const id = Number(p.id);
  if (!Number.isFinite(id)) return;
  const name = String(p.name || `居民 #${id}`);
  if (nuKind.value === 'group') {
    if (isNuMemberSelected(id)) {
      nuSelectedMembers.value = nuSelectedMembers.value.filter((m) => m.id !== id);
    } else {
      nuSelectedMembers.value = [...nuSelectedMembers.value, { id, name }];
    }
  } else if (nuKind.value === 'case') {
    nuCasePerson.value = nuCasePerson.value?.id === id ? null : { id, name };
  }
}

async function createUnit() {
  if (!project.value || !nuTitle.value.trim()) {
    toast('请输入标题', 'warn');
    return;
  }
  try {
    const payload: Record<string, unknown> = {
      title: nuTitle.value.trim(),
      unit_kind: nuKind.value,
      indicator_id: nuIndicator.value || null,
      initial_facts: nuDate.value ? { occurred_date: nuDate.value } : undefined,
    };
    if (nuKind.value === 'group') {
      payload.session_count = Number(nuSessions.value || 5);
      payload.member_person_ids = nuSelectedMembers.value.map((m) => m.id);
    }
    if (nuKind.value === 'case') {
      payload.case_pseudonym = nuPseudo.value.trim() || '案主（化名）';
      if (nuCasePerson.value) payload.case_person_id = nuCasePerson.value.id;
    }
    const res = await v7Api.createUnit(project.value.id, payload);
    showNewUnit.value = false;
    nuTitle.value = '';
    nuDate.value = '';
    nuPseudo.value = '';
    nuSelectedMembers.value = [];
    nuCasePerson.value = null;
    nuPeopleOptions.value = [];
    nuPeopleQuery.value = '';
    toast('创建成功', 'ok');
    await load();
    const targetId = res.unit?.id || res.group?.id;
    if (targetId) router.push(`/units/${encodeURIComponent(targetId)}`);
  } catch (err) {
    toast(err instanceof Error ? err.message : '创建失败', 'err');
  }
}

function normalizeDownloadPath(url: string): string {
  const s = String(url || '').trim();
  if (s.startsWith('/sw-api/api/')) return s.slice('/sw-api/api'.length);
  if (s.startsWith('/api/')) return s.slice(4);
  return s.startsWith('/') ? s : `/${s}`;
}

async function exportPack() {
  if (!project.value || exportBusy.value) return;
  const pid = project.value.id;
  exportBusy.value = true;
  try {
    toast('已开始打包项目验收包，请稍候…', 'info');
    const body: { date_start?: string; date_end?: string } = {};
    if (exportForm.date_start) body.date_start = exportForm.date_start;
    if (exportForm.date_end) body.date_end = exportForm.date_end;
    const created = await v7Api.createExportPackJob(pid, body);
    const jid = String(created.job_id || '');
    if (!jid) throw new Error('导出任务创建失败，未返回任务编号');
    let job: ExportPackJob = created;
    for (let i = 0; i < 120; i += 1) {
      if (job.status === 'ready') break;
      if (job.status === 'failed') {
        throw new Error(job.error ? `打包失败：${job.error}` : '打包失败，请稍后重试');
      }
      await new Promise((resolve) => window.setTimeout(resolve, 1500));
      job = await v7Api.getExportPackJob(pid, jid);
    }
    if (job.status !== 'ready') throw new Error('打包超时，请稍后重试');
    const dlPath = normalizeDownloadPath(
      job.download_url || `/v7/projects/${encodeURIComponent(pid)}/export-pack/jobs/${encodeURIComponent(jid)}/download`,
    );
    await apiDownloadUrl(dlPath, job.filename || `${project.value.short_name || project.value.slug}-验收包.zip`);
    toast('验收包已开始下载', 'ok');
    showExportModal.value = false;
  } catch (err) {
    toast(err instanceof Error ? err.message : '导出失败，请稍后重试', 'err');
  } finally {
    exportBusy.value = false;
  }
}

function openEditProject() {
  if (!project.value) return;
  editForm.name = project.value.name || '';
  editForm.short_name = project.value.short_name || '';
  editForm.period_start = project.value.period_start || '';
  editForm.period_end = project.value.period_end || '';
  editForm.total_budget = project.value.total_budget ?? 0;
  editForm.status = project.value.status || 'active';
  showEditProject.value = true;
}

async function saveProjectEdit() {
  if (!project.value || savingProject.value) return;
  if (!editForm.name.trim()) {
    toast('项目名称不能为空', 'warn');
    return;
  }
  savingProject.value = true;
  try {
    await v7Api.updateProject(project.value.id, {
      name: editForm.name.trim(),
      short_name: editForm.short_name.trim(),
      period_start: editForm.period_start || '',
      period_end: editForm.period_end || '',
      total_budget: Number(editForm.total_budget || 0),
      status: editForm.status,
    });
    toast('项目信息已更新', 'ok');
    showEditProject.value = false;
    await load();
  } catch (err) {
    toast(err instanceof Error ? err.message : '保存项目信息失败', 'err');
  } finally {
    savingProject.value = false;
  }
}

async function onUploadProposal(ev: Event) {
  const inp = ev.target as HTMLInputElement;
  const f = inp.files?.[0];
  inp.value = '';
  if (!f || !project.value) return;
  uploadingProposal.value = true;
  try {
    const res = await v7Api.uploadProjectProposal(project.value.id, f);
    const cnt = (res.created_units || []).length;
    toast(`项目书已上传，自动拆分 ${cnt} 项活动`, 'ok');
    await load();
  } catch (err) {
    toast(err instanceof Error ? err.message : '上传项目书失败', 'err');
  } finally {
    uploadingProposal.value = false;
  }
}

function triggerDocUpload(key: string) {
  docUploadKey.value = key;
  docUploadInput.value?.click();
}

async function onDocPicked(ev: Event) {
  const inp = ev.target as HTMLInputElement;
  const f = inp.files?.[0];
  const key = docUploadKey.value;
  inp.value = '';
  docUploadKey.value = '';
  if (!f || !key || !project.value) return;
  try {
    await v7Api.uploadProjectDeliverable(project.value.id, key, f);
    toast('项目级档案已上传', 'ok');
    await load();
  } catch (err) {
    toast(err instanceof Error ? err.message : '上传档案失败', 'err');
  }
}

function docAsset(d: ProjectDeliverableChecklistItem): AssetItem | null {
  return (d.asset as AssetItem | null) || null;
}

function isDocNa(d: ProjectDeliverableChecklistItem): boolean {
  const dlv = d.deliverable as Record<string, unknown> | null | undefined;
  return d.status === 'na' || dlv?.review_status === 'na';
}

function canDeleteDoc(d: ProjectDeliverableChecklistItem): boolean {
  return Boolean(d.deliverable || d.asset);
}

async function downloadDoc(d: ProjectDeliverableChecklistItem) {
  const asset = d.asset as Record<string, unknown> | null;
  const aid = asset?.id ? String(asset.id) : '';
  if (!aid) {
    toast('该档案尚未上传文件', 'warn');
    return;
  }
  try {
    await apiDownloadUrl(`/v7/assets/${encodeURIComponent(aid)}/download`, String(asset?.orig_filename || d.name || 'file'));
  } catch (err) {
    toast(err instanceof Error ? err.message : '下载失败', 'err');
  }
}

async function toggleDocStatus(d: ProjectDeliverableChecklistItem) {
  if (!project.value) return;
  const key = String(d.key);
  const na = isDocNa(d);
  try {
    await v7Api.setProjectDeliverableStatus(project.value.id, key, na ? 'active' : 'na');
    toast(na ? '已恢复适用' : '已标为不适用', 'ok');
    await load();
  } catch (err) {
    toast(err instanceof Error ? err.message : '更新状态失败', 'err');
  }
}

async function deleteDoc(d: ProjectDeliverableChecklistItem) {
  if (!project.value) return;
  const key = String(d.key);
  if (!window.confirm(`确定删除「${d.name || key}」已上传的文件？`)) return;
  try {
    await v7Api.deleteProjectDeliverable(project.value.id, key);
    toast('已删除该档案文件', 'ok');
    await load();
  } catch (err) {
    toast(err instanceof Error ? err.message : '删除失败', 'err');
  }
}

function openExpenseModal() {
  expenseForm.item_name = '';
  expenseForm.budget_category = '薪酬';
  expenseForm.amount = '';
  expenseForm.incurred_date = '';
  expenseForm.reimbursement_status = 'unclaimed';
  expenseForm.note = '';
  showExpenseModal.value = true;
}

async function createExpense() {
  if (!project.value || expenseSaving.value) return;
  const name = expenseForm.item_name.trim();
  if (!name) {
    toast('请填写支出项目名称', 'warn');
    return;
  }
  const amt = Number(expenseForm.amount);
  if (!Number.isFinite(amt) || amt < 0) {
    toast('金额需为非负数', 'warn');
    return;
  }
  expenseSaving.value = true;
  try {
    await v7Api.createProjectExpense(project.value.id, {
      item_name: name,
      budget_category: expenseForm.budget_category,
      amount: amt,
      incurred_date: expenseForm.incurred_date || '',
      reimbursement_status: expenseForm.reimbursement_status,
      note: expenseForm.note.trim(),
    });
    toast('已记一笔非活动支出', 'ok');
    showExpenseModal.value = false;
    await load();
  } catch (err) {
    toast(err instanceof Error ? err.message : '记账失败', 'err');
  } finally {
    expenseSaving.value = false;
  }
}

async function changeExpenseStatus(item: ProjectExpenseItem, ev: Event) {
  if (!project.value) return;
  const val = (ev.target as HTMLSelectElement).value as ReimbStatus;
  try {
    await v7Api.updateProjectExpense(project.value.id, item.id, { reimbursement_status: val });
    toast('报销状态已更新', 'ok');
    await load();
  } catch (err) {
    toast(err instanceof Error ? err.message : '更新报销状态失败', 'err');
    await load();
  }
}

async function deleteExpense(item: ProjectExpenseItem) {
  if (!project.value) return;
  if (!window.confirm(`确定删除非活动支出「${item.item_name}」？`)) return;
  try {
    await v7Api.deleteProjectExpense(project.value.id, item.id);
    toast('已删除该笔支出', 'ok');
    await load();
  } catch (err) {
    toast(err instanceof Error ? err.message : '删除支出失败', 'err');
  }
}

const localProjectDir = ref('');

function loadLocalDir() {
  if (!project.value) {
    localProjectDir.value = '';
    return;
  }
  localProjectDir.value = getStored(projectLocalDirKey(project.value.id));
}

async function bindLocalDir() {
  if (!project.value) return;
  const host = (window as unknown as { SW_HOST?: { pickFiles?: (opts: { mode: string }) => Promise<{ files?: Array<{ path?: string }> }> } }).SW_HOST;
  let nextPath: string | null = null;

  if (typeof host?.pickFiles === 'function') {
    try {
      const res = await host.pickFiles({ mode: 'folder' });
      const picked = res?.files?.[0]?.path;
      if (!picked) return;
      nextPath = picked;
    } catch {
      // 桌面端原生弹窗异常时回退到手动输入
    }
  }

  if (nextPath === null) {
    const val = window.prompt('请输入 Windows 本地项目目录（文件夹/文件以服务端规范为准，少了新建/拉取，多了不管）：', localProjectDir.value || '');
    if (val === null) return;
    nextPath = val;
  }

  const trimmed = nextPath.trim();
  localProjectDir.value = trimmed;
  setStored(projectLocalDirKey(project.value.id), trimmed);
  toast(trimmed ? `已绑定本地项目目录：${trimmed}` : '已取消本地项目目录绑定', 'ok');
}

const showPptModal = ref(false);

watch(() => route.params.projectId, load);
watch(() => project.value?.id, loadLocalDir);
onMounted(async () => {
  await load();
  try {
    const features = await v7Api.getFeatures();
    pptEnabled.value = features.ppt_enabled ?? true;
  } catch {
    pptEnabled.value = true;
  }
});
</script>

<template>
  <div v-if="project" class="stack">
    <section class="card">
      <div class="card-head" style="margin-bottom: 6px;">
        <div>
          <h2 style="margin: 0; font-size: 20px;">{{ project.short_name || project.name }}</h2>
          <div class="muted">{{ project.name }} · {{ project.suite_id }} 套系 · {{ project.period_start || '—' }} 至 {{ project.period_end || '—' }}</div>
        </div>
        <div class="row">
          <input ref="proposalInput" type="file" accept=".docx,.doc,.pdf,.md" hidden @change="onUploadProposal" />
          <button v-if="canWrite" class="btn sm" type="button" @click="openEditProject">编辑项目</button>
          <button v-if="canWrite && !project.has_proposal_doc" class="btn sm" type="button" :disabled="uploadingProposal" @click="proposalInput?.click()">
            {{ uploadingProposal ? '解析拆分中…' : '上传项目书并拆活动' }}
          </button>
          <button
            v-if="hasSwHost()"
            class="btn sm"
            type="button"
            :title="localProjectDir ? `已绑定：${localProjectDir}` : '指定 Windows 本地项目目录（按服务端规范补齐缺失文件夹和文件）'"
            @click="bindLocalDir"
          >
            {{ localProjectDir ? '📁 已指定目录' : '📁 指定项目目录' }}
          </button>
          <button class="btn sm" type="button" @click="openReportModal">
            📝 起草阶段汇报
          </button>
          <button
            v-if="pptEnabled"
            class="btn sm"
            type="button"
            :disabled="isTaskRunning(project ? `ppt:${project.id}` : '')"
            @click="showPptModal = true"
          >
            {{ isTaskRunning(project ? `ppt:${project.id}` : '') ? '⏳ PPT 生成中…' : '📊 生成汇报 PPT' }}
          </button>
          <button v-if="canWrite" class="btn primary sm" type="button" @click="openNewUnitModal">+ 新建活动</button>
          <button class="btn sm" type="button" @click="showExportModal = true">
            导出验收包 (.zip)
          </button>
        </div>
      </div>

      <div
        v-if="!project.has_proposal_doc"
        style="margin: 8px 0; padding: 8px 12px; background: var(--warn-bg); border: 1px solid var(--border); border-radius: 8px;"
        class="row"
      >
        <span style="flex: 1;">⚠️ {{ project.proposal_warning || '该项目尚未上传项目书，请尽快上传以自动解析指标并拆分活动清单。' }}</span>
        <button v-if="canWrite" class="btn primary sm" type="button" :disabled="uploadingProposal" @click="proposalInput?.click()">
          立即上传项目书
        </button>
      </div>

      <!-- 顶部常驻：预算执行 + 指标概况 + 快速筛选 -->
      <div class="project-summary-strip">
        <div class="row" style="justify-content: space-between; gap: 12px;">
          <div style="flex: 1; min-width: 220px;">
            <div class="row" style="justify-content: space-between; font-size: 12px; margin-bottom: 4px;">
              <span>预算执行 {{ budgetRate }}%</span>
              <span>已支 ¥{{ totalSpent.toFixed(2) }} / 总预算 ¥{{ totalBudget.toFixed(2) }}</span>
            </div>
            <div class="progress">
              <div :style="{ width: Math.min(100, Math.max(0, budgetRate)) + '%' }"></div>
            </div>
          </div>
          <div class="row" style="gap: 6px;">
            <span class="badge brand">指标 {{ indicatorSummary.total }} 项</span>
            <span class="badge">场次 {{ indicatorSummary.created }}/{{ indicatorSummary.target }}</span>
            <span class="badge ok">通过 {{ indicatorSummary.approved }}</span>
            <span v-if="ledger?.days_until_end != null" class="badge" :class="(ledger.days_until_end ?? 99) < 30 ? 'warn' : ''">
              距结项 {{ ledger.days_until_end }} 天
            </span>
          </div>
        </div>
        <div class="row" style="gap: 6px; margin-top: 8px;">
          <button
            v-for="c in filterChips"
            :key="c.key"
            type="button"
            class="chip-btn"
            :class="{ active: unitFilter === c.key }"
            @click="unitFilter = c.key"
          >
            {{ c.label }} ({{ c.count }})
          </button>
        </div>
      </div>

      <div class="tabs" style="margin-bottom: 0;">
        <button class="tab-btn" :class="{ active: tab === 'units' }" type="button" @click="tab = 'units'">
          活动清单 ({{ topLevelUnits.length }})
        </button>
        <button class="tab-btn" :class="{ active: tab === 'docs' }" type="button" @click="tab = 'docs'">
          项目级档案 ({{ projDocs.length }})
        </button>
        <button class="tab-btn" :class="{ active: tab === 'ledger' }" type="button" @click="tab = 'ledger'">
          预算与进度
        </button>
        <button class="tab-btn" :class="{ active: tab === 'expenses' }" type="button" @click="tab = 'expenses'">
          财务总台账
        </button>
      </div>
    </section>

    <template v-if="tab === 'units'">
      <div v-if="selectedIds.length" class="card row" style="justify-content: space-between; gap: 8px;">
        <span>已选 <strong>{{ selectedIds.length }}</strong> 项活动</span>
        <div class="row" style="gap: 6px;">
          <button class="btn primary sm" type="button" :disabled="batchBusy" @click="batchAction('submit')">批量提交</button>
          <button v-if="canReview" class="btn sm" type="button" :disabled="batchBusy" @click="batchAction('approve')">批量通过</button>
          <button class="btn ghost sm" type="button" :disabled="batchBusy" @click="selectedIds = []">取消选择</button>
        </div>
      </div>

      <section class="card" style="padding: 0; overflow: hidden;">
        <table class="tbl">
          <thead>
            <tr>
              <th v-if="!isTrashView" style="width: 32px;">
                <input
                  type="checkbox"
                  style="width: auto;"
                  :checked="allSelected"
                  title="全选"
                  @change="toggleSelectAll"
                />
              </th>
              <th>序号</th>
              <th>类型</th>
              <th>标题 / 体检</th>
              <th title="服务实际开展日期（来自服务单元事实卡 occurred_date，留空显示 —）">日期</th>
              <th title="实际参与人数（来自事实卡 actual_count，或按签到表出勤人数汇总）">实到</th>
              <th title="实际决算金额（来自事实卡 settled_amount，或按支出明细汇总）">决算</th>
              <th title="服务单元审阅流转状态（草稿中 / 待督导审阅 / 已通过 / 需修改 / 已归档）">状态</th>
              <th></th>
            </tr>
          </thead>
          <tbody>
            <template v-for="u in topLevelUnits" :key="u.id">
              <tr>
                <td v-if="!isTrashView" style="width: 32px;">
                  <input
                    type="checkbox"
                    style="width: auto;"
                    :checked="selectedIds.includes(u.id)"
                    @change="toggleSelect(u.id)"
                  />
                </td>
                <td class="mono">{{ String(u.seq_no).padStart(2, '0') }}</td>
                <td><span class="badge brand">{{ UNIT_KIND_LABELS[u.unit_kind] || u.unit_kind }}</span></td>
                <td>
                  <button
                    v-if="u.unit_kind === 'group' && (sessionsByParent[u.id] || []).length"
                    class="btn ghost sm"
                    type="button"
                    style="padding: 0 4px;"
                    @click="expandedGroups[u.id] = !expandedGroups[u.id]"
                  >
                    {{ expandedGroups[u.id] ? '▾' : '▸' }}
                  </button>
                  <strong>{{ u.title }}</strong>
                  <span v-if="u.code" class="muted mono" style="margin-left: 6px;">{{ u.code }}</span>
                  <span v-if="u.red_count" class="badge err" style="margin-left: 6px;">红灯 {{ u.red_count }}</span>
                  <span v-if="u.amber_count" class="badge warn" style="margin-left: 6px;">黄灯 {{ u.amber_count }}</span>
                  <span v-if="u.pending_inbox_count" class="badge brand" style="margin-left: 6px;">待确认 {{ u.pending_inbox_count }}</span>
                  <span v-if="u.deleted_at" class="badge muted" style="margin-left: 6px;">回收站</span>
                </td>
                <td>{{ u.occurred_date || '—' }}</td>
                <td>{{ u.actual_count ?? '—' }}</td>
                <td>{{ u.settled_amount != null ? '¥' + Number(u.settled_amount).toFixed(2) : '—' }}</td>
                <td>
                  <span class="badge" :class="WF_LABELS[u.workflow_stage]?.tone || 'muted'">
                    {{ WF_LABELS[u.workflow_stage]?.text || u.workflow_stage }}
                  </span>
                </td>
                <td style="white-space: nowrap;">
                  <router-link v-if="!isTrashView" class="btn sm primary" :to="`/units/${encodeURIComponent(u.id)}`">工作台</router-link>
                  <button
                    v-if="!isTrashView && canWrite"
                    class="btn sm"
                    type="button"
                    style="margin-left: 4px; color: var(--err);"
                    @click="softDeleteUnit(u)"
                  >
                    移入回收站
                  </button>
                  <button
                    v-if="isTrashView && canWrite"
                    class="btn sm primary"
                    type="button"
                    @click="restoreUnitRow(u)"
                  >
                    恢复
                  </button>
                </td>
              </tr>
              <template v-if="u.unit_kind === 'group' && expandedGroups[u.id]">
                <tr v-for="s in (sessionsByParent[u.id] || [])" :key="s.id" style="background: var(--surface-2);">
                  <td v-if="!isTrashView"></td>
                  <td class="mono">↳ S{{ s.session_no }}</td>
                  <td><span class="badge">分节</span></td>
                  <td>{{ s.title }}</td>
                  <td>{{ s.occurred_date || '—' }}</td>
                  <td>{{ s.actual_count ?? '—' }}</td>
                  <td>—</td>
                  <td><span class="badge">{{ WF_LABELS[s.workflow_stage]?.text || s.workflow_stage }}</span></td>
                  <td><router-link class="btn sm" :to="`/units/${encodeURIComponent(s.id)}`">打开</router-link></td>
                </tr>
              </template>
            </template>
            <tr v-if="!topLevelUnits.length">
              <td :colspan="isTrashView ? 8 : 9" class="muted" style="text-align: center; padding: 24px;">
                {{ isTrashView ? '回收站为空' : '暂无符合条件的服务单元，点击右上角「+ 新建活动」开始' }}
              </td>
            </tr>
          </tbody>
        </table>
      </section>
    </template>

    <section v-if="tab === 'docs'" class="card" style="padding: 0; overflow: hidden;">
      <input ref="docUploadInput" type="file" hidden @change="onDocPicked" />
      <table class="tbl">
        <thead>
          <tr><th>序号</th><th>档案名称</th><th>导出目录</th><th>状态</th><th style="text-align: right;">操作</th></tr>
        </thead>
        <tbody>
          <tr v-for="d in projDocs" :key="String(d.key)">
            <td>{{ d.seq }}</td>
            <td>
              <strong>{{ d.name }}</strong>
              <div v-if="docAsset(d)?.orig_filename" class="muted mono">{{ docAsset(d)?.orig_filename }}</div>
            </td>
            <td><span class="badge">{{ d.export_dir }}</span></td>
            <td>
              <span v-if="d.status === 'ok'" class="badge ok">已归档</span>
              <span v-else-if="isDocNa(d)" class="badge muted">不适用</span>
              <span v-else class="badge warn">缺失</span>
            </td>
            <td style="text-align: right; white-space: nowrap;">
              <button class="btn sm" type="button" :disabled="!canWrite" @click="triggerDocUpload(String(d.key))">上传</button>
              <button class="btn sm" type="button" style="margin-left: 4px;" :disabled="!docAsset(d)" @click="downloadDoc(d)">下载</button>
              <button class="btn sm" type="button" style="margin-left: 4px;" :disabled="!canWrite" @click="toggleDocStatus(d)">
                {{ isDocNa(d) ? '恢复适用' : '标为不适用' }}
              </button>
              <button
                class="btn sm"
                type="button"
                style="margin-left: 4px; color: var(--err);"
                :disabled="!canWrite || !canDeleteDoc(d)"
                @click="deleteDoc(d)"
              >
                删除
              </button>
            </td>
          </tr>
          <tr v-if="!projDocs.length"><td colspan="5" class="muted" style="text-align: center; padding: 24px;">暂无项目级档案配置</td></tr>
        </tbody>
      </table>
    </section>

    <section v-if="tab === 'ledger' && ledger" class="stack">
      <div class="card">
        <div class="card-head">
          <h3 class="card-title">预算科目活账本</h3>
          <span class="muted">总预算 ¥{{ ledger.total_budget.toFixed(2) }} · 已支出 ¥{{ ledger.total_spent.toFixed(2) }}（{{ ledger.budget_execution_rate }}%）</span>
        </div>
        <table class="tbl">
          <thead><tr><th>科目</th><th>预算</th><th>已支</th><th>剩余</th><th>执行率</th></tr></thead>
          <tbody>
            <tr v-for="b in ledger.budget_lines" :key="b.category">
              <td><strong>{{ b.category }}</strong></td>
              <td>¥{{ b.planned_amount.toFixed(2) }}</td>
              <td>¥{{ (b.spent_amount ?? 0).toFixed(2) }}</td>
              <td :style="{ color: b.over_budget ? 'var(--err)' : '' }">¥{{ (b.remaining_amount ?? 0).toFixed(2) }}</td>
              <td>{{ b.execution_rate ?? 0 }}%</td>
            </tr>
            <tr v-if="!ledger.budget_lines.length"><td colspan="5" class="muted">尚未配置预算科目</td></tr>
          </tbody>
        </table>
      </div>

      <div class="card">
        <h3 class="card-title" style="margin-bottom: 10px;">量化指标进度</h3>
        <table class="tbl">
          <thead><tr><th>指标名称</th><th>类型</th><th>场次进度</th><th>人次进度</th></tr></thead>
          <tbody>
            <tr v-for="ind in ledger.indicators" :key="ind.id || ind.name">
              <td><strong>{{ ind.name }}</strong></td>
              <td>{{ UNIT_KIND_LABELS[ind.unit_kind] || ind.unit_kind }}</td>
              <td>{{ ind.created_units ?? 0 }} / {{ ind.target_units }}（通过 {{ ind.approved_units ?? 0 }}）</td>
              <td>{{ ind.actual_people ?? 0 }} / {{ ind.target_people }}（{{ ind.people_rate ?? 0 }}%）</td>
            </tr>
            <tr v-if="!ledger.indicators.length"><td colspan="4" class="muted">尚未配置量化指标</td></tr>
          </tbody>
        </table>
      </div>
    </section>

    <section v-if="tab === 'expenses'" class="stack">
      <div class="grid-4">
        <div class="card">
          <div class="muted">项目支出总额</div>
          <div class="kpi-num">¥{{ (expenses?.total_amount ?? 0).toFixed(2) }}</div>
          <div class="muted">共 {{ expenses?.count ?? 0 }} 笔（含活动支出与非活动支出）</div>
        </div>
        <div class="card">
          <div class="muted">未报销</div>
          <div class="kpi-num" style="color: var(--warn);">¥{{ (expenses?.by_status?.unclaimed ?? 0).toFixed(2) }}</div>
        </div>
        <div class="card">
          <div class="muted">已提单</div>
          <div class="kpi-num" style="color: var(--brand);">¥{{ (expenses?.by_status?.submitted ?? 0).toFixed(2) }}</div>
        </div>
        <div class="card">
          <div class="muted">已打款</div>
          <div class="kpi-num" style="color: var(--ok);">¥{{ (expenses?.by_status?.paid ?? 0).toFixed(2) }}</div>
        </div>
      </div>

      <div class="card" style="padding: 0; overflow-x: auto;">
        <div class="card-head" style="padding: 12px 14px 0; margin: 0;">
          <h3 class="card-title">财务总台账</h3>
          <button v-if="canWrite" class="btn primary sm" type="button" @click="openExpenseModal">+ 记一笔非活动支出</button>
        </div>
        <table class="tbl">
          <thead>
            <tr>
              <th>范围</th>
              <th>所属活动 / 说明</th>
              <th>支出项目</th>
              <th>预算科目</th>
              <th>金额</th>
              <th>发生日期</th>
              <th>报销状态</th>
              <th>备注 / 票号</th>
              <th style="text-align: right;">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in (expenses?.items || [])" :key="`${item.scope}-${item.id}`">
              <td>
                <span class="badge" :class="item.scope === 'project' ? 'brand' : 'muted'">
                  {{ item.scope === 'project' ? '非活动支出' : '活动支出' }}
                </span>
              </td>
              <td>{{ item.scope === 'project' ? '项目公共 / 非活动支出' : (item.unit_title || '—') }}</td>
              <td><strong>{{ item.item_name }}</strong></td>
              <td>{{ item.budget_category || '—' }}</td>
              <td>¥{{ Number(item.amount || 0).toFixed(2) }}</td>
              <td>{{ item.incurred_date || '—' }}</td>
              <td>
                <select
                  :value="item.reimbursement_status || 'unclaimed'"
                  :disabled="!canWrite"
                  style="width: 100px;"
                  @change="changeExpenseStatus(item, $event)"
                >
                  <option value="unclaimed">未报销</option>
                  <option value="submitted">已提单</option>
                  <option value="paid">已打款</option>
                </select>
              </td>
              <td class="muted">{{ item.note || '—' }}</td>
              <td style="text-align: right; white-space: nowrap;">
                <button
                  v-if="item.scope === 'project' && canWrite"
                  class="btn sm"
                  type="button"
                  style="color: var(--err);"
                  @click="deleteExpense(item)"
                >
                  删除
                </button>
                <span v-else class="muted">—</span>
              </td>
            </tr>
            <tr v-if="!(expenses?.items || []).length">
              <td colspan="9" class="muted" style="text-align: center; padding: 24px;">暂无支出记录</td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- 新建服务单元 -->
    <div v-if="showNewUnit" class="modal-mask" @click.self="closeNewUnitModal">
      <div class="modal-box">
        <div class="card-head" style="margin: 0;">
          <h3 class="card-title">新建服务单元</h3>
          <button class="btn ghost sm" type="button" @click="closeNewUnitModal">×</button>
        </div>
        <div class="form-grid">
          <label class="field">
            <span>单元类型</span>
            <select v-model="nuKind">
              <option value="activity">单场社区活动</option>
              <option value="group">连续小组（自动建分节）</option>
              <option value="case">专业个案（自动脱敏套表）</option>
            </select>
          </label>
          <label class="field">
            <span>关联指标</span>
            <select v-model="nuIndicator">
              <option value="">暂不关联</option>
              <option v-for="i in indicators" :key="i.id" :value="i.id">{{ i.name }}</option>
            </select>
          </label>
        </div>
        <label class="field"><span>标题 *</span><input v-model="nuTitle" placeholder="例如：端午香囊手工 / 银龄互助小组" /></label>
        <div class="form-grid">
          <label class="field"><span>举办日期</span><input v-model="nuDate" type="date" /></label>
          <label v-if="nuKind === 'group'" class="field"><span>小组节数</span><input v-model.number="nuSessions" type="number" min="1" max="20" /></label>
          <label v-if="nuKind === 'case'" class="field"><span>案主化名</span><input v-model="nuPseudo" placeholder="例如：王阿姨（化名）" /></label>
        </div>

        <div v-if="nuKind === 'group' || nuKind === 'case'" class="stack" style="gap: 6px;">
          <div class="muted" style="font-size: 12px;">
            {{ nuKind === 'group' ? '从通讯录选择小组成员（可多选）' : '从通讯录关联案主（单选）' }}
          </div>
          <div class="row" style="gap: 6px;">
            <input
              v-model="nuPeopleQuery"
              style="flex: 1;"
              placeholder="搜姓名 / 楼栋 / 电话尾号…"
              @keyup.enter="searchNuPeople"
            />
            <button class="btn sm" type="button" :disabled="nuPeopleLoading" @click="searchNuPeople">
              {{ nuPeopleLoading ? '搜索中…' : '搜索' }}
            </button>
          </div>
          <div v-if="nuKind === 'group' && nuSelectedMembers.length" class="row" style="gap: 4px; flex-wrap: wrap;">
            <span v-for="m in nuSelectedMembers" :key="m.id" class="badge brand" style="gap: 4px;">
              {{ m.name }}
              <button
                type="button"
                style="border: none; background: transparent; color: inherit; cursor: pointer; padding: 0 2px;"
                @click="nuSelectedMembers = nuSelectedMembers.filter((x) => x.id !== m.id)"
              >×</button>
            </span>
          </div>
          <div v-if="nuKind === 'case' && nuCasePerson" class="row" style="gap: 6px;">
            <span class="badge brand">案主：{{ nuCasePerson.name }}</span>
            <button class="btn ghost sm" type="button" style="padding: 0 4px;" @click="nuCasePerson = null">清除</button>
          </div>
          <div
            v-if="nuPeopleOptions.length"
            class="stack"
            style="gap: 4px; max-height: 150px; overflow-y: auto; border: 1px solid var(--border); border-radius: 8px; padding: 6px;"
          >
            <button
              v-for="p in nuPeopleOptions.slice(0, 20)"
              :key="String(p.id)"
              class="btn ghost sm"
              type="button"
              style="justify-content: space-between; width: 100%;"
              @click="pickNuPerson(p)"
            >
              <span class="nav-ellipsis">{{ p.name }} · {{ p.category_label || p.category || '居民' }} · {{ p.address_building || '—' }}</span>
              <span class="badge brand">
                {{
                  nuKind === 'group'
                    ? (isNuMemberSelected(Number(p.id)) ? '已选' : '选择')
                    : (nuCasePerson?.id === Number(p.id) ? '已选' : '选择')
                }}
              </span>
            </button>
          </div>
          <div v-else-if="!nuPeopleLoading" class="muted" style="font-size: 12px;">没有匹配的人员</div>
        </div>

        <div class="row" style="justify-content: flex-end;">
          <button class="btn" type="button" @click="closeNewUnitModal">取消</button>
          <button class="btn primary" type="button" @click="createUnit">创建并进入</button>
        </div>
      </div>
    </div>

    <!-- 起草阶段汇报弹窗 -->
    <div v-if="showReportModal" class="modal-mask" @click.self="showReportModal = false">
      <div class="modal-box">
        <div class="card-head" style="margin: 0;">
          <h3 class="card-title">📝 起草阶段汇报</h3>
          <button class="btn ghost sm" type="button" @click="showReportModal = false">×</button>
        </div>
        <div class="muted">按当前项目数据一键起草 Word / Excel 汇报文件，生成后自动开始下载。</div>
        <label class="field">
          <span>汇报类型 *</span>
          <select v-model="reportForm.report_kind">
            <option v-for="o in REPORT_KIND_OPTIONS" :key="o.value" :value="o.value">
              {{ o.label }}（.{{ o.ext }}）
            </option>
          </select>
        </label>
        <label class="field">
          <span>标题（可选）</span>
          <input v-model="reportForm.title" placeholder="留空则使用默认标题" />
        </label>
        <div class="form-grid">
          <label class="field"><span>开始日期（可选）</span><input v-model="reportForm.date_start" type="date" /></label>
          <label class="field"><span>结束日期（可选）</span><input v-model="reportForm.date_end" type="date" /></label>
        </div>
        <label class="row" style="gap: 6px; font-size: 12.5px;">
          <input v-model="reportForm.save_as_deliverable" type="checkbox" style="width: auto;" />
          <span>同步归档到项目级档案</span>
        </label>
        <div class="row" style="justify-content: flex-end;">
          <button class="btn" type="button" @click="showReportModal = false">取消</button>
          <button class="btn primary" type="button" :disabled="reportBusy" @click="generateReport">
            {{ reportBusy ? '⏳ 正在起草…' : '生成并下载' }}
          </button>
        </div>
      </div>
    </div>

    <!-- 导出阶段验收包弹窗 -->
    <div v-if="showExportModal" class="modal-mask" @click.self="showExportModal = false">
      <div class="modal-box">
        <div class="card-head" style="margin: 0;">
          <h3 class="card-title">导出阶段验收包 (.zip)</h3>
          <button class="btn ghost sm" type="button" @click="showExportModal = false">×</button>
        </div>
        <div class="muted">起止日期可选；留空则导出全部活动与项目级档案。</div>
        <div class="form-grid">
          <label class="field"><span>开始日期（date_start）</span><input v-model="exportForm.date_start" type="date" /></label>
          <label class="field"><span>结束日期（date_end）</span><input v-model="exportForm.date_end" type="date" /></label>
        </div>
        <div class="row" style="justify-content: flex-end;">
          <button class="btn" type="button" @click="showExportModal = false">取消</button>
          <button class="btn primary" type="button" :disabled="exportBusy" @click="exportPack">
            {{ exportBusy ? '⏳ 正在打包…' : '开始导出' }}
          </button>
        </div>
      </div>
    </div>

    <!-- 编辑项目弹窗 -->
    <div v-if="showEditProject" class="modal-mask" @click.self="showEditProject = false">
      <div class="modal-box">
        <div class="card-head" style="margin: 0;">
          <h3 class="card-title">编辑项目</h3>
          <button class="btn ghost sm" type="button" @click="showEditProject = false">×</button>
        </div>
        <label class="field"><span>项目全称 *</span><input v-model="editForm.name" /></label>
        <div class="form-grid">
          <label class="field"><span>项目简称</span><input v-model="editForm.short_name" /></label>
          <label class="field"><span>项目状态</span>
            <select v-model="editForm.status">
              <option v-for="o in statusOptions" :key="o.value" :value="o.value">{{ o.label }}</option>
            </select>
          </label>
          <label class="field"><span>合同开始日期</span><input v-model="editForm.period_start" type="date" /></label>
          <label class="field"><span>合同结束日期</span><input v-model="editForm.period_end" type="date" /></label>
          <label class="field"><span>总预算（元）</span><input v-model="editForm.total_budget" type="number" min="0" step="0.01" /></label>
        </div>
        <div class="row" style="justify-content: flex-end;">
          <button class="btn" type="button" @click="showEditProject = false">取消</button>
          <button class="btn primary" type="button" :disabled="savingProject" @click="saveProjectEdit">
            {{ savingProject ? '保存中…' : '保存' }}
          </button>
        </div>
      </div>
    </div>

    <!-- 记一笔非活动支出 -->
    <div v-if="showExpenseModal" class="modal-mask" @click.self="showExpenseModal = false">
      <div class="modal-box">
        <div class="card-head" style="margin: 0;">
          <h3 class="card-title">记一笔非活动支出</h3>
          <button class="btn ghost sm" type="button" @click="showExpenseModal = false">×</button>
        </div>
        <div class="form-grid">
          <label class="field">
            <span>预算科目 *</span>
            <select v-model="expenseForm.budget_category">
              <option v-for="c in PROJECT_EXPENSE_CATEGORIES" :key="c" :value="c">{{ c }}</option>
            </select>
          </label>
          <label class="field"><span>发生日期</span><input v-model="expenseForm.incurred_date" type="date" /></label>
        </div>
        <label class="field"><span>支出项目 *</span><input v-model="expenseForm.item_name" placeholder="例如：项目督导费 / 6 月社保" /></label>
        <div class="form-grid">
          <label class="field"><span>金额（元）*</span><input v-model="expenseForm.amount" type="number" min="0" step="0.01" /></label>
          <label class="field">
            <span>报销状态</span>
            <select v-model="expenseForm.reimbursement_status">
              <option value="unclaimed">未报销</option>
              <option value="submitted">已提单</option>
              <option value="paid">已打款</option>
            </select>
          </label>
        </div>
        <label class="field"><span>备注</span><input v-model="expenseForm.note" placeholder="可选，例如凭证号或说明" /></label>
        <div class="row" style="justify-content: flex-end;">
          <button class="btn" type="button" @click="showExpenseModal = false">取消</button>
          <button class="btn primary" type="button" :disabled="expenseSaving" @click="createExpense">
            {{ expenseSaving ? '保存中…' : '保存' }}
          </button>
        </div>
      </div>
    </div>
  </div>

  <ProjectPptModal
    v-if="project"
    v-model="showPptModal"
    :project="project"
  />
</template>
