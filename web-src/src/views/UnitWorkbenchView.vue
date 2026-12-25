<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue';
import { useRoute } from 'vue-router';
import { apiDownloadUrl } from '@/api/http';
import { fetchAuthenticatedPreviewUrl, revokeAllPreviewUrls } from '@/api/blobPreview';
import { BUDGET_CATEGORIES, PULSE_PACKS, UNIT_KIND_LABELS, WF_LABELS } from '@/api/constants';
import { exportUnitToLocal, hasSwHost, notifyPet, openDeliverableInWps } from '@/api/swHost';
import { v7Api, type AssetItem, type DeliverableItem, type UnitExpense, type UnitWorkspace } from '@/api/v7';
import { canWrite, isAdmin, session, toast } from '@/stores/session';

const route = useRoute();
const ws = ref<UnitWorkspace | null>(null);
const loading = ref(true);
const busy = ref('');
const dragging = ref(false);
const factCollapsed = ref(false);
const editingTitle = ref(false);
const titleDraft = ref('');
const noteInput = ref('');
const fileInput = ref<HTMLInputElement | null>(null);
const previewAsset = ref<AssetItem | null>(null);
const previewUrls = ref<Record<string, string>>({});

async function ensurePreviewUrl(aid: string) {
  if (!aid || previewUrls.value[aid]) return;
  try {
    const url = await fetchAuthenticatedPreviewUrl(aid);
    if (url) previewUrls.value = { ...previewUrls.value, [aid]: url };
  } catch {
    /* ignore */
  }
}

async function deleteAsset(aid: string) {
  if (!ws.value) return;
  try {
    await v7Api.deleteUnitAsset(ws.value.unit.id, aid);
    if (previewAsset.value?.id === aid) previewAsset.value = null;
    toast('已移除/解绑该资产并刷新体检', 'ok');
    await load();
  } catch (err) {
    toast(err instanceof Error ? err.message : '移除资产失败', 'err');
  }
}

function onHostAutoSynced() {
  toast('WPS 文档已自动同步回工作台，正在刷新版本…', 'ok');
  load();
}

function onHostDeliverableConflict(ev: Event) {
  const detail = (ev as CustomEvent<{ filename?: string; message?: string }>).detail;
  toast(`《${detail?.filename || '文档'}》存在远端冲突：${detail?.message || '已暂停自动回传'}`, 'err');
}

const factsForm = ref({
  occurred_date: '',
  time_range: '',
  location: '',
  target_audience: '',
  expected_count: '' as string | number,
  actual_count: '' as string | number,
  volunteer_count: '' as string | number,
  questionnaire_count: '' as string | number,
  satisfaction_score: '' as string | number,
  planned_budget: '' as string | number,
  settled_amount: '' as string | number,
});
const expensesDraft = ref<UnitExpense[]>([]);
const rejectComment = ref('');
const showReject = ref(false);

const unitId = computed(() => String(route.params.unitId || ''));
const expenseTotal = computed(() =>
  expensesDraft.value.reduce((acc, it) => acc + Number(it.amount || 0), 0),
);
const nonConsumableNames = computed(() =>
  expensesDraft.value
    .filter((e) => !e.is_consumable && e.item_name.trim())
    .map((e) => e.item_name.trim()),
);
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

function syncFormsFromWs(data: UnitWorkspace) {
  titleDraft.value = data.unit.title;
  const f = data.facts;
  factsForm.value = {
    occurred_date: f.occurred_date || '',
    time_range: f.time_range || '',
    location: f.location || '',
    target_audience: f.target_audience || '',
    expected_count: f.expected_count ?? '',
    actual_count: f.actual_count ?? '',
    volunteer_count: f.volunteer_count ?? '',
    questionnaire_count: f.questionnaire_count ?? '',
    satisfaction_score: f.satisfaction_score ?? '',
    planned_budget: f.planned_budget ?? '',
    settled_amount: f.settled_amount ?? '',
  };
  expensesDraft.value = (data.expenses || []).map((e) => ({ ...e }));
  factCollapsed.value = data.unit.workflow_stage === 'approved';
}

