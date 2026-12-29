<script setup lang="ts">
import { ref, watch, computed } from 'vue';
import { v7Api, type ProjectSummary } from '@/api/v7';
import { toast } from '@/stores/session';
import { finishGenTask, isTaskRunning, pollServerPptJob, startGenTask } from '@/stores/tasks';
import BaseModal from '@/components/BaseModal.vue';

const props = defineProps<{
  modelValue: boolean;
  project: ProjectSummary;
}>();

const emit = defineEmits<{
  'update:modelValue': [value: boolean];
}>();

// --- 步骤状态 ---
const wizardStep = ref<1 | 2>(1);
const pptBusy = ref(false);
const planBusy = ref(false);
const pptPreviewText = ref('');
let sessionSeq = 0;

// --- 步骤 2：大纲编辑状态 ---
interface DeckSlide {
  id: string;
  layout: string;
  bento_grid?: string;
  kicker?: string;
  title: string;
  subtitle?: string;
  payload?: unknown;
  speaker_notes?: string;
  data_sources?: unknown;
  [key: string]: unknown;
}
interface DeckSpec {
  title?: string;
  template_id?: string;
  purpose?: string;
  style?: string;
  footer_left?: string;
  narrative_brief?: string;
  slides: DeckSlide[];
  [key: string]: unknown;
}
const deckSpec = ref<DeckSpec | null>(null);
const slideNotesExpanded = ref<Set<number>>(new Set());

const imageGenEnabled = ref(false);
const pptForm = ref({
  date_start: '',
  date_end: '',
  purpose: 'evaluation',
  style: '务实',
  template_id: 'huadu_classic',
  compact_max_10: false,
  hide_expense_detail: false,
  highlight_stories: false,
  include_pending_slide: false,
  custom_prompt: '',
  title: '',
  use_llm: false,
  ai_cover_image: false,
});

const LAYOUT_LABELS: Record<string, string> = {
  cover: '封面',
  kpi_overview: '实绩总览',
  alignment_2col: '对标交账',
  table_list: '执行清单',
  story_case: '故事专题',
  org_tier_chart: '四级梯队',
  finance_percent: '百分比财务',
  timeline_with_reflection: '时间轴+反思',
  pending_schedule: '待办排期',
  closing: '封底',
};

const BENTO_LABELS: Record<string, string> = {
  two_col: '两栏',
  asymmetric: '主次',
  hero_top: '大图置顶',
};

const PRESETS = [
  { value: 'progress', label: '季度推进汇报', desc: '按时间线展示已完成活动、进度与下一步安排' },
  { value: 'evaluation', label: '中期或结项验收汇报', desc: '突出指标完成、经费执行与成效亮点' },
  { value: 'publicity', label: '对外宣传展示', desc: '突出居民故事与项目特色，适合对外宣讲' },
];

function applyPreset(purpose: string) {
  pptForm.value.purpose = purpose;
}

function layoutLabel(layout: string): string {
  return LAYOUT_LABELS[layout] || layout;
}

function bentoLabel(grid: string): string {
  return BENTO_LABELS[grid] || grid;
}

watch(() => props.modelValue, (open) => {
  sessionSeq += 1;
  if (open) {
    const seq = sessionSeq;
    wizardStep.value = 1;
    deckSpec.value = null;
    slideNotesExpanded.value = new Set();
    pptForm.value = {
      date_start: '',
      date_end: '',
      purpose: 'evaluation',
      style: '务实',
      template_id: 'huadu_classic',
      compact_max_10: false,
      hide_expense_detail: false,
      highlight_stories: false,
      include_pending_slide: false,
      custom_prompt: '',
      title: '',
      use_llm: false,
      ai_cover_image: false,
    };
    v7Api.getFeatures()
      .then((f) => { if (seq === sessionSeq) imageGenEnabled.value = Boolean(f.image_gen_enabled); })
      .catch(() => { if (seq === sessionSeq) imageGenEnabled.value = false; });
    void refreshPptPreview();
  }
});

async function refreshPptPreview() {
  if (!props.project) return;
  const seq = sessionSeq;
  pptPreviewText.value = '正在筛选已开展活动…';
  try {
    const d = await v7Api.previewPpt(props.project.id, {
      date_start: pptForm.value.date_start || null,
      date_end: pptForm.value.date_end || null,
    });
    if (seq !== sessionSeq) return;
    pptPreviewText.value = `将纳入 ${d.included_count} 场已开展活动（已自动跳过 ${d.skipped_count} 场未开展/范围外活动）`;
  } catch {
    if (seq === sessionSeq) pptPreviewText.value = '暂无法预览筛选数量';
  }
}

