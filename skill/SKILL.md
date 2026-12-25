---
name: social-work
description: 社工工作助手：检索知识库（政策文件、项目资料、个案记录）并生成社工文书（个案记录、家访提纲、服务计划、活动方案、项目申报、评估报告）。凡涉及政策、法规、项目资料、个案记录的提问，先用知识库检索再回答。
---

# social-work

服务端 API：由 `SOCIALWORK_API` 指定（形如 `https://<host>/sw-api/api`，token 存 `~/.dsh/skills/social-work/.token`）。
Web 界面是 `/app/`（2026-12 起由 `/sw/` 更名），API 前缀仍是 `/sw-api/`。
完整端点见 [`docs/API-使用说明.md`](../docs/API-使用说明.md) §14（全站唯一 API 文档，线上 `/sw-api/api/public/api-doc.md` 即本文件）。

## 项目与模板发现

项目列表不再硬编码，通过以下接口动态发现：

- `GET /api/projects` — 返回当前可见的全部项目及对应活动列表
- `GET /api/sw/capabilities` — 返回支持的项目、任务类型、文风（`llm.styles`）及可用模板套件

调用前先确认 `SOCIALWORK_API` 已设置，且 token 有效。

## 命令

| 命令 | 什么时候用 |
|---|---|
| `api.sh archive <文件路径> [项目]` | **收到文件只调这条** |
| `api.sh search "<查询>" [项目]` | 检索知识库 |
| `api.sh list [项目]` | 文档列表 |

项目参数省略时，先调 `GET /api/projects` 获取可用项目列表再选择。

## 核心工作流接口（推荐 v7）

- `GET /api/v7/projects` / `GET /api/v7/projects/{project_id}/units` — 列出不可变 ID 的项目与服务单元（活动 / 小组 / 个案）
- `GET /api/v7/units/{unit_id}` — 首屏聚合读取事实卡、速记、支出、配图槽位、交付物与红黄灯体检
- `POST /api/v7/units/{unit_id}/inbox` — 混合投喂照片、PDF 发票、文档或文本速记（本地 OCR 与自动分拣）
- `POST /api/v7/units/{unit_id}/packs/{pack_kind}` — 触发三脉冲打包生成（`pre_pack` / `post_pack` / `finance_pack` / `case_pack`）

## 核心工作流接口（兼容旧版）

### 能力与任务

- `GET /api/sw/capabilities` — 查看支持的项目、任务、文风 `llm.styles`，用于确认当前部署支持哪些操作
- `POST /api/sw/run` — 发起生成任务；body 中可设 `async: true` 走异步模式
- `GET /api/sw/tasks/{task_id}` — 轮询异步任务状态，直到 `status` 为 `done` / `failed`

### 现场速记

- `POST /api/projects/{project}/activities/{activity}/field-notes` — 一线社工在活动现场通过飞书机器人或手动提交的文字/语音/照片速记，自动沉淀为活动速记与素材

### 结项验收包

- `GET /api/projects/{project}/export-pack` — 导出结项验收包，包含全部活动材料、归档核对结果与报账汇总

## 公众号 / 网页资料入库

拿到文章链接或正文，调公共知识库入库接口（需要 `sk-sw-` 开头的 API Key，放进 `X-Api-Key` 头）：

| 情况 | 调用 |
|---|---|
| 只有链接 | `POST /kb/public/ingest`，body `{"url":"…","category":"时事资讯或政策文件"}` |
| 手上已有正文（最稳，绕开反爬） | `POST /kb/public/text-ingest`，body `{"title","content","source_url","account","publish_date","category"}` |

返回 `ok:true` 即已进「共享参考资料」（飞书云盘 + vault + Cognee）。同一链接重复提交返回
HTTP 409 `DUPLICATE`；非公众号链接返回 400 `INVALID_URL`。完整字段见 `docs/API-使用说明.md` §4.5。

注意：这两个端点要求**共享参考资料**的写权限。API Key 的 scope 限制 `scopes` 读取失败时
按只读处理（fail closed），此时会返回 403 而不是静默降级。

## 生成文书

读 `templates/<type>.md` + `review-checklists/<type>.yaml`，先 `api.sh search` 取政策与案例，按模板填充、引用标来源、不补造事实。

路由：个案/服务记录→`case-record`｜家访提纲→`home-visit-outline`｜服务计划→`service-plan`｜活动方案→`activity-plan`｜项目申报→`project-application`｜评估报告→`evaluation-report`；匹配失败列出六种让用户选。

## 硬约束

- 含真实姓名/证件号/电话/精确地址 → 提醒用户先脱敏，不代为脱敏
- 不编造政策文号、统计数据、案例细节；引用给可核查来源；正文 ≤14,000 字
- token 失效（401）→ 让用户重新登录 `${SOCIALWORK_WEB:-https://<host>/app/}` 并更新 `.token`
- **不要**调 `/api/admin/*` 或 `/api/sw/keys`：API Key 访问这些端点一律 403，这是设计而非故障
- 运行时三层约束已收口至 `engine/llm_guardrails.py`（代码护栏）、`config/copilot_skills.yaml`（侧边栏业务 Skill 与范围红线）及 `config/llm_style.yaml`（文风与禁用词自检）
- 侧边栏 Copilot 已启用按 `user_id` 严格隔离的双轨自进化 Skill（`engine/copilot/user_skills.py`）；普通用户通过 `GET /api/copilot/my-skill` 只读查看（`editable: false`），被护栏拦截的对话绝不参与进化
- 客户端文件列表默认隐藏 `_llm/`、`_*`、`.md`/`.markdown`、`activity.yaml`、`scores.json`、`~$*`、`*.bak*` 等内部与摘要文件；覆盖上传（`overwrite=true`）内置相同内容去重 + 10 分钟冷却合并 + 单文件最多保留 3 份防膨胀策略