async function load() {
  if (!unitId.value) return;
  loading.value = true;
  try {
    const data = await v7Api.getUnit(unitId.value);
    ws.value = data;
    session.activeUnitId = data.unit.id;
    syncFormsFromWs(data);
    for (const a of data.assets || []) {
      if (a.media_kind === 'photo') ensurePreviewUrl(a.id);
    }
  } catch (err) {
    toast(err instanceof Error ? err.message : '加载工作台失败', 'err');
  } finally {
    loading.value = false;
  }
}

async function saveTitle() {
  if (!ws.value || !titleDraft.value.trim()) {
    editingTitle.value = false;
    return;
  }
  try {
    await v7Api.updateUnit(ws.value.unit.id, { title: titleDraft.value.trim() });
    editingTitle.value = false;
    toast('标题已更新（编号与关联不断链）', 'ok');
    await load();
  } catch (err) {
    toast(err instanceof Error ? err.message : '改名失败', 'err');
  }
}

async function saveFacts() {
  if (!ws.value) return;
  busy.value = 'facts';
  try {
    const toNum = (v: string | number) => (v === '' || v == null ? null : Number(v));
    await v7Api.patchFacts(ws.value.unit.id, {
      occurred_date: factsForm.value.occurred_date,
      time_range: factsForm.value.time_range,
      location: factsForm.value.location,
      target_audience: factsForm.value.target_audience,
      expected_count: toNum(factsForm.value.expected_count),
      actual_count: toNum(factsForm.value.actual_count),
      volunteer_count: toNum(factsForm.value.volunteer_count),
      questionnaire_count: toNum(factsForm.value.questionnaire_count),
      satisfaction_score: toNum(factsForm.value.satisfaction_score),
      planned_budget: toNum(factsForm.value.planned_budget),
      settled_amount: toNum(factsForm.value.settled_amount),
      expenses: expensesDraft.value.filter((e) => e.item_name.trim()),
    });
    toast('事实卡与支出明细已保存', 'ok');
    await load();
  } catch (err) {
    toast(err instanceof Error ? err.message : '保存失败', 'err');
  } finally {
    busy.value = '';
  }
}

function addExpenseRow() {
  expensesDraft.value.push({
    budget_category: '活动物资费',
    item_name: '',
    spec: '',
    quantity: 1,
    unit_price: 0,
    amount: 0,
    is_consumable: false,
  });
}

async function submitNote() {
  if (!ws.value || !noteInput.value.trim()) return;
  try {
    await v7Api.uploadInbox(ws.value.unit.id, [], noteInput.value.trim(), false);
    noteInput.value = '';
    toast('已投喂至收件箱，请确认采纳', 'ok');
    await load();
  } catch (err) {
    toast(err instanceof Error ? err.message : '录入失败', 'err');
  }
}

async function handleFiles(files: FileList | File[]) {
  if (!ws.value || !files.length) return;
  busy.value = 'inbox';
  notifyPet('thinking', '正在智能归档材料…');
  try {
    const res = await v7Api.uploadInbox(ws.value.unit.id, Array.from(files), '', false);
    toast(`已分拣 ${res.items.length} 项到收件箱`, 'ok');
    notifyPet('celebrate', '材料归档完成！');
    await load();
  } catch (err) {
    toast(err instanceof Error ? err.message : '上传分拣失败', 'err');
    notifyPet('rescue', '归档失败，请重试');
  } finally {
    busy.value = '';
  }
}

