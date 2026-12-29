import { createApp } from 'vue';
import './styles/theme.css';
import App from './App.vue';
import router from './router';
import { registerUnauthorizedHandler } from './api/http';
import { handleFeishuParams } from './api/feishuAuth';
import { applyTheme, clearSession, hydrateSession, toast } from './stores/session';

applyTheme();

registerUnauthorizedHandler(() => {
  clearSession('登录已失效，请重新登录');
  router.replace('/login');
});

async function bootstrap() {
  const feishu = await handleFeishuParams((msg, kind) => toast(msg, kind));
  if (feishu.notice) {
    clearSession(feishu.notice);
  }
  await hydrateSession();
  const app = createApp(App);
  app.use(router);
  app.mount('#app');
}

function registerServiceWorker(): void {
  if (!import.meta.env.PROD) return;
  if (typeof navigator === 'undefined' || !('serviceWorker' in navigator)) return;
  const isSecure =
    location.protocol === 'https:' ||
    location.hostname === 'localhost' ||
    location.hostname === '127.0.0.1';
  if (!isSecure) return;
  window.addEventListener('load', () => {
    navigator.serviceWorker.register('/app/sw.js', { scope: '/app/' }).catch(() => {
      /* 离线壳注册失败不影响主流程 */
    });
  });
}

registerServiceWorker();
bootstrap();
