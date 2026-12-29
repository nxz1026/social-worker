# 社工工作台 v7 — Agent Skill 速查

> 免鉴权在线读取：`GET https://<host>/sw-api/api/public/skill.md`（完整接口文档见 `GET /api/public/api-doc.md`）。

## 核心原则

1. **单一真相源**：所有业务事实都在 PostgreSQL（`v7_projects` / `v7_service_units` / `v7_unit_facts` / `v7_unit_expenses` / `v7_deliverables`）+ 内容寻址 `blobs/` 中。
2. **严禁使用已退役旧路由**：不要调用 `/api/sw/run`、`/api/projects/{name}/activities/*`、`/api/cognee/*` 或 `/api/client/debug/*`。
3. **鉴权头**：使用 `Authorization: Bearer <token>` 或 `x-token: <session_token>`；绝不把 token 拼进 URL 查询参数。
4. **时序与保护**：
   - `post_pack` 不把计划书预算拟购物资塞进简报。
   - **打包前先预演**：调用 `POST .../packs/{pack_kind}` 前先传 `{"dry_run":true}` 检查 `keys`、`templates`、`lock_conflicts`、`llm_calls`；仅改单份时传 `keys:["brief"]`，可传 `style`（默认 `"务实"`），不需要 LLM 时显式传 `use_llm:false`（`de_ai` 只控制去 AI 味，不关 LLM）。
   - **活动后空内容拦截**：`post_pack` 在既无活动内容（实到/满意度/亮点/速记）又无活动照片时返回 `400`，避免生成空内容简报/总结。
   - **独立模块开关**：调用 PPT 或 `ai-tone` 前可先查 `GET /api/features`（`SW_ENABLE_PPT` / `SW_ENABLE_AI_TONE`）；关闭时返回 `503`，不影响主线。
   - **角色权限边界**：**新建项目（`POST /api/v7/projects`、`/from-docx`）已对 `editor` 开放**；**删除项目、模板套系增改、说人话全局规则/范文画像/审核生效/快照回滚（`feed/rule` · `feed/exemplar` · `corpus/review` · `corpus/rollback`）、用户与 Key 管理、异地备份及客户端日志仅限 `admin`**。
   - **严禁盲目覆盖精修锁**：`source='wps_edited'` 的交付物受精修锁保护（含 `case_pack`），重新打包需显式 `force_overwrite_keys`；回滚 `wps_edited` 默认返回 `409 WPS_LOCK_ROLLBACK`，未经用户确认绝不传 `force:true`。
   - **严格字段与状态流转契约**：全部 v7 写端点开启 `extra="forbid"`，拼错字段会返回 `422`；`PATCH /api/v7/units/{unit_id}` 不再接受 `workflow_stage` / `workflow_note`（返回 `422`），状态流转必须走 `POST /api/v7/units/{unit_id}/workflow`。先查 `/openapi.json` 或 `docs/API-使用说明.md`，切勿猜字段（如收件箱用 `raw_text`、速记用 `content`、参与者用非空 `items` 或顶层 `person_id`）。
   - **上传限额与预览安全**：`POST /api/v7/units/{unit_id}/inbox` 单次最多 30 个文件（音频与 OCR 文本送 LLM 前先做 PII 脱敏）；`GET /api/v7/assets/{asset_id}/preview` 仅对位图图片与 PDF 允许内联预览（附 `nosniff` + `sandbox` CSP），`.html`/`.svg` 等非白名单类型强制 `attachment` + `application/octet-stream` 下载；`POST /api/kb/public/upload` 仅限受允许文档后缀并拦截 `category` 路径穿越。
   - **凭据、飞书与语音边界**：`PUT /api/me/credentials` 拦截私网/回环 `base_url`（`400`），且在本人无自有密钥或修改 `base_url` 时不接受 `"****"` 占位符；`POST /api/sw/feishu/login-token` 拒绝 `readonly` API Key 及通过 API Key 签发管理员 Web 会话（`X-Feishu-Open-Id` 继承只读范围）；语音转写（ASR）与 OCR 已内置主服务（原 `sw-bridge` 已退役）。
   - **通讯录类别**：`POST /api/people` 的 `category` 支持 `resident`（居民）/ `staff`（工作人员）/ `volunteer`（志愿者）/ `partner`（合作单位）/ `grid_member`（网格员，兼容「微网格员」别名）。
   - **大包走异步导出**：整项目包优先用 `POST /api/v7/projects/{project_id}/export-pack/jobs` 轮询下载，避免同步长连接中断。
   - 存在红灯（`red_lights` 非空）时不允许 `workflow` 流转为 `submit`；黄灯只提醒不阻断。
   - 所有管理接口（含 `GET /api/sw/client-logs`）仅限 `admin` 的 Web 登录会话，API Key 调用一律 `403`。

