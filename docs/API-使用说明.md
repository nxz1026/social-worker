# 社工工作台 v7 API 使用说明

> **版本基线**：2026-12-29（纯 v7 架构 · Wave 1–4 全生态重构与加固版）  
> **线上规模**：**122 个路径 / 151 个 OpenAPI 操作**（含阶段汇报、跨项目日历 `.ics`、财务总台账、统一机构资料中心、持久站内通知、活动 AI 海报/配图、活动目录、满意度/签到扫描识别统计与人员跟进删除）  
> **主机占位**：文中统一使用 `<host>` 表示部署域名，线上入口为 `https://<host>/sw-api`（本机回环 `http://127.0.0.1:8001`）。

本文件为全站唯一 API 文档，`GET /api/public/api-doc.md` 直接返回本文件原文，**不要另建副本**。

---

## 1. 认证与权限

支持两种鉴权方式（`Authorization: Bearer` 优先于 `x-token`）：

1. **Web / 移动端会话 Token**（`x-token: <session_token>`）：由 `POST /api/login` 或 `POST /api/feishu/login-by-token` 签发，默认 **7 天滑动续期**（移动端指定 `client_type: "harmony"` 等可签发 30 天长效会话）。
2. **API Key**（`Authorization: Bearer sk-sw-...`）：由管理员在管理台或 `POST /api/sw/keys` 签发，可带 `scopes: ["readonly"]` 只读限制。

> **安全边界**：所有管理与敏感配置接口（`/api/admin/*`（含 `/api/admin/ai-config`）、`/api/sw/client-logs`、`/api/sw/keys*`、`/api/feishu/bind`、`/api/feishu/binding` 删除）**统一仅允许 Web 登录会话**，使用 API Key 调用一律返回 `403`。通过 `X-Feishu-Open-Id` 代理调用时继承当前 API Key 的 `readonly` 权限限制；`POST /api/sw/feishu/login-token` 拒绝 `readonly` API Key，且禁止通过 API Key 为 `admin` 账号签发 Web 会话。登录与用户密码 UTF-8 长度上限为 **72 字节**（超长拒绝）。

> **请求契约**：全部 `/api/v7/*` JSON 写端点均为具名 Pydantic v2 模型且开启 `extra="forbid"`，传入拼错或未声明的字段一律返回 `422`（不再静默忽略）。
> - **路径参数规范**：`{project_id}` 推荐使用 `prj_*` ID（为兼容旧链接与改名别名，后端同时支持按项目 `slug`/历史别名/`name` 解析）；`{unit_id}` 严格仅接受 `unt_*` ID（不支持中文活动名）。
> - **日期字段规范**：所有业务日期字段（`period_start`/`period_end`/`date_start`/`date_end`/`occurred_date`/`incurred_date`/`invoice_date`）严格要求 `YYYY-MM-DD` 格式（允许留空 `""` 或省略），非法日期及 `start > end` 反向区间统一返回 `422`（仅 `POST /catalog` 的 `archive_date` 兼容中文日期）。
> - **数值与集合边界规范**：金额类字段上限为 `9,999,999,999.99`（匹配 PG `NUMERIC(12, 2)`，禁止 `NaN`/`Infinity`/负数），人数类字段 `0~1,000,000`，满意度均分 `0~100`；`PATCH /assets/{asset_id}/tags` 的 `matched_items` 最多 100 项、单项 ≤100 字符。

### 功能范围与角色权限矩阵

| 能力范围 | `viewer` | `editor` | `supervisor` | `admin` | 说明 |
| --- | :---: | :---: | :---: | :---: | --- |
| 查看总览 / 授权项目 / 预览下载 / 汇报 PPT / 日历 / 知识库检索 | ✅ | ✅ | ✅ | ✅ | 仅限已授权项目 |
| **新建项目（含上传项目书预览与拆活动）** | ❌ | **✅** | **✅** | ✅ | 创建后自动授予创建者该项目写权限 |
| 活动读写 / 收件箱确认 / 三脉冲生成 / 单文件重生成 / WPS 同步 | ❌ | ✅ | ✅ | ✅ | 含显式交付物上传覆盖与标不适用 |
| **阶段汇报 / 财务总台账（含项目公共非活动支出）** | 只读 | ✅ | ✅ | ✅ | `reports/generate` · `projects/{id}/expenses` |
| **审阅流转（通过/驳回）与审阅批注（`review-comments`）** | ❌ | 仅提交/重开 | **✅（授权项目）** | ✅ | `supervisor` 仅限已授权项目 |
| **保密个案（`unit_kind='case'` 且指定 `case_owner_id`）** | ❌ | 仅责任社工本人 | **✅（授权项目）** | ✅ | 其余角色统一返回 `403` |
| **统一机构资料中心写入（上传 / 从交付物收录 / 删除）** | ❌ | ✅ | ✅ | ✅ | `/api/kb/public/*`（PG `kb_documents`） |
| **人员通讯录写入与维护** | ❌ | ✅ | 只读（需 `editor`/`admin`） | ✅ | 导表与彻底删除仅限 `admin` Web 会话 |
| **删除项目** | ❌ | ❌ | ❌ | **✅** | `DELETE /api/v7/projects/{project_id}` |
| **模板套系增改** | ❌ | ❌ | ❌ | **✅** | `POST /api/template-suites*` |
| **机构级 AI 配置 / 用户与 API Key 管理 / 审计 / 客户端日志** | ❌ | ❌ | ❌ | **✅** | 仅限 Web 登录会话（API Key 一律 `403`） |

错误响应统一返回 JSON：`{"detail": "..."}`（或 `{"code": "...", "detail": "..."}`）。

---

