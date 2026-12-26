<script setup lang="ts">
import { apiDownloadUrl } from '@/api/http';
import { PULSE_PACKS } from '@/api/constants';
import type { AssetItem, DeliverableItem } from '@/api/v7';

const props = defineProps<{
  unitKind: string;
  casePseudonym?: string;
  factsRev: number;
  unitSpecs: Array<Record<string, unknown>>;
  dlvByKey: Record<string, DeliverableItem>;
  assetById: Record<string, AssetItem>;
  canWrite: boolean;
  busy: string;
}>();

const emit = defineEmits<{
  (e: 'run-pack', packKind: string): void;
  (e: 'preview', asset: AssetItem): void;
  (e: 'open-wps', key: string): void;
  (e: 'rollback', key: string): void;
}>();

function isOutOfSync(dlv: DeliverableItem | undefined): boolean {
  if (!dlv || dlv.based_on_facts_rev == null) return false;
  return dlv.based_on_facts_rev < props.factsRev;
}
</script>

<template>
  <section class="card stack" style="gap: 12px;">
    <div class="card-head" style="margin: 0;">
      <h3 class="card-title">🚀 三脉冲打包出稿与交付物清单</h3>
    </div>

    <div v-if="unitKind === 'case'" class="pulse-grid">
      <button class="pulse-btn" type="button" :disabled="Boolean(busy)" @click="emit('run-pack', 'case_pack')">
        <strong>一键脱敏渲染个案档案包</strong>
        <span class="muted">化名：{{ casePseudonym || '案主（化名）' }}</span>
      </button>
    </div>
    <div v-else class="pulse-grid">
      <button
        v-for="pk in PULSE_PACKS"
        :key="pk.key"
        class="pulse-btn"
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
                <button class="btn sm" type="button" @click="emit('preview', assetById[dlvByKey[String(sp.key)].current_asset_id!])">预览</button>
                <button class="btn primary sm" type="button" @click="emit('open-wps', String(sp.key))">用 WPS 打开</button>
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
                  @click="emit('rollback', String(sp.key))"
                >
                  回滚
                </button>
              </template>
              <template v-if="dlvByKey[String(sp.key)]?.signed_asset_id">
                <button
                  class="btn sm"
                  :class="{ primary: !dlvByKey[String(sp.key)]?.current_asset_id }"
                  type="button"
                  @click="emit('preview', assetById[dlvByKey[String(sp.key)].signed_asset_id!])"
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
</template>
