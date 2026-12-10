// 社工管理界面 · ES Module 入口（业务逻辑已按领域拆至 web/modules/*.js）
import { openNewProjectModal, route } from './modules/project-wizard.js';
import { closeModal, openModal, pageHead, setTitle, showLogin } from './modules/shell.js';
import './modules/events.js';

// 为尚未 ES 模块化的经典脚本（core.js / admin-projects.js）提供最小显式桥接
Object.assign(window, {
  showLogin,
  openModal,
  closeModal,
  openNewProjectModal,
  pageHead,
  route,
  setTitle,
});