## 2. 认证、个人账号与飞书免登

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| `POST` | `/api/login` | 公开 | 账号密码登录，返回 `{token, username, role}` |
| `POST` | `/api/logout` | 登录 | 注销当前会话并使 `x-token` 失效 |
| `GET` | `/api/me` | 登录 | 当前用户与权限信息 |
| `POST` | `/api/me/password` | 登录 | 登录用户自助修改密码（修改后清除该用户全部历史会话） |
| `GET` | `/api/sw/me` | 登录 | 当前用户、角色与鉴权方式摘要（供 CLI / 集成探活） |
| `GET` | `/api/sw/keys` | 仅 Web | API Key 列表（`admin` 看全部，普通用户看自己；`secret` 恒为 `null`） |
| `POST` | `/api/sw/keys` | `admin`（仅 Web） | 签发 API Key：`{user?, name, expires_days?, scopes?}` |
| `POST` | `/api/sw/keys/{key_id}/reveal` | `admin` / 本人（仅 Web） | 按需解密并返回单把 Key 明文（写审计，不记明文） |
| `DELETE` | `/api/sw/keys/{key_id}` | `admin` / 本人（仅 Web） | 吊销 API Key（写 `revoked_at`） |
| `GET` | `/api/feishu/binding` | 登录 | 查询当前账号绑定的飞书 `open_id` |
| `POST` | `/api/feishu/bind` | 仅 Web | 消费一次性绑定票据（`{token}`）绑定飞书账号 |
| `DELETE` | `/api/feishu/binding` | 仅 Web | 解绑飞书账号 |
| `POST` | `/api/sw/feishu/bind-token` | `admin` / 受信桥接 | 为未绑定飞书用户签发一次性绑定票据 |
| `POST` | `/api/sw/feishu/login-token` | `admin` / 受信桥接 | 为已绑定飞书用户签发一次性免登票据（拒绝 `readonly` API Key，且禁止通过 API Key 为 `admin` 账号签发 Web 会话） |
| `POST` | `/api/feishu/login-by-token` | 公开 | 消费免登票据签发 Web `session_token` |

---

## 3. v7 核心工作台

### 3.1 项目、申报书、财务总台账、阶段汇报与导出

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| `GET` | `/api/v7/dashboard` | 登录 | 今日工作台聚合（含 30s TTL 短缓存，任意 v7 写操作即刻失效） |
| `GET` | `/api/v7/projects` | 登录 | 项目列表（含 `has_proposal_doc`、`proposal_warning`、红灯数） |
| `POST` | `/api/v7/projects` | `editor` / `supervisor` / `admin` | 新建空白项目（未传项目书时将持续提示补传） |
| `POST` | `/api/v7/projects/parse-proposal` | `editor` / `supervisor` / `admin` | 申报书无状态预览拆分（解析周期、预算科目、指标与活动清单，不写库） |
| `POST` | `/api/v7/projects/from-docx` | `editor` / `supervisor` / `admin` | 上传项目申报书（`.docx`/`.doc`/`.pdf`/`.md`），自动解析周期、预算、指标并拆分活动单元 |
| `GET` | `/api/v7/projects/{project_id}` | 登录 | 项目详情（含项目级 19 项档案与服务单元概览） |
| `PATCH` | `/api/v7/projects/{project_id}` | `editor` / `supervisor` / `admin` | 更新项目基础信息与套系（支持改 `slug`/`name` 并自动记别名） |
| `DELETE` | `/api/v7/projects/{project_id}` | `admin` | 删除项目（同步级联清理无其他项目引用的物理 `blobs/`、对应 `preview_cache` 及该项目的异步导出/PPT 任务文件） |
| `POST` | `/api/v7/projects/{project_id}/proposal` | `editor` / `supervisor` / `admin` | 为已有空白项目补传项目书并自动拆分活动单元 |
| `GET` | `/api/v7/projects/{project_id}/ledger` | 登录 | 项目预算执行率与指标完成度活账本（自动汇入活动支出与项目公共非活动支出） |
| `GET` | `/api/v7/projects/{project_id}/expenses` | 登录 | 列出项目公共非活动支出（薪酬/管理费/税费/督导费/办公费等） |
| `POST` | `/api/v7/projects/{project_id}/expenses` | `editor` / `supervisor` / `admin` | 新增项目公共非活动支出（自动汇入 `ledger`） |
| `PATCH` | `/api/v7/projects/{project_id}/expenses/{expense_id}` | `editor` / `supervisor` / `admin` | 更新项目公共非活动支出 |
| `DELETE` | `/api/v7/projects/{project_id}/expenses/{expense_id}` | `editor` / `supervisor` / `admin` | 删除项目公共非活动支出 |
| `POST` | `/api/v7/projects/{project_id}/deliverables/{deliverable_key}/upload` | `editor` / `supervisor` / `admin` | 上传项目级 19 项档案交付物（支持覆盖；`deliverable_key` 严格按当前套系配置校验，未定义键返回 `400`） |
| `PATCH` | `/api/v7/projects/{project_id}/deliverables/{deliverable_key}/status` | `editor` / `supervisor` / `admin` | 标记项目级档案状态（`active` / `na` 不适用） |
| `DELETE` | `/api/v7/projects/{project_id}/deliverables/{deliverable_key}` | `editor` / `supervisor` / `admin` | 删除项目级档案交付物 |
| `POST` | `/api/v7/projects/{project_id}/reports/generate` | `editor` / `supervisor` / `admin` | 按 `report_kind` **单次起草并返回 1 份二进制文件流**（`quarterly`/`midterm`/`final` → `.docx`，`progress_table`/`media_list` → `.xlsx`；响应头附 `X-Report-Asset-Id` 与 `X-Report-Deliverable-Key`；归档时尊重 `source='wps_edited'` 精修锁） |
| `POST` | `/api/v7/projects/{project_id}/units/batch-workflow` | `editor` / `supervisor` / `admin` | 对项目下多个服务单元执行批量审阅流转（`approve`/`reject` 支持只读授权项目的 `supervisor`；自动隔离无权保密个案） |
| `POST` | `/api/v7/projects/{project_id}/export-pack/jobs` | 登录 | 创建项目总包异步导出任务（任务目录位于 `var/export_jobs`（`0700`）；自动剔除无权保密个案，显式指定返回 `403`；支持 `date_start` / `date_end`（要求 `start <= end`） / `unit_ids`（禁传空数组 `[]`，不存在/非本项目单元返 `400`），返回 `202` + `{job_id, status, download_url}`） |
| `GET` | `/api/v7/projects/{project_id}/export-pack/jobs/{job_id}` | 登录 | 查询异步导出任务进度（`queued`/`running`/`ready`/`failed`） |
| `GET` | `/api/v7/projects/{project_id}/export-pack/jobs/{job_id}/download` | 登录 | 流式下载已就绪的异步导出包 `.zip`（未完成返回 `409`，保留 1h） |
| `GET` | `/api/v7/projects/{project_id}/units` | 登录 | 列出项目下所有服务单元（附 `occurred_date`、`actual_count`、`settled_amount`） |
| `POST` | `/api/v7/projects/{project_id}/units` | `editor` / `supervisor` / `admin` | 新建服务单元（`activity` / `group` / `group_session` / `case`） |

