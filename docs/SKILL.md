---
name: social-worker-api
description: 调用社工工作台（social-worker）HTTP API 完成活动定位、材料缺件核对、文书生成、现场速记、照片上传、知识库检索与人员通讯录查询/记录。凡涉及社工项目、活动目录、简报/总结/通知/计划书/监督记录、三表校验或居民/工作人员通讯录时使用。
---

# 社工工作台 API 官方操作规范

## 1. 连接与鉴权

- 环境变量：
  - `SW_API_BASE`：默认 `https://shegong.me/sw-api`（局域网/本机直连时可设为 `http://127.0.0.1:8001`）。
  - `SW_API_KEY`：`sk-sw-...`（通过 `Authorization: Bearer $SW_API_KEY` 传递，也支持 `x-api-key`）。
- 安全要求：**严禁**在回复、日志或临时文件中回显 `SW_API_KEY`；**不要**尝试用 API Key 调仅限 Web 登录会话的管理接口。
- 中文路径编码：URL 路径段中的项目名、活动目录名必须做 UTF-8 percent-encode：
  - Python：`urllib.parse.quote(seg, safe="")`
  - Shell：`curl --get --data-urlencode "q=关键词"`（查询参数）；路径段优先用 Python `urllib.parse.quote` 生成。

## 2. 黄金调用顺序（严禁无脑遍历）

1. **找活动 → 一步直查，禁止先列全部项目再逐个列活动**
   - 一律先调：`GET /api/sw/activities?q=<关键词>&project=<全名或简称>&code=<编号>&status=<状态>&include_planned=<bool>&limit=50`
   - 拿到精确的 `(project, dirname)` 与 `code`、`workflow_stage`、`exists` 后，后续所有操作直接拼路径。
2. **不确定可用任务/文风/参数 → 探能力（免鉴权）**
   - `GET /api/sw/capabilities`（返回 `endpoints`、`docs`、`llm.tasks`、`llm.styles`、`default_style` 及错误码表）。
3. **查缺件与活动详情**
   - `GET /api/sw/projects/{project}/activities/{dirname}`
   - 齐备度看 `check.effective_ok_count`（含签字补位），**不要**把物理计数 `ok_count` 当作有效齐备数。
4. **查知识库 / 历史资料**
   - 移动端/精简问答：`POST /api/sw/ask`（`{"question":"...","project":"可选","max_chars":220,"top_k":5}`）
   - 文档台账 + 图谱检索：`GET /api/sw/search?q=<关键词>&project=<可选>&limit=10`
5. **查人员通讯录**
   - `GET /api/people?q=<关键词>&category=<类别>&tag=<标签>&project=<项目>&building=<楼栋>&overdue=<天>&follow_due=<bool>`
   - 默认只返回脱敏手机号，API Key 无法调用明文查看接口。

## 3. 常用操作速查

### 3.1 一步定位活动（替代遍历）

```bash
curl -sS -G "$SW_API_BASE/api/sw/activities" \
  -H "Authorization: Bearer $SW_API_KEY" \
  --data-urlencode "q=共治行动" \
  --data-urlencode "limit=20"
```

### 3.2 一步生成文件（写作 vs 纯填表）

- 接口：`POST /api/sw/run`
- **二选一**：
  - `task`（LLM 写作类，可选：`plan` / `notice` / `brief` / `summary` / `supervision`；可配 `style`：`党建` / `务实` / `平实` / `轻松活泼`，默认 `务实`）
  - `template`（纯模板填充，如 `签到表`、`活动通知`、`物资领取表`、`志愿者补贴领取表`、`监督记录`、`简报`、`总结报告`、`计划书`、`对公付款申请单` 等）
- 先不确定是否会落盘或改对字段时，传 `"dry_run": true` 预演。
- 长耗时 LLM 写作建议传 `"async": true` 拿到 `task_id`，再轮询 `GET /api/sw/tasks/{task_id}`（状态：`pending` / `running` / `done` / `failed`）。
- 仅在用户**明确同意覆盖已有人工修改文件**时，才传 `"force": true`。

