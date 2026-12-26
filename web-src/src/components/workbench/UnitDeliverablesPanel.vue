<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue';
import { apiDownloadUrl } from '@/api/http';
import { PULSE_PACKS } from '@/api/constants';
import { hasSwHost } from '@/api/swHost';
import type { AssetItem, DeliverableItem } from '@/api/v7';
import type { WorkbenchStep } from '@/stores/session';

const props = defineProps<{
  unitKind: string;
  casePseudonym?: string;
  factsRev: number;
  unitSpecs: Array<Record<string, unknown>>;
  dlvByKey: Record<string, DeliverableItem>;
  assetById: Record<string, AssetItem>;
  canWrite: boolean;
  busy: string;
  stage?: WorkbenchStep;
  highlightKey?: string;
}>();

const emit = defineEmits<{
  (e: 'run-pack', packKind: string): void;
  (e: 'preview', asset: AssetItem): void;
  (e: 'open-wps', key: string): void;
  (e: 'rollback', key: string): void;
}>();

const PRE_KEYS = new Set(['plan', 'notice', 'signin', 'satisfaction_raw']);
const POST_KEYS = new Set(['brief', 'supervision', 'summary']);
const STAGE_TO_PACK: Record<string, string> = {
  pre: 'pre_pack',
  post: 'post_pack',
  finance: 'finance_pack',
};

const openMenuKey = ref('');
const panelEl = ref<HTMLElement | null>(null);
const inDesktop = computed(() => hasSwHost());

const visiblePacks = computed(() => {
  const st = props.stage || 'all';
  if (st === 'all' || !STAGE_TO_PACK[st]) return PULSE_PACKS;
  return PULSE_PACKS.filter((pk) => pk.key === STAGE_TO_PACK[st]);
});

const visibleSpecs = computed(() => {
  const st = props.stage || 'all';
  if (props.unitKind === 'case' || st === 'all') return props.unitSpecs;
  if (st === 'pre') return props.unitSpecs.filter((sp) => PRE_KEYS.has(String(sp.key)));
  if (st === 'post') return props.unitSpecs.filter((sp) => POST_KEYS.has(String(sp.key)));
  return props.unitSpecs.filter((sp) => {
    const k = String(sp.key);
    return !PRE_KEYS.has(k) && !POST_KEYS.has(k);
  });
});

function isOutOfSync(dlv: DeliverableItem | undefined): boolean {
  if (!dlv || dlv.based_on_facts_rev == null) return false;
  return dlv.based_on_facts_rev < props.factsRev;
}

function toggleMenu(key: string) {
  openMenuKey.value = openMenuKey.value === key ? '' : key;
}

function closeMenu() {
  openMenuKey.value = '';
}

function onDocClick(ev: MouseEvent) {
  const t = ev.target as HTMLElement | null;
  if (!t?.closest('.more-menu-wrap')) closeMenu();
}

function onPrimaryAction(key: string) {
  const dlv = props.dlvByKey[key];
  if (!dlv) return;
  if (dlv.current_asset_id) {
    if (inDesktop.value) emit('open-wps', key);
    else emit('preview', props.assetById[dlv.current_asset_id]);
    return;
  }
  if (dlv.signed_asset_id) {
    emit('preview', props.assetById[dlv.signed_asset_id]);
  }
}

watch(
  () => props.highlightKey,
  (hk) => {
    if (!hk) return;
    nextTick(() => {
      const target = panelEl.value?.querySelector(`[data-guide-key="${hk}"]`);
      if (target) target.scrollIntoView({ behavior: 'smooth', block: 'center' });
    });
  },
);

onMounted(() => window.addEventListener('click', onDocClick));
onUnmounted(() => window.removeEventListener('click', onDocClick));
</script>