### 3.2 服务单元三脉冲工作台、小组与个案、审阅批注

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| `GET` | `/api/v7/units/{unit_id}` | 登录 | 单元工作台全量视图（单元、事实卡、交付物、资产、待确认收件箱、红黄灯、审阅批注） |
| `PATCH` | `/api/v7/units/{unit_id}` | `editor` / `supervisor` / `admin` | 更新服务单元元信息（不接受 `workflow_stage` / `workflow_note`，传参返回 `422`；状态流转必须走 `POST /api/v7/units/{unit_id}/workflow`） |
| `DELETE` | `/api/v7/units/{unit_id}` | `editor` / `supervisor` / `admin` | 软删除服务单元（可在恢复接口还原） |
| `POST` | `/api/v7/units/{unit_id}/restore` | `editor` / `supervisor` / `admin` | 恢复已软删除的服务单元 |
| `PATCH` / `PUT` | `/api/v7/units/{unit_id}/facts` | `editor` / `supervisor` / `admin` | 更新单一真相源事实卡（`facts_rev` 自动递增；`PUT` 为移动端兼容别名） |
| `POST` | `/api/v7/units/{unit_id}/notes` | `editor` / `supervisor` / `admin` | 新增现场速记 |
| `DELETE` | `/api/v7/units/{unit_id}/notes/{note_id}` | `editor` / `supervisor` / `admin` | 删除现场速记 |
| `PUT` | `/api/v7/units/{unit_id}/participants` | `editor` / `supervisor` / `admin` | 整体更新参与名单/出勤状态 |
| `DELETE` | `/api/v7/units/{unit_id}/participants/{person_id}` | `editor` / `supervisor` / `admin` | 从服务单元移出参与人 |
| `POST` | `/api/v7/units/{unit_id}/sessions` | `editor` / `supervisor` / `admin` | 小组单元动态新增节次（`group_session`） |
| `GET` | `/api/v7/units/{unit_id}/attendance-matrix` | 登录 | 小组跨节次出勤矩阵（`?format=json\|xlsx`） |
| `POST` | `/api/v7/units/{unit_id}/packs/{pack_kind}` | `editor` / `supervisor` / `admin` | 触发三脉冲同源生成：`pre_pack` / `post_pack` / `finance_pack` / `case_pack`（均尊重 `source='wps_edited'` 精修锁：批量打包默认返回 `200` 并在 `result.skipped_wps_edited` 中列出跳过项，不阻断同包其他交付物，如需覆盖传 `force_overwrite_keys`；传入当前打包类型不支持的 `keys` 返回 `400`；支持 `dry_run`、`use_llm:false`、`de_ai`、`style`） |
| `POST` | `/api/v7/units/{unit_id}/deliverables/{deliverable_key}/upload` | `editor` / `supervisor` / `admin` | 显式上传交付物文件（`deliverable_key` 严格按当前套系配置校验，未定义键返回 `400`；支持 `slot=primary\|signed` 区分原件与签字件；上传 `signin` / `satisfaction_raw` PDF 或图片时自动触发扫描识别，写回 `actual_count` / `questionnaire_count` / `satisfaction_score` 并生成 `05-满意度测评汇总表.docx`） |
| `PATCH` | `/api/v7/units/{unit_id}/deliverables/{deliverable_key}/status` | `editor` / `supervisor` / `admin` | 标记单元交付物状态（`active` / `na` 不适用） |
| `POST` | `/api/v7/units/{unit_id}/deliverables/{key}/wps-sync` | `editor` / `supervisor` / `admin` | WPS 精修回传（支持 `expected_sha256` 并发冲突保护，不匹配返回 `409`；写 `source='wps_edited'` 锁定） |
| `POST` | `/api/v7/units/{unit_id}/deliverables/{key}/rollback` | `editor` / `supervisor` / `admin` | 从 `history_asset_ids` 回滚交付物至上一版本（当前为 `wps_edited` 时返回 `409 WPS_LOCK_ROLLBACK`，需显式传 `{"force":true,"reason":"..."}`；写审计日志） |
| `POST` | `/api/v7/units/{unit_id}/workflow` | `editor` / `supervisor` / `admin` | 审阅状态流转（`submit` / `approve` / `reject` / `reopen`；有红灯禁止 `submit`；`approve`/`reject` 限 `supervisor`/`admin` 且允许仅对项目只读的授权 `supervisor`（拒绝只读 API Key）；`approved` 状态仅 `supervisor`/`admin` 可 `reopen`；保密个案审阅通知仅发给 `case_owner_id`） |
| `POST` | `/api/v7/units/{unit_id}/review-comments` | `editor` / `supervisor` / `admin` | 添加审阅或退回修改批注（持久化至 `v7_review_comments`） |
| `POST` | `/api/v7/units/{unit_id}/catalog` | `editor` / `supervisor` / `admin` | 按单元标题、项目编号、社工/负责人与归档日期生成 15 项归档清单《活动目录.docx》（默认 `save_as_deliverable:true` 时尊重 `wps_edited` 精修锁并返回 `409 WPS_LOCK_CONFLICT`，`force:true` 覆盖；显式传 `save_as_deliverable:false` 时仅渲染返回元数据不落库，返回 `200` 且 `asset:null, deliverable:null`） |
| `GET` | `/api/v7/units/{unit_id}/catalog` | 登录 | 单独下载单元《活动目录.docx》（只读；优先返回未过期或人工精修定稿，否则实时生成；支持 `?refresh=true`、`?archive_date=...`、`?archiver=...`） |
| `GET` | `/api/v7/units/{unit_id}/satisfaction` | 登录 | 只读查询单元满意度明细、统计摘要、事实卡分值及 `05-满意度测评汇总表.docx` 交付物信息 |
| `PUT` | `/api/v7/units/{unit_id}/satisfaction` | `editor` / `supervisor` / `admin` | 人工录分 / 校对问卷分数明细，同步事实卡 `questionnaire_count` / `satisfaction_score`（`entries: []` 默认返 `422`，清空须显式传 `allow_clear:true`；`blank:true` 禁止同时传 `score`/`satisfied`/`dims`；支持 `auto_fill:true` 自动重生成汇总表） |
| `POST` | `/api/v7/units/{unit_id}/satisfaction/scan` | `editor` / `supervisor` / `admin` | 触发满意度问卷扫描件识别（5 题打勾 OMR 优先，手写总分仅裁切底部「总计」条带交多模态拼图识别，降级本地 OCR），同步事实卡并默认生成 `05-满意度测评汇总表.docx` |
| `POST` | `/api/v7/units/{unit_id}/satisfaction/fill` | `editor` / `supervisor` / `admin` | 按已保存分数明细（或事实卡均分/份数）渲染并落库 `05-满意度测评汇总表.docx`（尊重 `wps_edited` 精修锁，默认 `409 WPS_LOCK_CONFLICT`，`force:true` 覆盖） |
| `POST` | `/api/v7/units/{unit_id}/signin/scan` | `editor` / `supervisor` / `admin` | 触发签到表扫描件识别（表格网格去线 + 姓名列墨迹判定，无网格回退 OCR）并将识别人数回写 `facts.actual_count` |
| `GET` | `/api/v7/units/{unit_id}/export-zip` | 登录 | 导出单个服务单元归档包 `.zip`（`activity` 单元默认自动附带 15 项《活动目录.docx》，若已有定稿则直接复用） |

