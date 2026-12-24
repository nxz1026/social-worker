# social-worker Copilot 实施记录

> 遵循「先落文档 → 再实施 → 完成后回写本记录与 API 文档」纪律。

---

## M1：服务端 Copilot 最小完整闭环（2026-12-24）

### 子任务清单

- [x] 建立方案文档 [`docs/copilot-服务端改造方案.md`](copilot-服务端改造方案.md) 并在 [`docs/README.md`](README.md) 登记
- [x] `migrations/007_copilot_sessions.sql`（会话、消息、待确认动作表，全量幂等 DDL）
- [x] 生成链路增强：
  - `engine/llm_prompts.py`：`build_prompt(..., extra_instructions="")`
  - `engine/llm.py`：`write(..., extra_instructions="")`
  - `api/shared/agent_ops.py`：`_sw_run_impl` 支持 `extra_instructions`（仅非空时传入 `_llm.write`，兼容既有调用与单测 mock）与 `auto_backup=true`（覆盖前备份旧版至 `.trash/`），新增 `restore_activity_backup(...)`
- [x] `engine/copilot/` 纯 Python 核心（零新增第三方依赖）：
  - `__init__.py`
  - `store.py`（PG 持久化 + `sqlite:///:memory:` 线程安全内存降级 + 所有权校验）
  - `resolver.py`（中文任务映射 + 跨项目模糊活动定位 + `unique`/`ambiguous`/`not_found`）
  - `tools.py`（7+1 工具集 + `execute_confirmed_action` 确认执行器，接入 `api_transition_activity_workflow`、`api_create_activity`、`soft_delete_file`）
  - `agent.py`（兼容 OpenAI tool-calling 循环、复用 `llm_client._llm_settings()` 与 `llm_metrics`、SSE 事件回调、活跃活动上下文保持）
- [x] `api/routes/copilot.py` 路由实现（8 个端点：sessions CRUD、suggestions、chat SSE/JSON、actions confirm、undo）与 `api/app.py` 挂载
- [x] `web/modules/copilot.js` 对话主界面（`#/copilot`）、`web/modules/shell.js` 侧边栏入口、`web/modules/project-wizard.js` 路由注册、`web/app.css` 亮/暗/窄屏样式（支持 `window.SW_HOST.openFile` 按钮自动显隐）、`web/index.html` 缓存版本号更新至 `?v=20261224c`
- [x] `tests/test_copilot.py` 单元测试 + 全量回归 + 前端 JS 语法检查 + `scripts/stats.py`
- [x] 回写 `docs/API-使用说明.md`（§14.11 与 `/api/sw/run` 新增参数说明）与本记录

### 改动文件清单

- 新增：`migrations/007_copilot_sessions.sql`、`engine/copilot/{__init__,store,resolver,tools,agent}.py`、`api/routes/copilot.py`、`web/modules/copilot.js`、`tests/test_copilot.py`、`docs/copilot-服务端改造方案.md`、`docs/copilot-实施记录.md`
- 修改：`engine/llm_prompts.py`、`engine/llm.py`、`api/shared/agent_ops.py`、`api/app.py`、`web/index.html`、`web/app.css`、`web/modules/shell.js`、`web/modules/project-wizard.js`、`docs/README.md`、`docs/API-使用说明.md`

### 验证结果

1. **JS 语法检查**：
   - `node --check web/app.js` + `web/modules/*.js` → `JS OK`
2. **首轮定向测试（`tests/test_copilot.py tests/test_repo.py`）**：
   - `20 passed in 16.37s`
3. **全量测试（`./scripts/run_tests.sh`）**：
   - 首轮发现 1 处兼容问题：`tests/test_api_sw.py::test_run_task_uses_llm_and_default_template` mock 了不带 `extra_instructions` 的 `_llm.write` lambda，其余 `1481 passed, 90 skipped`
   - 修复：`api/shared/agent_ops.py` 仅在 `extra_instructions` 非空时向 `_llm.write` 传递该关键字参数
