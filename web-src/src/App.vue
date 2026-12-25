<script setup lang="ts">
import { session } from '@/stores/session';
</script>

<template>
  <router-view v-if="session.ready" />
  <div v-else class="login-wrap"><div class="muted">正在初始化工作台…</div></div>
</template>
