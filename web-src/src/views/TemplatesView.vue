<script setup lang="ts">
import { computed, onMounted, ref } from 'vue';
import { miscApi } from '@/api/v7';
import { toast } from '@/stores/session';

interface TemplateRow {
  name: string;
  suite: string;
  kind?: string;
  placeholders?: string[];
  fillable?: boolean;
  reason?: string;
}

const suites = ref<string[]>([]);
const defaultSuite = ref('');
const activeSuite = ref('__all__');
const loading = ref(false);
const bySuite = ref<Record<string, TemplateRow[]>>({});

const totalCount = computed(() =>
  Object.values(bySuite.value).reduce((sum, list) => sum + list.length, 0),
);

const visibleItems = computed<TemplateRow[]>(() => {
  if (activeSuite.value === '__all__') {
    return suites.value.flatMap((s) => bySuite.value[s] || []);
  }
  return bySuite.value[activeSuite.value] || [];
});

async function loadAll() {
  loading.value = true;
  try {
    const sres = await miscApi.listTemplateSuites();
    const list = Array.isArray(sres?.suites) ? sres.suites.filter(Boolean) : [];
    defaultSuite.value = String(sres?.default || list[0] || '');
    if (list.length) {
      suites.value = list;
      const entries = await Promise.all(
        list.map(async (s) => {
          const res = await miscApi.listTemplates(s);
          const rows = Array.isArray(res) ? res : (res?.items || []);
          return [s, rows as unknown as TemplateRow[]] as const;
        }),
      );
      const mapped: Record<string, TemplateRow[]> = {};
      for (const [s, rows] of entries) mapped[s] = rows;
      bySuite.value = mapped;
    } else {
      const res = await miscApi.listTemplates();
      const rows = (Array.isArray(res) ? res : (res?.items || [])) as unknown as TemplateRow[];
      suites.value = defaultSuite.value ? [defaultSuite.value] : ['默认'];
      bySuite.value = { [suites.value[0]]: rows };
    }
  } catch (err) {
    toast(err instanceof Error ? err.message : '加载模板列表失败', 'err');
  } finally {
    loading.value = false;
  }
}

onMounted(loadAll);
</script>

<template>
  <div class="stack">
    <div class="card stack" style="gap: 10px;">
      <div class="card-head" style="margin: 0;">
        <h2 class="card-title" style="margin: 0;">声明式归档套系（suite.yaml v2）</h2>
        <button class="btn sm" type="button" :disabled="loading" @click="loadAll">
          {{ loading ? '刷新中…' : '刷新' }}
        </button>
      </div>
      <div class="tabs" style="margin: 0; flex-wrap: wrap;">
        <button
          class="tab-btn"
          :class="{ active: activeSuite === '__all__' }"
          type="button"
          @click="activeSuite = '__all__'"
        >
          全部套系 ({{ totalCount }})
        </button>
        <button
          v-for="name in suites"
          :key="name"
          class="tab-btn"
          :class="{ active: activeSuite === name }"
          type="button"
          @click="activeSuite = name"
        >
          {{ name }}<span v-if="name === defaultSuite" class="muted" style="font-size: 11px;"> · 默认</span> ({{ (bySuite[name] || []).length }})
        </button>
      </div>
    </div>

    <div class="card" style="padding: 0; overflow: hidden;">
      <table class="tbl">
        <thead>
          <tr>
            <th>模板名称</th>
            <th>套系</th>
            <th>类型</th>
            <th>可自动生成</th>
            <th>占位符数</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="(it, idx) in visibleItems" :key="`${it.suite}-${it.name}-${idx}`">
            <td><strong>{{ it.name }}</strong></td>
            <td><span class="badge brand">{{ it.suite }}</span></td>
            <td class="mono muted">{{ it.kind || '—' }}</td>
            <td>
              <span v-if="it.fillable !== false" class="badge ok">可填充</span>
              <span v-else class="badge warn" :title="it.reason || '人工填写'">仅校验</span>
            </td>
            <td class="mono">{{ Array.isArray(it.placeholders) ? it.placeholders.length : 0 }}</td>
          </tr>
          <tr v-if="!visibleItems.length">
            <td colspan="5" class="muted" style="padding: 18px; text-align: center;">
              {{ loading ? '加载中…' : '暂无可展示模板条目' }}
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>
</template>
