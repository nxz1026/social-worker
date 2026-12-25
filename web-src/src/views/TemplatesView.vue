<script setup lang="ts">
import { onMounted, ref } from 'vue';
import { miscApi } from '@/api/v7';

const items = ref<Array<Record<string, unknown>>>([]);
const suitesObj = ref<Record<string, unknown>>({});

onMounted(async () => {
  try {
    const [res, sres] = await Promise.all([miscApi.listTemplates(), miscApi.listTemplateSuites()]);
    if (Array.isArray(res)) {
      items.value = res;
    } else {
      items.value = res.items || [];
      suitesObj.value = res.suites || {};
    }
    if (sres && !Array.isArray(sres)) {
      if (sres.suites) suitesObj.value = sres.suites;
      else if (Array.isArray(sres.items)) {
        const mapped: Record<string, unknown> = {};
        for (const it of sres.items) {
          const k = String(it.name || it.id || '');
          if (k) mapped[k] = it;
        }
        if (Object.keys(mapped).length) suitesObj.value = mapped;
      }
    }
  } catch {
    /* ignore */
  }
});
</script>

<template>
  <div class="stack">
    <div class="card">
      <h2 class="card-title" style="margin-bottom: 8px;">声明式归档套系（suite.yaml v2）</h2>
      <div class="row">
        <span v-for="name in Object.keys(suitesObj)" :key="name" class="badge brand">{{ name }}</span>
        <span v-if="!Object.keys(suitesObj).length" class="muted">套系配置已由服务端加载</span>
      </div>
    </div>
    <div class="card" style="padding: 0; overflow: hidden;">
      <table class="tbl">
        <thead><tr><th>模板名称</th><th>套系</th></tr></thead>
        <tbody>
          <tr v-for="(it, idx) in items" :key="idx">
            <td>{{ it.name || it.filename || JSON.stringify(it) }}</td>
            <td><span class="badge">{{ it.suite || '默认' }}</span></td>
          </tr>
          <tr v-if="!items.length"><td colspan="2" class="muted" style="padding: 18px; text-align: center;">暂无可展示模板条目</td></tr>
        </tbody>
      </table>
    </div>
  </div>
</template>