## 高频接口速查

| 场景 | 方法与路径 |
| --- | --- |
| 工作台总览（30s 缓存） | `GET /api/v7/dashboard` |
| 项目列表 / 活账本 | `GET /api/v7/projects` · `GET /api/v7/projects/{project_id}/ledger` |
| 上传项目书建项并拆活动 | `POST /api/v7/projects/from-docx` |
| 补传项目书 | `POST /api/v7/projects/{project_id}/proposal` |
| 单元工作台全量状态 | `GET /api/v7/units/{unit_id}` |
| 修改事实卡 | `PATCH /api/v7/units/{unit_id}/facts` |
| 投喂材料/速记进收件箱 | `POST /api/v7/units/{unit_id}/inbox` |
| 确认/忽略收件箱建议 | `POST /api/v7/inbox/{inbox_id}/resolve` |
| 三脉冲打包预演/局部生成 | `POST /api/v7/units/{unit_id}/packs/{pre_pack\|post_pack\|finance_pack\|case_pack}` |
| 交付物版本回滚（防误覆盖） | `POST /api/v7/units/{unit_id}/deliverables/{key}/rollback` |
| 红黄灯体检 / 忽略黄灯 | `GET /api/v7/units/{unit_id}/audit` · `POST /api/v7/units/{unit_id}/audit/dismiss` |
| 九宫格视觉匹配物资 | `POST /api/v7/units/{unit_id}/audit/match-photos` |
| WPS 回传（带乐观锁） | `POST /api/v7/units/{unit_id}/deliverables/{key}/wps-sync` |
| 审阅状态流转 | `POST /api/v7/units/{unit_id}/workflow` |
| 导出单元 / 项目包（含异步任务） | `GET /api/v7/units/{unit_id}/export-zip` · `POST /api/v7/projects/{project_id}/export-pack/jobs` |
| 对话式 AI 副驾 | `POST /api/copilot/chat` |
| 异步汇报 PPT v2（预演/大纲/渲染/状态/下载） | `POST /api/v7/projects/{project_id}/ppt/{preview\|plan\|jobs}` · `GET /api/v7/ppt/jobs/{job_id}` · `GET .../download`（纯原生 `.pptx`，支持 `docx` 内嵌图与智能选图、分项进度条/双图版式、纯百分比财务口径、`MPO` 自动转码、`deck_spec` 0-Token 渲染与 `verify` 质检） |
| 模块开关状态查询 | `GET /api/features` |
| 文风检测 / 改写 / 说人话工坊 v2 | `POST /api/materials/ai-tone/{detect\|rewrite\|eval}` · `GET .../corpus` · `POST .../feed/example`（全局 `feed/rule` · `feed/exemplar` · `corpus/review` · `corpus/rollback` 仅 `admin`） |
| 人员通讯录 / 知识库检索 | `GET /api/people` · `GET /api/kb/public/search?q=...` |
| 模板套系清单 | `GET /api/template-suites` · `GET /api/templates?suite=...` |
