<script setup lang="ts">
import { computed, ref } from 'vue';
import { BUDGET_CATEGORIES } from '@/api/constants';
import type { AssetItem, UnitExpense, UnitWorkspace } from '@/api/v7';
import type { WorkbenchStep } from '@/stores/session';

type UnitNote = UnitWorkspace['notes'][number];

export interface FactsFormState {
  occurred_date: string;
  time_range: string;
  location: string;
  target_audience: string;
  expected_count: string | number;
  actual_count: string | number;
  volunteer_count: string | number;
  questionnaire_count: string | number;
  satisfaction_score: string | number;
  planned_budget: string | number;
  settled_amount: string | number;
}

const props = defineProps<{
  factsRev: number;
  factsForm: FactsFormState;
  expensesDraft: UnitExpense[];
  photos: AssetItem[];
  notes: UnitNote[];
  previewUrls: Record<string, string>;
  canWrite: boolean;
  busy: string;
  initiallyCollapsed: boolean;
  stage?: WorkbenchStep;
  highlightKey?: string;
}>();

const currentStage = computed<WorkbenchStep>(() => props.stage || 'all');
const showPreFields = computed(() => currentStage.value === 'all' || currentStage.value === 'pre');
const showPostFields = computed(() => currentStage.value === 'all' || currentStage.value === 'post');
const showFinanceFields = computed(() => currentStage.value === 'all' || currentStage.value === 'finance');
const showExpenses = computed(() => currentStage.value === 'all' || currentStage.value === 'finance');
const showPhotos = computed(() => currentStage.value === 'all' || currentStage.value === 'post' || currentStage.value === 'finance');
const showPhotoTags = computed(() => currentStage.value === 'all' || currentStage.value === 'finance');
const showNotes = computed(() => currentStage.value === 'all' || currentStage.value === 'post');

const emit = defineEmits<{
  (e: 'save-facts'): void;
  (e: 'add-expense'): void;
  (e: 'remove-expense', idx: number): void;
  (e: 'preview', asset: AssetItem): void;
  (e: 'delete-asset', assetId: string): void;
  (e: 'toggle-tag', asset: AssetItem, tag: string): void;
}>();

const collapsed = ref(props.initiallyCollapsed);

function onDeletePhoto(ph: AssetItem) {
  if (!window.confirm('确认移除这张照片？')) return;
  emit('delete-asset', ph.id);
}

const expenseTotal = computed(() =>
  props.expensesDraft.reduce((acc, it) => acc + Number(it.amount || 0), 0),
);
const nonConsumableNames = computed(() =>
  props.expensesDraft
    .filter((e) => !e.is_consumable && e.item_name.trim())
    .map((e) => e.item_name.trim()),
);

defineExpose({ setCollapsed: (v: boolean) => { collapsed.value = v; } });
</script>

