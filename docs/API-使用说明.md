# 社工工作台 v7 API 使用说明

> **版本基线**：2026-12-29（纯 v7 架构 · Wave 1–4 全生态重构与加固版）  
> **线上规模**：**116 个路径 / 142 个 OpenAPI 操作**（含阶段汇报、跨项目日历 `.ics`、财务总台账、统一资料中心与持久站内通知）  
> **主机占位**：文中统一使用 `<host>` 表示部署域名，线上入口为 `https://<host>/sw-api`（本机回环 `http://127.0.0.1:8001`）。

本文件为全站唯一 API 文档，`GET /api/public/api-doc.md` 直接返回本文件原文，**不要另建副本**。

---

## 1. 认证与权限

支持两种鉴权方式（`Authorization: Bearer` 优先于 `x-token`）：

1. **Web / 移动端会话 Token**（`x-token: <session_token>`）：由 `POST /api/login` 或 `POST /api/feishu/login-by-token` 签发，默认 **7 天滑动续期**。
2. **API Key**（`Authorization: Bearer sk-sw-...`）：由管理员在管理台或 `POST /api/sw/keys` 签发，可带 `scopes: ["readonly"]` 只读限制。

> **安全边界**：所有管理与凭据接口（`/api/admin/*`、`/api/backup/*`、`/api/sw/client-logs`、`/api/sw/keys*`、`/api/feishu/bind`、`/api/feishu/binding` 删除）**统一仅允许 Web 登录会话**，使用 API Key 调用一律返回 `403`。通过 `X-Feishu-Open-Id` 代理调用时继承当前 API Key 的 `readonly` 权限限制；`POST /api/sw/feishu/login-token` 拒绝 `readonly` API Key，且禁止通过 API Key 为 `admin` 账号签发 Web 会话。登录与用户密码 UTF-8 长度上限为 **72 字节**（超长拒绝）。

> **请求契约**：全部 `/api/v7/*` JSON 写端点均为具名 Pydantic v2 模型且开启 `extra="forbid"`，传入拼错或未声明的字段一律返回 `422`（不再静默忽略）。

### 功能范围与角色权限矩阵

| 能力范围 | `viewer` | `editor` | `admin` | 说明 |
| --- | :---: | :---: | :---: | --- |
| 查看总览 / 授权项目 / 预览下载 / PPT 预演与生成 / 知识库检索 | ✅ | ✅ | ✅ | 仅限已授权项目 |
| **新建项目（含上传项目书拆活动）** | ❌ | **✅** | ✅ | 创建后自动授予创建者该项目写权限 |
| 活动读写 / 收件箱确认 / 三脉冲生成 / 单文件重生成 / WPS 同步 | ❌ | ✅ | ✅ | 含上传覆盖定稿 |
| 说人话日常使用（检测 / 改写 / 采纳 / 投喂对比样例 / 10 题评测） | 只读评测 | ✅ | ✅ | `feed/example` 对 `editor` 开放 |
| **说人话全局治理（禁用偏好规则 / 范文画像 / 审核生效 / 回滚快照）** | ❌ | ❌ | **✅** | `feed/rule` · `feed/exemplar` · `corpus/review` · `corpus/rollback` |
| **删除项目** | ❌ | ❌ | **✅** | `DELETE /api/v7/projects/{project_id}` |
| **模板套系增改 / 人员全量导入导出 / LLM 与反馈指标** | ❌ | ❌ | **✅** | 含 `/api/admin/*` |
| **用户与 API Key 管理 / 异地备份 / 客户端日志排查** | ❌ | ❌ | **✅** | 仅限 Web 登录会话（API Key 一律 `403`） |

错误响应统一返回 JSON：`{"detail": "..."}`（或 `{"code": "...", "detail": "..."}`）。

---

