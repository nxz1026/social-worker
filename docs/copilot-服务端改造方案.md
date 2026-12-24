# social-worker Copilot 服务端改造方案（定位 A：垂直业务副驾）

> **制定日期**：2026-12-24  
> **定位**：社工垂直业务 AI 副驾（**对话即入口 / Chat-First**）——一线社工不用点多层菜单、不用填表单，直接说一句「帮我生成 XX 活动计划书，预算 1200」，系统模糊定位活动、注入增量要求、自动备份旧版并直接把成品卡递到手里。  
> **关联客户端仓**：`/home/ubuntu/DSH/social-worker-desktop`（Tauri 2 Windows 10/11 客户端，通过统一 `window.SW_HOST` 桥接契约复用本仓 `web/`）

---

## 一、架构选型：零新增依赖纯 Python Agent Loop

| 对比维度 | 结论 |
| :--- | :--- |
| 依赖增量 | **零新增第三方依赖**（继续保持 `requirements.txt` 的 11 个直接依赖） |
| 运行时 | 直接嵌入 `social-worker` FastAPI 进程，**无需额外 Node.js 容器**，多租户 `Dockerfile.tenant` 开箱即用 |
| 能力复用 | 直接复用 `engine/llm_client.py`（`_llm_settings`、用户级 `llm_override_ctx`）、`api/user_creds.py`、`engine/llm_metrics.py`、`api/shared/agent_ops.py`、`engine/field_notes.py`、`api/db.py` 连接池与 PG 迁移体系 |
| 权限边界 | 所有业务 Tool 强制透传当前登录用户的 `user` 与 `conn`，严格沿用 `admin`/`editor`/`viewer` 与项目级 `write`/`readonly` 权限 |
| 黄金原则 | 数字、编号、15 项核对、写盘自愈全部走确定性引擎；Agent 只负责意图理解、模糊消歧、多步工具编排与口语化回应 |

---

## 二、数据模型（`migrations/007_copilot_sessions.sql`）

1. **`copilot_sessions`**：四端共享的对话会话表，保存 `user_id`、`title`、当前上下文 `active_project` / `active_activity` 与扩展 `context`（JSONB），让追问（如「把预算改成 800 重新出一版」）无需重复报活动名。
2. **`copilot_messages`**：消息历史表（`role`、`content`、`cards` JSONB、`tool_calls` JSONB），支持恢复历史会话及交互式卡片。
3. **`copilot_pending_actions`**：高风险待确认动作表（`action_type`、`summary`、`payload`、`status`、`result`、`resolved_at`），防止越权执行与重复确认（已处理动作再次确认返回 `409`）。

> 单元测试在 `sqlite:///:memory:` 下自动降级为线程安全内存存储，保持既有无 PG 单测快速可用。

---

## 三、生成链路增强（向后 100% 兼容）

1. **`extra_instructions`（口语增量指令透传）**
   - `engine/llm_prompts.py` 的 `build_prompt(..., extra_instructions="")`
   - `engine/llm.py` 的 `write(..., extra_instructions="")`
   - `api/shared/agent_ops.py` 的 `_sw_run_impl(...)` 读取 `body.get("extra_instructions")`
   - 非空时（去除首尾空白、上限 2000 字符）追加在 prompt 中，指示模型优先吸收用户关于预算、对象、主题、环节与语气的具体要求，同时严禁编造机构事实或政策文号。
2. **`auto_backup`（覆盖前自动备份 + 一键撤销）**
   - `_sw_run_impl(...)` 读取 `body.get("auto_backup", False)`。
   - 当 `auto_backup=true` 且非 `dry_run` 且目标文件已存在时，自动拷贝旧版至 `<activity>/.trash/<ts>_<filename>`，允许新版覆盖落盘，并在返回体中带出 `backup_path`。
   - 提供 `restore_activity_backup(...)` 与 `POST /api/copilot/undo`，验证写权限与路径安全（必须位于 `.trash/` 下且目标为合法相对路径）后原子恢复旧版，并写入审计日志。

---

## 四、7+1 核心业务工具与三级安全矩阵