<template>
  <section
    class="card stack"
    :class="{ 'guide-spotlight': highlightKey === 'facts' }"
    data-jump-key="facts"
    style="gap: 14px;"
  >
    <div class="card-head" style="margin: 0;">
      <h3 class="card-title" :title="`数据版本 v${factsRev}`">📋 活动信息</h3>
      <div class="row">
        <button v-if="canWrite && !collapsed" class="btn primary sm" type="button" :disabled="busy === 'facts'" @click="emit('save-facts')">
          {{ busy === 'facts' ? '保存中…' : '保存信息' }}
        </button>
        <button class="btn ghost sm" type="button" @click="collapsed = !collapsed">
          {{ collapsed ? '展开' : '折叠' }}
        </button>
      </div>
    </div>

    <template v-if="!collapsed">
      <div class="form-grid">
        <label v-if="showPreFields || showPostFields" class="field"><span>举办日期</span><input v-model="factsForm.occurred_date" type="date" /></label>
        <label v-if="showPreFields" class="field"><span>时段</span><input v-model="factsForm.time_range" placeholder="14:00-16:00" /></label>
        <label v-if="showPreFields" class="field"><span>活动地点</span><input v-model="factsForm.location" /></label>
        <label v-if="showPreFields" class="field"><span>服务对象</span><input v-model="factsForm.target_audience" /></label>
        <label v-if="showPreFields" class="field"><span>预计人数</span><input v-model="factsForm.expected_count" type="number" /></label>
        <label v-if="showPostFields" class="field"><span>实到人数</span><input v-model="factsForm.actual_count" type="number" /></label>
        <label v-if="showPostFields" class="field"><span>志愿者人数</span><input v-model="factsForm.volunteer_count" type="number" /></label>
        <label v-if="showPostFields" class="field"><span>满意度份数</span><input v-model="factsForm.questionnaire_count" type="number" /></label>
        <label v-if="showPostFields" class="field"><span>满意度均分</span><input v-model="factsForm.satisfaction_score" type="number" step="0.01" /></label>
        <label v-if="showPreFields" class="field"><span>预算金额（元）</span><input v-model="factsForm.planned_budget" type="number" step="0.01" /></label>
        <label v-if="showFinanceFields" class="field"><span>决算金额（元）</span><input v-model="factsForm.settled_amount" type="number" step="0.01" /></label>
      </div>

      <div v-if="showExpenses" class="stack" style="gap: 6px;">
        <div class="row" style="justify-content: space-between;">
          <strong>报销物品与经费明细（合计 ¥{{ expenseTotal.toFixed(2) }}）</strong>
          <button v-if="canWrite" class="btn sm" type="button" @click="emit('add-expense')">+ 添加一行</button>
        </div>
        <table class="tbl">
          <thead>
            <tr><th>科目</th><th>报销品名</th><th>规格</th><th>金额(元)</th><th>票号</th><th>物资核验</th><th></th></tr>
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
              <td><span class="badge" :class="e.is_consumable ? 'ok' : 'muted'">{{ e.is_consumable ? '无需配图' : '需物资照' }}</span></td>
              <td><button v-if="canWrite" class="btn ghost sm" type="button" @click="emit('remove-expense', idx)">删</button></td>
            </tr>
            <tr v-if="!expensesDraft.length"><td colspan="7" class="muted">暂无经费明细（拖入电子发票 PDF 或点右侧「添加一行」）</td></tr>
          </tbody>
        </table>
      </div>

      <div
        v-if="showPhotos && photos.length"
        class="stack"
        :class="{ 'guide-spotlight': highlightKey === 'photos' }"
        data-jump-key="photos"
        style="gap: 8px;"
      >
        <div class="row" style="justify-content: space-between;">
          <strong>{{ showPhotoTags ? `现场照片与物资标签（${photos.length} 张）` : `现场照片（${photos.length} 张）` }}</strong>
        </div>
        <div class="photo-grid">
          <div v-for="ph in photos" :key="ph.id" class="photo-tile">
            <img :src="previewUrls[ph.id] || ''" :alt="ph.orig_filename" @click="emit('preview', ph)" />
            <div class="photo-tile-body">
              <div class="row" style="justify-content: space-between; gap: 4px;">
                <div class="nav-ellipsis" style="font-size: 11px; flex: 1;" :title="ph.orig_filename">{{ ph.orig_filename }}</div>
                <button v-if="canWrite" class="btn ghost sm" style="padding: 0 4px; font-size: 11px;" type="button" title="从本活动移除" @click="onDeletePhoto(ph)">×</button>
              </div>
              <div v-if="showPhotoTags && nonConsumableNames.length" class="row" style="gap: 3px;">
                <button
                  v-for="tag in nonConsumableNames"
                  :key="tag"
                  type="button"
                  class="pill-toggle"
                  :class="{ active: (ph.extracted_meta?.matched_items || []).includes(tag) }"
                  @click="emit('toggle-tag', ph, tag)"
                >
                  {{ tag }}
                </button>
              </div>
            </div>
          </div>
        </div>
      </div>

      <div v-if="showNotes && notes.length" class="stack" style="gap: 6px;">
        <strong>现场速记（{{ notes.length }} 条）</strong>
        <div v-for="n in notes" :key="n.id" style="padding: 7px 10px; border-left: 3px solid var(--brand); background: var(--surface-2); border-radius: 6px;">
          <div class="muted">{{ n.source }} · {{ n.author || '社工' }} · {{ String(n.created_at).slice(0, 16).replace('T', ' ') }}</div>
          <div>{{ n.content }}</div>
        </div>
      </div>
    </template>
  </section>
</template>
