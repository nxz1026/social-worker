<script setup lang="ts">
import { ref } from 'vue';
import { useRouter } from 'vue-router';
import { authApi } from '@/api/v7';
import { hydrateSession, session, themeIcon, themeLabel, toggleTheme } from '@/stores/session';

const router = useRouter();
const username = ref('');
const password = ref('');
const submitting = ref(false);

const baseUrl = import.meta.env.BASE_URL || '/app/';
const splashWebm = `${baseUrl}mascot/splash-solo.webm`;
const splashMp4 = `${baseUrl}mascot/splash-solo.mp4`;
const splashPoster = `${baseUrl}mascot/splash-solo-poster.png`;
const brandHeart = `${baseUrl}mascot/brand-heart.png`;

async function onSubmit() {
  if (!username.value.trim() || !password.value) {
    session.loginError = '请输入账号和密码';
    return;
  }
  submitting.value = true;
  session.loginError = '';
  try {
    const isMobile = window.innerWidth < 768;
    const res = await authApi.login(username.value.trim(), password.value, isMobile ? 'mobile' : 'web');
    session.token = res.token;
    await hydrateSession();
    if (!session.user) {
      throw new Error('登录状态校验失败，请重试');
    }
    router.replace(isMobile ? '/m/field' : '/dashboard');
  } catch (err) {
    session.loginError = err instanceof Error ? err.message : '登录失败，请检查账号密码';
  } finally {
    submitting.value = false;
  }
}
</script>

<template>
  <div class="login-wrap">
    <form
      id="loginForm"
      class="login-card"
      method="post"
      action="javascript:void(0)"
      autocomplete="on"
      @submit.prevent="onSubmit"
    >
      <div style="width: 100%; border-radius: 12px; overflow: hidden; background: #fff; border: 1px solid var(--border); margin-bottom: 2px;">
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

      <div class="row" style="justify-content: space-between;">
        <div class="row">
          <img :src="brandHeart" class="brand-logo" alt="社工工作台" />
          <div>
            <div class="brand-title" style="font-size: 18px;">社工工作台</div>
            <div class="brand-sub">少写一点材料，多留一点时间给居民和自己</div>
          </div>
        </div>
        <button class="btn ghost sm" type="button" :title="`当前主题：${themeLabel()}（点击切换柔白/暖纸/暗色）`" @click="toggleTheme">
          {{ themeIcon() }}
        </button>
      </div>

      <label class="field">
        <span>账号</span>
        <input id="loginUser" v-model="username" name="username" placeholder="请输入用户名" autocomplete="username" required />
      </label>

      <label class="field">
        <span>密码</span>
        <input id="loginPass" v-model="password" name="password" type="password" placeholder="请输入密码" autocomplete="current-password" required />
      </label>

      <div class="login-err">{{ session.loginError }}</div>

      <button id="btnLogin" class="btn primary block lg" type="submit" :disabled="submitting">
        {{ submitting ? '登录中…' : '登录工作台' }}
      </button>
    </form>
  </div>
</template>