// --- 步骤 1 直接生成 ---
async function generatePptDirect() {
  if (!props.project) return;
  const taskKey = `ppt:${props.project.id}`;
  if (isTaskRunning(taskKey) || pptBusy.value) {
    toast('当前项目正在生成 PPT，请等待完成后再试', 'warn');
    return;
  }
  const label = `${props.project.short_name || props.project.name || '项目'}-汇报.pptx`;
  pptBusy.value = true;
  emit('update:modelValue', false);
  try {
    const job = await v7Api.submitPptJob(props.project.id, {
      ...pptForm.value,
      date_start: pptForm.value.date_start || null,
      date_end: pptForm.value.date_end || null,
    });
    const tid = startGenTask(`PPT：${label}`, taskKey, String(job.job_id));
    toast('已提交后台生成，刷新页面不会中断，完成后可在右上角「🔔 任务」下载', 'ok');
    pollServerPptJob(tid, String(job.job_id), (ok, msg) => {
      toast(ok ? `PPT 已生成完成：${msg}` : `PPT 生成失败：${msg}`, ok ? 'ok' : 'err');
    });
  } catch (err) {
    const msg = err instanceof Error ? err.message : '提交 PPT 任务失败';
    const tid = startGenTask(`PPT：${label}`, taskKey);
    finishGenTask(tid, { status: 'error', message: msg });
    toast(msg, 'err');
  } finally {
    pptBusy.value = false;
  }
}

// --- 步骤 1 → 步骤 2：生成大纲便利贴 ---
async function generateDeckPlan() {
  if (!props.project) return;
  if (planBusy.value) return;
  const seq = sessionSeq;
  planBusy.value = true;
  try {
    const result = await v7Api.planPpt(props.project.id, {
      ...pptForm.value,
      date_start: pptForm.value.date_start || null,
      date_end: pptForm.value.date_end || null,
    });
    if (seq !== sessionSeq) return;
    deckSpec.value = result as DeckSpec;
    slideNotesExpanded.value = new Set();
    wizardStep.value = 2;
    toast(`大纲已生成，共 ${deckSpec.value?.slides?.length ?? 0} 页`, 'ok');
  } catch (err) {
    if (seq !== sessionSeq) return;
    const msg = err instanceof Error ? err.message : '生成大纲失败';
    toast(msg, 'err');
  } finally {
    if (seq === sessionSeq) planBusy.value = false;
  }
}

// --- 步骤 2：便利贴操作 ---
function toggleNotes(idx: number) {
  const s = new Set(slideNotesExpanded.value);
  if (s.has(idx)) s.delete(idx); else s.add(idx);
  slideNotesExpanded.value = s;
}

function moveSlide(idx: number, dir: -1 | 1) {
  if (!deckSpec.value) return;
  const slides = deckSpec.value.slides;
  const newIdx = idx + dir;
  if (newIdx < 0 || newIdx >= slides.length) return;
  const tmp = slides[idx];
  slides[idx] = slides[newIdx];
  slides[newIdx] = tmp;
  // 更新 slideNotesExpanded 索引
  const newSet = new Set<number>();
  for (const k of slideNotesExpanded.value) {
    if (k === idx) newSet.add(newIdx);
    else if (k === newIdx) newSet.add(idx);
    else newSet.add(k);
  }
  slideNotesExpanded.value = newSet;
}

function deleteSlide(idx: number) {
  if (!deckSpec.value) return;
  if (deckSpec.value.slides.length <= 2) {
    toast('至少保留 2 页（封面 + 封底），无法继续删除', 'warn');
    return;
  }
  deckSpec.value.slides.splice(idx, 1);
  // 重建 slideNotesExpanded 索引
  const newSet = new Set<number>();
  for (const k of slideNotesExpanded.value) {
    if (k < idx) newSet.add(k);
    else if (k > idx) newSet.add(k - 1);
    // k === idx 的被删除了，跳过
  }
  slideNotesExpanded.value = newSet;
}

// --- 步骤 2 → 确认渲染 ---
async function confirmRender() {
  if (!props.project || !deckSpec.value) return;
  const taskKey = `ppt:${props.project.id}`;
  if (isTaskRunning(taskKey) || pptBusy.value) {
    toast('当前项目正在生成 PPT，请等待完成后再试', 'warn');
    return;
  }
  const label = `${props.project.short_name || props.project.name || '项目'}-汇报.pptx`;
  pptBusy.value = true;
  emit('update:modelValue', false);
  try {
    const job = await v7Api.submitPptJob(props.project.id, {
      ...pptForm.value,
      date_start: pptForm.value.date_start || null,
      date_end: pptForm.value.date_end || null,
      deck_spec: deckSpec.value,
    });
    const tid = startGenTask(`PPT：${label}`, taskKey, String(job.job_id));
    toast('已提交后台渲染，刷新页面不会中断，完成后可在右上角「🔔 任务」下载', 'ok');
    pollServerPptJob(tid, String(job.job_id), (ok, msg) => {
      toast(ok ? `PPT 已生成完成：${msg}` : `PPT 生成失败：${msg}`, ok ? 'ok' : 'err');
    });
  } catch (err) {
    const msg = err instanceof Error ? err.message : '提交 PPT 任务失败';
    const tid = startGenTask(`PPT：${label}`, taskKey);
    finishGenTask(tid, { status: 'error', message: msg });
    toast(msg, 'err');
  } finally {
    pptBusy.value = false;
  }
}

