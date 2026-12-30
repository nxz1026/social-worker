<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue';
import { apiDownloadUrl, apiFetch } from '@/api/http';
import { PULSE_PACKS } from '@/api/constants';
import { hasSwHost } from '@/api/swHost';
import type { AssetItem, DeliverableItem } from '@/api/v7';
import type { WorkbenchStep } from '@/stores/session';
import { toast } from '@/stores/session';

const props = defineProps<{
  unitId?: string;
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
  canGeneratePost?: boolean;
  postBlockReason?: string;
  naKeys?: string[];
}>();

const emit = defineEmits<{
  (e: 'run-pack', packKind: string, style: string): void;
  (e: 'run-single', packKind: string, docKey: string, style: string): void;
  (e: 'upload-override', docKey: string, file: File): void;
  (e: 'preview', asset: AssetItem): void;
  (e: 'open-wps', key: string): void;
  (e: 'rollback', key: string): void;
  (e: 'upload-deliverable', key: string, file: File, slot: 'primary' | 'signed'): void;
  (e: 'set-status', key: string, status: 'active' | 'na'): void;
  (e: 'ai-tone', key: string): void;
}>();

const overrideInput = ref<HTMLInputElement | null>(null);
const overrideTargetKey = ref('');
const deliverableUploadInput = ref<HTMLInputElement | null>(null);
const uploadTargetKey = ref('');
const uploadSlot = ref<'primary' | 'signed'>('primary');
const archivingKey = ref('');

async function archiveToKb(key: string) {
  if (!props.unitId) {
    toast('缺少活动标识，无法收入机构范例库', 'err');
    return;
  }
  if (archivingKey.value) return;
  archivingKey.value = key;
  try {
    await apiFetch('/kb/public/from-deliverable', {
      method: 'POST',
      body: { unit_id: props.unitId, deliverable_key: key, category: '机构范例' },
    });
    toast('已收入机构范例库', 'ok');
  } catch (err) {
    toast(err instanceof Error ? err.message : '收入机构范例库失败', 'err');
  } finally {
    archivingKey.value = '';
  }
}

function triggerUpload(key: string, slot: 'primary' | 'signed') {
  uploadTargetKey.value = key;
  uploadSlot.value = slot;
  closeMenu();
  deliverableUploadInput.value?.click();
}

function onDeliverableUploadPicked(ev: Event) {
  const inp = ev.target as HTMLInputElement;
  const f = inp.files?.[0];
  const k = uploadTargetKey.value;
  const slot = uploadSlot.value;
  inp.value = '';
  uploadTargetKey.value = '';
  if (f && k) emit('upload-deliverable', k, f, slot);
}

function isNaKey(key: string): boolean {
  return (props.naKeys || []).includes(key);
}

function isDocxDeliverable(key: string): boolean {
  const dlv = props.dlvByKey[key];
  if (!dlv?.current_asset_id) return false;
  const asset = props.assetById[dlv.current_asset_id];
  return /\.docx$/i.test(String(asset?.orig_filename || ''));
}

function triggerUploadOverride(key: string) {
  overrideTargetKey.value = key;
  closeMenu();
  overrideInput.value?.click();
}

function onOverridePicked(ev: Event) {
  const inp = ev.target as HTMLInputElement;
  const f = inp.files?.[0];
  const k = overrideTargetKey.value;
  inp.value = '';
  overrideTargetKey.value = '';
  if (f && k) emit('upload-override', k, f);
}

const STYLE_OPTIONS = [
  { value: '务实', label: '务实风（默认）' },
  { value: '平实', label: '平实风' },
  { value: '党建', label: '党建风' },
  { value: '轻松活泼', label: '轻松活泼' },
];
const selectedStyle = ref('务实');

function packKindForDocKey(key: string): string {
  if (key === 'catalog') return 'catalog';
  if (PRE_KEYS.has(key)) return 'pre_pack';
  if (POST_KEYS.has(key)) return 'post_pack';
  return 'finance_pack';
}

function isPostBlocked(packKind: string): boolean {
  return packKind === 'post_pack' && props.canGeneratePost === false;
}

const PRE_KEYS = new Set(['plan', 'notice', 'signin', 'satisfaction_raw']);
const POST_KEYS = new Set(['brief', 'supervision', 'summary', 'satisfaction_summary']);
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

function formatBjt(raw?: string | null): string {
  if (!raw) return '—';
  let s = String(raw).trim();
  // 若后端返回无时区的 UTC 时间字符串（如 "2026-12-28 01:22:00"），按 UTC 解析再转本地时间
  if (/^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2})?(\.\d+)?$/.test(s)) {
    s = s.replace(' ', 'T') + 'Z';
  }
  const d = new Date(s);
  if (Number.isNaN(d.getTime())) return '—';
  return d.toLocaleString('zh-CN', {
    timeZone: 'Asia/Shanghai',
    hour12: false,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  });
}

