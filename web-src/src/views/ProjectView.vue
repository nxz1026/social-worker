<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { apiDownloadUrl, apiFetch } from '@/api/http';
import { UNIT_KIND_LABELS, WF_LABELS } from '@/api/constants';
import { hasSwHost } from '@/api/swHost';
import { v7Api, type BudgetLine, type IndicatorItem, type ProjectLedger, type ProjectSummary, type ServiceUnit } from '@/api/v7';
import { canWrite, toast } from '@/stores/session';
import { getStored, projectLocalDirKey, setStored } from '@/stores/storage';
import { isTaskRunning } from '@/stores/tasks';
import ProjectPptModal from '@/components/ProjectPptModal.vue';

const route = useRoute();
const router = useRouter();
const tab = ref<'units' | 'docs' | 'ledger'>('units');
const project = ref<ProjectSummary | null>(null);
const units = ref<ServiceUnit[]>([]);
const budgetLines = ref<BudgetLine[]>([]);
const indicators = ref<IndicatorItem[]>([]);
const projDocs = ref<Array<Record<string, unknown>>>([]);
const ledger = ref<ProjectLedger | null>(null);
const expandedGroups = ref<Record<string, boolean>>({});

const showNewUnit = ref(false);
const proposalInput = ref<HTMLInputElement | null>(null);
const uploadingProposal = ref(false);
const nuKind = ref<'activity' | 'group' | 'case'>('activity');
const nuTitle = ref('');
const nuSessions = ref(5);
const nuDate = ref('');
const nuPseudo = ref('');
const nuIndicator = ref('');

const pptEnabled = ref(true);

const topLevelUnits = computed(() => units.value.filter((u) => !u.parent_unit_id));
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
    const res = await v7Api.getProject(pid);
    project.value = res.project;
    units.value = res.units || [];
    budgetLines.value = res.budget_lines || [];
    indicators.value = res.indicators || [];
    projDocs.value = res.project_deliverables || [];
    ledger.value = res.ledger;
  } catch (err) {
    toast(err instanceof Error ? err.message : '加载项目失败', 'err');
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
    if (nuKind.value === 'group') payload.session_count = Number(nuSessions.value || 5);
    if (nuKind.value === 'case') payload.case_pseudonym = nuPseudo.value.trim() || '案主（化名）';
    const res = await v7Api.createUnit(project.value.id, payload);
    showNewUnit.value = false;
    nuTitle.value = '';
    nuDate.value = '';
    nuPseudo.value = '';
    toast('创建成功', 'ok');
    await load();
    const targetId = res.unit?.id || res.group?.id;
    if (targetId) router.push(`/units/${encodeURIComponent(targetId)}`);
  } catch (err) {
    toast(err instanceof Error ? err.message : '创建失败', 'err');
  }
}

interface ExportPackJob {
  job_id: string;
  status: string;
  filename?: string;
  download_url?: string;
  error?: string;
}

const exportBusy = ref(false);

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
    const created = await apiFetch<ExportPackJob>(
      `/v7/projects/${encodeURIComponent(pid)}/export-pack/jobs`,
      { method: 'POST' },
    );
    const jid = String(created.job_id || '');
    if (!jid) throw new Error('导出任务创建失败，未返回任务编号');
    let job = created;
    for (let i = 0; i < 120; i += 1) {
      if (job.status === 'ready') break;
      if (job.status === 'failed') {
        throw new Error(job.error ? `打包失败：${job.error}` : '打包失败，请稍后重试');
      }
      await new Promise((resolve) => window.setTimeout(resolve, 1500));
      job = await apiFetch<ExportPackJob>(
        `/v7/projects/${encodeURIComponent(pid)}/export-pack/jobs/${encodeURIComponent(jid)}`,
      );
    }
    if (job.status !== 'ready') throw new Error('打包超时，请稍后重试');
    const dlPath = normalizeDownloadPath(
      job.download_url || `/v7/projects/${encodeURIComponent(pid)}/export-pack/jobs/${encodeURIComponent(jid)}/download`,
    );
    await apiDownloadUrl(dlPath, job.filename || `${project.value.short_name || project.value.slug}-验收包.zip`);
    toast('验收包已开始下载', 'ok');
  } catch (err) {
    toast(err instanceof Error ? err.message : '导出失败，请稍后重试', 'err');
  } finally {
    exportBusy.value = false;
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
          <button
            v-if="pptEnabled"
            class="btn sm"
            type="button"
            :disabled="isTaskRunning(project ? `ppt:${project.id}` : '')"
            @click="showPptModal = true"
          >
            {{ isTaskRunning(project ? `ppt:${project.id}` : '') ? '⏳ PPT 生成中…' : '📊 生成汇报 PPT' }}
          </button>
          <button v-if="canWrite" class="btn primary sm" type="button" @click="showNewUnit = true">+ 新建活动</button>
          <button class="btn sm" type="button" :disabled="exportBusy" @click="exportPack">
            {{ exportBusy ? '⏳ 正在打包…' : '导出整项目验收包 (.zip)' }}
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
      </div>
    </section>

    <section v-if="tab === 'units'" class="card" style="padding: 0; overflow: hidden;">
      <table class="tbl">
        <thead>
          <tr>
            <th>序号</th>
            <th>类型</th>
            <th>标题</th>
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
              </td>
              <td>{{ u.occurred_date || '—' }}</td>
              <td>{{ u.actual_count ?? '—' }}</td>
              <td>{{ u.settled_amount != null ? '¥' + Number(u.settled_amount).toFixed(2) : '—' }}</td>
              <td>
                <span class="badge" :class="WF_LABELS[u.workflow_stage]?.tone || 'muted'">
                  {{ WF_LABELS[u.workflow_stage]?.text || u.workflow_stage }}
                </span>
              </td>
              <td><router-link class="btn sm primary" :to="`/units/${encodeURIComponent(u.id)}`">工作台</router-link></td>
            </tr>
            <template v-if="u.unit_kind === 'group' && expandedGroups[u.id]">
              <tr v-for="s in (sessionsByParent[u.id] || [])" :key="s.id" style="background: var(--surface-2);">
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
          <tr v-if="!topLevelUnits.length"><td colspan="8" class="muted" style="text-align: center; padding: 24px;">暂无服务单元，点击右上角「+ 新建服务」开始</td></tr>
        </tbody>
      </table>
    </section>

    <section v-if="tab === 'docs'" class="card" style="padding: 0; overflow: hidden;">
      <table class="tbl">
        <thead><tr><th>序号</th><th>档案名称</th><th>导出目录</th><th>状态</th></tr></thead>
        <tbody>
          <tr v-for="d in projDocs" :key="String(d.key)">
            <td>{{ d.seq }}</td>
            <td><strong>{{ d.name }}</strong></td>
            <td><span class="badge">{{ d.export_dir }}</span></td>
            <td><span class="badge" :class="d.status === 'ok' ? 'ok' : 'warn'">{{ d.status === 'ok' ? '已归档' : '缺失' }}</span></td>
          </tr>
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

    <div v-if="showNewUnit" class="modal-mask" @click.self="showNewUnit = false">
      <div class="modal-box">
        <div class="card-head" style="margin: 0;">
          <h3 class="card-title">新建服务单元</h3>
          <button class="btn ghost sm" type="button" @click="showNewUnit = false">×</button>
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
        <div class="row" style="justify-content: flex-end;">
          <button class="btn" type="button" @click="showNewUnit = false">取消</button>
          <button class="btn primary" type="button" @click="createUnit">创建并进入</button>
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