| 工具名 | 作用 | 安全策略 |
| :--- | :--- | :--- |
| `resolve_activity` | 在用户可见项目中模糊匹配活动（支持简称/分词/二元重叠/计划项）；并列候选返回 `ambiguous` 并推送消歧按钮卡 | 零确认（只读） |
| `get_my_todos` | 聚合今日待办（缺件活动、督导驳回、待审活动（admin）、临期预警与待跟进居民） | 零确认（只读） |
| `check_activity_gaps` | 查询活动 15 项核对结果、缺失项、已有文件、工作流状态与唯一「下一步建议」 | 零确认（只读） |
| `generate_material` | 调 `_sw_run_impl`（`auto_backup=true` + `extra_instructions`）生成计划书/通知/简报/总结/监督记录，并输出结构化成品卡（含 `client_action` 对接 `window.SW_HOST.openFile`） | 零确认 + 自动备份可撤销 |
| `add_field_note` | 调 `engine.field_notes.append_field_note(..., source="copilot")` 沉淀一手现场速记 | 零确认 |
| `search_kb` | 调 `unified_search` 检索政策知识库与项目资料并带出处 | 零确认（只读） |
| `query_people` | 查询人员通讯录（复用既有脱敏与 RBAC 规则） | 零确认（只读） |
| `propose_confirm_action` | 创建待确认动作（`submit_review` / `create_activity` / `delete_file`）并推送确认卡，绝不静默执行 | 必须人工点确认 |

---

## 五、API 契约（`/api/copilot/*`）

全部端点要求 `Depends(current_user)`：

- `GET /api/copilot/sessions` — 当前用户会话列表（按更新时间倒序）
- `POST /api/copilot/sessions` — 新建会话
- `GET /api/copilot/sessions/{session_id}` — 获取会话详情与消息列表（非本人非 admin 返回 403）
- `DELETE /api/copilot/sessions/{session_id}` — 删除会话（非本人非 admin 返回 403）
- `GET /api/copilot/suggestions` — 基于用户真实项目/活动动态生成最多 3 条开场快捷气泡
- `POST /api/copilot/chat` — 核心对话端点：
  - 支持 `stream: true`（默认，SSE `text/event-stream`，后台线程 + `queue.Queue` 非阻塞推送）
  - 支持 `stream: false`（直接返回完整 JSON `{session_id, reply, cards, active_project, active_activity}`）
  - SSE 事件类型：`status` / `tool_start` / `tool_done` / `card` / `delta` / `done` / `error`
- `POST /api/copilot/actions/{action_id}/confirm` — `{decision: "confirm" | "cancel"}`，幂等防重复（已处理返回 409）
- `POST /api/copilot/undo` — `{project, activity, backup_path, target_path}`，一键恢复覆盖前备份

### 成品卡结构（对接 Web / Tauri `SW_HOST` / 鸿蒙 ArkWeb）

```json
{
  "type": "artifact",
  "title": "已生成活动计划书",
  "project": "惠民社区保障资金项目",
  "activity": "08-端午节手工制作活动-第一期",
  "task": "plan",
  "filename": "01-活动计划书.docx",
  "rel_path": "01-活动计划书.docx",
  "download_url": "/sw-api/api/projects/.../files/download?path=...",
  "preview_url": "/sw-api/api/projects/.../files/preview?path=...",
  "backup_path": ".trash/20261224-120000_01-活动计划书.docx",
  "summary": "已按预算 1200、独居老人对象生成初稿",
  "warnings": [],
  "incomplete_content": false,
  "client_action": {
    "type": "open_file",
    "project": "惠民社区保障资金项目",
    "activity": "08-端午节手工制作活动-第一期",
    "rel_path": "01-活动计划书.docx",
    "filename": "01-活动计划书.docx"
  }
}
```

---

## 六、前端 Chat-First 入口（零构建 ESM）

- 新增 `web/modules/copilot.js` 挂载 `#/copilot` 路由，侧边栏顶部增加「AI 助手」醒目入口。
- 居中极简空态 + 动态快捷气泡 + 会话切换 + SSE 实时步骤条 + 消歧卡 / 成品卡（检测 `window.SW_HOST?.openFile` 自动展示 `[用 WPS/Word 打开]`） / 确认卡 / 一键 `[恢复旧版]`。
- 当前活跃活动提示条（`当前活动：项目 / 活动`）支持一键清除。

---

## 七、分期计划

| 里程碑 | 范围 | 状态 |
| :--- | :--- | :--- |
| **M1（本次）** | `007` 迁移、`extra_instructions`/`auto_backup`+撤销、`engine/copilot/`、`api/routes/copilot.py`、`web/modules/copilot.js`、全量测试与文档回写 | 进行中 |
| **M2（后续）** | 通用语音转写 `/api/asr`（复用 `sw-bridge` faster-whisper/飞书 STT）、异步长任务细粒度进度推流、`sw-bridge` 意图路由收敛 | 待启动 |
| **M3（后续）** | 与 `social-worker-desktop`（Tauri 2）联调 `window.SW_HOST.openFile` 与保存自动回传 | 待启动 |
