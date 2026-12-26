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

bootstrap();