4. **修复后回归（`tests/test_api_sw.py tests/test_copilot.py tests/test_repo.py tests/test_api_readme.py`）**：
   - `49 passed, 1 skipped in 16.30s`（0 failed）
5. **发布前全量回归（`./scripts/run_tests.sh`）**：
   - `1482 passed, 90 skipped in 46.30s`（0 failed）
6. **路由统计（`python3 scripts/stats.py`）**：
   - `端点：132 个路径`（较改动前新增 7 个 `/api/copilot/*` 路径 / 8 个操作，零缺失路由）

### 约束核对

- `requirements.txt` 未新增任何依赖（保持 11 个直接依赖）。
- 关联桌面端仓 `social-worker-desktop` 已绑定并推送至 `https://github.com/nxz1026/social-worker-desktop`（`a0bfacd`）。

### 下一步

1. **M2（服务端后续增量，供桌面端 M2 联动）**：暴露通用语音转写端点 `POST /api/asr`（复用 `sw-bridge` `faster-whisper` / 飞书 STT），并为桌面端自定义全局快捷键悬浮框与多图压缩预检提供支撑。

---

## M1.1：桌面端对齐（右侧 Copilot 侧边栏 + WPS 打开回传）（2026-12-24）

### 改动内容
- **覆盖上传自动备份**（`api/routes/assets.py`）：`POST /api/projects/{name}/activities/{dirname}/upload` 新增可选表单参数 `overwrite=true`（覆盖前自动备份旧版至 `.trash/` 并返回 `backup_path`；显式收敛 `FormInfo` 默认值为 `False` 兼容直接函数调用）。
- **右侧可收起 Copilot 侧边栏**（`web/index.html`、`web/app.css`、`web/modules/copilot.js`、`web/modules/shell.js`、`web/modules/project-wizard.js`、`web/modules/events.js`）：顶栏新增 `✦ AI 助手` 开关，`#/dashboard` 桌面宽屏默认展开 `#copilotDock`，窄屏滑出抽屉；缓存版本号升至 `?v=20261224d`。
- **桌面端 WPS/Word 打开与同步横幅**（`web/modules/activity.js`、`web/modules/copilot.js`、`web/modules/events.js`）：活动文件列表与预览弹窗在 `window.SW_HOST.openFile` 可用时自动呈现 `[用 WPS/Word 打开]`；新增全局 `sw-host:file-modified` 横幅（`[立即同步]` / `[忽略]`）。
- **测试与文档**：`tests/test_copilot.py` 新增 `test_activity_upload_overwrite_with_auto_backup`；同步 `docs/API-使用说明.md` 与本记录。

### 关联客户端构建
- `social-worker-desktop` commit `a49e4c9` 已通过 GitHub Actions `windows-latest` 构建（run `51579596108`），产出免管理员中文 NSIS 安装包。

---

## M1.2：客户端自动日志、安全远程调试、自动更新源与 Jade Studio 全新视觉重构（2026-12-24）

### 范围
1. **`migrations/008_client_telemetry.sql`**：幂等创建 `client_logs`（自动上报脱敏日志）与 `client_debug_commands`（安全白名单远程调试指令队列）。
2. **`api/routes/client_ops.py`**：日志上报/管理员检索、远程调试 poll/report/dispatch（仅允许 `dump_logs`/`health_check`/`reload_ui`/`check_update`）、自建 Tauri Updater 更新源 `/api/public/desktop/latest.json` 与 `/download/{filename}`。
3. **`scripts/publish_desktop_release.sh`**：一键从 GitHub Actions 拉取签名后的 `.exe` + `.exe.sig` 发布至 `/srv/social-work/state/desktop-releases/`。
4. **Web 端「Jade Studio」桌面视觉重构**：重写 `web/app.css` 修复浅色模式下侧边栏/顶栏硬编码暗色问题，升级 2 列主数据网格、单行核对清单、现代化 KPI 与 Copilot 右侧工作区。