> **核心生成与保密说明**：
> - `finance_pack`：自动生成决算表、发票明细表（>20 行动态扩行）与 `21-报销单.xlsx`（合并单元格安全 >6 行动态扩行 + 人民币大写金额）。
> - `post_pack`：生成简报、监督记录、总结，以及**在已有问卷分数明细或事实卡满意度值时**生成 `05-满意度测评汇总表.docx`（显式传 `keys:["satisfaction_summary"]` 时无分数数据返回 `400`）；既无活动内容（实到/满意度/亮点/速记）又无活动照片则返回 `400`。
> - `case` 保密个案：支持 `case_stage` 6 阶段推进；当指定 `case_owner_id` 时，仅 `admin`、该项目 `supervisor` 与责任社工本人可访问（其余角色返回 `403`）。

### 3.3 收件箱、资产池与红黄灯体检

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| `GET` | `/api/v7/units/{unit_id}/inbox` | 登录 | 查看服务单元收件箱条目 |
| `POST` | `/api/v7/units/{unit_id}/inbox` | `editor` / `supervisor` / `admin` | 投喂多文件/图片/发票/音频/文字速记（单次最多 **30** 个文件；自动 OCR/ASR/分类/提炼，送 LLM 前先做 PII 脱敏；干净活动/物资照与纯文本速记高置信直入，发票/签字扫描件/文档留待确认；`.txt`/`.md` 纯文本附件提取正文归类 `text_note`；同单元按原始字节 `sha256` 自动拦截重复投喂并写入响应 `skipped_duplicates`） |
| `POST` | `/api/v7/inbox/{inbox_id}/resolve` | `editor` / `supervisor` / `admin` | 确认或忽略单条收件箱建议（`decision: "apply" \| "dismiss"`） |
| `POST` | `/api/v7/units/{unit_id}/inbox/batch-resolve` | `editor` / `supervisor` / `admin` | 批量确认或忽略收件箱建议（省略 `inbox_ids` 表示处理全部待确认项；传入空列表 `[]` 返回 `422` 防误操作） |
| `GET` | `/api/v7/units/{unit_id}/audit` | 登录 | 运行单单元红黄灯体检（结果缓存至 `audit_summary_json`） |
| `POST` | `/api/v7/units/{unit_id}/audit/dismiss` | `editor` / `supervisor` / `admin` | 按指纹忽略单条黄灯警告（金额/文本变动自动重新亮起） |
| `GET` | `/api/v7/assets/{asset_id}/download` | 登录 | 下载原始资产文件（`blobs/` 内容寻址） |
| `GET` | `/api/v7/assets/{asset_id}/preview` | 登录 | 鉴权预览资产（严格内联 MIME 白名单：仅位图图片与 PDF 允许 inline 并附 `X-Content-Type-Options: nosniff` 与 `sandbox` CSP；`.html`/`.svg` 等非白名单类型强制 `Content-Disposition: attachment` + `application/octet-stream`） |
| `PATCH` / `PUT` | `/api/v7/assets/{asset_id}/tags` | `editor` / `supervisor` / `admin` | 更新照片/资产标签与集合归类（`PUT` 为移动端兼容别名） |
| `DELETE` | `/api/v7/units/{unit_id}/assets/{asset_id}` | `editor` / `supervisor` / `admin` | 从单元解绑资产 |
| `POST` | `/api/v7/units/{unit_id}/ai-image` | `editor` / `supervisor` / `admin` | 调用已配置的 OpenAI 兼容文生图网关生成海报底图/封面/插画（`scene`/`style`/`size`/`prompt`/`model`）；严格隔离入库至 `extra_evidence`（`ai_generated: true`），绝不混入真实活动照；未配置返回 `503` |