## 2. 认证、个人凭据与飞书免登

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| `POST` | `/api/login` | 公开 | 账号密码登录，返回 `{token, username, role}` |
| `POST` | `/api/logout` | 登录 | 注销当前会话并使 `x-token` 失效 |
| `GET` | `/api/me` | 登录 | 当前用户与权限信息 |
| `GET` | `/api/sw/me` | 登录 | 当前用户、角色与鉴权方式摘要（供 CLI / 桥接探活） |
| `GET` | `/api/me/credentials` | 登录 | 读取本人凭据脱敏状态（`llm` / `decision_llm` / `embedding` / `ima` / `feishu`） |
| `PUT` | `/api/me/credentials` | 登录 | 更新本人凭据（加密存储；`base_url` 拦截内网/回环等 SSRF 地址并返 `400`；`"****"` 占位符仅在 `base_url` 未变更且本人已有自有密钥时保留原值，不回退系统/admin 默认密钥） |
| `DELETE` | `/api/me/credentials/{provider}` | 登录 | 清空本人某类凭据（回退系统/admin 默认） |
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

## 3. v7 核心工作台（29 个端点）

### 3.1 项目、指标与活账本

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| `GET` | `/api/v7/dashboard` | 登录 | 今日工作台聚合（含 30s TTL 短缓存，任意 v7 写操作即刻失效） |
| `GET` | `/api/v7/projects` | 登录 | 项目列表（含 `has_proposal_doc`、`proposal_warning`、红灯数） |
| `POST` | `/api/v7/projects` | `editor` / `admin` | 新建空白项目（未传项目书时将持续提示补传） |
| `POST` | `/api/v7/projects/from-docx` | `editor` / `admin` | 上传项目申报书（`.docx`/`.doc`/`.pdf`/`.md`），自动解析周期、预算、指标并拆分活动单元 |
| `GET` | `/api/v7/projects/{project_id}` | 登录 | 项目详情（含项目级档案与服务单元概览） |
| `PATCH` | `/api/v7/projects/{project_id}` | `editor` / `admin` | 更新项目基础信息与套系（支持改 `slug`/`name` 并自动记别名） |
| `DELETE` | `/api/v7/projects/{project_id}` | `admin` | 删除项目 |
| `POST` | `/api/v7/projects/{project_id}/proposal` | `editor` / `admin` | 为已有空白项目补传项目书并自动拆分活动单元 |
| `GET` | `/api/v7/projects/{project_id}/ledger` | 登录 | 项目预算执行率与指标完成度活账本 |
| `GET` | `/api/v7/projects/{project_id}/export-pack` | 登录 | 同步导出项目总包 `.zip`（含 `00-项目材料完备度自评报告.md`） |
| `POST` | `/api/v7/projects/{project_id}/export-pack/jobs` | 登录 | 创建项目总包异步导出任务（返回 `202` + `{job_id, status, download_url}`） |
| `GET` | `/api/v7/projects/{project_id}/export-pack/jobs/{job_id}` | 登录 | 查询异步导出任务进度（`queued`/`running`/`ready`/`failed`） |
| `GET` | `/api/v7/projects/{project_id}/export-pack/jobs/{job_id}/download` | 登录 | 流式下载已就绪的异步导出包 `.zip`（未完成返回 `409`，保留 1h） |
| `GET` | `/api/v7/projects/{project_id}/units` | 登录 | 列出项目下所有服务单元（附 `occurred_date`、`actual_count`、`settled_amount`） |
| `POST` | `/api/v7/projects/{project_id}/units` | `editor` / `admin` | 新建服务单元（`activity` / `group` / `group_session` / `case`） |