```bash
curl -sS -X POST "$SW_API_BASE/api/sw/run" \
  -H "Authorization: Bearer $SW_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"project":"<项目全名>","activity":"<精确目录名>","task":"brief","style":"务实","async":true}'
```

### 3.3 活动现场速记（自动反哺后续 LLM 写作）

- `POST /api/projects/{project}/activities/{dirname}/field-notes`
- Body：`{"text":"现场记录内容","source":"agent","tag":"optional"}`

### 3.4 上传活动照片

- **先预检再上传**：
  1. `POST /api/sw/photos/precheck`（判断重复/清晰度/分类）
  2. `POST /api/sw/photos/upload`（`multipart/form-data` 单张或多张）
  3. 若用户给的是 **ZIP 压缩包**（不支持 `.7z`/`.rar`），直接走 `POST /api/sw/photos/upload-archive`

### 3.5 批量操作

- `POST /api/sw/batch`
- Body：`{"action":"check|generate|readme|backfill_code|tidy|upload","project":"可选","activities":["可选"],"params":{}}`

### 3.6 人员互动记录与活动关联

- 追加互动记录（自动推进 `last_contact_at`）：`POST /api/people/{person_id}/notes`
  - Body：`{"content":"...","noted_at":"可选","next_follow_at":"可选","activity_project":"可选","activity_dir":"可选","source":"agent"}`
- 关联活动：`POST /api/people/{person_id}/activities`
  - Body：`{"project":"<项目全名>","activity_dir":"<精确目录名>","role":"可选"}`

### 3.7 三表校验与单文件删除

- 发票扫描与三表校验：`POST /api/projects/{project}/activities/{dirname}/invoice/scan`（**不是** `GET`）
- 软删单个文件到 `.trash`：`DELETE /api/sw/projects/{project}/activities/{dirname}/files`（**不支持**删除整个活动目录）

## 4. 红线与避坑清单

1. **API Key 禁止调仅限 Web 会话的管理接口**（否则必返 `403`）：
   - `/api/admin/*`
   - `/api/backup/*`
   - `/api/people/export`、`/api/people/import`
   - `POST /api/people/{id}/reveal`（明文电话）
   - `DELETE /api/people/{id}`（彻底删除）
2. **`决算表`、`报销单` 不可自动生成**（`NO_GENERATE`，调用生成接口返回 `400`）。
3. **补活动编号 ≠ 重命名目录**：
   - 补/改编号：`PATCH /api/projects/{project}/activities/{dirname}/code`
   - 重命名目录：`PATCH /api/projects/{project}/activities/{dirname}`（`new_name` 必填）
4. **新建活动目录名**必须满足 `两位序号-活动名-期次或小区`，否则返回 `400`。
5. **保护人工改动**：遇到 `409 NEED_FORCE` 必须停下来询问用户，禁止自行追加 `force: true`。
6. **避免无效轮询**：`GET /api/sw/activities` 为实时直扫（毫秒级），无需客户端长期缓存活动列表；只有拿到异步 `task_id` 时才轮询 `GET /api/sw/tasks/{id}`。

## 5. 标准错误码处理

| HTTP / 错误码 | 含义 | Agent 正确动作 |
|---|---|---|
| `401` | Key 缺失、错误、过期或被吊销 | 停止重试，提示用户检查 `SW_API_KEY` |
| `403 FORBIDDEN` | 无该项目权限或误调 Web 管理接口 | 停止重试，明确告知权限范围限制 |
| `403 READONLY` | 当前 Key 对该项目只有只读权限 | 改为只读操作，或请管理员提权 |
| `404` | 项目或活动目录不存在 | 重新调 `GET /api/sw/activities?q=...` 确认精确 `dirname`（可加 `include_planned=true`） |
| `400 CODE_MISSING` | 活动缺编号 | 先请用户确认或调 `PATCH .../code` 补齐，再重试生成 |
| `400 INCOMPLETE_CONTENT` | `strict_content: true` 时核心正文缺失 | 补充现场速记 / `data` 字段，或改用 `task` 写作 |
| `409 NEED_FORCE` | 目标文件已存在且可能被人工改过 | 询问用户是否覆盖；未获确认前严禁传 `force: true` |