> **上传白名单与跨活动照片查重说明**：
> - **上传后缀白名单**：交付物上传（单元/项目）允许 Office（`.docx`/`.doc`/`.xlsx`/`.xls`/`.pptx`/`.ppt`）、`.pdf`、位图图片（`.png`/`.jpg`/`.jpeg`/`.bmp`/`.webp`/`.gif`）及 `.txt`/`.md`/`.csv`；收件箱额外允许音频（`.m4a`/`.ogg`/`.wav`/`.mp3`/`.opus`/`.aac`/`.flac`）；WPS 回传仅允许 Office 与 `.pdf`；其余类型（如 `.exe`/`.svg`/`.html` 或无后缀）统一返回 `400`。`/download` 对存量高风险后缀/MIME 强制降级为 `application/octet-stream` 并附 `X-Content-Type-Options: nosniff`。
> - **查重策略**：同单元收件箱按原始字节 `sha256` 自动拦截重复投喂（不新增资产与条目，记录在 `skipped_duplicates`）；跨活动同字节照片由体检引擎亮红灯拦截，感知哈希 `dHash <= 4` 相似降级为**可按指纹忽略的黄灯提醒**；标准化表单与票据扫描件（签到表、满意度调查表、物资领取表、排查记录表、发票、签字件等）不做 `dHash` 误报。

### 3.4 跨项目日历与 `.ics` 订阅

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| `GET` | `/api/v7/calendar` | 登录 | 跨已授权项目按月/周聚合活动排期、结项截止与 `status='active'` 且符合 `person_projects`/公共库范围的居民待回访 |
| `GET` | `/api/v7/calendar/ics-token` | 登录 | 获取/签发当前用户的只读日历订阅 Token（域分离 HMAC-SHA256 密钥） |
| `GET` | `/api/v7/calendar/{token}.ics` | Token 鉴权 | RFC 5545 `text/calendar` 日历订阅源（附 `Cache-Control: private, no-store`） |

### 3.5 异步汇报 PPT（独立可开关：`SW_ENABLE_PPT`，纯原生可编辑 `.pptx`）

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| `POST` | `/api/v7/projects/{project_id}/ppt/preview` | 登录（项目可读） | 预演筛选结果：时间范围 + 已开展硬校验双过滤（自动剔除保密个案 `case` 与小组父容器防重复统计） |
| `POST` | `/api/v7/projects/{project_id}/ppt/plan` | 登录（`use_llm` 需写权限） | 生成「数字便利贴」大纲 `DeckSpec` JSON（`use_llm` 默认 `false`，只读 Key / `viewer` 禁开；自动清洗简报 `.docx` 并提取内嵌图引用 `brief_photo_refs`，按日期升序排期并计算分项指标进度） |
| `POST` | `/api/v7/projects/{project_id}/ppt/jobs` | 登录（AI 能力需写权限） | 异步提交 `.pptx` 渲染任务（`202`）；支持微调后的 `deck_spec`（`<= 60` 页、严格校验 `blob_rel_path` 项目/个案归属与 `docx_member` 路径安全）；`use_llm` / `ai_cover_image` 禁止只读 Key 与 `viewer` 调用 |
| `GET` | `/api/v7/ppt/jobs/{job_id}` | 登录（校验项目权限） | 查询任务状态（`running \| done \| error`）与质检报告 `verify` |
| `GET` | `/api/v7/ppt/jobs/{job_id}/download` | 登录（校验项目权限） | 下载已完成的 `.pptx` 文件 |

> **模块开关**：`SW_ENABLE_PPT=0` 时上述接口统一返回 `503 PPT 模块已关闭`，不影响主线业务。打包参数补充：`POST /api/v7/units/{unit_id}/packs/{pack_kind}` 支持 `style`（默认 `"务实"`，可选 `"平实" \| "党建" \| "轻松活泼"`）。

### 3.6 常用请求示例

