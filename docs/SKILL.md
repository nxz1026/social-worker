# 社工工作台 v7 — Agent Skill 速查

> 免鉴权在线读取：`GET https://<host>/sw-api/api/public/skill.md`（完整接口文档见 `GET /api/public/api-doc.md`）。

## 核心原则

1. **单一真相源**：所有业务事实都在 PostgreSQL（`v7_projects` / `v7_service_units` / `v7_unit_facts` / `v7_unit_expenses` / `v7_project_expenses` / `v7_deliverables` / `v7_review_comments` / `kb_documents`）+ 内容寻址 `blobs/` 中。
2. **严禁使用已退役旧路由**：不要调用 `/api/sw/run`、`/api/projects/{name}/activities/*`、`/api/cognee/*`、`/api/client/debug/*`、`/api/materials/ai-tone/corpus*`、`/api/materials/ai-tone/eval`、`/api/copilot/my-skill`、`/api/me/credentials*`、`/api/v7/units/{id}/audit/match-photos`、`/api/v7/projects/{id}/export-pack`（同步）或 `/api/v7/projects/{id}/ppt/generate`（同步）。
3. **鉴权头与角色**：使用 `Authorization: Bearer <token>` 或 `x-token: <session_token>`；绝不把 token 拼进 URL 查询参数。角色支持 `admin` / `supervisor`（项目督导，可审阅授权项目与查看保密个案）/ `editor` / `viewer`。
4. **时序与保护**：
   - `post_pack` 不把计划书预算拟购物资塞进简报；活动后无内容且无照片返回 `400`。
   - **个案保密隔离与知识库红线**：`unit_kind='case'` 且指定 `case_owner_id` 时，仅 `admin`、该项目 `supervisor` 与责任社工本人可访问（覆盖列表、驾驶舱、财务、资产与导出包）；**严禁将个案交付物发布至公共知识库（`403`）**；普通 `editor` 仅可删本人上传的 `kb_documents`。
   - **PPT 与 AI 配图保护**：`deck_spec` 限 `<= 60` 页并校验全部 `blob_rel_path` 项目/个案归属与 `docx_member` 安全；`use_llm` 与 `ai_cover_image` 禁止只读 Key / `viewer` 调用。
   - **日历与通知安全**：`/api/v7/calendar` 仅返 `status='active'` 且有权限或公共库的居民待回访，`.ics` 带 `Cache-Control: private, no-store`；`approved` 状态仅 `supervisor`/`admin` 可 `reopen`，保密个案审阅通知仅发给 `case_owner_id`。
   - **财务闭环**：`finance_pack` 自动生成决算表、发票明细表（>20 行动态扩行）与 `21-报销单.xlsx`（>6 行动态扩行 + 人民币大写）；项目公共非活动支出（薪酬/管理费/税费/督导费/办公费）走 `/api/v7/projects/{id}/expenses`。
   - **精修锁与严格字段契约**：`source='wps_edited'` 交付物受精修锁保护（含 `case_pack`）；全部 v7 写端点开启 `extra="forbid"`；`PATCH /api/v7/units/{unit_id}` 禁传 `workflow_stage`/`workflow_note`（返回 `422`），状态流转必须走 `POST /api/v7/units/{unit_id}/workflow`；`{project_id}` 优先传 `prj_*`（兼容项目 `slug`/别名），`{unit_id}` 仅接受 `unt_*`；日期严格 `YYYY-MM-DD` 且 `start <= end`（非法 `422`）；金额上限 `9,999,999,999.99`、人数 `>=0`、满意度 `0~100`；`batch-resolve` / `export-pack/jobs.unit_ids` / `PUT /satisfaction.entries` 禁传空数组（清空满意度需 `allow_clear:true`，`blank:true` 与分数互斥）；`deliverable_key` 与打包 `keys` 按套系校验（非法 `400`）。
   - **上传限额与预览安全**：收件箱单次最多 30 个文件（干净活动/物资照高置信直入，发票/签字扫描件/文档留待确认；支持 `batch-resolve`）；`/preview` 仅白名单位图/PDF 内联（附 `nosniff` + `sandbox` CSP），非白名单强制 `attachment`。
   - **机构级 AI 配置 & 通知**：原每人 5-Provider 凭据已收敛为管理员 `/api/admin/ai-config`；站内通知走非破坏性 `GET /api/notifications` 与 `POST /api/notifications/read`。
   - **大包走异步导出**：支持按 `date_start` / `date_end` / `unit_ids` 导出阶段验收包（`POST /api/v7/projects/{id}/export-pack/jobs`）。
   - **通讯录与语音**：`POST /api/people` 支持 `resident` / `staff` / `volunteer` / `partner` / `grid_member`（兼容「微网格员」）；ASR 与 OCR 已内置主服务（`sw-bridge` 与 `ima-sync` 已退役）。

