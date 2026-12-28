import { createRouter, createWebHashHistory } from 'vue-router';
import { session, toast } from '@/stores/session';
import AppLayout from '@/components/AppLayout.vue';
import MobileLayout from '@/components/MobileLayout.vue';
import LoginView from '@/views/LoginView.vue';
import DashboardView from '@/views/DashboardView.vue';
import ProjectView from '@/views/ProjectView.vue';
import UnitWorkbenchView from '@/views/UnitWorkbenchView.vue';
import PeopleView from '@/views/PeopleView.vue';
import KbView from '@/views/KbView.vue';
import TemplatesView from '@/views/TemplatesView.vue';
import SettingsView from '@/views/SettingsView.vue';
import AdminView from '@/views/AdminView.vue';
import AiToneView from '@/views/AiToneView.vue';
import MobileFieldView from '@/views/mobile/MobileFieldView.vue';
import MobileCopilotView from '@/views/mobile/MobileCopilotView.vue';
import MobilePeopleView from '@/views/mobile/MobilePeopleView.vue';
import MobileTodoView from '@/views/mobile/MobileTodoView.vue';

const router = createRouter({
  history: createWebHashHistory(),
  routes: [
    { path: '/login', component: LoginView, meta: { public: true, title: '登录' } },
    {
      path: '/',
      component: AppLayout,
      children: [
        { path: '', redirect: '/dashboard' },
        { path: 'dashboard', component: DashboardView, meta: { title: '今日工作台' } },
        { path: 'copilot', redirect: () => { session.copilotOpen = true; return '/dashboard'; } },
        { path: 'projects/:projectId', component: ProjectView, meta: { title: '项目空间' } },
        { path: 'units/:unitId', component: UnitWorkbenchView, meta: { title: '活动工作台' } },
        { path: 'people', component: PeopleView, meta: { title: '人员通讯录' } },
        { path: 'kb', component: KbView, meta: { title: '知识中心' } },
        { path: 'templates', component: TemplatesView, meta: { title: '模板与套系' } },
        { path: 'settings', component: SettingsView, meta: { title: '个人中心' } },
        { path: 'admin', component: AdminView, meta: { title: '系统管理', requiresAdmin: true } },
        { path: 'ai-tone', component: AiToneView, meta: { title: '说人话 · 文风工坊' } },
      ],
    },
    {
      path: '/m',
      component: MobileLayout,
      children: [
        { path: '', redirect: '/m/field' },
        { path: 'field', component: MobileFieldView, meta: { title: '外勤现场采集' } },
        { path: 'units/:unitId', component: MobileFieldView, meta: { title: '活动现场采集' } },
        { path: 'copilot', component: MobileCopilotView, meta: { title: 'AI 小搭档' } },
        { path: 'people', component: MobilePeopleView, meta: { title: '居民走访' } },
        { path: 'todos', component: MobileTodoView, meta: { title: '待办与审阅' } },
      ],
    },
    { path: '/:pathMatch(.*)*', redirect: '/dashboard' },
  ],
});

router.beforeEach((to) => {
  if (to.meta.public) {
    if (session.user) return '/dashboard';
    return true;
  }
  if (!session.user) {
    return '/login';
  }
  if (to.meta.requiresAdmin && session.user.role !== 'admin') {
    toast('仅管理员可访问系统管理', 'warn');
    return '/dashboard';
  }
  return true;
});

export default router;
