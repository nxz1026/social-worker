<script setup lang="ts">
import type { UnitWorkspace } from '@/api/v7';

type AuditLight = UnitWorkspace['audit']['red_lights'][number];

defineProps<{
  redLights: AuditLight[];
  amberLights: AuditLight[];
  busy: string;
}>();

const emit = defineEmits<{
  (e: 'match-photos'): void;
  (e: 'open-wps', key: string): void;
  (e: 'dismiss', ruleCode: string, fingerprint: string): void;
}>();
</script>

<template>
  <!-- 红灯（阻断提交） -->
  <div v-for="r in redLights" :key="r.rule_code" class="light-box red">
    <div class="row" style="justify-content: space-between;">
      <span>🔴 <strong>{{ r.title }}</strong> — {{ r.detail }}</span>
      <span class="badge err">阻断提交</span>
    </div>
  </div>

  <!-- 黄灯（软提醒，绝不阻断提交） -->
  <div v-for="a in amberLights" :key="a.rule_code" class="light-box amber">
    <div class="row" style="justify-content: space-between;">
      <div>
        <span>🟡 <strong>{{ a.title }}</strong></span>
        <div class="muted" style="color: inherit; opacity: 0.85;">{{ a.detail }}</div>
      </div>
      <div class="row" style="gap: 6px;">
        <button v-if="a.actions?.includes('match_photos')" class="btn sm" type="button" :disabled="busy === 'match'" @click="emit('match-photos')">
          AI 九宫格找图
        </button>
        <button v-if="a.actions?.includes('open_wps')" class="btn sm" type="button" @click="emit('open-wps', 'brief')">
          WPS 微调简报
        </button>
        <button v-if="a.actions?.includes('dismiss')" class="btn sm" type="button" @click="emit('dismiss', a.rule_code, a.fingerprint || '')">
          忽略
        </button>
      </div>
    </div>
  </div>
</template>
