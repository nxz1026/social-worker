<script setup lang="ts">
import { onBeforeUnmount, watch } from 'vue';

const props = withDefaults(
  defineProps<{
    open: boolean;
    title?: string;
    maxWidth?: string;
    hideClose?: boolean;
  }>(),
  { title: '', maxWidth: '', hideClose: false },
);

const emit = defineEmits<{ close: [] }>();

function onKeydown(ev: KeyboardEvent) {
  if (ev.key === 'Escape' && props.open) emit('close');
}

watch(
  () => props.open,
  (val) => {
    if (val) window.addEventListener('keydown', onKeydown);
    else window.removeEventListener('keydown', onKeydown);
  },
  { immediate: true },
);

onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKeydown);
});
</script>

<template>
  <div v-if="open" class="modal-mask" @click.self="emit('close')">
    <div class="modal-box" :style="maxWidth ? { maxWidth } : undefined">
      <div v-if="title || !hideClose" class="card-head" style="margin: 0;">
        <h3 class="card-title">{{ title }}</h3>
        <button v-if="!hideClose" class="btn ghost sm" type="button" @click="emit('close')">×</button>
      </div>
      <slot />
      <div v-if="$slots.footer" class="row" style="justify-content: flex-end;">
        <slot name="footer" />
      </div>
    </div>
  </div>
</template>