<template>
  <section ref="panelEl" class="card stack" style="gap: 12px;">
    <div class="card-head" style="margin: 0;">
      <h3 class="card-title">🌸 生成与材料清单</h3>
      <span v-if="unitKind !== 'case' && (stage || 'all') !== 'all'" class="muted" style="font-size: 12px;">
        当前仅显示本步骤需要的文件
      </span>
    </div>

    <div v-if="unitKind === 'case'" class="pulse-grid">
      <button
        class="pulse-btn"
        :class="{ 'guide-spotlight': highlightKey === 'pack' }"
        data-guide-key="pack"
        type="button"
        :disabled="Boolean(busy)"
        @click="emit('run-pack', 'case_pack')"
      >
        <strong>一键生成脱敏个案包</strong>
        <span class="muted">化名：{{ casePseudonym || '案主（化名）' }}</span>
      </button>
    </div>
    <div v-else class="pulse-grid">
      <button
        v-for="pk in visiblePacks"
        :key="pk.key"
        class="pulse-btn"
        :class="{ 'guide-spotlight': highlightKey === 'pack' }"
        data-guide-key="pack"
        type="button"
        :disabled="Boolean(busy)"
        @click="emit('run-pack', pk.key)"
      >
        <strong>{{ busy === pk.key ? '正在生成…' : pk.title }}</strong>
        <span class="muted">{{ pk.desc }}</span>
      </button>
    </div>

    <table class="tbl">
      <thead>
        <tr><th>材料名称</th><th>进度</th><th style="width: 170px;">操作</th></tr>
      </thead>
      <tbody>
        <tr
          v-for="sp in visibleSpecs"
          :key="String(sp.key)"
          :data-guide-key="String(sp.key)"
          :class="{ 'guide-spotlight': highlightKey === String(sp.key) }"
        >
          <td>
            <span v-if="sp.prefix" class="muted mono">{{ sp.prefix }}</span><strong>{{ sp.name }}</strong>
          </td>
          <td>
            <template v-if="dlvByKey[String(sp.key)]?.current_asset_id">
              <span class="badge ok">已生成</span>
              <span v-if="dlvByKey[String(sp.key)].source === 'wps_edited'" class="badge brand" style="margin-left: 4px;">已手动定稿</span>
              <span v-if="isOutOfSync(dlvByKey[String(sp.key)])" class="badge warn" style="margin-left: 4px;">信息有变动</span>
            </template>
            <span v-else-if="dlvByKey[String(sp.key)]?.signed_asset_id" class="badge ok">已传签字件</span>
            <span v-else class="badge">待生成</span>
            <span v-if="dlvByKey[String(sp.key)]?.current_asset_id && dlvByKey[String(sp.key)]?.signed_asset_id" class="badge ok" style="margin-left: 4px;">含签字件</span>
          </td>
          <td>
            <div
              v-if="dlvByKey[String(sp.key)]?.current_asset_id || dlvByKey[String(sp.key)]?.signed_asset_id"
              class="row"
              style="gap: 6px; flex-wrap: nowrap;"
            >
              <button class="btn primary sm" type="button" @click="onPrimaryAction(String(sp.key))">
                {{
                  dlvByKey[String(sp.key)]?.current_asset_id
                    ? (inDesktop ? '用 WPS 打开' : '预览')
                    : '预览签字件'
                }}
              </button>

              <div class="more-menu-wrap">
                <button
                  class="btn ghost sm"
                  type="button"
                  title="更多操作"
                  @click.stop="toggleMenu(String(sp.key))"
                >
                  ⋯
                </button>
                <div v-if="openMenuKey === String(sp.key)" class="more-menu-pop">
                  <template v-if="dlvByKey[String(sp.key)]?.current_asset_id">
                    <button
                      v-if="inDesktop"
                      class="more-menu-item"
                      type="button"
                      @click="closeMenu(); emit('preview', assetById[dlvByKey[String(sp.key)].current_asset_id!])"
                    >
                      在线预览
                    </button>
                    <button
                      v-else
                      class="more-menu-item"
                      type="button"
                      @click="closeMenu(); emit('open-wps', String(sp.key))"
                    >
                      用 WPS 打开
                    </button>
                    <button
                      class="more-menu-item"
                      type="button"
                      @click="closeMenu(); apiDownloadUrl(`/v7/assets/${dlvByKey[String(sp.key)].current_asset_id}/download`, assetById[dlvByKey[String(sp.key)].current_asset_id!]?.orig_filename)"
                    >
                      下载文件
                    </button>
                    <button
                      v-if="(dlvByKey[String(sp.key)].history_asset_ids || []).length && canWrite"
                      class="more-menu-item danger"
                      type="button"
                      @click="closeMenu(); emit('rollback', String(sp.key))"
                    >
                      回滚上一版
                    </button>
                  </template>
                  <template v-if="dlvByKey[String(sp.key)]?.signed_asset_id">
                    <button
                      v-if="dlvByKey[String(sp.key)]?.current_asset_id"
                      class="more-menu-item"
                      type="button"
                      @click="closeMenu(); emit('preview', assetById[dlvByKey[String(sp.key)].signed_asset_id!])"
                    >
                      预览签字件
                    </button>
                    <button
                      class="more-menu-item"
                      type="button"
                      @click="closeMenu(); apiDownloadUrl(`/v7/assets/${dlvByKey[String(sp.key)].signed_asset_id}/download`, assetById[dlvByKey[String(sp.key)].signed_asset_id!]?.orig_filename)"
                    >
                      下载签字件
                    </button>
                  </template>
                </div>
              </div>
            </div>
            <span v-else class="muted">—</span>
          </td>
        </tr>
        <tr v-if="!visibleSpecs.length">
          <td colspan="3" class="muted">本步骤暂无对应文档，可切换其他步骤或点「全部展开」。</td>
        </tr>
      </tbody>
    </table>
  </section>
</template>