### 3.2 服务单元三脉冲工作台、事实卡与审阅

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| `GET` | `/api/v7/units/{unit_id}` | 登录 | 单元工作台全量视图（单元、事实卡、交付物、资产、待确认收件箱、红黄灯） |
| `PATCH` | `/api/v7/units/{unit_id}` | `editor` / `admin` | 更新服务单元元信息（不接受 `workflow_stage` / `workflow_note`，传参返回 `422`；状态流转必须走 `POST /api/v7/units/{unit_id}/workflow`） |
| `PATCH` / `PUT` | `/api/v7/units/{unit_id}/facts` | `editor` / `admin` | 更新单一真相源事实卡（`facts_rev` 自动递增；`PUT` 为鸿蒙 API 12 兼容别名） |
| `POST` | `/api/v7/units/{unit_id}/notes` | `editor` / `admin` | 新增现场速记 |
| `PUT` | `/api/v7/units/{unit_id}/participants` | `editor` / `admin` | 整体更新参与名单/出勤状态 |
| `POST` | `/api/v7/units/{unit_id}/packs/{pack_kind}` | `editor` / `admin` | 触发三脉冲同源生成：`pre_pack` / `post_pack` / `finance_pack` / `case_pack`（均尊重 `source='wps_edited'` 精修锁；支持 `dry_run` 预演、`keys` 局部生成、`use_llm:false` 纯模板模式、`de_ai`、`force_overwrite_keys`） |
| `POST` | `/api/v7/units/{unit_id}/deliverables/{key}/wps-sync` | `editor` / `admin` | WPS 精修回传（支持 `expected_sha256` 并发冲突保护，不匹配返回 `409`；写 `source='wps_edited'` 锁定） |
| `POST` | `/api/v7/units/{unit_id}/deliverables/{key}/rollback` | `editor` / `admin` | 从 `history_asset_ids` 回滚交付物至上一版本（当前为 `wps_edited` 时返回 `409 WPS_LOCK_ROLLBACK`，需显式传 `{"force":true,"reason":"..."}`；写入审计日志） |
| `POST` | `/api/v7/units/{unit_id}/workflow` | `editor` / `admin` | 审阅状态流转（`submit` / `approve` / `reject` / `archive` / `reopen`；存在红灯时禁止 `submit`） |
| `GET` | `/api/v7/units/{unit_id}/export-zip` | 登录 | 导出单个服务单元归档包 `.zip` |

### 3.3 收件箱、资产池与红黄灯体检

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| `GET` | `/api/v7/units/{unit_id}/inbox` | 登录 | 查看服务单元收件箱条目 |
| `POST` | `/api/v7/units/{unit_id}/inbox` | `editor` / `admin` | 投喂多文件/图片/发票/音频/文字速记（单次最多 **30** 个文件；自动 OCR/ASR/分类/提炼，音频与 OCR 文本送 LLM 前先做 PII 脱敏；`.md` 仅提正文作速记，不作为 Word/Excel 交付物入库） |
| `POST` | `/api/v7/inbox/{inbox_id}/resolve` | `editor` / `admin` | 确认或忽略收件箱建议（`decision: "apply" \| "dismiss"`） |
| `GET` | `/api/v7/units/{unit_id}/audit` | 登录 | 运行单单元红黄灯体检 |
| `POST` | `/api/v7/units/{unit_id}/audit/dismiss` | `editor` / `admin` | 按指纹忽略单条黄灯警告（金额/文本变动自动重新亮起） |
| `POST` | `/api/v7/units/{unit_id}/audit/match-photos` | `editor` / `admin` | 闭卷九宫格视觉匹配（异常自动降级本地关键词匹配） |
| `GET` | `/api/v7/assets/{asset_id}/download` | 登录 | 下载原始资产文件（`blobs/` 内容寻址） |
| `GET` | `/api/v7/assets/{asset_id}/preview` | 登录 | 鉴权预览资产（严格内联 MIME 白名单：仅位图图片与 PDF 允许 inline 并附 `X-Content-Type-Options: nosniff` 与 `sandbox` CSP；`.html`/`.svg` 等非白名单类型强制 `Content-Disposition: attachment` + `application/octet-stream`） |
| `PATCH` / `PUT` | `/api/v7/assets/{asset_id}/tags` | `editor` / `admin` | 更新照片/资产标签与集合归类（`PUT` 为鸿蒙 API 12 兼容别名） |
| `DELETE` | `/api/v7/units/{unit_id}/assets/{asset_id}` | `editor` / `admin` | 从单元解绑资产 |

> **跨活动照片查重说明**：标准化表单与票据扫描件（签到表、满意度调查表、物资领取表、排查记录表、发票、签字件等）版式天然雷同，仅比对 `sha256` 同字节重复，不做感知哈希 `dHash` 误报；真实活动现场照片保留 `dHash <= 4` 查重。

