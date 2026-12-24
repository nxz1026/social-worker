# 社工工作台 UI v5 实施记录

> 遵循「先落文档 → 再实施 → 校验通过 → 回写结果」纪律。
> 设计蓝图见 [`ui-v5-重设计方案.md`](ui-v5-重设计方案.md)。

## 进度清单

- [x] 落地设计方案 [`ui-v5-重设计方案.md`](ui-v5-重设计方案.md) 与本实施记录
- [x] 重构 `web/index.html`、`web/modules/ui.js`、`web/modules/shell.js`（扁平化导航 + 组件基元）
- [x] 推倒重做三大核心工作台：`projects.js`（今日工作台 + 统一项目工作区）、`activity.js` / `activity-stage.js` / `people-activity.js`（紧凑头部 + 3 页签活动工作台）
- [x] 统一精修次级页面：`kb.js` / `docs.js`（单层 5 页签）、`admin.js` / `admin-projects.js`（统一 3 页签 + 操作下拉）、`events.js` / `project-wizard.js`
- [x] 推倒重写 `web/app.css` 设计系统（浅/暗双主题 Token + 桌面双宽度响应式适配）
- [x] 执行 `node --check` 与 `./scripts/run_tests.sh` 全量校验（`1486 passed, 90 skipped`）
- [x] 提交推送并执行 `./deploy.sh` 部署校验（见下方实测记录）

## 实测与发布记录

- `node --check web/*.js web/modules/*.js`：全部通过
- `./scripts/run_tests.sh`：`1486 passed, 90 skipped in 45.16s`（0 failed）
- 缓存版本：`app.css?v=20261224f`、`app.js?v=20261224f`、`admin-projects.js?v=20261224f`
- 契约守卫：`test_repo.py`、`test_template_llm_coverage.py`、`test_web_util.py` 全部通过（保留 `activity-modals.js` 的 `LLM_TASK_BY_TPL` 与 `REQUIRED_LLM_TASKS`、仅 1 段 `sw_theme` 内联脚本、POST `#loginForm`、全部静态 ID）