## 高频接口速查

| 场景 | 方法与路径 |
| --- | --- |
| 工作台总览 / 跨项目日历 | `GET /api/v7/dashboard` · `GET /api/v7/calendar` · `GET /api/v7/calendar/ics-token` |
| 申报书无状态预览 / 建项 | `POST /api/v7/projects/parse-proposal` · `POST /api/v7/projects/from-docx` |
| 项目财务总台账（含非活动支出） | `GET/POST /api/v7/projects/{pid}/expenses` · `PATCH/DELETE .../expenses/{eid}` |
| 项目阶段汇报一键起草 | `POST /api/v7/projects/{pid}/reports/generate`（`quarterly`/`midterm`/`final`/`progress_table`/`media_list`） |
| 项目级 19 项档案读写 | `POST /api/v7/projects/{pid}/deliverables/{key}/upload` · `DELETE .../deliverables/{key}` · `PATCH .../status` |
| 服务单元工作台 / 软删恢复 | `GET /api/v7/units/{uid}` · `DELETE .../units/{uid}` · `POST .../restore` |
| 收件箱投喂 / 批量确认 | `POST /api/v7/units/{uid}/inbox` · `POST .../inbox/batch-resolve` |
| 显式交付物上传 / 标不适用 | `POST /api/v7/units/{uid}/deliverables/{key}/upload` · `PATCH .../status` |
| 活动目录生成 / 单独下载（15 项） | `POST /api/v7/units/{uid}/catalog` · `GET /api/v7/units/{uid}/catalog` |
| 满意度扫描统计 / 签到人数识别 | `GET/PUT /api/v7/units/{uid}/satisfaction` · `POST .../satisfaction/{scan\|fill}` · `POST .../signin/scan` |
| 小组动态加节 / 考勤矩阵 | `POST /api/v7/units/{uid}/sessions` · `GET .../attendance-matrix?format=json\|xlsx` |
| 三脉冲打包 / 审阅流转 / 批注 | `POST .../packs/{pre_pack\|post_pack\|finance_pack\|case_pack}` · `POST .../workflow` · `POST .../review-comments` |
| 批量审阅 / 阶段异步导出 | `POST /api/v7/projects/{pid}/units/batch-workflow` · `POST .../export-pack/jobs` |
| 活动 AI 海报 / 配图（不混入现场照） | `POST /api/v7/units/{uid}/ai-image`（`extra_evidence` + `ai_generated: true`） |
| 异步汇报 PPT v2（大纲/渲染/下载） | `POST /api/v7/projects/{pid}/ppt/{preview\|plan\|jobs}`（可选 `ai_cover_image`） · `GET /api/v7/ppt/jobs/{jid}` · `GET .../download` |
| AI 副驾 / 润色（保留事实） | `POST /api/copilot/chat` · `POST /api/materials/ai-tone/{detect\|rewrite\|rewrite-docx}` |
| 机构资料中心（上传即索引） | `GET /api/kb/public/{docs\|search}` · `POST .../upload` · `POST .../from-deliverable` · `DELETE .../doc/{token}` |
| 站内通知中心 / 自助改密 | `GET /api/notifications` · `POST /api/notifications/read` · `POST /api/me/password` |
| 管理员项目授权 / 机构 AI | `GET /api/admin/projects-catalog` · `GET/PUT/DELETE /api/admin/ai-config` |
