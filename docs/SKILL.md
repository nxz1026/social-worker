---
name: social-worker-api
description: 调用社工工作台（social-worker）API 完成活动一步定位、缺件核对、文书生成、现场速记、照片上传、知识库检索与人员通讯录读写。
---

# social-worker API 操作指南

> **文档互指**：本文件只保留高频规则与速查；完整参数、返回示例与全部端点见 `$SW_API_BASE/api/public/api-doc.md`（仓库 `docs/API-使用说明.md`）。本 Skill 在线地址：`$SW_API_BASE/api/public/skill.md`（别名 `/api/sw/skill`）。

## 1. 连接与原则

- 环境变量：`SW_API_BASE`（默认 `https://shegong.me/sw-api`，本机直连 `http://127.0.0.1:8001`）、`SW_API_KEY`（`Authorization: Bearer $SW_API_KEY` 或 `x-api-key`）。**严禁**回显密钥。
- 中文路径段须做 UTF-8 percent-encode（Python `urllib.parse.quote(seg, safe="")`）；查询参数用 `curl --get --data-urlencode`。
- **四条铁律**：
  1. **找活动严禁遍历项目**：一律先调 `GET /api/sw/activities` 一步拿到 `(project, dirname)`。
  2. **不确定参数先探能力**：调免鉴权 `GET /api/sw/capabilities`（含 `llm.tasks`、`llm.styles`、`default_style`、`docs`）。
  3. **齐备度看有效计数**：用 `check.effective_ok_count`（含签字补位），别把物理计数 `ok_count` 当作齐备数。
  4. **保护人工改动**：遇 `409 NEED_FORCE` 必须先问用户，未确认前禁止传 `force: true`。

## 2. 高频接口速查

| 场景 | 方法与路径 | 关键参数 / 说明 |
|---|---|---|
| 一步找活动 | `GET /api/sw/activities` | `q`（空格 AND）、`project`（全名/简称）、`code`、`status`、`include_planned`、`limit`（1..200） |
| 探能力/文风 | `GET /api/sw/capabilities` | 免鉴权；`docs` 给出 API 文档与 Skill 地址 |
| 活动详情/缺件 | `GET /api/sw/projects/{p}/activities/{a}` | 看 `check.effective_ok_count`、`workflow`、`files` |
| 一步生成文件 | `POST /api/sw/run` | `project`,`activity` + `task`（`plan`/`notice`/`brief`/`summary`/`supervision`）**或** `template`；可传 `style`（`党建`/`务实`/`平实`/`轻松活泼`）、`dry_run:true`、`async:true` |
| 异步任务轮询 | `GET /api/sw/tasks/{task_id}` | 状态：`pending` / `running` / `done` / `failed` |
| 现场速记 | `POST /api/projects/{p}/activities/{a}/field-notes` | `{text,source?,tag?}`，自动反哺后续写作并推送桌面事件 |
| 导入飞书妙记 | `POST /api/projects/{p}/activities/{a}/field-notes/import-minutes` | `{title?,content,url?}`，自动拦截证件号/掩码手机号 |
| 发文件到飞书 | `POST /api/projects/{p}/activities/{a}/send-feishu` | `{path,open_id?}`；`99992361` 表示应用凭据与绑定 `open_id` 所属机器人不一致 |
| 表格双向同步 | `GET/POST .../satisfaction/{export,import}-xlsx`、`.../people/{export,import}-xlsx` | `.xlsx` 导出/回传同步（`openpyxl`） |
| 照片预检/上传 | `POST /api/sw/photos/precheck` → `upload` | 单/多图走 `upload`；ZIP 包（仅限 `.zip`）走 `POST /api/sw/photos/upload-archive` |
| 活动覆盖上传 | `POST /api/projects/{p}/activities/{a}/upload` | `overwrite=true` 自动备份（同内容去重 + 10 分钟冷却合并 + 最多 3 份） |
| Copilot 个人 Skill | `GET /api/copilot/my-skill` | 只读查看本人隔离的习惯画像与进化记录（`editable: false`） |
| 批量操作 | `POST /api/sw/batch` | `{action:"check\|generate\|readme\|backfill_code\|tidy\|upload",project?,activities?,params?}` |
| 知识库问答/检索 | `POST /api/sw/ask` / `GET /api/sw/search` | `ask`: `{question,project?,max_chars?,top_k?}`；`search`: `q`（必填）、`project`、`limit` |
| 人员通讯录 | `GET /api/people` | `q`,`category`,`tag`,`status`,`project`,`building`,`overdue`,`follow_due`,`mine`,`sort`,`limit`,`offset`（默认脱敏） |
| 人员记录/关联 | `POST /api/people/{id}/notes` / `activities` | `notes`: `{content,noted_at?,next_follow_at?,activity_project?,activity_dir?,source?}`；`activities`: `{project,activity_dir,role?}` |
| 补活动编号 | `PATCH /api/projects/{p}/activities/{a}/code` | 补/改编号专用（**不是**重命名目录） |
| 三表校验 | `POST /api/projects/{p}/activities/{a}/invoice/scan` | **POST**，不是 `GET` |
| 单文件软删 | `DELETE /api/sw/projects/{p}/activities/{a}/files` | 移入 `.trash`，不支持删整个活动目录 |

```bash
# 1) 一步定位活动（替代遍历）
curl -sS -G "$SW_API_BASE/api/sw/activities" -H "Authorization: Bearer $SW_API_KEY" --data-urlencode "q=共治行动" --data-urlencode "limit=20"

# 2) 异步生成简报（拿 task_id 后轮询 GET /api/sw/tasks/{task_id}）
curl -sS -X POST "$SW_API_BASE/api/sw/run" -H "Authorization: Bearer $SW_API_KEY" -H "Content-Type: application/json" \
  -d '{"project":"<项目全名>","activity":"<精确目录名>","task":"brief","style":"务实","async":true}'
```

## 3. 红线与错误码

- **API Key 禁用仅限 Web 会话接口**（否则 403）：`/api/admin/*`、`/api/backup/*`、`/api/people/{export,import}`、`POST /api/people/{id}/reveal`、`DELETE /api/people/{id}`。
- **`决算表`、`报销单` 不可自动生成**（`NO_GENERATE`，返 `400`）。
- **补编号 ≠ 重命名**：`PATCH .../code` 改编号；`PATCH .../activities/{dirname}`（`new_name` 必填）是重命名。
- **三表校验用 `POST .../invoice/scan`**，不要用 `GET`。
- **删除仅限单文件软删**，不支持删除活动目录。
- **新建活动目录名**须为 `两位序号-活动名-期次或小区`。

| 错误 | 动作 |
|---|---|
| `401` | 停手，提示检查 `SW_API_KEY` |
| `403 FORBIDDEN` / `READONLY` | 停手，说明无该项目权限或只读（或误调 Web 管理接口） |
| `404` | 重调 `GET /api/sw/activities?q=...&include_planned=true` 确认精确目录名 |
| `400 CODE_MISSING` | 先请用户确认或 `PATCH .../code` 补编号 |
| `400 INCOMPLETE_CONTENT` | 补现场速记/`data`，或改用 `task` 写作 |
| `409 NEED_FORCE` | 询问用户是否覆盖；禁止擅自传 `force: true` |