function backToStep1() {
  wizardStep.value = 1;
  deckSpec.value = null;
}

const canDeleteSlide = computed(() => {
  return deckSpec.value && deckSpec.value.slides.length > 2;
});
</script>

<template>
  <BaseModal
    :open="props.modelValue"
    :title="wizardStep === 1 ? '📊 生成汇报 PPT' : `📝 大纲便利贴（${deckSpec?.slides?.length ?? 0} 页）`"
    max-width="720px"
    @close="emit('update:modelValue', false)"
  >
    <div style="max-height: 70vh; overflow-y: auto;">
      <!-- 步骤 1：参数配置 -->
      <template v-if="wizardStep === 1">
        <div class="stack" style="gap: 10px;">
          <div class="muted" style="font-size: 12px;">先选一个用途，系统会按对应结构生成；需要细调再展开「更多选项」。</div>
          <div class="row" style="gap: 8px; align-items: stretch; flex-wrap: wrap;">
            <button
              v-for="p in PRESETS"
              :key="p.value"
              class="btn"
              :class="{ primary: pptForm.purpose === p.value }"
              type="button"
              style="flex: 1 1 180px; flex-direction: column; align-items: flex-start; gap: 3px; padding: 10px 12px; text-align: left;"
              @click="applyPreset(p.value)"
            >
              <strong>{{ p.label }}</strong>
              <span class="muted" style="font-size: 11.5px; white-space: normal;">{{ p.desc }}</span>
            </button>
          </div>
          <div class="muted" style="font-size: 12px; padding: 6px 8px; background: var(--surface); border-radius: 6px; border: 1px solid var(--border);">
            {{ pptPreviewText || '不填日期默认覆盖全部已开展活动' }}
          </div>
          <details class="stack" style="gap: 8px;">
            <summary style="cursor: pointer; font-size: 12.5px; font-weight: 600;">更多选项</summary>
            <div class="row" style="gap: 8px;">
              <label class="field" style="flex: 1;">
                <span>开始日期</span>
                <input v-model="pptForm.date_start" type="date" @change="refreshPptPreview" />
              </label>
              <label class="field" style="flex: 1;">
                <span>结束日期</span>
                <input v-model="pptForm.date_end" type="date" @change="refreshPptPreview" />
              </label>
            </div>
            <div class="row" style="gap: 8px;">
              <label class="field" style="flex: 1;">
                <span>PPT 模板</span>
                <select v-model="pptForm.template_id">
                  <option value="huadu_classic">花都微格 · 深墨绿暖米（默认）</option>
                  <option value="sky_bright">亮色调 · 浅天蓝清爽风</option>
                  <option value="party_red">党建红 · 暖金督导风</option>
                  <option value="civic_blue">政务蓝 · 清晰推进风</option>
                </select>
              </label>
              <label class="field" style="flex: 1;">
                <span>写作风格</span>
                <select v-model="pptForm.style">
                  <option value="务实">务实风</option>
                  <option value="平实">平实风</option>
                  <option value="党建">党建风</option>
                  <option value="轻松活泼">轻松活泼</option>
                </select>
              </label>
            </div>
            <label class="field">
              <span>自定义标题（可选）</span>
              <input v-model="pptForm.title" placeholder="留空则按项目名 + 用途自动生成" />
            </label>
            <div class="stack" style="gap: 4px; font-size: 13px;">
              <span class="muted" style="font-size: 12px;">常见补充要求：</span>
              <label class="row" style="gap: 6px;"><input v-model="pptForm.compact_max_10" type="checkbox" /> 控制在 10 页以内（精简版）</label>
              <label class="row" style="gap: 6px;"><input v-model="pptForm.hide_expense_detail" type="checkbox" /> 隐藏经费明细</label>
              <label class="row" style="gap: 6px;"><input v-model="pptForm.highlight_stories" type="checkbox" /> 突出居民反馈与暖心故事</label>
              <label class="row" style="gap: 6px;"><input v-model="pptForm.include_pending_slide" type="checkbox" /> 末尾附「待开展活动排期」页</label>
              <label class="row" style="gap: 6px;"><input v-model="pptForm.use_llm" type="checkbox" /> AI 自动优化讲述逻辑</label>
              <label v-if="imageGenEnabled" class="row" style="gap: 6px;"><input v-model="pptForm.ai_cover_image" type="checkbox" /> 🎨 为封面生成 AI 主题配图</label>
            </div>
            <label class="field">
              <span>自由补充要求（可选）</span>
              <textarea v-model="pptForm.custom_prompt" rows="2" placeholder="如：给街道领导看，重点突出青少年共治亮点" />
            </label>
          </details>
          <div class="row" style="justify-content: flex-end; gap: 8px;">
            <button class="btn" type="button" @click="emit('update:modelValue', false)">取消</button>
            <button class="btn" type="button" :disabled="pptBusy || planBusy" @click="generatePptDirect">
              直接生成 PPT
            </button>
            <button class="btn primary" type="button" :disabled="pptBusy || planBusy" @click="generateDeckPlan">
              {{ planBusy ? '生成大纲中…' : '① 生成大纲便利贴' }}
            </button>
          </div>
        </div>
      </template>

      <!-- 步骤 2：数字便利贴大纲编辑器 -->
      <template v-else-if="wizardStep === 2 && deckSpec">
        <p class="muted" style="font-size: 12px; margin: 0 0 10px;">
          像便利贴一样撕页、换序、改标题或版式；确认后快速生成可编辑的 PPT
        </p>
        <div class="stack" style="gap: 8px;">
          <!-- 逐页卡片 -->
          <div
            v-for="(slide, idx) in deckSpec.slides"
            :key="slide.id || idx"
            class="card"
            style="padding: 10px; border: 1px solid var(--border); border-radius: 8px; background: var(--surface);"
          >
            <!-- 页码徽标 + 版式标签 + 操作按钮 -->
            <div class="row" style="gap: 8px; align-items: center; margin-bottom: 8px;">
              <span class="badge" style="background: var(--brand); color: #fff; padding: 2px 8px; border-radius: 4px; font-size: 12px; font-weight: 600;">
                P{{ String(idx + 1).padStart(2, '0') }}
              </span>
              <span class="badge" style="background: var(--brand-soft); color: var(--brand); padding: 2px 8px; border-radius: 4px; font-size: 12px;">
                {{ layoutLabel(slide.layout) }}
              </span>
              <div style="flex: 1;"></div>
              <button class="btn sm" type="button" :disabled="idx === 0" @click="moveSlide(idx, -1)" title="上移">↑</button>
              <button class="btn sm" type="button" :disabled="idx === deckSpec.slides.length - 1" @click="moveSlide(idx, 1)" title="下移">↓</button>
              <button class="btn sm" type="button" :disabled="!canDeleteSlide" @click="deleteSlide(idx)" title="撕掉此页" style="color: var(--err);">撕掉</button>
            </div>

            <!-- 标题 -->
            <label class="field" style="margin-bottom: 6px;">
              <span style="font-size: 12px;">标题</span>
              <input v-model="slide.title" placeholder="页标题" />
            </label>

            <!-- 副标题 -->
            <label class="field" style="margin-bottom: 6px;">
              <span style="font-size: 12px;">副标题</span>
              <input v-model="slide.subtitle" placeholder="页副标题（可选）" />
            </label>

            <!-- 图文排版下拉（仅 story_case） -->
            <div v-if="slide.layout === 'story_case'" style="margin-bottom: 6px;">
              <label class="field">
                <span style="font-size: 12px;">图文排版</span>
                <select v-model="slide.bento_grid">
                  <option value="">（默认）</option>
                  <option value="two_col">{{ bentoLabel('two_col') }}</option>
                  <option value="asymmetric">{{ bentoLabel('asymmetric') }}</option>
                  <option value="hero_top">{{ bentoLabel('hero_top') }}</option>
                </select>
              </label>
            </div>

            <!-- 演讲者串台词（可折叠） -->
            <div>
              <button
                class="btn sm"
                type="button"
                style="font-size: 12px; padding: 2px 8px; margin-bottom: 4px;"
                @click="toggleNotes(idx)"
              >
                {{ slideNotesExpanded.has(idx) ? '▼ 收起串台词' : '▶ 展开串台词' }}
              </button>
              <textarea
                v-if="slideNotesExpanded.has(idx)"
                v-model="slide.speaker_notes"
                rows="3"
                placeholder="演讲者串台词（可选）"
                style="width: 100%; font-size: 13px;"
              />
            </div>
          </div>

          <!-- 底部按钮 -->
          <div class="row" style="justify-content: flex-end; gap: 8px; margin-top: 8px;">
            <button class="btn" type="button" @click="backToStep1">← 返回修改参数</button>
            <button class="btn primary" type="button" :disabled="pptBusy" @click="confirmRender">
              {{ pptBusy ? '生成中…' : '② 快速生成 PPT' }}
            </button>
          </div>
        </div>
      </template>

    </div>
  </BaseModal>
</template>