```bash
# 1) 上传项目书预览拆分，再正式建项（editor / supervisor / admin）
curl -X POST "https://<host>/sw-api/api/v7/projects/parse-proposal" \
  -H "Authorization: Bearer <YOUR_TOKEN>" \
  -F "file=@proposal.docx"

curl -X POST "https://<host>/sw-api/api/v7/projects/from-docx" \
  -H "Authorization: Bearer <YOUR_TOKEN>" \
  -F "file=@proposal.docx" \
  -F "suite_id=<DEFAULT_SUITE>"

# 2) 投喂文本速记到收件箱（字段必须为 raw_text，未知字段返 422）
curl -X POST "https://<host>/sw-api/api/v7/units/<UNIT_ID>/inbox" \
  -H "Authorization: Bearer <YOUR_TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{"raw_text":"实到 26 位居民，现场氛围轻松","auto_apply":false}'

# 3) 批量更新参与者（items 不能为空；单项也可用顶层 person_id）
curl -X PUT "https://<host>/sw-api/api/v7/units/<UNIT_ID>/participants" \
  -H "Authorization: Bearer <YOUR_TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{"items":[{"person_id":11,"role":"participant","attended":true,"note":"准时到场"}]}'

# 4) 打包预演（0 写库 0 调 LLM）与单份纯模板生成
curl -X POST "https://<host>/sw-api/api/v7/units/<UNIT_ID>/packs/post_pack" \
  -H "Authorization: Bearer <YOUR_TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{"dry_run":true}'

curl -X POST "https://<host>/sw-api/api/v7/units/<UNIT_ID>/packs/post_pack" \
  -H "Authorization: Bearer <YOUR_TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{"keys":["brief"],"use_llm":false,"de_ai":false}'

# 5) 保护 WPS 精修稿的回滚（默认 409 WPS_LOCK_ROLLBACK，确认后带 force 与 reason）
curl -X POST "https://<host>/sw-api/api/v7/units/<UNIT_ID>/deliverables/brief/rollback" \
  -H "Authorization: Bearer <YOUR_TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{"force":true,"reason":"确认回退到上一版本"}'

# 6) 异步导出阶段验收包（支持按 date_start / date_end / unit_ids 筛选）
curl -X POST "https://<host>/sw-api/api/v7/projects/<PROJECT_ID>/export-pack/jobs" \
  -H "Authorization: Bearer <YOUR_TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{"date_start":"2026-01-01","date_end":"2026-03-31"}'
# 轮询 status=="ready" 后访问 download_url 流式下载

# 7) WPS 回传（带乐观锁 expected_sha256，冲突返回 409）
curl -X POST "https://<host>/sw-api/api/v7/units/<UNIT_ID>/deliverables/brief/wps-sync" \
  -H "Authorization: Bearer <YOUR_TOKEN>" \
  -F "file=@07-简报.docx" \
  -F "expected_sha256=<ORIGINAL_SHA256>"
```

---

## 4. 模板与套系

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| `GET` | `/api/template-suites` | 登录 | 返回全部可用套系名（如 `<suite_a>`、`<suite_b>`）及默认套系 |
| `POST` | `/api/template-suites` | `admin` | 新建模板套系目录 |
| `GET` | `/api/template-suites/{suite}/schema` | 登录 | 获取套系 `suite.yaml` 声明式定义 |
| `POST` | `/api/template-suites/{suite}/templates` | `admin` | 上传 `.docx` / `.xlsx` 模板至指定套系 |
| `GET` | `/api/templates` | 登录 | 列出指定套系（`?suite=...`）的模板及占位符清单 |
| `POST` | `/api/templates/inspect` | 登录 | 预检上传模板文件内的占位符（含上传体积上限校验） |

---

## 5. AI 副驾与文风润色

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| `POST` | `/api/copilot/chat` | 登录 | 对话式业务副驾（全量对齐 v7 工具，支持流式 SSE 与 `stream=false`；含 `query_people` / `add_person_note` / `v7_add_note` / `ai_tone_polish_deliverable` / `v7_create_unit` 等，PII 自动脱敏而非硬拒答） |
| `GET` | `/api/copilot/suggestions` | 登录 | 快捷建议词 |
| `GET` | `/api/copilot/sessions` | 登录 | 会话列表 |
| `POST` | `/api/copilot/sessions` | 登录 | 新建会话 |
| `GET` | `/api/copilot/sessions/{session_id}` | 登录 | 会话消息历史 |
| `DELETE` | `/api/copilot/sessions/{session_id}` | 登录 | 删除会话 |
| `POST` | `/api/copilot/actions/{action_id}/confirm` | 登录 | 确认/取消副驾待确认动作 |
| `POST` | `/api/copilot/undo` | 登录 | 撤销最近一步副驾修改 |
| `POST` | `/api/materials/ai-tone/detect` | 登录 | 检测文本 AI 痕迹与句式问题 |
| `POST` | `/api/materials/ai-tone/rewrite` | 登录 | 按机构务实文风改写去 AI 味（严守原文事实与数字） |
| `POST` | `/api/materials/ai-tone/rewrite-docx` | `editor` / `supervisor` / `admin` | 对 v7 `.docx` 交付物去 AI 味改写并写入新版本（尊重 `wps_edited` 精修锁，默认 `409 WPS_LOCK_CONFLICT`，支持 `force:true` 覆盖） |

> 模块开关：`SW_ENABLE_AI_TONE=0` 时上述 `ai-tone` 接口返回 `503`，不影响主线业务。

---

## 6. 人员通讯录与统一机构资料中心

### 6.1 人员通讯录（`/api/people*`）

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| `GET` | `/api/people` | 登录 | 搜索/筛选人员（`q`、`status`、`follow_due`、`overdue`） |
| `POST` | `/api/people` | `editor` / `admin` | 新增人员（`category` 支持 `resident` 居民 / `staff` 工作人员 / `volunteer` 志愿者 / `partner` 合作单位 / `grid_member` 网格员，含「微网格员」别名） |
| `GET` | `/api/people/stats` | 登录 | 统计人数与待跟进指标 |
| `GET` | `/api/people/by-activity` | 登录 | 按活动查询关联人员 |
| `GET` | `/api/people/export` | `admin`（仅 Web） | 导出通讯录（CSV 自动转义公式注入前缀） |
| `POST` | `/api/people/import` | `editor` / `admin`（仅 Web） | 批量导入通讯录 |
| `POST` | `/api/people/merge` | `editor` / `admin` | 合并重复人员记录 |
| `GET` | `/api/people/{person_id}` | 登录 | 人员详情（手机号默认脱敏） |
| `PATCH` | `/api/people/{person_id}` | `editor` / `admin` | 编辑人员信息 |
| `DELETE` | `/api/people/{person_id}` | `admin`（仅 Web） | 彻底删除人员（需 `?confirm=yes`） |
| `POST` | `/api/people/{person_id}/reveal` | `editor` / `admin`（仅 Web） | 查看完整手机号（写审计） |
| `POST` | `/api/people/{person_id}/status` | `editor` / `admin` | 更新跟进状态 |
| `POST` | `/api/people/{person_id}/activities` | `editor` / `admin` | 关联活动 |
| `DELETE` | `/api/people/{person_id}/activities` | `editor` / `admin` | 取消活动关联 |
| `GET` | `/api/people/{person_id}/notes` | 登录 | 查看跟进记录 |
| `POST` | `/api/people/{person_id}/notes` | `editor` / `admin` | 新增跟进记录 |
| `PATCH` | `/api/people/{person_id}/notes/{note_id}` | `editor` / `admin` | 编辑跟进记录 |
| `DELETE` | `/api/people/{person_id}/notes/{note_id}` | `editor`（本人）/ `admin` | 删除跟进记录（非作者返回 `403`，已合并人员返回 `409`） |

