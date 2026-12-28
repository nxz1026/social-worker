<script setup lang="ts">
import { ref, watch } from 'vue';
import { v7Api, type ProjectSummary } from '@/api/v7';
import { toast } from '@/stores/session';
import { finishGenTask, isTaskRunning, pollServerPptJob, startGenTask } from '@/stores/tasks';

const props = defineProps<{
  modelValue: boolean;
  project: ProjectSummary;
}>();

const emit = defineEmits<{
  'update:modelValue': [value: boolean];
}>();

const pptBusy = ref(false);
const pptPreviewText = ref('');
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
});

watch(() => props.modelValue, (open) => {
  if (open) {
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
    };
    void refreshPptPreview();
  }
});

async function refreshPptPreview() {
  if (!props.project) return;
  pptPreviewText.value = '正在筛选已开展活动…';
  try {
    const d = await v7Api.previewPpt(props.project.id, {
      date_start: pptForm.value.date_start || null,
      date_end: pptForm.value.date_end || null,
    });
    pptPreviewText.value = `将纳入 ${d.included_count} 场已开展活动（已自动跳过 ${d.skipped_count} 场未开展/范围外活动）`;
  } catch {
    pptPreviewText.value = '暂无法预览筛选数量';
  }
}

async function generatePpt() {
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
</script>

<template>
  <div v-if="props.modelValue" class="modal-mask" @click.self="emit('update:modelValue', false)">
    <div class="modal-box" style="max-width: 520px; width: 92vw;">
      <h3 class="card-title" style="margin: 0 0 8px;">📊 生成汇报 PPT（原生可编辑 .pptx）</h3>
      <div class="stack" style="gap: 10px;">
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
        <div class="muted" style="font-size: 12px; padding: 6px 8px; background: var(--surface); border-radius: 6px; border: 1px solid var(--border);">
          {{ pptPreviewText || '不填日期默认覆盖全部已开展活动' }}
        </div>
        <label class="field">
          <span>PPT 模板</span>
          <select v-model="pptForm.template_id">
            <option value="huadu_classic">花都微格 · 深墨绿暖米（默认）</option>
            <option value="party_red">党建红 · 暖金督导风</option>
            <option value="civic_blue">政务蓝 · 清晰推进风</option>
          </select>
        </label>
        <div class="row" style="gap: 8px;">
          <label class="field" style="flex: 1;">
            <span>会议目的 / 用途</span>
            <select v-model="pptForm.purpose">
              <option value="evaluation">中期 / 末期评估汇报</option>
              <option value="publicity">宣传展示 / 对外宣讲</option>
              <option value="progress">工作推进 / 内部复盘</option>
              <option value="party">党建 / 上级督导汇报</option>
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
        </div>
        <label class="field">
          <span>自由补充要求（可选）</span>
          <textarea v-model="pptForm.custom_prompt" rows="2" placeholder="如：给街道领导看，重点突出青少年共治亮点" />
        </label>
        <div class="row" style="justify-content: flex-end; gap: 8px;">
          <button class="btn" type="button" @click="emit('update:modelValue', false)">取消</button>
          <button class="btn primary" type="button" :disabled="pptBusy" @click="generatePpt">
            {{ pptBusy ? '正在生成…' : '生成并下载 .pptx' }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>