### 3.4 异步汇报 PPT（独立可开关：`SW_ENABLE_PPT`，纯原生可编辑 `.pptx`）

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| `POST` | `/api/v7/projects/{project_id}/ppt/preview` | 登录（项目可读） | 预演筛选结果：时间范围 + 已开展硬校验双过滤，返回 `{included_count, skipped_count, included_titles, stats}` |
| `POST` | `/api/v7/projects/{project_id}/ppt/plan` | 登录（项目可读） | **生成「数字便利贴」大纲 `DeckSpec` JSON**（`use_llm` 默认 `false`，开启最多调 1 次 LLM；自动清洗简报 `.docx` 并提取内嵌图引用 `brief_photo_refs`，按日期升序排期并计算分项指标进度） |
| `POST` | `/api/v7/projects/{project_id}/ppt/jobs` | 登录（项目可读） | 异步提交 `.pptx` 渲染任务（`202`）；支持传用户微调后的 `deck_spec` 走 **0 Token** 确定性渲染（真母版 ZIP 规范化克隆、扁平锚点卡、`sky_bright` 亮色调、分项进度条/双图实景/纯百分比财务版式、`MPO`/大图自动转码、`notes_slide` 双模块备注与 `verifier` 质检摘要） |
| `GET` | `/api/v7/ppt/jobs/{job_id}` | 登录（校验项目权限） | 查询任务状态（`running \| done \| error`）与质检报告 `verify` |
| `GET` | `/api/v7/ppt/jobs/{job_id}/download` | 登录（校验项目权限） | 下载已完成的 `.pptx` 文件 |
| `POST` | `/api/v7/projects/{project_id}/ppt/generate` | 登录（项目可读） | 同步生成并流式返回 `.pptx`（兼容旧调用；推荐走两步 `/ppt/plan` → `/ppt/jobs`） |

> **PPT v2.1 流水线要点**：
> - **采集清洗**：自动过滤 Markdown 索引桩、简报抬头套话与异常地点字段；提取简报 `.docx` 内嵌图为 JSON 安全引用（`brief_photo_refs`）；照片智能排序自动降权签到表/物资实物照、优先现场照；待办排期按日期升序。
> - **策划与版式**：封面右侧进展摘要卡（不再泄露内部风格参数）；KPI 智能剔除空/零值卡片并配左 2×2 + 深色锚点卡 + 右实景大图；目标交账页水平分项指标进度条；专题页支持双图并排与无图关键信息卡（不生成空 `[图片Prompt]` 凑数页）；财务页严守纯百分比口径不露金额；待办排期与时间轴自动去重。
> - **渲染与兼容**：支持真母版克隆与 ZIP 规范化（兼容非标导出母版）；关闭默认形状阴影；自动对 `MPO`/超大图执行 EXIF 矫正与 RGB JPEG 压缩转码。
> - **模块开关**：`SW_ENABLE_PPT=0` 时上述接口统一返回 `503 PPT 模块已关闭`，不影响主线业务。  
> 打包参数补充：`POST /api/v7/units/{unit_id}/packs/{pack_kind}` 支持 `style`（默认 `"务实"`，可选 `"平实" \| "党建" \| "轻松活泼"`）；`post_pack` 若既无活动内容（实到/满意度/亮点/速记）又无活动照片则返回 `400`。

### 3.5 常用请求示例

