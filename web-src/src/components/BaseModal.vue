<script lang="ts">
const modalStack: symbol[] = [];
let listenerAttached = false;
const closeHandlers = new Map<symbol, () => void>();

function handleStackKeydown(ev: KeyboardEvent) {
  if (ev.key !== 'Escape' || !modalStack.length) return;
  const topId = modalStack[modalStack.length - 1];
  const fn = closeHandlers.get(topId);
  if (fn) {
    ev.stopPropagation();
    fn();
  }
}

function pushModal(id: symbol, onClose: () => void) {
  closeHandlers.set(id, onClose);
  const idx = modalStack.indexOf(id);
  if (idx >= 0) modalStack.splice(idx, 1);
  modalStack.push(id);
  if (!listenerAttached && typeof window !== 'undefined') {
    window.addEventListener('keydown', handleStackKeydown);
    listenerAttached = true;
  }
}

function popModal(id: symbol) {
  closeHandlers.delete(id);
  const idx = modalStack.indexOf(id);
  if (idx >= 0) modalStack.splice(idx, 1);
  if (!modalStack.length && listenerAttached && typeof window !== 'undefined') {
    window.removeEventListener('keydown', handleStackKeydown);
    listenerAttached = false;
  }
}
</script>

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
const modalId = Symbol('base-modal');

function requestClose() {
  if (props.hideClose) return;
  emit('close');
}

watch(
  () => props.open,
  (val) => {
    if (val) pushModal(modalId, requestClose);
    else popModal(modalId);
  },
  { immediate: true },
);

onBeforeUnmount(() => {
  popModal(modalId);
});
</script>

<template>
  <Teleport to="body">
    <div v-if="open" class="modal-mask" @click.self="requestClose">
      <div
        class="modal-box"
        role="dialog"
        aria-modal="true"
        :aria-label="title || undefined"
        :style="maxWidth ? { maxWidth } : undefined"
      >
        <div v-if="title || !hideClose" class="card-head" style="margin: 0;">
          <h3 class="card-title">{{ title }}</h3>
          <button v-if="!hideClose" class="btn ghost sm" type="button" @click="requestClose">×</button>
        </div>
        <slot />
        <div v-if="$slots.footer" class="row" style="justify-content: flex-end;">
          <slot name="footer" />
        </div>
      </div>
    </div>
  </Teleport>
</template>