function lastGeneratedAt(key: string): string {
  const dlv = props.dlvByKey[key];
  if (!dlv) return '—';
  const asset = dlv.current_asset_id ? props.assetById[dlv.current_asset_id] : undefined;
  return formatBjt(asset?.created_at || dlv.updated_at || dlv.created_at);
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

function previewAssetById(assetId?: string | null) {
  if (!assetId) return;
  const asset = props.assetById[assetId];
  if (asset) emit('preview', asset);
}

async function downloadAsset(assetId?: string | null, filename?: string) {
  if (!assetId) return;
  try {
    await apiDownloadUrl(`/v7/assets/${encodeURIComponent(assetId)}/download`, filename);
  } catch (err) {
    toast(err instanceof Error ? err.message : '下载失败', 'err');
  }
}

async function downloadCatalogDocx() {
  if (!props.unitId) return;
  try {
    await apiDownloadUrl(`/v7/units/${encodeURIComponent(props.unitId)}/catalog`, '活动目录.docx');
    toast('活动目录.docx 已开始下载', 'ok');
  } catch (err) {
    toast(err instanceof Error ? err.message : '下载活动目录失败', 'err');
  }
}

function onPrimaryAction(key: string) {
  const dlv = props.dlvByKey[key];
  if (!dlv) return;
  if (dlv.current_asset_id) {
    if (inDesktop.value) emit('open-wps', key);
    else previewAssetById(dlv.current_asset_id);
    return;
  }
  if (dlv.signed_asset_id) {
    previewAssetById(dlv.signed_asset_id);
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
    <input ref="overrideInput" type="file" accept=".docx,.doc,.xlsx,.xls,.pdf" hidden @change="onOverridePicked" />
    <input ref="deliverableUploadInput" type="file" hidden @change="onDeliverableUploadPicked" />
    <div class="card-head" style="margin: 0; gap: 8px; flex-wrap: wrap;">
      <h3 class="card-title">🌸 生成与材料清单</h3>
      <div class="row" style="gap: 8px;">
        <label v-if="unitKind !== 'case'" class="row" style="gap: 4px; font-size: 12px;">
          <span class="muted">生成风格</span>
          <select v-model="selectedStyle" style="padding: 3px 6px; font-size: 12px;">
            <option v-for="opt in STYLE_OPTIONS" :key="opt.value" :value="opt.value">{{ opt.label }}</option>
          </select>
        </label>
        <span v-if="unitKind !== 'case' && (stage || 'all') !== 'all'" class="muted" style="font-size: 12px;">
          当前仅显示本步骤需要的文件
        </span>
      </div>
    </div>

    <div v-if="unitKind === 'case'" class="pulse-grid">
      <button
        class="pulse-btn"
        :class="{ 'guide-spotlight': highlightKey === 'pack' }"
        data-guide-key="pack"
        type="button"
        :disabled="Boolean(busy)"
        @click="emit('run-pack', 'case_pack', selectedStyle)"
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
        :disabled="Boolean(busy) || isPostBlocked(pk.key)"
        :title="isPostBlocked(pk.key) ? (postBlockReason || '请先录入活动内容或上传活动照片') : ''"
        @click="emit('run-pack', pk.key, selectedStyle)"
      >
        <strong>{{ busy === pk.key ? '正在生成…' : pk.title }}</strong>
        <span class="muted">{{ isPostBlocked(pk.key) ? (postBlockReason || '请先补充内容或照片') : pk.desc }}</span>
      </button>
    </div>

    <table class="tbl">
      <thead>
        <tr><th>材料名称</th><th>进度</th><th style="width: 150px;">上次生成时间</th><th style="width: 170px;">操作</th></tr>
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
            <span v-if="isNaKey(String(sp.key))" class="badge muted" style="margin-left: 4px;">不适用</span>
          </td>
          <td class="muted mono" style="font-size: 12px; white-space: nowrap;">
            {{ lastGeneratedAt(String(sp.key)) }}
          </td>
          <td>
            <div class="stack" style="gap: 4px;">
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
                        class="more-menu-item"
                        type="button"
                        @click="closeMenu(); previewAssetById(dlvByKey[String(sp.key)].current_asset_id)"
                      >
                        在线预览
                      </button>
                      <button
                        v-if="inDesktop"
                        class="more-menu-item"
                        type="button"
                        @click="closeMenu(); emit('open-wps', String(sp.key))"
                      >
                        用 WPS 打开
                      </button>
                      <button
                        class="more-menu-item"
                        type="button"
                        @click="closeMenu(); downloadAsset(dlvByKey[String(sp.key)].current_asset_id, assetById[dlvByKey[String(sp.key)].current_asset_id!]?.orig_filename)"
                      >
                        下载文件
                      </button>
                      <button
                        v-if="canWrite && isDocxDeliverable(String(sp.key))"
                        class="more-menu-item"
                        type="button"
                        :disabled="Boolean(busy)"
                        @click="closeMenu(); emit('ai-tone', String(sp.key))"
                      >
                        去 AI 味润色
                      </button>
                      <button
                        v-if="canWrite"
                        class="more-menu-item"
                        type="button"
                        :disabled="archivingKey === String(sp.key)"
                        @click="closeMenu(); archiveToKb(String(sp.key))"
                      >
                        {{ archivingKey === String(sp.key) ? '正在收入…' : '收入机构范例库' }}
                      </button>
                      <button
                        v-if="canWrite"
                        class="more-menu-item"
                        type="button"
                        @click="triggerUploadOverride(String(sp.key))"
                      >
                        上传覆盖（定稿）
                      </button>
                      <button
                        v-if="canWrite"
                        class="more-menu-item"
                        type="button"
                        :disabled="isPostBlocked(packKindForDocKey(String(sp.key))) || Boolean(busy)"
                        :title="isPostBlocked(packKindForDocKey(String(sp.key))) ? (postBlockReason || '请先录入内容或上传活动照片') : ''"
                        @click="closeMenu(); emit('run-single', packKindForDocKey(String(sp.key)), String(sp.key), selectedStyle)"
                      >
                        重新生成此文件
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
                        @click="closeMenu(); previewAssetById(dlvByKey[String(sp.key)].signed_asset_id)"
                      >
                        预览签字件
                      </button>
                      <button
                        class="more-menu-item"
                        type="button"
                        @click="closeMenu(); downloadAsset(dlvByKey[String(sp.key)].signed_asset_id, assetById[dlvByKey[String(sp.key)].signed_asset_id!]?.orig_filename)"
                      >
                        下载签字件
                      </button>
                    </template>
                  </div>
                </div>
              </div>
              <button
                v-else-if="canWrite"
                class="btn sm"
                type="button"
                :disabled="isPostBlocked(packKindForDocKey(String(sp.key))) || Boolean(busy)"
                :title="isPostBlocked(packKindForDocKey(String(sp.key))) ? (postBlockReason || '请先录入内容或上传活动照片') : ''"
                @click="emit('run-single', packKindForDocKey(String(sp.key)), String(sp.key), selectedStyle)"
              >
                {{ busy === String(sp.key) ? '生成中…' : '单独生成' }}
              </button>
              <button
                v-else-if="String(sp.key) === 'catalog' && unitId"
                class="btn sm"
                type="button"
                @click="downloadCatalogDocx"
              >
                下载目录
              </button>
              <span v-else class="muted">—</span>

              <div v-if="String(sp.key) === 'catalog' && unitId && !dlvByKey['catalog']?.current_asset_id" class="row" style="gap: 4px; flex-wrap: wrap;">
                <button
                  v-if="canWrite"
                  class="btn ghost sm"
                  type="button"
                  title="即时生成并下载活动目录.docx"
                  @click="downloadCatalogDocx"
                >
                  直接下载
                </button>
              </div>

              <div v-if="canWrite" class="row" style="gap: 4px; flex-wrap: wrap;">
                <button
                  class="btn ghost sm"
                  type="button"
                  title="上传该交付物原件"
                  :disabled="Boolean(busy)"
                  @click="triggerUpload(String(sp.key), 'primary')"
                >
                  上传原件
                </button>
                <button
                  class="btn ghost sm"
                  type="button"
                  title="上传该交付物签字扫描件"
                  :disabled="Boolean(busy)"
                  @click="triggerUpload(String(sp.key), 'signed')"
                >
                  上传签字件
                </button>
                <button
                  class="btn ghost sm"
                  type="button"
                  :disabled="Boolean(busy)"
                  @click="emit('set-status', String(sp.key), isNaKey(String(sp.key)) ? 'active' : 'na')"
                >
                  {{ isNaKey(String(sp.key)) ? '恢复适用' : '标为不适用' }}
                </button>
              </div>
            </div>
          </td>
        </tr>
        <tr v-if="!visibleSpecs.length">
          <td colspan="4" class="muted">本步骤暂无对应文档，可切换其他步骤或点「全部展开」。</td>
        </tr>
      </tbody>
    </table>
  </section>
</template>
