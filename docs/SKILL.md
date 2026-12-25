# 社工工作台 v7 — Agent Skill 速查

> 免鉴权在线读取：`GET https://<host>/sw-api/api/public/skill.md`（完整接口文档见 `GET /api/public/api-doc.md`）。

## 核心原则

1. **单一真相源**：所有业务事实都在 PostgreSQL（`v7_projects` / `v7_service_units` / `v7_unit_facts` / `v7_unit_expenses` / `v7_deliverables`）+ 内容寻址 `blobs/` 中。
2. **严禁使用已退役旧路由**：不要调用 `/api/sw/run`、`/api/projects/{name}/activities/*`、`/api/cognee/*` 或 `/api/client/debug/*`。
3. **鉴权头**：使用 `Authorization: Bearer <token>` 或 `x-token: <session_token>`；绝不把 token 拼进 URL 查询参数。
4. **时序与保护**：
   - `post_pack` 不把计划书预算拟购物资塞进简报。
   - `source='wps_edited'` 的交付物受精修锁保护，除非显式传 `force_overwrite_keys` 否则不覆盖。
   - 存在红灯（`red_lights` 非空）时不允许 `workflow` 流转为 `submit`；黄灯只提醒不阻断。

## 高频接口速查

| 场景 | 方法与路径 |
| --- | --- |
| 工作台总览 | `GET /api/v7/dashboard` |
| 项目列表 / 活账本 | `GET /api/v7/projects` · `GET /api/v7/projects/{project_id}/ledger` |
| 上传项目书建项并拆活动 | `POST /api/v7/projects/from-docx` |
| 补传项目书 | `POST /api/v7/projects/{project_id}/proposal` |
| 单元工作台全量状态 | `GET /api/v7/units/{unit_id}` |
| 修改事实卡 | `PATCH /api/v7/units/{unit_id}/facts` |
| 投喂材料/速记进收件箱 | `POST /api/v7/units/{unit_id}/inbox` |
| 确认/忽略收件箱建议 | `POST /api/v7/inbox/{inbox_id}/resolve` |
| 三脉冲打包生成 | `POST /api/v7/units/{unit_id}/packs/{pre_pack\|post_pack\|finance_pack\|case_pack}` |
| 红黄灯体检 / 忽略黄灯 | `GET /api/v7/units/{unit_id}/audit` · `POST /api/v7/units/{unit_id}/audit/dismiss` |
| 九宫格视觉匹配物资 | `POST /api/v7/units/{unit_id}/audit/match-photos` |
| WPS 回传（带乐观锁） | `POST /api/v7/units/{unit_id}/deliverables/{key}/wps-sync` |
| 审阅状态流转 | `POST /api/v7/units/{unit_id}/workflow` |
| 导出单元 / 项目包 `.zip` | `GET /api/v7/units/{unit_id}/export-zip` · `GET /api/v7/projects/{project_id}/export-pack` |
| 对话式 AI 副驾 | `POST /api/copilot/chat` |
| 文风检测 / 去 AI 味 | `POST /api/materials/ai-tone/detect` · `POST /api/materials/ai-tone/rewrite` |
| 人员通讯录 / 知识库检索 | `GET /api/people` · `GET /api/kb/public/search?q=...` |
| 模板套系清单 | `GET /api/template-suites` · `GET /api/templates?suite=...` |