function onDrop(ev: DragEvent) {
  dragging.value = false;
  if (ev.dataTransfer?.files?.length) handleFiles(ev.dataTransfer.files);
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

async function runPack(packKind: string) {
  if (!ws.value) return;
  busy.value = packKind;
  notifyPet('thinking', '正在生成活动文档包…');
  try {
    const res = await v7Api.runPack(ws.value.unit.id, packKind, { de_ai: true });
    const skipped = (res.result.skipped_wps_edited as string[]) || [];
    if (skipped.length) {
      toast(`已生成，并跳过保护 WPS 精修稿：${skipped.join('、')}`, 'warn');
    } else {
      toast('阶段材料包已同源生成', 'ok');
    }
    notifyPet('celebrate', '文档包生成完成！');
    await load();
  } catch (err) {
    toast(err instanceof Error ? err.message : '生成失败', 'err');
    notifyPet('rescue', '生成遇到异常，请检查提示');
  } finally {
    busy.value = '';
  }
}

async function togglePhotoTag(asset: AssetItem, tag: string) {
  const cur = new Set(asset.extracted_meta?.matched_items || []);
  if (cur.has(tag)) cur.delete(tag);
  else cur.add(tag);
  try {
    await v7Api.updateAssetTags(asset.id, Array.from(cur));
    await load();
  } catch (err) {
    toast(err instanceof Error ? err.message : '更新标签失败', 'err');
  }
}

async function dismissAmber(ruleCode: string, fp = '') {
  if (!ws.value) return;
  try {
    await v7Api.dismissAudit(ws.value.unit.id, ruleCode, fp, '已核实无误');
    toast('已忽略该黄灯提醒', 'ok');
    await load();
  } catch (err) {
    toast(err instanceof Error ? err.message : '忽略失败', 'err');
  }
}

async function matchPhotos() {
  if (!ws.value) return;
  busy.value = 'match';
  notifyPet('thinking', '正在匹配活动照片…');
  try {
    const res = await v7Api.matchPhotos(ws.value.unit.id);
    const fb = res.match.used_fallback ? '（已降级本地 OCR）' : '';
    toast(`九宫格闭卷找图完成${fb}`, 'ok');
    notifyPet('celebrate', '照片匹配完成！');
    await load();
  } catch (err) {
    toast(err instanceof Error ? err.message : '找图失败', 'err');
    notifyPet('rescue', '照片匹配异常');
  } finally {
    busy.value = '';
  }
}

async function doWorkflow(action: 'submit' | 'approve' | 'reject' | 'reopen', comment = '') {
  if (!ws.value) return;
  if (action === 'submit' && (ws.value.audit?.red_lights || []).length > 0) {
    notifyPet('scold', '还有红灯未解决，先修完再提交哦');
    toast('当前存在阻断提交的红灯项，请先修复后再提交', 'warn');
    return;
  }
  try {
    await v7Api.workflow(ws.value.unit.id, action, comment);
    showReject.value = false;
    rejectComment.value = '';
    toast('状态已更新', 'ok');
    if (action === 'submit' || action === 'approve') {
      notifyPet('celebrate', '流程状态已更新！');
    }
    await load();
  } catch (err) {
    toast(err instanceof Error ? err.message : '流转失败', 'err');
    if ((ws.value.audit?.red_lights || []).length > 0) {
      notifyPet('scold', '还有红灯未解决，先修完再提交哦');
    }
  }
}

async function openWps(key: string) {
  if (!ws.value) return;
  const dlv = dlvByKey.value[key];
  const aid = dlv?.current_asset_id;
  if (!aid) {
    toast('该材料尚未生成，请先点击对应脉冲包按钮', 'warn');
    return;
  }
  const asset = assetById.value[aid];
  try {
    await openDeliverableInWps({
      unitId: ws.value.unit.id,
      projectId: ws.value.project.id,
      deliverableKey: key,
      assetId: aid,
      filename: asset?.orig_filename || `${key}.docx`,
      expectedSha256: asset?.sha256,
    });
    toast('已拉起本地 WPS（保存后自动回传并上精修锁）', 'ok');
  } catch (err) {
    toast(err instanceof Error ? err.message : '当前为浏览器模式，可点预览或下载', 'warn');
  }
}

async function rollback(key: string) {
  if (!ws.value) return;
  try {
    await v7Api.rollbackDeliverable(ws.value.unit.id, key);
    toast('已回滚至上一版本', 'ok');
    notifyPet('rescue', '已安全回滚到上一版本');
    await load();
  } catch (err) {
    toast(err instanceof Error ? err.message : '回滚失败', 'err');
  }
}

async function exportZip() {
  if (!ws.value) return;
  try {
    await apiDownloadUrl(
      `/v7/units/${encodeURIComponent(ws.value.unit.id)}/export-zip`,
      `${ws.value.unit.title}.zip`,
    );
    toast('活动包已开始下载', 'ok');
  } catch (err) {
    toast(err instanceof Error ? err.message : '导出失败', 'err');
  }
}

async function exportLocal() {
  if (!ws.value) return;
  try {
    await exportUnitToLocal(ws.value.unit.id, 'desktop');
    toast('已导出标准目录到本地桌面', 'ok');
  } catch (err) {
    toast(err instanceof Error ? err.message : '导出失败', 'warn');
  }
}

function previewUrlOf(aid: string): string {
  return previewUrls.value[aid] || '';
}

watch(previewAsset, (a) => {
  if (a?.id) ensurePreviewUrl(a.id);
});

function isOutOfSync(dlv: DeliverableItem | undefined): boolean {
  if (!dlv || !ws.value || dlv.based_on_facts_rev == null) return false;
  return dlv.based_on_facts_rev < ws.value.facts.facts_rev;
}

watch(unitId, load);
watch(
  () => session.unitRefreshTick,
  () => {
    if (session.unitRefreshTarget === unitId.value) load();
  },
);
onMounted(() => {
  load();
  window.addEventListener('sw-host:file-auto-synced', onHostAutoSynced);
  window.addEventListener('sw-host:deliverable-conflict', onHostDeliverableConflict);
});
onUnmounted(() => {
  if (session.activeUnitId === unitId.value) session.activeUnitId = '';
  window.removeEventListener('sw-host:file-auto-synced', onHostAutoSynced);
  window.removeEventListener('sw-host:deliverable-conflict', onHostDeliverableConflict);
  revokeAllPreviewUrls();
  previewUrls.value = {};
});
</script>

<template>
  <div v-if="loading && !ws" class="muted" style="padding: 32px; text-align: center;">正在加载三脉冲工作台…</div>
  <div v-else-if="ws" class="stack">
    <!-- 顶部状态头与红黄灯体检条 -->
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
              <h2 style="margin: 0; font-size: 20px; cursor: pointer;" title="点击内联改名（不断链）" @click="canWrite && (editingTitle = true)">
                {{ ws.unit.title }}
              </h2>
            </template>
            <span class="badge brand">{{ UNIT_KIND_LABELS[ws.unit.unit_kind] || ws.unit.unit_kind }}</span>
            <span v-if="ws.unit.code" class="badge mono">{{ ws.unit.code }}</span>
            <span class="badge" :class="WF_LABELS[ws.unit.workflow_stage]?.tone || 'muted'">
              {{ WF_LABELS[ws.unit.workflow_stage]?.text || ws.unit.workflow_stage }}
            </span>
            <span class="badge">事实 v{{ ws.facts.facts_rev }}</span>
          </div>
        </div>

        <div class="row">
          <button v-if="canWrite && (ws.unit.workflow_stage === 'draft' || ws.unit.workflow_stage === 'changes_requested')" class="btn primary sm" type="button" @click="doWorkflow('submit')">
            提交督导审阅
          </button>
          <template v-if="isAdmin && ws.unit.workflow_stage === 'submitted'">
            <button class="btn primary sm" type="button" @click="doWorkflow('approve')">督导通过</button>
            <button class="btn danger sm" type="button" @click="showReject = true">驳回批注</button>
          </template>
          <button v-if="canWrite && (ws.unit.workflow_stage === 'approved' || ws.unit.workflow_stage === 'submitted')" class="btn ghost sm" type="button" @click="doWorkflow('reopen')">
            退回草稿
          </button>
          <button class="btn sm" type="button" @click="exportZip">导出活动包 (.zip)</button>
          <button v-if="hasSwHost()" class="btn sm" type="button" @click="exportLocal">导出到桌面</button>
        </div>
      </div>

      <div v-if="ws.unit.workflow_stage === 'changes_requested' && ws.unit.workflow_note" class="light-box red">
        <div><b>督导批注（{{ ws.unit.workflow_by || '督导' }}）：</b>{{ ws.unit.workflow_note }}</div>
      </div>

      <!-- 红灯（阻断提交） -->
      <div v-for="r in ws.audit.red_lights" :key="r.rule_code" class="light-box red">
        <div class="row" style="justify-content: space-between;">
          <span>🔴 <strong>{{ r.title }}</strong> — {{ r.detail }}</span>
          <span class="badge err">阻断提交</span>
        </div>
      </div>

      <!-- 黄灯（软提醒，绝不阻断提交） -->
      <div v-for="a in ws.audit.amber_lights" :key="a.rule_code" class="light-box amber">
        <div class="row" style="justify-content: space-between;">
          <div>
            <span>🟡 <strong>{{ a.title }}</strong></span>
            <div class="muted" style="color: inherit; opacity: 0.85;">{{ a.detail }}</div>
          </div>
          <div class="row" style="gap: 6px;">
            <button v-if="a.actions?.includes('match_photos')" class="btn sm" type="button" :disabled="busy === 'match'" @click="matchPhotos">
              AI 九宫格找图
            </button>
            <button v-if="a.actions?.includes('open_wps')" class="btn sm" type="button" @click="openWps('brief')">
              WPS 微调简报
            </button>
            <button v-if="a.actions?.includes('dismiss')" class="btn sm" type="button" @click="dismissAmber(a.rule_code, a.fingerprint)">
              忽略
            </button>
          </div>
        </div>
      </div>
    </section>

    <!-- 第一区：统一混合投喂条（Unified Dropzone） -->
    <section
      v-if="canWrite"
      class="dropzone stack"
      :class="{ dragging }"
      style="gap: 10px;"
      @dragover.prevent="dragging = true"
      @dragleave.prevent="dragging = false"
      @drop.prevent="onDrop"
    >
      <div class="row" style="justify-content: space-between;">
        <div>
          <strong>📥 统一混合投喂口</strong>
          <span class="muted" style="margin-left: 8px;">直接拖入现场照片、电子发票 PDF、签字照或录音，系统自动 OCR 分拣</span>
        </div>
        <div class="row">
          <input ref="fileInput" type="file" multiple hidden @change="(e: any) => e.target.files && handleFiles(e.target.files)" />
          <button class="btn primary sm" type="button" :disabled="busy === 'inbox'" @click="fileInput?.click()">
            {{ busy === 'inbox' ? '正在分拣…' : '+ 选择多文件' }}
          </button>
        </div>
      </div>

      <form class="row" @submit.prevent="submitNote">
        <input v-model="noteInput" style="flex: 1;" placeholder="随手记一句现场实到人数、居民反馈或亮点，自动提炼写入事实卡…" />
        <button class="btn sm" type="submit">投喂速记</button>
      </form>

      <div v-if="ws.inbox_pending.length" class="stack" style="gap: 6px;">
        <div class="muted"><b>待确认收件箱（{{ ws.inbox_pending.length }} 项）</b></div>
        <div
          v-for="item in ws.inbox_pending"
          :key="item.id"
          class="row"
          style="justify-content: space-between; background: var(--surface); padding: 8px 10px; border-radius: 8px; border: 1px solid var(--border);"
        >
          <div>
            <span class="badge brand">{{ item.detected_kind }}</span>
            <span style="margin-left: 6px;">{{ item.raw_text || assetById[item.asset_id || '']?.orig_filename || item.id }}</span>
          </div>
          <div class="row" style="gap: 6px;">
            <button class="btn primary sm" type="button" @click="resolveInbox(item.id, 'apply')">采纳入账</button>
            <button class="btn sm" type="button" @click="resolveInbox(item.id, 'dismiss')">忽略</button>
          </div>
        </div>
      </div>
    </section>

    <!-- 第二区：实时可折叠《本场事实、配图与支出卡》 -->
    <section class="card stack" style="gap: 14px;">
      <div class="card-head" style="margin: 0;">
        <h3 class="card-title">📋 本场事实、配图与支出卡（唯一真相源 · v{{ ws.facts.facts_rev }}）</h3>
        <div class="row">
          <button v-if="canWrite && !factCollapsed" class="btn primary sm" type="button" :disabled="busy === 'facts'" @click="saveFacts">
            {{ busy === 'facts' ? '保存中…' : '保存事实卡' }}
          </button>
          <button class="btn ghost sm" type="button" @click="factCollapsed = !factCollapsed">
            {{ factCollapsed ? '展开' : '折叠' }}
          </button>
        </div>
      </div>

      <template v-if="!factCollapsed">
        <div class="form-grid">
          <label class="field"><span>举办日期</span><input v-model="factsForm.occurred_date" type="date" /></label>
          <label class="field"><span>时段</span><input v-model="factsForm.time_range" placeholder="14:00-16:00" /></label>
          <label class="field"><span>活动地点</span><input v-model="factsForm.location" /></label>
          <label class="field"><span>服务对象</span><input v-model="factsForm.target_audience" /></label>
          <label class="field"><span>预计人数</span><input v-model="factsForm.expected_count" type="number" /></label>
          <label class="field"><span>实到人数（唯一口径）</span><input v-model="factsForm.actual_count" type="number" /></label>
          <label class="field"><span>志愿者人数</span><input v-model="factsForm.volunteer_count" type="number" /></label>
          <label class="field"><span>满意度份数</span><input v-model="factsForm.questionnaire_count" type="number" /></label>
          <label class="field"><span>满意度均分</span><input v-model="factsForm.satisfaction_score" type="number" step="0.01" /></label>
          <label class="field"><span>预算金额（元）</span><input v-model="factsForm.planned_budget" type="number" step="0.01" /></label>
          <label class="field"><span>决算金额（元）</span><input v-model="factsForm.settled_amount" type="number" step="0.01" /></label>
        </div>

        <!-- 实际经费明细表 -->
        <div class="stack" style="gap: 6px;">
          <div class="row" style="justify-content: space-between;">
            <strong>实际经费与报销物品明细（合计 ¥{{ expenseTotal.toFixed(2) }}）</strong>
            <button v-if="canWrite" class="btn sm" type="button" @click="addExpenseRow">+ 添加一行</button>
          </div>
          <table class="tbl">
            <thead>
              <tr><th>科目</th><th>报销品名</th><th>规格</th><th>金额(元)</th><th>票号</th><th>耗材</th><th></th></tr>
            </thead>
            <tbody>
              <tr v-for="(e, idx) in expensesDraft" :key="e.id || idx">
                <td>
                  <select v-model="e.budget_category" style="min-width: 110px;">
                    <option v-for="c in BUDGET_CATEGORIES" :key="c" :value="c">{{ c }}</option>
                  </select>
                </td>
                <td><input v-model="e.item_name" placeholder="如 纯牛奶" /></td>
                <td><input v-model="e.spec" placeholder="10提" style="width: 90px;" /></td>
                <td><input v-model.number="e.amount" type="number" step="0.01" style="width: 96px;" /></td>
                <td><input v-model="e.invoice_no" class="mono" style="min-width: 130px;" /></td>
                <td><span class="badge" :class="e.is_consumable ? 'ok' : 'muted'">{{ e.is_consumable ? '免检' : '主项' }}</span></td>
                <td><button v-if="canWrite" class="btn ghost sm" type="button" @click="expensesDraft.splice(idx, 1)">删</button></td>
              </tr>
              <tr v-if="!expensesDraft.length"><td colspan="7" class="muted">暂无经费支出明细（后置报账时拖入发票 PDF 或手动添加）</td></tr>
            </tbody>
          </table>
        </div>

        <!-- 现场照片与报销物品胶囊标签 -->
        <div v-if="photos.length" class="stack" style="gap: 8px;">
          <div class="row" style="justify-content: space-between;">
            <strong>现场照片与物资标签（{{ photos.length }} 张）</strong>
            <button v-if="canWrite && nonConsumableNames.length" class="btn sm" type="button" :disabled="busy === 'match'" @click="matchPhotos">
              九宫格拼图自动匹配
            </button>
          </div>
          <div class="photo-grid">
            <div v-for="ph in photos" :key="ph.id" class="photo-tile">
              <img :src="previewUrlOf(ph.id)" :alt="ph.orig_filename" @click="previewAsset = ph" />
              <div class="photo-tile-body">
                <div class="row" style="justify-content: space-between; gap: 4px;">
                  <div class="nav-ellipsis" style="font-size: 11px; flex: 1;" :title="ph.orig_filename">{{ ph.orig_filename }}</div>
                  <button v-if="canWrite" class="btn ghost sm" style="padding: 0 4px; font-size: 11px;" type="button" title="从本活动移除" @click="deleteAsset(ph.id)">×</button>
                </div>
                <div class="row" style="gap: 3px;">
                  <button
                    v-for="tag in nonConsumableNames"
                    :key="tag"
                    type="button"
                    class="pill-toggle"
                    :class="{ active: (ph.extracted_meta?.matched_items || []).includes(tag) }"
                    @click="togglePhotoTag(ph, tag)"
                  >
                    {{ tag }}
                  </button>
                </div>
              </div>
            </div>
          </div>
        </div>

        <!-- 现场速记时间线 -->
        <div v-if="ws.notes.length" class="stack" style="gap: 6px;">
          <strong>现场速记（{{ ws.notes.length }} 条）</strong>
          <div v-for="n in ws.notes" :key="n.id" style="padding: 7px 10px; border-left: 3px solid var(--brand); background: var(--surface-2); border-radius: 6px;">
            <div class="muted">{{ n.source }} · {{ n.author || '社工' }} · {{ String(n.created_at).slice(0, 16).replace('T', ' ') }}</div>
            <div>{{ n.content }}</div>
          </div>
        </div>
      </template>
    </section>

    <!-- 第三区：三脉冲打包操作栏与交付物清单 -->
    <section class="card stack" style="gap: 12px;">
      <div class="card-head" style="margin: 0;">
        <h3 class="card-title">🚀 三脉冲打包出稿与交付物清单</h3>
      </div>

      <div v-if="ws.unit.unit_kind === 'case'" class="pulse-grid">
        <button class="pulse-btn" type="button" :disabled="Boolean(busy)" @click="runPack('case_pack')">
          <strong>一键脱敏渲染个案档案包</strong>
          <span class="muted">化名：{{ ws.unit.case_pseudonym || '案主（化名）' }}</span>
        </button>
      </div>
      <div v-else class="pulse-grid">
        <button
          v-for="pk in PULSE_PACKS"
          :key="pk.key"
          class="pulse-btn"
          type="button"
          :disabled="Boolean(busy)"
          @click="runPack(pk.key)"
        >
          <strong>{{ busy === pk.key ? '正在生成…' : pk.title }}</strong>
          <span class="muted">{{ pk.desc }}</span>
        </button>
      </div>

      <table class="tbl">
        <thead>
          <tr><th>交付项</th><th>状态与血缘</th><th>操作</th></tr>
        </thead>
        <tbody>
          <tr v-for="sp in unitSpecs" :key="String(sp.key)">
            <td>
              <span v-if="sp.prefix" class="muted mono">{{ sp.prefix }}</span><strong>{{ sp.name }}</strong>
            </td>
            <td>
              <template v-if="dlvByKey[String(sp.key)]?.current_asset_id">
                <span class="badge ok">已生成 v{{ dlvByKey[String(sp.key)].based_on_facts_rev ?? '?' }}</span>
                <span v-if="dlvByKey[String(sp.key)].source === 'wps_edited'" class="badge brand" style="margin-left: 4px;">🔒 WPS 精修锁</span>
                <span v-if="isOutOfSync(dlvByKey[String(sp.key)])" class="badge warn" style="margin-left: 4px;">⚠️ 事实已更新</span>
              </template>
              <span v-else-if="dlvByKey[String(sp.key)]?.signed_asset_id" class="badge ok">已归档签字件</span>
              <span v-else class="badge">未生成</span>
              <span v-if="dlvByKey[String(sp.key)]?.current_asset_id && dlvByKey[String(sp.key)]?.signed_asset_id" class="badge ok" style="margin-left: 4px;">已附签字件</span>
            </td>
            <td>
              <div
                v-if="dlvByKey[String(sp.key)]?.current_asset_id || dlvByKey[String(sp.key)]?.signed_asset_id"
                class="row"
                style="gap: 4px; flex-wrap: wrap;"
              >
                <template v-if="dlvByKey[String(sp.key)]?.current_asset_id">
                  <button class="btn sm" type="button" @click="previewAsset = assetById[dlvByKey[String(sp.key)].current_asset_id!]">预览</button>
                  <button class="btn primary sm" type="button" @click="openWps(String(sp.key))">用 WPS 打开</button>
                  <button
                    class="btn sm"
                    type="button"
                    @click="apiDownloadUrl(`/v7/assets/${dlvByKey[String(sp.key)].current_asset_id}/download`, assetById[dlvByKey[String(sp.key)].current_asset_id!]?.orig_filename)"
                  >
                    下载
                  </button>
                  <button
                    v-if="(dlvByKey[String(sp.key)].history_asset_ids || []).length && canWrite"
                    class="btn ghost sm"
                    type="button"
                    @click="rollback(String(sp.key))"
                  >
                    回滚
                  </button>
                </template>
                <template v-if="dlvByKey[String(sp.key)]?.signed_asset_id">
                  <button
                    class="btn sm"
                    :class="{ primary: !dlvByKey[String(sp.key)]?.current_asset_id }"
                    type="button"
                    @click="previewAsset = assetById[dlvByKey[String(sp.key)].signed_asset_id!]"
                  >
                    预览签字件
                  </button>
                  <button
                    class="btn sm"
                    type="button"
                    @click="apiDownloadUrl(`/v7/assets/${dlvByKey[String(sp.key)].signed_asset_id}/download`, assetById[dlvByKey[String(sp.key)].signed_asset_id!]?.orig_filename)"
                  >
                    下载签字件
                  </button>
                </template>
              </div>
              <span v-else class="muted">—</span>
            </td>
          </tr>
        </tbody>
      </table>
    </section>

    <!-- 驳回批注弹窗 -->
    <div v-if="showReject" class="modal-mask" @click.self="showReject = false">
      <div class="modal-box">
        <h3 class="card-title" style="margin: 0;">督导驳回批注</h3>
        <textarea v-model="rejectComment" rows="4" placeholder="说明需补充或修改的具体问题…" />
        <div class="row" style="justify-content: flex-end;">
          <button class="btn" type="button" @click="showReject = false">取消</button>
          <button class="btn danger" type="button" @click="doWorkflow('reject', rejectComment)">确认驳回</button>
        </div>
      </div>
    </div>

    <!-- 简单图片/资产预览 -->
    <div v-if="previewAsset" class="modal-mask" @click.self="previewAsset = null">
      <div class="modal-box" style="max-width: 780px;">
        <div class="card-head" style="margin: 0;">
          <h3 class="card-title">{{ previewAsset.orig_filename }}</h3>
          <button class="btn ghost sm" type="button" @click="previewAsset = null">×</button>
        </div>
        <img v-if="previewAsset.media_kind === 'photo' && previewUrlOf(previewAsset.id)" :src="previewUrlOf(previewAsset.id)" style="max-width: 100%; border-radius: 8px;" />
        <iframe v-else-if="previewUrlOf(previewAsset.id)" :src="previewUrlOf(previewAsset.id)" style="width: 100%; height: 65vh; border: 1px solid var(--border); border-radius: 8px;" />
        <div v-else class="muted" style="padding: 24px; text-align: center;">正在加载受鉴权预览…</div>
      </div>
    </div>
  </div>
</template>