> Web 端 `PeopleView.vue` 已支持全量 CRUD 与 v7 服务单元联动；移动端 PWA 提供「居民走访」快速检索、拨号与记回访。

### 6.2 统一机构资料中心（`/api/kb/public/*`，PG `kb_documents` 上传即索引）

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| `GET` | `/api/kb/public/search` | 登录 | 全文检索政策法规与机构公共资料库 |
| `GET` | `/api/kb/public/docs` | 登录 | 分页列出资料库文档 |
| `GET` | `/api/kb/public/doc/{token}` | 登录 | 读取指定文档正文 |
| `DELETE` | `/api/kb/public/doc/{token}` | 上传者 / `supervisor` / `admin` | 删除资料库文档（普通 `editor` 仅可删本人上传的文档；`shared` 文档无其他引用时同步清理磁盘物理文件） |
| `GET` | `/api/kb/public/stats` | 登录 | 资料库统计 |
| `POST` | `/api/kb/public/upload` | `editor` / `supervisor` / `admin` | 上传文档入资料中心（受允许后缀校验、拒绝 `category` 中的 `..` 穿越，上传即写入 PG `kb_documents` 索引） |
| `POST` | `/api/kb/public/from-deliverable` | `editor` / `supervisor` / `admin` | 从 v7 服务单元/项目交付物一键收录至机构资料中心（校验单元写权限，**严禁发布保密个案 `case`，返回 `403`**） |

---

## 7. 系统管理、站内通知、客户端与公共端点

### 7.1 系统管理（全部仅 `admin` 且仅 Web 登录会话）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/api/admin/users` | 用户列表（含 `real_name`、`feishu_bound`、`projects`） |
| `POST` | `/api/admin/users` | 新建用户：`{username, password, role, real_name?, projects?}`（`role` 支持 `admin`/`supervisor`/`editor`/`viewer`） |
| `PATCH` | `/api/admin/users/{uid}` | 改 `username` / `real_name` / `role` / `enabled` / `password` / `projects`；改密会清掉该用户全部会话 |
| `DELETE` | `/api/admin/users/{uid}` | 删除用户（不能删自己、不能删最后一个 `admin`） |
| `DELETE` | `/api/admin/users/{uid}/sessions` | 踢掉指定用户全部登录会话 |
| `GET` | `/api/admin/projects-catalog` | 获取项目目录清单（供管理员授权用户项目范围时下拉选择） |
| `GET` | `/api/admin/ai-config` | 读取全机构统一 AI 配置（脱敏，替代原每人 5-Provider 凭据） |
| `PUT` | `/api/admin/ai-config` | 更新全机构统一 AI 配置（加密存储，含 `base_url` 内网/回环 SSRF 校验） |
| `DELETE` | `/api/admin/ai-config` | 清空自定义 AI 配置（回退环境变量默认） |
| `GET` | `/api/admin/audit` | 审计日志（`?limit=100`） |
| `GET` | `/api/admin/llm-metrics` | LLM 调用指标统计 |

### 7.2 站内持久通知（`/api/notifications*`）

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| `GET` | `/api/notifications` | 登录 | 读取当前用户的站内持久通知列表及未读数（非破坏性读取，不会因桌面轮询丢失） |
| `POST` | `/api/notifications/read` | 登录 | 标记指定通知或全部通知为已读（更新 `desktop_events.read_at`） |

### 7.3 客户端、语音转写与公共端点

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| `GET` | `/api/client/events/poll` | 登录 | 桌面客户端轮询实时事件通知（督导驳回、审阅通过等） |
| `POST` | `/api/client/logs` | 登录 | 桌面客户端上传脱敏异常日志 |
| `GET` | `/api/sw/client-logs` | `admin`（仅 Web） | 管理员查看客户端上报日志（API Key 一律 `403`） |
| `POST` | `/api/sw/transcribe` | 登录 | 音频转写（内置 `faster-whisper`，供 Web / 移动外勤语音速记） |
| `GET` | `/api/sw/skill` | 登录 | 读取本系统 Skill 文档（Markdown） |
| `GET` | `/api/public/api-doc.md` | 公开 | 免鉴权读取本文件（Markdown） |
| `GET` | `/api/public/skill.md` | 公开 | 免鉴权读取 `docs/SKILL.md`（Markdown） |
| `GET` | `/api/features` | 公开 | 查询独立模块开关：`{"ppt_enabled": bool, "ai_tone_enabled": bool, "image_gen_enabled": bool}` |
| `GET` | `/api/public/desktop/latest.json` | 公开 | Windows Tauri 更新器清单（当前 `0.7.0`） |
| `GET` | `/api/public/desktop/download/{filename}` | 公开 | 下载已签名 Windows 安装包（仅 `GET`） |

