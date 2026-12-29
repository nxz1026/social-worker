---
name: social-worker-v7
description: 操作社工工作台 v7（项目建项拆分、三脉冲生成文档、收件箱分拣、红黄灯体检、WPS 协同、人员通讯录与公共知识库）。
---

# 社工工作台 v7 Skill

在线接口文档：`GET /api/public/api-doc.md`  
鉴权：`Authorization: Bearer <API_KEY>` 或 `x-token: <SESSION_TOKEN>`。

## 标准工作流

1. **查看全局**：`GET /api/v7/dashboard`、`GET /api/v7/projects`。
2. **建项**：有项目书时优先 `POST /api/v7/projects/from-docx` 自动拆活动；已有空白项目补传用 `POST /api/v7/projects/{project_id}/proposal`。
3. **补料与事实**：
   - 把照片、发票、音频、文字速记统一丢进 `POST /api/v7/units/{unit_id}/inbox`（单次最多 30 个文件；音频与 OCR 文本送 LLM 前先做 PII 脱敏）；
   - 或直接 `PATCH /api/v7/units/{unit_id}/facts` / `POST /api/v7/units/{unit_id}/notes`。
4. **三脉冲生成**：`POST /api/v7/units/{unit_id}/packs/{pre_pack|post_pack|finance_pack|case_pack}`（支持 `keys` 单独生成、`style` 默认 `务实`，包括 `case_pack` 在内均尊重 `source='wps_edited'` 精修锁；`post_pack` 无内容且无照片返回 `400`）。
5. **汇报 PPT v2（原生可编辑 `.pptx`）**：`POST /api/v7/projects/{project_id}/ppt/preview` 预演筛选 → `POST .../ppt/plan` 生成数字便利贴 `DeckSpec` JSON（`use_llm` 默认 `false`）→ `POST .../ppt/jobs` 传 `deck_spec` 走 0-Token 渲染 → 轮询 `GET /api/v7/ppt/jobs/{job_id}`（含 `verify` 质检）并经 `.../download` 下载（均校验项目权限）。
6. **体检与交付**：`GET /api/v7/units/{unit_id}/audit`；无红灯后 `POST /api/v7/units/{unit_id}/workflow` 提交审阅；通过 `GET /api/v7/units/{unit_id}/export-zip` 或 `GET /api/v7/projects/{project_id}/export-pack` 导出归档包。
7. **辅助能力与开关**：先查 `GET /api/features`（`SW_ENABLE_PPT` / `SW_ENABLE_AI_TONE`，关闭返回 `503` 且不阻塞主线）；`POST /api/copilot/chat`、`POST /api/materials/ai-tone/{detect|rewrite|rewrite-docx|eval|feed/example}`、`GET /api/people`、`GET /api/kb/public/search`。

## 角色边界与红线

- **新建项目**（`POST /api/v7/projects`、`/from-docx`）对 `editor` 和 `admin` 开放；**删除项目、模板套系增改、说人话全局规则/范文/审核/回滚、用户/Key/备份/日志管理仅限 `admin`**。

- 不调用已删除的旧 v1–v6 路由（如 `/api/sw/run`、`/api/projects/{project}/activities/{activity}/*`）；语音转写（ASR）与 OCR 已内置主服务（原 `sw-bridge` 已退役）。
- `PATCH /api/v7/units/{unit_id}` 不再接受 `workflow_stage` / `workflow_note`（返回 `422`），状态流转必须走 `POST /api/v7/units/{unit_id}/workflow`。
- `GET /api/v7/assets/{asset_id}/preview` 严格白名单内联（位图 / PDF + `nosniff` + `sandbox` CSP），`.html`/`.svg` 等非白名单类型强制 `attachment` 下载；`POST /api/kb/public/upload` 仅允许合规文档后缀并禁止 `category` 路径穿越。
- `PUT /api/me/credentials` 拦截私网/回环 `base_url`（`400`），且本人无自有密钥或变更 `base_url` 时不接受 `"****"` 占位符；`POST /api/sw/feishu/login-token` 拒绝只读 API Key 及签发管理员 Web 会话。
- 通讯录 `POST /api/people` 的 `category` 支持 `grid_member`（网格员，兼容「微网格员」别名）。
- 未经显式确认不覆盖 `source='wps_edited'` 的交付物（含 `case_pack`）。
- `.md` 摘要副产物不再作为 Word/Excel 交付物入库。
- 标准化表单/签字扫描件只比对 `sha256` 同字节重复，不做 `dHash` 误报。