```bash
# 1) 上传项目书建项并自动拆活动（editor / admin）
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

# 6) 异步导出整项目验收包（避免大包同步超时）
curl -X POST "https://<host>/sw-api/api/v7/projects/<PROJECT_ID>/export-pack/jobs" \
  -H "Authorization: Bearer <YOUR_TOKEN>"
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

## 5. AI 副驾、用户技能与文风克隆

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| `POST` | `/api/copilot/chat` | 登录 | 对话式业务副驾（支持流式 SSE 与 `stream=false` 供飞书桥接调用） |
| `GET` | `/api/copilot/suggestions` | 登录 | 快捷建议词 |
| `GET` | `/api/copilot/sessions` | 登录 | 会话列表 |
| `POST` | `/api/copilot/sessions` | 登录 | 新建会话 |
| `GET` | `/api/copilot/sessions/{session_id}` | 登录 | 会话消息历史 |
| `DELETE` | `/api/copilot/sessions/{session_id}` | 登录 | 删除会话 |
| `POST` | `/api/copilot/actions/{action_id}/confirm` | 登录 | 确认/取消副驾待确认动作 |
| `POST` | `/api/copilot/undo` | 登录 | 撤销最近一步副驾修改 |
| `GET` | `/api/copilot/my-skill` | 登录 | 查看当前用户的隔离个性化技能画像 |
| `POST` | `/api/materials/ai-tone/detect` | 登录 | 检测文本 AI 痕迹与句式问题 |
| `POST` | `/api/materials/ai-tone/rewrite` | 登录 | 按机构文风改写去 AI 味 |
| `POST` | `/api/materials/ai-tone/rewrite-docx` | 登录 | 对 `.docx` 文档执行去 AI 味改写 |
| `POST` | `/api/materials/ai-tone/adopt` | 登录 | 采纳改写反馈（用于文风迭代） |
| `GET` | `/api/materials/ai-tone/corpus` | 登录 | 查看语料库（对比样例、禁用/偏好规则、范文画像、版本快照） |
| `POST` | `/api/materials/ai-tone/feed/example` | `editor` / `admin` | 投喂「改前 → 改后」对比样例（支持动态 Top-4 检索） |
| `POST` | `/api/materials/ai-tone/feed/rule` | `admin` | 投喂全局自定义禁用词（`ban`）或偏好表达（`prefer`） |
| `POST` | `/api/materials/ai-tone/feed/exemplar` | `admin` | 投喂全局优秀范文，自动提取句长/段落/动词画像 |
| `POST` | `/api/materials/ai-tone/corpus/review` | `admin` | 审核采纳/归档样例（含 `wps_diff`）或启停规则 |
| `POST` | `/api/materials/ai-tone/corpus/rollback` | `admin` | 按 `snapshot_id` 回滚全局语料库快照（保留最近 20 份） |
| `POST` | `/api/materials/ai-tone/eval` | 登录 | 运行 10 题黄金评测集（默认 `run_llm=false` 0 Token 规则评测） |

> 模块开关：`SW_ENABLE_AI_TONE=0` 时上述 `ai-tone` 接口返回 `503`，文档生成管线 `polish_generated_fields` 与 `wps-sync` 自动 Diff 采集均自动跳过，不影响主线。

---

## 6. 人员通讯录与公共知识库

### 6.1 人员通讯录（`/api/people*`）

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| `GET` | `/api/people` | 登录 | 搜索/筛选人员（`q`、`status`、`follow_due`、`overdue`） |
| `POST` | `/api/people` | `editor` / `admin` | 新增人员（`category` 支持 `resident` 居民 / `staff` 工作人员 / `volunteer` 志愿者 / `partner` 合作单位 / `grid_member` 网格员，含「微网格员」别名） |
| `GET` | `/api/people/stats` | 登录 | 统计人数与待跟进指标 |
| `GET` | `/api/people/by-activity` | 登录 | 按活动查询关联人员 |
| `GET` | `/api/people/export` | 登录 | 导出通讯录（CSV 自动转义公式注入前缀） |
| `POST` | `/api/people/import` | `editor` / `admin` | 批量导入通讯录 |
| `POST` | `/api/people/merge` | `editor` / `admin` | 合并重复人员记录 |
| `GET` | `/api/people/{person_id}` | 登录 | 人员详情（手机号默认脱敏） |
| `PATCH` | `/api/people/{person_id}` | `editor` / `admin` | 编辑人员信息 |
| `DELETE` | `/api/people/{person_id}` | `admin` / `editor` | 删除人员 |
| `POST` | `/api/people/{person_id}/reveal` | 登录 | 查看完整手机号（写审计） |
| `POST` | `/api/people/{person_id}/status` | `editor` / `admin` | 更新跟进状态 |
| `POST` | `/api/people/{person_id}/activities` | `editor` / `admin` | 关联活动 |
| `DELETE` | `/api/people/{person_id}/activities` | `editor` / `admin` | 取消活动关联 |
| `GET` | `/api/people/{person_id}/notes` | 登录 | 查看跟进记录 |
| `POST` | `/api/people/{person_id}/notes` | `editor` / `admin` | 新增跟进记录 |
| `PATCH` | `/api/people/{person_id}/notes/{note_id}` | `editor` / `admin` | 编辑跟进记录 |

### 6.2 知识库（`/api/kb/*`）

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| `GET` | `/api/kb/public/search` | 登录 | 检索政策法规与公共知识库 |
| `GET` | `/api/kb/public/docs` | 登录 | 列出知识库文档 |
| `GET` | `/api/kb/public/doc/{token}` | 登录 | 读取指定文档正文 |
| `GET` | `/api/kb/public/stats` | 登录 | 知识库统计 |
| `POST` | `/api/kb/public/upload` | `editor` / `admin` | 上传文档入公共知识库（仅限受允许的文档后缀，并拒绝 `category` 中的 `..` 路径穿越） |

---

## 7. 系统管理、备份、客户端与公共端点

### 7.1 系统管理（全部仅 `admin`）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/api/admin/users` | 用户列表（含 `real_name`、`feishu_bound`、`projects`） |
| `POST` | `/api/admin/users` | 新建用户：`{username, password, role, real_name?, projects?}` |
| `PATCH` | `/api/admin/users/{uid}` | 改 `username` / `real_name` / `role` / `enabled` / `password` / `projects`；改密会清掉该用户全部会话 |
| `DELETE` | `/api/admin/users/{uid}` | 删除用户（不能删自己、不能删最后一个 `admin`） |
| `DELETE` | `/api/admin/users/{uid}/sessions` | 踢掉指定用户全部登录会话 |
| `GET` | `/api/admin/users/{uid}/credentials` | 读取用户级凭据（脱敏 + `sources`） |
| `PUT` | `/api/admin/users/{uid}/credentials` | 更新用户级凭据 |
| `DELETE` | `/api/admin/users/{uid}/credentials/{provider}` | 清空用户某类凭据 |
| `GET` | `/api/admin/users/{uid}/copilot-skill` | 查看指定用户的个性化 Copilot 技能 |
| `PUT` | `/api/admin/users/{uid}/copilot-skill/evolution` | 开关该用户的技能自进化 |
| `POST` | `/api/admin/users/{uid}/copilot-skill/reset` | 重置该用户的技能画像 |
| `GET` | `/api/admin/audit` | 审计日志（`?limit=100`） |
| `GET` | `/api/admin/llm-metrics` | LLM 调用指标统计 |
| `GET` | `/api/admin/ai-tone/feedback` | 文风改写采纳反馈列表 |

### 7.2 备份任务（`/api/backup/*`）

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| `GET` | `/api/backup/plan` | `admin` | 预览备份计划 |
| `GET` | `/api/backup/remote` | `admin` | 查看远端备份目录概况 |
| `POST` | `/api/backup/run` | `admin` | 触发后台备份任务 |
| `GET` | `/api/backup/runs` | `admin` | 历史备份任务记录 |
| `GET` | `/api/backup/status` | `admin` | 当前备份任务状态 |

### 7.3 客户端、语音转写与公共端点

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| `GET` | `/api/client/events/poll` | 登录 | 桌面客户端轮询实时事件通知 |
| `POST` | `/api/client/logs` | 登录 | 桌面客户端上传脱敏异常日志 |
| `GET` | `/api/sw/client-logs` | `admin`（仅 Web） | 管理员查看客户端上报日志（API Key 一律 `403`） |
| `POST` | `/api/sw/transcribe` | 登录 | 音频转写（供 Web / 移动外勤语音速记） |
| `GET` | `/api/sw/skill` | 登录 | 读取本系统 Skill 文档（Markdown） |
| `GET` | `/api/public/api-doc.md` | 公开 | 免鉴权读取本文件（Markdown） |
| `GET` | `/api/public/skill.md` | 公开 | 免鉴权读取 `docs/SKILL.md`（Markdown） |
| `GET` | `/api/features` | 公开 | 查询独立模块开关：`{"ppt_enabled": bool, "ai_tone_enabled": bool}` |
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
- **项目级 19 项档案**：`POST/DELETE /api/v7/projects/{pid}/deliverables/{key}`、`PATCH .../status`。
- **单元闭环与多态**：`DELETE /api/v7/units/{uid}`（软删）/`POST .../restore`、`DELETE .../notes/{nid}`、`DELETE .../participants/{pid}`、`POST .../inbox/batch-resolve`、`POST .../deliverables/{key}/upload`、`PATCH .../deliverables/{key}/status`、`POST .../review-comments`、`POST .../sessions`、`GET .../attendance-matrix?format=json|xlsx`。
- **统一机构资料中心**：`GET /api/kb/public/docs`、`POST .../upload`、`POST .../from-deliverable`、`DELETE .../doc/{token}`、`GET .../search`（PG `kb_documents` 上传即索引）。
- **日历订阅与站内通知**：`GET /api/v7/calendar`、`GET /api/v7/calendar/ics-token`、`GET /api/v7/calendar/{token}.ics`、`GET /api/notifications`、`POST /api/notifications/read`。
