<script setup lang="ts">
import { session } from '@/stores/session';

const baseUrl = import.meta.env.BASE_URL || '/app/';
const splashWebm = `${baseUrl}mascot/splash-solo.webm`;
const splashMp4 = `${baseUrl}mascot/splash-solo.mp4`;
const splashPoster = `${baseUrl}mascot/splash-solo-poster.png`;
</script>

<template>
  <router-view v-if="session.ready" />
  <div v-else class="login-wrap">
    <div class="login-card" style="text-align: center; gap: 12px; align-items: center;">
      <div style="width: 100%; max-width: 300px; border-radius: 12px; overflow: hidden; background: #fff; border: 1px solid var(--border);">
        <video
          autoplay
          loop
          muted
          playsinline
          :poster="splashPoster"
          style="display: block; width: 100%; height: auto; aspect-ratio: 420 / 236; object-fit: cover;"
        >
          <source :src="splashWebm" type="video/webm" />
          <source :src="splashMp4" type="video/mp4" />
        </video>
      </div>
      <div class="muted">正在唤醒社工工作台…</div>
    </div>
  </div>
</template>