---

## 8. Wave 1–4 变更摘要（2026-12-29）

### 已下线 / 精简端点
- AI 去 AI 味工坊：移除 `/corpus`、`/feed/*`、`/corpus/review`、`/corpus/rollback`、`/eval`、`/adopt`、`/api/admin/ai-tone/feedback`，仅保留 `detect` / `rewrite` / `rewrite-docx`。
- Copilot 自进化与每人 5-Provider 凭据：移除 `/api/copilot/my-skill`、`/api/admin/users/{uid}/copilot-skill*`、`/api/me/credentials*`、`/api/admin/users/{uid}/credentials*`；收敛为管理员 `GET/PUT/DELETE /api/admin/ai-config`。
- 其他移除：`POST /api/v7/units/{uid}/audit/match-photos`、同步 `GET /api/v7/projects/{pid}/export-pack`（改异步 `/export-pack/jobs`）、同步 `POST /api/v7/projects/{pid}/ppt/generate`（改 `/ppt/plan` + `/ppt/jobs`）、`/api/backup/*`、`POST /api/public/landing-visit`。

### 新增核心端点
- **管理员与自助账号**：`GET /api/admin/projects-catalog`、`GET/PUT/DELETE /api/admin/ai-config`、`POST /api/me/password`；角色新增 `supervisor`（项目督导）。
- **申报书预览 / 阶段汇报 / 财务总台账**：`POST /api/v7/projects/parse-proposal`、`POST /api/v7/projects/{pid}/reports/generate`、`GET/POST /api/v7/projects/{pid}/expenses`、`PATCH/DELETE /api/v7/projects/{pid}/expenses/{eid}`、`POST /api/v7/projects/{pid}/units/batch-workflow`。
- **项目级 19 项档案**：`POST /api/v7/projects/{pid}/deliverables/{key}/upload`、`DELETE /api/v7/projects/{pid}/deliverables/{key}`、`PATCH /api/v7/projects/{pid}/deliverables/{key}/status`。
- **单元闭环与多态**：`DELETE /api/v7/units/{uid}`（软删）/`POST .../restore`、`DELETE .../notes/{nid}`、`DELETE .../participants/{pid}`、`POST .../inbox/batch-resolve`、`POST .../deliverables/{key}/upload`、`PATCH .../deliverables/{key}/status`、`POST .../review-comments`、`POST .../sessions`、`GET .../attendance-matrix?format=json|xlsx`。
- **统一机构资料中心**：`GET /api/kb/public/docs`、`POST .../upload`、`POST .../from-deliverable`、`DELETE .../doc/{token}`、`GET .../search`（PG `kb_documents` 上传即索引）。
- **日历订阅与站内通知**：`GET /api/v7/calendar`、`GET /api/v7/calendar/ics-token`、`GET /api/v7/calendar/{token}.ics`、`GET /api/notifications`、`POST /api/notifications/read`。
- **活动 AI 配图（`117/143`）**：新增 `POST /api/v7/units/{unit_id}/ai-image` 与 `ai_cover_image`（`ppt/jobs`），网关配置全部经环境变量或 `config/api.yaml` 注入。
- **活动目录（`118/145`）**：单元 `activity` 交付物由 14 项扩展为 **15 项**（新增 `catalog` / `活动目录.docx`），新增 `POST /api/v7/units/{unit_id}/catalog` 与 `GET /api/v7/units/{unit_id}/catalog`（支持单独生成、单独下载、WPS 精修锁保护及随单元/项目导出包自动拉取）。
- **满意度统计与扫描识别链路（`122/150`）**：迁移 v6 满意度统计与 `05-满意度测评汇总表.docx` 渲染至 v7，新增 `GET/PUT /api/v7/units/{unit_id}/satisfaction`、`POST .../satisfaction/scan`、`POST .../satisfaction/fill`、`POST .../signin/scan`；上传 `signin` / `satisfaction_raw` 与收件箱投喂纯图像扫描 PDF 均接入首页 OCR 与自动识别统计，修正 `post_pack` 预演与生成对齐。
- **E2E 实测问题全量修复（`122/151`）**：修复 `ai-tone/rewrite-docx` 传参 500 并补 `wps_edited` 锁保护；申报书解析新增 7/8 列合并偏移兼容的 `budget_lines` 归并提取，活账本补齐科目超预算 `warnings`；全部二进制/文本端点补齐 OpenAPI 200 MIME 声明；知识库检索改为大小写不敏感多词 + 融合 `manifest.yaml` 并透传降级 `reason`；优化 `content_disposition` ASCII 回退名；纯文本速记改标 `text_note`；新增 `DELETE /api/people/{person_id}/notes/{note_id}`；软删/恢复 `group` 单元级联派生 `group_session` 子单元。

### 安全与质量加固要点（2026-12-29 · Batch A–C）
- **保密个案全链路隔离**：`case_owner_id` 校验下沉 `require_v7_unit` / `can_access_unit`，覆盖列表、驾驶舱、财务、资产下载、导出包、`kb/from-deliverable`（禁止个案公开）与审阅通知。
- **SSRF / IDOR / 契约加固**：`image_gen` 统一走 `url_guard.safe_urlopen`（禁 302 重定向、严格端口同源、拦截链路本地/保留 DNS 解析）；`deck_spec` 限制 `<= 60` 页并校验资产归属；拆分 `facts`/`tags` 的 `PATCH`/`PUT` 路由消除 FastAPI `Duplicate Operation ID` 告警；生产环境 CORS 通配符 fail-closed。
- **前端与 PWA**：离线队列按 `ownerUserId` 账号隔离，`sw-shegong-v2` 仅缓存无查询串哈希静态资源，预览 Blob URL 引入 epoch 防竞态泄露。
