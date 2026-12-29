<script setup lang="ts">
import { ref } from 'vue';
import type { AssetItem, InboxItem } from '@/api/v7';

defineProps<{
  pending: InboxItem[];
  assetById: Record<string, AssetItem>;
  previewUrls?: Record<string, string>;
  busy: string;
  hint?: string;
}>();

const emit = defineEmits<{
  (e: 'submit-note', text: string): void;
  (e: 'upload-files', files: File[]): void;
  (e: 'resolve', inboxId: string, decision: 'apply' | 'dismiss'): void;
  (e: 'batch-resolve'): void;
}>();

const dragging = ref(false);
const noteInput = ref('');
const fileInput = ref<HTMLInputElement | null>(null);

function kindLabel(kind: string): string {
  switch (kind) {
    case 'photo_activity': return '现场照';
    case 'photo_material': return '物资照';
    case 'signed_scan': return '签字扫描件';
    case 'invoice': return '发票';
    case 'voice_note': return '速记';
    case 'doc': return '文档';
    default: return kind || '材料';
  }
}

function onDrop(ev: DragEvent) {
  dragging.value = false;
  if (ev.dataTransfer?.files?.length) emit('upload-files', Array.from(ev.dataTransfer.files));
}

function onPick(ev: Event) {
  const inp = ev.target as HTMLInputElement;
  if (inp.files?.length) emit('upload-files', Array.from(inp.files));
  inp.value = '';
}

function onSubmitNote() {
  const txt = noteInput.value.trim();
  if (!txt) return;
  emit('submit-note', txt);
  noteInput.value = '';
}
</script>

<template>
  <section
    class="dropzone stack"
    :class="{ dragging }"
    style="gap: 10px;"
    @dragover.prevent="dragging = true"
    @dragleave.prevent="dragging = false"
    @drop.prevent="onDrop"
  >
    <div class="row" style="justify-content: space-between;">
      <div>
        <strong>✨ 随手丢材料</strong>
        <span class="muted" style="margin-left: 8px;">{{ hint || '拖入照片、发票、签字照或录音，会自动帮你整理归类' }}</span>
      </div>
      <div class="row">
        <input ref="fileInput" type="file" multiple hidden @change="onPick" />
        <button class="btn primary sm" type="button" :disabled="busy === 'inbox'" @click="fileInput?.click()">
          {{ busy === 'inbox' ? '正在整理…' : '+ 选照片或文件' }}
        </button>
      </div>
    </div>

    <form class="row" @submit.prevent="onSubmitNote">
      <input v-model="noteInput" style="flex: 1;" placeholder="随手记一句实到人数、居民反馈或小亮点…" />
      <button class="btn sm" type="submit">记一笔</button>
    </form>

    <div v-if="pending.length" class="stack" style="gap: 6px;">
      <div class="row" style="justify-content: space-between; gap: 8px;">
        <div class="muted"><b>待你确认的材料（{{ pending.length }} 项）</b></div>
        <button
          class="btn primary sm"
          type="button"
          :disabled="busy === 'inbox' || busy === 'inbox-batch'"
          @click="emit('batch-resolve')"
        >
          {{ busy === 'inbox-batch' ? '确认中…' : '一键全部确认填入' }}
        </button>
      </div>
      <div
        v-for="item in pending"
        :key="item.id"
        class="row"
        style="justify-content: space-between; background: var(--surface); padding: 8px 10px; border-radius: 8px; border: 1px solid var(--border); gap: 10px;"
      >
        <div class="row" style="gap: 10px; min-width: 0; flex: 1;">
          <img
            v-if="item.asset_id && previewUrls?.[item.asset_id] && assetById[item.asset_id]?.media_kind === 'photo'"
            :src="previewUrls[item.asset_id]"
            alt=""
            style="width: 44px; height: 44px; object-fit: cover; border-radius: 6px; border: 1px solid var(--border); flex-shrink: 0;"
          />
          <div style="min-width: 0; flex: 1;">
            <div class="row" style="gap: 6px; flex-wrap: wrap;">
              <span class="badge brand">{{ kindLabel(item.detected_kind) }}</span>
              <span style="word-break: break-all;">{{ item.raw_text || assetById[item.asset_id || '']?.orig_filename || item.id }}</span>
            </div>
            <div
              v-if="item.asset_id && (assetById[item.asset_id]?.ocr_text || (assetById[item.asset_id]?.extracted_meta?.matched_items || []).length)"
              class="muted"
              style="font-size: 12px; margin-top: 2px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;"
            >
              <span v-if="(assetById[item.asset_id]?.extracted_meta?.matched_items || []).length">
                识别物品：{{ (assetById[item.asset_id]?.extracted_meta?.matched_items || []).join('、') }} ·
              </span>
              <span v-if="assetById[item.asset_id]?.ocr_text">
                OCR：{{ String(assetById[item.asset_id]?.ocr_text || '').slice(0, 60) }}
              </span>
            </div>
          </div>
        </div>
        <div class="row" style="gap: 6px; flex-shrink: 0;">
          <button class="btn primary sm" type="button" @click="emit('resolve', item.id, 'apply')">确认填入</button>
          <button class="btn sm" type="button" @click="emit('resolve', item.id, 'dismiss')">忽略</button>
        </div>
      </div>
    </div>
  </section>
</template>
