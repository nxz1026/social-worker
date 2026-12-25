# 社工工作台 API 使用文档

> 面向客户端 Agent 的接口说明。Web 管理界面用另一套 `/api/*`，本文只讲 Agent 用的 `/api/sw/*`。
> 所有示例均为实跑验证过的输出。
> **本文档是全站唯一 API 文档**：公开端点 `GET /sw-api/api/public/api-doc.md` 直接把本文件原文吐出来（`api/app.py` 里 `ROOT/"docs"/"API-使用说明.md"`），
> 租户镜像（`Dockerfile.tenant` 的 `COPY docs ./docs`）也打包这一份；不另维护副本，改文档只改这里，跑 `./deploy.sh` 即对外生效。
> **2026-12-11 同步**：重构后按 `openapi.json` 重新对账（**101 个路径 / 122 个方法**）；§14 就是完整清单，
> 原先重复的「补充端点全量对齐」已并入 §14 删除。同日新增「动态项目归档」（§11.1.3）：
> **2026-12-25 v7 终局架构接口上线（`/api/v7/*`）**：新增面向不可变 ID（`prj_`/`unt_`/`ast_`/`inb_`）的 v7 领域 API：`GET /api/v7/dashboard`、`GET/POST /api/v7/projects`、`GET/PATCH /api/v7/projects/{project_id}`、`GET /api/v7/projects/{project_id}/ledger`、`GET /api/v7/projects/{project_id}/export-pack`、`GET/POST /api/v7/projects/{project_id}/units`、`GET/PATCH /api/v7/units/{unit_id}`、`PATCH /api/v7/units/{unit_id}/facts`、`POST /api/v7/units/{unit_id}/workflow`、`GET /api/v7/units/{unit_id}/export-zip`、`POST /api/v7/units/{unit_id}/inbox`、`POST /api/v7/inbox/{inbox_id}/resolve`、`POST /api/v7/units/{unit_id}/packs/{pack_kind}`、`POST /api/v7/units/{unit_id}/deliverables/{key}/rollback`、`POST /api/v7/units/{unit_id}/deliverables/{key}/wps-sync`（带 `expected_sha256` 409 冲突保护）、`POST /api/v7/units/{unit_id}/audit/{dismiss,match-photos}`、`GET /api/v7/assets/{asset_id}/{download,preview}`、`PATCH /api/v7/assets/{asset_id}/tags`。`POST /api/copilot/chat` 同步支持可选 `active_unit_id`。
> **2026-12-25 v6.2 桌面端受控本地磁盘协作**：`POST /api/copilot/chat` 新增可选 `client_capabilities: ["local_fs"]`。仅当桌面客户端声明该能力时，Copilot 会开放 3 个本机动作工具（`local_save_workbench_file` / `local_list_dir` / `local_upload_to_activity`）并下发 `type="local_fs"` 动作卡由桌面端 Rust `window.SW_HOST` 执行（默认白名单含桌面/下载，超出白名单弹窗+卡片确认，永久硬拦截系统敏感目录）。
> **2026-12-24 v6.1 鸿蒙端补齐**：当前服务共 **144 个 OpenAPI 路径**。新增 `POST /api/sw/transcribe`（音频上传转中文文本，复用本机 `faster-whisper` 作为鸿蒙端 Core Speech Kit 兜底）；`POST /api/login` 新增可选 `client_type`（`harmony` / `mobile` 签发 **30 天滑动续期会话**，`web` 保持默认 TTL）与 `device_id`。
> **2026-12-24 v6 实测同步**：已下线历史遗留与重复入口：`/api/docs*`、`/api/wx*`、`/api/queue*`、`/api/cognee/*`、`/api/kb/public/ingest`、`/api/kb/public/text-ingest` 及重复的 `/api/ai-tone/{detect,rewrite}`（统一使用 `/api/materials/ai-tone/*`）；新增 `POST /api/materials/ai-tone/rewrite-docx` 与 `POST /api/templates/inspect`。详见 `docs/v6-三仓瘦身与文书引擎增强实施方案.md`。
> `require_admin` 接口显式拒绝 `api_key` 通道（返回 403），仅允许 Web 登录会话（`x-token`）。
> **2026-12-24（v4 / v4.1）同步**：当前服务共 **129 个路径 / 158 个 OpenAPI 操作**（含人员通讯录 `/api/people*` 17 个操作、飞书一键免登 SSO 2 个端点）；Web 登录会话（`x-token`）有效期调整为 **7 天（168 小时）滑动续期**（剩余不足一半自动顺延）；`GET /api/dashboard` 新增优先级 **`todos`** 待办列表与 15s 内存缓存（写操作即时失效）；`GET /api/admin/users` 新增 `feishu_bound` 字段标识用户是否已绑定飞书。
>
> **2026-12-25（v7）同步**：已完成旧版路由收敛，当前服务共 **98 个路径 / 118 个 OpenAPI 操作**；`PATCH /api/admin/users/{uid}` 新增支持修改 `username`（空值 400、重名 409），管理台集成 `POST /api/sw/keys/{key_id}/reveal` 按需显隐与复制 Token；旧 Obsidian `.md` 摘要副产物不再作为交付物入库（单元收件箱自动提取正文作速记）；跨活动相似照片体检（`dHash`）排除标准化表单与票据扫描件，仅保留 `sha256` 同字节查重。

## 1. 网络接入

### 1.1 地址与端口

| 项 | 值 |
|---|---|
| 协议 | **HTTPS**（TLS 1.2/1.3） |
| 主机 | `shegong.me`（2026-12-05 域名上线；旧公网 IP 直连已 301 退场） |
| HTTPS 端口 | **443** |
| HTTP 端口 | **80**（仅做重定向，不建议 Agent 使用） |
| API Base URL | `https://<host>/sw-api` |
| Web 管理界面 | `https://<host>/app/`（旧 `/sw/` 已不再由 nginx 提供） |
| 后端上游 | `127.0.0.1:8001`（仅本机，**不对外暴露**） |

**链路**：`客户端 → nginx :443 → 反代 127.0.0.1:8001`

**`<host>` 是什么**：部署地址已固化为域名 **`shegong.me`**（2026-12-05 上线；旧公网 IP 直连已 301 到本域名，nginx server 级 `if ($host != "shegong.me")`）。
本文档示例仍写 `<host>` 占位符（仓库有密钥扫描规则，禁止提交真实地址），实际调用一律替换为 `shegong.me`。
服务端本地可核对当前地址：`cat /srv/social-work/config/server_endpoint.txt`。

### 1.2 证书（重要）

服务器用的是 **Let's Encrypt 签发的证书**（域名 `shegong.me`），在系统信任链内，默认校验即可通过：

```
subject = CN=shegong.me
SAN     = DNS:shegong.me
issuer  = Let's Encrypt（公共 CA，有中间 CA）
```

**一般客户端无需任何特殊处理**。实测（2026-12-05，无任何 TLS 参数）：

```bash
curl https://shegong.me/sw-api/api/sw/capabilities   # 200，正常 JSON
```

只在以下情况才需要额外动作：

| 情况 | 处理 |
|---|---|
| 以前按旧文档导出过 `sw.crt`、用了 `--cacert` / `-k` | 删掉该文件，改回默认校验 |
| 精简镜像缺公共 CA 根证书 | `update-ca-certificates`（Debian/Ubuntu）后重试 |

> 历史：2026-12-05 之前服务器用自签证书（SAN 仅公网 IP），当时「导出证书 + `--cacert`」的用法已作废；
> 原自签证书原件备份在 `/etc/nginx/ssl/dsh.crt.selfsigned.bak`。

### 1.3 通用请求头

| 头 | 值 | 说明 |
|---|---|---|
| `Authorization` | `Bearer sk-sw-xxx` | API Key 认证（**首选**） |
| `x-api-key` | `sk-sw-xxx` | 同上，二选一 |
| `x-token` | `<session>` | Web 登录态，管理操作用（**7 天 / 168h 有效期，剩余不足一半自动滑动续期**） |
| `Content-Type` | `application/json` | 除文件上传外 |
| `Content-Type` | `multipart/form-data` | 文件上传时 |

### 1.4 文件上传限制

三条上传链路的上限不同，详见 **§11.3**。速查：

| 链路 | 单文件 | 单次 | 条数 |
|---|---|---|---|
| 活动文件 `POST /api/projects/{p}/activities/{a}/upload` | 20 MB | — | — |
| 照片 `POST /api/sw/photos/upload` | 20 MB | 120 MB | 60 张 |
| 压缩包 `POST /api/sw/photos/upload-archive` | **20 MB（压缩包本身）** | **解压后 500 MB** | **2000 条** |

活动文件允许扩展名：`.docx .xlsx .doc .xls .pdf .jpg .jpeg .png .gif .bmp .webp .txt .md .zip .7z`
nginx `client_max_body_size` 是 100 MB，API 层更严，超限由 API 回 413。

> 压缩包的两个数字容易混：**上传的 zip 文件本身 ≤20 MB**（`api/state.py` 的
> `_ARCHIVE_MAX_BYTES = MAX_UPLOAD_BYTES`）；**解压后累计 ≤500 MB**
> （`MAX_EXTRACT_BYTES`）。条目数上限 **2000 条**，三个常量全部唯一定义在
> `scripts/config.py`，`api/state.py` 只做引用，命令行与 API 不再各说各话。

### 1.5 超时

| 项 | 值 |
|---|---|
| nginx 读超时 | **300 秒**（`deploy/nginx/shegong.me.conf` 的 `proxy_read_timeout`） |
| LLM 调用超时 | 240 秒（`/api/sw/run` 带 `task` 时可能接近该值） |
| 建议 Agent 客户端超时 | ≥ 300 秒 |

### 1.6 Base URL 速查

| 项 | 值 |
|---|---|
| Base URL | `https://<host>/sw-api` |
| 认证 | `Authorization: Bearer sk-sw-xxx` 或 `x-api-key: sk-sw-xxx` |
| 自描述 | `GET /api/sw/capabilities`（**免认证**，Agent 先探能力；`llm.styles` 给出当前可用的文风清单，`docs` 给出以下两份文档地址） |
| 完整 API 文档 | `GET /api/public/api-doc.md`（**免认证**，即本文档 Markdown 原文） |
| 官方 Skill | `GET /api/public/skill.md`（别名 `GET /api/sw/skill`，**免认证**，仓库 [`docs/SKILL.md`](SKILL.md)，精简速查版，供 AI Agent 直接加载） |
| 内容类型 | `application/json`，文件上传用 `multipart/form-data` |

## 2. 认证与权限

### 2.1 签发 API Key

> **签发、列表、吊销都只允许 Web 登录会话（`x-token`）**。API Key 访问这三个端点一律
> 403「API Key 不能访问凭据管理接口（只允许 Web 登录会话）」（2026-12-05 审计 P0）。

```bash
curl -X POST https://<host>/sw-api/api/sw/keys \
  -H "x-token: <管理员 session>" -H "Content-Type: application/json" \
  -d '{"user":"admin","name":"my-agent","expires_days":365}'
```

请求体字段：`user`（可选，默认当前管理员）、`name`（必填）、`expires_days`
（可选，正整数或 `null`）、`scopes`（可选数组，目前只认 `readonly`）。

返回：

```json
{"key":"sk-sw-xxxxxxxx","id":5,"name":"my-agent","prefix":"sk-sw-pnPz",
 "user":"admin","expires_at":"2027-11-19T11:06:12+08:00"}
```

**明文 `key` 只返回这一次**，之后列表接口的 `secret` 恒为 `null`，只能看到 `prefix`。
丢失就重新签发。

### 2.2 权限模型

项目级，两级：

| access | 能做什么 |
|---|---|
| `readonly` | 查项目、查活动、看核对、检索、下载 |
| `write` | 以上 + 生成文件、上传、改状态、跑 LLM |

`admin` 角色对所有项目恒为 `write`。

查自己的权限：

```bash
curl -H "Authorization: Bearer sk-sw-xxx" https://<host>/sw-api/api/sw/me
```

```json
{"username":"admin","real_name":"社工A","role":"admin",
 "projects":{"A社区保障资金项目":"write","B社区保障资金项目":"write","B社区激励资金项目":"write"},
 "auth_type":"api_key"}
```

### 2.3 Key 管理

```bash
GET    /api/sw/keys            # 列表（admin 看全部，普通人看自己）
DELETE /api/sw/keys/{key_id}   # 吊销（软删，写 revoked_at）
```

- **只允许 Web 会话**：这两个端点对 `auth_type=api_key` 一律 403。用 `x-token` 调。
- 列表项含 `id` / `user_id` / `user` / `real_name` / `name` / `prefix` / `scopes` /
  `expires_at` / `created_at` / `last_used_at` / `revoked_at` / `revoked` / `active`，
  **`secret` 恒为 `null`**（明文只在 §2.1 签发时出现一次）。
- 吊销：admin 可吊销任何人的；普通账号只能吊销自己的，否则 403 `FORBIDDEN`；
  key 不存在 → 404 `KEY_NOT_FOUND`。

## 3. 错误格式

`/api/sw/*` 的错误统一为：

```json
{"error":{"code":"READONLY","message":"项目 A社区保障资金项目 只读，不能执行写操作",
          "hint":"向管理员申请该项目的 write 权限"}}
```

| code | HTTP | 含义 |
|---|---|---|
| `UNAUTHORIZED` | 401 | 未认证 / Key 无效 / 已吊销 / 已过期 |
| `PROJECT_NOT_FOUND` | 404 | 项目不存在 |
| `ACTIVITY_NOT_FOUND` | 404 | 活动目录不存在 |
| `FORBIDDEN` | 403 | 无该项目权限 / API Key 不能访问管理或凭据接口 |
| `READONLY` | 403 | 该项目只读（或 API Key 被标为只读），不能写 |
| `CODE_MISSING` | 400 | **活动缺编号**（`activity.yaml` 的 `code` 为空），无法生成材料 |
| `TEMPLATE_NOT_FOUND` | 404 | 模板不存在 |
| `TEMPLATE_NOT_GENERATABLE` | 400 | 模板被列为「不可生成」（决算表 / 报销单，需人工填） |
| `VALIDATION` | 400 | 参数校验失败 |
| `LLM_FAILED` | 502 | 上游 LLM 调用失败 |
| `NEED_FORCE` | 409 | 目标文件已存在且可能被人工改过，需 `force=true` |
| `DUPLICATE_NAME` | 409 | 同名文件已存在（项目资料上传） |
| `FILE_EXISTS` | 409 | 目标路径已有同名文件（/api/sw/run 或批量上传） |
| `KEY_NOT_FOUND` | 404 | 要吊销的 API Key 不存在 |
| `DUPLICATE_BATCH` | 409 | 24 小时内同活动+同日期+同场景已传过（照片） |
| `TOO_MANY_FILES` | 400 | 单请求超 60 张（照片，§11.3） |
| `FILE_TOO_LARGE` | 413 | 单文件超限（活动文件 / 照片 20 MB；zip 内单张 20 MB） |
| `PAYLOAD_TOO_LARGE` | 413 | 整批或压缩包总量超限（照片 120 MB；zip 包体 20 MB） |
| `IMAGE_TOO_LARGE` | 400 | 单图像素超过 8000 万（防解压炸弹） |
| `NOT_AN_IMAGE` | 400 | 扩展名不是图片，或图片无法解析 |
| `ARCHIVE_UNSUPPORTED` | 400 | 压缩格式不支持（只收 zip） |
| `ARCHIVE_EMPTY` | 400 | 压缩包里没有图片 |
| `ARCHIVE_TOO_MANY_ENTRIES` | 400 | zip 条目数超过 2000（见 §11.3） |
| `ARCHIVE_TOO_LARGE` | 400 | zip 解压后总量超过 **500 MB** |
| `ARCHIVE_SUSPICIOUS` | 400 | zip 单条压缩比异常（疑似压缩炸弹） |
| `NO_MATCHED_ACTIVITY` | 400 | 压缩包内目录匹配不上任何活动 |
| `AMBIGUOUS_ACTIVITY` | 409 | 压缩包一级目录前缀匹配到多个活动，无法判定归属 |
| `CONFIRM_REQUIRED` | 400 | 删除未带 `confirm="DELETE"`（Agent 删除端点） |
| `NOT_FOUND` | 404 | 通用「文件 / 资源不存在」 |
| `INVALID_BASE64` | 400 | 批量上传的 `content_base64` 不合法 |
| `EMPTY_CONTENT` | 400 | 批量上传解码后为 0 字节 |
| `INVALID_URL` / `INVALID_CATEGORY` | 400 | 知识库入库：链接非 `mp.weixin.qq.com` / 类别不在白名单 |
| `INVALID` | 400 | 文本入库参数非法（标题、正文长度、日期等） |
| `DUPLICATE` | 409 | 知识库入库：同一 URL / 同名标题已入库 |
| `BUSY` | 409 | 已有一个 ingest 正在执行 |
| `FETCH_FAILED` | 502 | 知识库抓取 / OCR / 摘要失败 |
| `ARCHIVE_FAILED` | 503 | 归档脚本返回非 0 或超时 |
| `TOO_MANY_ATTEMPTS` | 429 | 登录失败过多（15 分钟内同账号 + IP 失败 10 次） |
| `TASKS_NOT_IMPLEMENTED` | 501 | 异步任务端点尚未接入 |

> 非 `/api/sw/*` 的 Web 端点仍用 FastAPI 默认的 `{"detail": ...}`；只有
> `/api/sw/*`（以及知识库 ingest 的两个端点）返回上面的 `{"error":{...}}` 机器可读结构。

## 4. 读操作

### 4.0 跨项目一步检索活动（推荐 AI Agent 优先入口）

AI Agent 新会话无需先「列项目 → 逐个列活动 → 逐个查详情」，直接调用本接口即可按关键词、编号、项目或状态一次定位目标活动（服务端直扫磁盘，无缓存，数据实时一致）。

```bash
curl -H "Authorization: Bearer sk-sw-xxx" \
  "https://<host>/sw-api/api/sw/activities?q=共治行动&project=项目甲&limit=20"
```

| 参数 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `q` | string | `""` | 关键词（空白分词 AND 匹配，大小写不敏感），匹配 `project`、`project_short`、`dirname`、`name`、`code`、`indicator` |
| `project` | string | `""` | 按项目全名或简称过滤（精确匹配优先，否则子串包含，大小写不敏感） |
| `code` | string | `""` | 按活动编号精确或子串匹配（大小写不敏感） |
| `status` | string | `""` | 按 `activity.yaml` 的 `status` 或 `workflow.stage` 精确匹配（大小写不敏感） |
| `include_planned` | bool | `false` | 为 `true` 时同时合并尚未建目录的计划活动（`exists: false`），已建目录不重复 |
| `limit` | int | `50` | 返回条数上限，自动夹紧在 `1..200` |

```json
{
  "total": 1,
  "returned": 1,
  "items": [
    {
      "project": "A社区保障资金项目",
      "project_short": "项目甲",
      "access": "write",
      "dirname": "11-共治行动-第一期",
      "name": "共治行动第一期",
      "code": "CDXXA2026008-C-1110002",
      "date": "2026-11-10",
      "status": "imported",
      "workflow_stage": "draft",
      "exists": true
    }
  ]
}
```

### 4.1 列项目

```bash
curl -H "Authorization: Bearer sk-sw-xxx" https://<host>/sw-api/api/sw/projects
```

```json
{"total":3,"items":[{"name":"A社区保障资金项目","yaml_path":"...","access":"write","data":{"project":{...}}}]}
```

`data` 是项目 yaml 的完整内容，含 `project.name`、`code_rules`、`budget`、`indicators`、`indicators[].act_types`。

### 4.2 列活动

```bash
curl -H "Authorization: Bearer sk-sw-xxx" \
  "https://<host>/sw-api/api/sw/projects/A社区保障资金项目/activities"
```

```json
{"planned":[{"seq":1,"dirname":"01-走访调研-第一期","activity_budget":1100}],
 "existing":["01-走访调研-第一期"],
 "missing":[],"extra":[]}
```

- `planned`：按项目 yaml 的 `indicators` 拆出来的计划
- `existing`：磁盘上实际存在的目录
- `missing` / `extra`：两者差异（手工改过目录时会出现）

### 4.3 活动详情

```bash
curl -H "Authorization: Bearer sk-sw-xxx" \
  "https://<host>/sw-api/api/sw/projects/A社区保障资金项目/activities/11-共治行动-第一期"
```

```json
{"dirname":"11-共治行动-第一期","code":"CDXXA2026008-C-1110002","status":"imported",
 "files":[{"name":"01-计划书-共治行动.docx","size":12345,"mtime":"..."}],
 "dirs":[{"name":"11-活动照片资料","count":31}],
 "check":{"ok_count":13,"partial_count":1,"missing_count":0,"na_count":1,"complete":false,
          "effective_ok_count":14,"signed_absent_count":0,
          "items":[{"no":1,"name":"活动计划","status":"ok","detail":"命中 01-...docx"}]}}
```

**15 项核对状态**：`ok` 齐 / `partial` 待补（如只有未签字 docx）/ `missing` 缺 / `na` 不适用。
`complete` 要求 **`effective_partial_count == 0` 且 `effective_missing_count == 0`**
（即签字补位后不再有未签的 partial / missing），不是直接看物理的
`partial_count` / `missing_count`。

核对结果里每项还带 `review`（谁核对 / 何时 / 备注，未核对为 `null`）与 `signed`；
顶层带：

| 字段 | 含义 |
|---|---|
| `required_count` | 必需项数（`status != na` 的项） |
| `reviewed_required_count` | **必需项里**已核对的项数 |
| `reviewed_count` | 所有已核对项数（含 na 项，仅供统计） |
| `signed_count` | 已签字项数 |
| `deliverable` | 必需项全部**齐备**（含签字确认的）即为 `true`，与 `complete` 同源 |
| `pending_upload_count` | 已人工签字确认、但文件还没上传的项数 |
| `effective_ok_count` / `effective_partial_count` / `effective_missing_count` | 叠加人工签字后的**有效**计数 |
| `signed_absent_count` | 物理缺失但已签字的项数 |

#### 物理计数 vs 有效计数（2026-11-24 起）

`ok_count` / `partial_count` / `missing_count` **永远是物理事实**——文件到底在不在。

签字只影响 `effective_*` 与 `complete`：

| 场景 | `ok_count` | `effective_ok_count` | `complete` |
|---|---|---|---|
| 文件在 | +1 | +1 | — |
| 文件缺、已签字 | 不变 | +1 | 可完成 |
| 文件缺、未签字 | 不变 | 不变 | 不能完成 |

实测 A社区01-走访调研：物理 `ok=5 missing=8`，有效 `ok=13 missing=1`，
`signed_absent_count=7`。**这份活动有 7 项没有文件、只靠签字标记**，界面用
橙色「签字补位 7」标出，不给「完整」二字盖过去。

历史上曾把 `ok_count` 直接改成有效值，导致物理缺 8 项的活动显示「齐 14 / 缺 0」，
对甲方交付判断是失真。

`deliverable` 与 `complete` **同源**（都基于 `_effective_status == ok`）。
曾出现两者判据不同（一个把 `partial` 算齐备、另一个不算），
导致 `complete=False` 却 `deliverable=True` 的自相矛盾。

**`reviewed_required_count` 只数必需项**（`na` 项即使有核对记录也不计入）——
否则「13/14 必需项核对 + na 项凑数」会错位（审计 R-03）。

#### 4.3.1 标记核对 / 签字

```bash
curl -X POST -H "x-token: $TOK" -H "Content-Type: application/json" \
  -d '{"item":1,"note":"金额已核对","signed":false,"scan":""}' \
  "https://<host>/sw-api/api/projects/A社区保障资金项目/activities/11-共治行动-第一期/review"
```

- `item`：材料序号 1–15；`note` 备注可选；`signed` 是否已签字；`scan` 可选，
  传活动目录内已存在的图片/PDF（不传表示人工确认、扫描件后补）；`clear: true` 撤销该序号记录。
- 权限：项目 write（admin/editor）。记录写进 `activity.yaml` 的 `reviews` 字段，并记 `audit_log`。

#### 4.3.2 回收站：列出与恢复

删除活动内文件时不会真删，而是移到 `<活动目录>/.trash/<时间戳>/<原相对路径>`。

```bash
# 列出回收站
curl -H "x-token: $TOK" \
  "https://<host>/sw-api/api/projects/<p>/activities/<a>/trash"

# 恢复一个文件
curl -X POST -H "x-token: $TOK" -H "Content-Type: application/json" \
  -d '{"trash":".trash/20261121-120000/01-计划书.docx"}' \
  "https://<host>/sw-api/api/projects/<p>/activities/<a>/trash/restore"
```

列表返回：

```json
{"items":[{"trash":".trash/20261121-120000/01-计划书.docx",
           "original":"01-计划书.docx","deleted_at":"20261121-120000",
           "size":464913,"mtime":"2026-11-21T20:00:00+08:00"}]}
```

- `trash` 字段可直接回传给恢复接口，不用自己拼路径。
- 恢复时原位置已有同名文件 → **409**，不静默覆盖，需先改名或删除。
- 只能恢复 `.trash/` 下的文件；越界路径（`..`、绝对路径）返回 400。
- 恢复成功后时间戳目录若已空会自动清掉。
- 权限：列出需项目读权限；恢复需项目 write。

### 4.4 检索

```bash
curl -H "Authorization: Bearer sk-sw-xxx" \
  "https://<host>/sw-api/api/sw/search?q=决算金额&project=A社区保障资金项目&limit=10"
```

返回 `{"query":"…","results":[…]}`。`limit` 上限 50（默认 10）；`project` 省略时检索
当前账号有权限的全部项目；零项目 → 403 `FORBIDDEN`。结果项含 `source`
（`document` / `cognee`）、`path`、`snippet`、`score`。

### 4.5 公共知识库（`/api/kb/public/*`）

「共享参考资料」知识库的接口：读接口数据来自台账 `state/manifest.yaml` 中
`project=共享参考资料` 的条目，正文从 vault 的 md 读取；另有一个按 URL 入库的
写接口（见 §4.5.1）。

> 这组是 Web 管理端 `/api/*` 接口，也接受 API Key（不必用 Web 登录态）。

**权限**：需要认证；账号必须对项目「共享参考资料」有读权限，否则 403
（`{"error":{"code":"FORBIDDEN",...}}`，同 §3）。admin 恒有权限。

| 端点 | 参数 | 说明 |
|---|---|---|
| `GET /api/kb/public/stats` | 无 | 总数、按类别计数、最近 5 条 |
| `GET /api/kb/public/docs` | `category`、`q`、`limit`(1–100，默认 20)、`offset`(≥0) | 分页列表；`category` 精确匹配；`q` 只匹配**标题**子串（不区分大小写） |
| `GET /api/kb/public/doc/{token}` | 路径参数 `token` | 单篇全文；token 不存在或不属于共享库 → 404 |
| `GET /api/kb/public/search` | `q`、`limit`(1–50，默认 10) | Cognee 语义检索；上游 20 秒超时返回 `{"items":[]}` |

`stats` 实际返回：

```json
{"total":4,
 "categories":[{"category":"时事资讯","count":3},{"category":"其他","count":1}],
 "recent":[{"token":"local-8490e6926a998bad",
            "name":"某市民政局关于开展2025年某市社会组织能力提升培训（第一期）的通知-20251013.md",
            "category":"时事资讯","archived_at":"2026-12-03T08:29:37+08:00"}],
 "last_archived_at":"2026-12-03T08:29:37+08:00"}
```

`docs` 的 `items[]` 字段：`token` / `name` / `category` / `archived_at`（可能为
`null`）/ `status` / `summary`（正文首段，最多 120 字）/ `url`（原文链接）。

```bash
curl -H "x-token: $TOK" \
  "https://<host>/sw-api/api/kb/public/docs?category=时事资讯&limit=2&offset=0"
```

```json
{"total":3,
 "items":[{"token":"local-8490e6926a998bad","name":"某市民政局…-20251013.md",
           "category":"时事资讯","archived_at":"2026-12-03T08:29:37+08:00",
           "status":"done","summary":"培训共3期9天，第一期10月21日至23日，每家任选一天参训",
           "url":"https://mp.weixin.qq.com/s/yg0R326rKdZmtYJ34pRf3w"}]}
```

`doc/{token}` 返回全文；`body` 是完整 md，`md` / `original` 是服务端相对路径：

```json
{"token":"local-8490e6926a998bad","name":"某市民政局…-20251013.md",
 "category":"时事资讯","archived_at":"2026-12-03T08:29:37+08:00","status":"done",
 "md":"vault-shared/md/时事资讯/…/….md",
 "original":"sources/projects/共享/时事资讯/….md",
 "url":"https://mp.weixin.qq.com/s/yg0R326rKdZmtYJ34pRf3w",
 "summary":"培训共3期9天，…","body":"> 原件：…\n\n> 原文：[…](https://…)\n…"}
```

`search` 的 `items[]` 来自 Cognee `CHUNKS` 检索，`source` 是 chunk 所在文档名，
`text` 是命中片段，`score` 可能缺省：

```json
{"items":[{"dataset":"共享参考资料",
           "source":"【学员招募】2026年某市家事社工实务实训项目学员招募开始啦！-20261202",
           "score":0.386,"text":"阶段 课程名称 内容要点 学时 …"}]}
```

#### 4.5.1 按 URL 入库（`POST /api/kb/public/ingest`）

外部工具只给一个公众号文章链接，服务端同步完成抓正文 + 图片 OCR + 摘要 →
落 `inbox/` 与 `meta.json` → `scan-inbox.py` 归档 → Cognee 建图。**不需要
微信登录态**，也不要求调用方在 Windows 上装 OCR / 抓取环境。

**权限**：认证方式同其它 `/api/kb/public/*`；账号需是 editor/admin，且对
「共享参考资料」有 write 权限。

**请求体**（`category` 省略时默认 `时事资讯`，只接受 `时事资讯|政策文件|其他`）：

```json
{"url": "https://mp.weixin.qq.com/s/xxxxxxxx", "category": "时事资讯"}
```

**成功 200**：

```json
{"ok": true, "token": "local-0123456789abcdef", "title": "文章标题",
 "url": "https://mp.weixin.qq.com/s/xxxxxxxx", "category": "时事资讯",
 "ocr_chars": 0, "words": 1280, "cognee": "ok"}
```

`cognee` 为 `ok` 表示已 `add` + `cognify` 到数据集「共享参考资料」；`skip`
表示文件不存在或建图失败（归档本身已成功，不回滚）。

**错误**：

| 状态码 | `error.code` | 场景 |
|---|---|---|
| 400 | `INVALID_URL` / `INVALID_CATEGORY` | 非 http(s)、域名不是 `mp.weixin.qq.com`、category 不在白名单 |
| 409 | `DUPLICATE` | manifest 已有同 URL，或 inbox 已有同源文件（`该链接已入库`） |
| 409 | `BUSY` | 已有一个 ingest 正在执行 |
| 502 | `FETCH_FAILED` | 抓取/OCR/摘要失败，`message` 保留原始异常 |
| 503 | `ARCHIVE_FAILED` | `scan-inbox.py` 返回非 0 或超时（整体 180 秒） |

```bash
curl -X POST -H "Authorization: Bearer sk-sw-xxx" \
  -H "Content-Type: application/json" \
  -d '{"url":"https://mp.weixin.qq.com/s/xxxxxxxx","category":"时事资讯"}' \
  "https://<host>/sw-api/api/kb/public/ingest"
```

#### 4.5.2 文本资料入库（`POST /api/kb/public/text-ingest`）

外部工具（如 Windows 上的 workbuddy）从本机微信拿到公众号正文后，可直接把
「标题 + 正文 + 原文链接」推给服务端入库，服务端不再抓取。成功后会写
`inbox/`、触发 `scan-inbox.py` 归档，并尝试 `cognee.py add` + `cognify` 到
数据集「共享参考资料」。

**权限**：同其它 `/api/kb/public/*`；账号需是 editor/admin，且对
「共享参考资料」有 write 权限。

**请求体**：

```json
{"title": "文章标题", "content": "正文（纯文本或 markdown，10~60000 字）",
 "source_url": "https://mp.weixin.qq.com/s/xxxxxxxx",
 "account": "某市社工", "publish_date": "2026-12-03",
 "category": "时事资讯"}
```

`source_url` / `account` / `publish_date` 可选；给了 `source_url` 就必须是
`mp.weixin.qq.com` 链接。`category` 可选，取值 `时事资讯|政策文件|其他`，
默认 `时事资讯`。文件按「标题-YYYYMMDD.md」写入 `inbox/`（有
`publish_date` 用其日期，否则用当天）。

**成功 200**：

```json
{"ok": true, "token": "local-0123456789abcdef", "title": "文章标题",
 "category": "时事资讯",
 "file": "vault-shared/md/时事资讯/文章标题-20261203/文章标题-20261203.md",
 "cognee": "ok"}
```

`cognee` 为 `ok` / `skip`；`skip` 表示建图失败或文件不存在，归档本身已成功。

**错误**：

| 状态码 | `error.code` | 场景 |
|---|---|---|
| 400 | `INVALID` | title 为空、content 少于 10 字或多于 60000、source_url 非 mp.weixin、category 非法、publish_date 格式错 |
| 409 | `DUPLICATE` | `source_url` 已入库；无 url 时同名标题已入库 |
| 503 | `ARCHIVE_FAILED` | `scan-inbox.py` 返回非 0 或超时（180 秒） |

```bash
curl -X POST -H "Authorization: Bearer sk-sw-xxx" \
  -H "Content-Type: application/json" \
  -d '{"title":"文章标题","content":"正文……","source_url":"https://mp.weixin.qq.com/s/xxxxxxxx","category":"时事资讯"}' \
  "https://<host>/sw-api/api/kb/public/text-ingest"
```

### 4.6 微信公众号抓取（`/api/wx/*`）

不再登录公众号后台、不再同步账号列表、没有 12 小时窗口。公众号文章链接由外部（Windows 上的
workbuddy 或任意 Agent）通过 `POST /api/kb/public/ingest` 直接提交，或先放进本机的 URL 队列，
再由本机按 URL 抓取入库。配置在 `config/wechat-news.yaml`，运行日志在
`state/wx-news.log`，队列存储在 `state/ingest_queue.json`。

**权限**：以下「读」接口需认证（Web 登录态 `x-token` 或 API Key），**且对
「共享参考资料」有读权限**（否则 403）；「写」接口需 editor/admin（可用 API Key），
且对「共享参考资料」有 write 权限。`PUT /api/wx/settings` 是 `require_admin`，
**只允许 Web 会话**（API Key 会 403）。
注意 `require_admin` 里的管理接口白名单：如果给队列端点改用 `require_admin`，
API Key 会直接 403「API Key 不能访问管理接口」，所以队列写端点用的是
`require_write` + `check_project(..., write=True)`。

| 端点 | 方法/权限 | 说明 |
|---|---|---|
| `/api/wx/status` | GET / 读 | 运行状态、定时器、队列计数 |
| `/api/wx/settings` | GET / 读 | 运行参数 |
| `/api/wx/settings` | PUT / admin | 改运行参数（见下） |
| `/api/wx/run` | POST / 写 | 立即启动一次定时抓取任务（写权限，API Key 亦可，需共享参考资料写权限） |
| `/api/wx/runs` | GET / 读 | 运行记录，`limit`(1–100，默认 20) |
| `/api/wx/queue` | GET / 读 | 最近的 URL 队列（最多 100 条，倒序） |
| `/api/wx/queue` | POST / 写 | 添加 URL（单次 ≤50 条） |
| `/api/wx/queue` | DELETE / 写 | 删除指定 URL；不传 `urls` 则清空 done/failed |
| `/api/wx/queue/run` | POST / 写 | 起一个后台任务抓取全部 pending 项，立即返回 `started_at` |

`status` 实际返回：

```json
{"exporter_up":false,"running":false,
 "last_run_at":"2026-12-04T09:10:51+08:00","last_run_ok":true,
 "timer_enabled":true,"timer_next":"2026-12-04T21:10:00+08:00",
 "timer_times":["09:10","21:10"],"queue_urls":3,"queue_pending":2}
```

`last_run_*` 取自 `state/wx-news.manual.log`（手动触发）/ `state/wx-news.log`（定时器）
最后一段，`EXIT=0` 记为成功。两者分开写，避免定时器与手动运行交错。
`exporter_up` 仅为兼容旧前端保留，恒为 `false`。

`settings` 是**分区对象**，顶层放 `categories` / `push_feishu` / `cognee_now` / `schedule`。
旧字段 `window`（12h 窗口）与 `summary_model` 已废弃：现在推上来一条处理一条，
窗口不再生效；点要交给 IMA / Cognee 按需生成，md 里只留一行 `#tags`。收到这两个字段会被忽略：

```json
{"categories":["政策文件","时事资讯"],"push_feishu":false,
 "cognee_now":true,"schedule":{"enabled":true,"times":["09:10","21:10"]}}
```

PUT 用同样的结构，**整对象替换**该分区里传了的字段；`schedule.times` 最多 4
个、格式 `HH:MM`，会同步到 systemd user timer（`wx-news.timer`）。
```bash
curl -X PUT -H "x-token: $TOK" -H "Content-Type: application/json" \
  -d '{"schedule":{"enabled":true,"times":["09:10","21:10"]}}' \
  https://<host>/sw-api/api/wx/settings
```

`run` 启动后立即返回；同一时刻只允许一个任务，已在跑 → **409**
（`{"detail":"已有任务在跑（pid …）"}`）：

```json
{"ok":true,"started_at":"2026-12-04T21:10:51+08:00"}
```

`runs.items[]` 的 `status`：`running`（无 EXIT 行）/ `ok`（EXIT=0）/
`partial`（EXIT=4，队列里有失败条目）/ `failed`（EXIT=3，有入库失败）/
`error`（EXIT=2，拉取失败）。

#### 4.6.1 URL 队列

队列项：

```json
{"url":"https://mp.weixin.qq.com/s/xxxxxxxx","category":"时事资讯",
 "added_at":"2026-12-04T10:00:00+08:00","added_by":"admin",
 "status":"pending","message":""}
```

`status` 为 `pending` / `done` / `failed`。最多保存 500 条；同一 URL 不论状态
只保留一条。非同域（`mp.weixin.qq.com`）或非 http(s) 链接会在添加时跳过。

添加（也支持 `{"url":"…"}` 单条）：

```bash
curl -X POST -H "x-token: $TOK" -H "Content-Type: application/json" \
  -d '{"urls":["https://mp.weixin.qq.com/s/aaaaaaaa"]}' \
  https://<host>/sw-api/api/wx/queue
# {"ok":true,"added":1,"skipped":[]}
```

删除指定 URL；不传 `urls` 时清空 `done`/`failed`，保留 `pending`：

```bash
curl -X DELETE -H "x-token: $TOK" -H "Content-Type: application/json" \
  -d '{"urls":["https://mp.weixin.qq.com/s/aaaaaaaa"]}' \
  https://<host>/sw-api/api/wx/queue
```

抓取 pending 项。单条失败不中断，失败原因写进该条的 `message`。
`queue/run` 与 `/api/wx/run` 等价：起一个后台进程后立即返回 `started_at`，
不会在请求里同步抓：

```bash
curl -X POST -H "x-token: $TOK" \
  https://<host>/sw-api/api/wx/queue/run
# {"ok":true,"started_at":"2026-12-04T21:10:51+08:00"}
```

定时任务（`scripts/wx_news_job.py`）**只做一件事**：消费队列 pending 项。
每轮条数由 `config/wechat-news.yaml` 的 `queue.max_per_run`（默认 20）控制。
不再登录公众号后台、不再拉账号列表、没有 12 小时窗口——推一条处理一条。
md 里只有一个规则词表生成的 `#tags` 行（`scripts/wx_news.py:TAG_WORDS`），不调任何 LLM；
要点交给 IMA / Cognee 按需生成。

#### 4.6.2 IMA 单向备份（不在 API 里，跑在服务器上）

`scripts/ima_sync.py` 把工作台必要文档推到 IMA「社工」知识库，由 `ima-sync.timer`
每天 21:40 触发；**只推不删、不覆盖**，对账键为「路径 + 文件名 + 字节数」。
推哪些见 `docs/服务器部署.md` §5.5。

## 5. 写操作：一步生成

### 5.1 `POST /api/sw/run`

两种模式，二选一。

**模式 A：填模板（确定性，不调 LLM）**

```bash
curl -X POST -H "Authorization: Bearer sk-sw-xxx" -H "Content-Type: application/json" \
  -d '{"project":"A社区保障资金项目","activity":"11-共治行动-第一期",
       "template":"活动目录","data":{},"dry_run":false}' \
  https://<host>/sw-api/api/sw/run
```

**模式 B：LLM 生成文字再填**

```bash
curl -X POST -H "Authorization: Bearer sk-sw-xxx" -H "Content-Type: application/json" \
  -d '{"project":"A社区保障资金项目","activity":"11-共治行动-第一期",
       "task":"brief","style":"务实"}' \
  https://<host>/sw-api/api/sw/run
```

**参数**：

| 参数 | 说明 |
|---|---|
| `project` | 项目名（必填） |
| `activity` | 活动目录名（必填） |
| `template` | 模板名，如 `活动目录`、`计划书`、`简报`（配合 `suite` 支持逻辑名自动映射，如 `suite=机构B` 时 `活动通知`→`02活动通知`、`简报`→`08新闻稿模板`） |
| `suite` | 模板套名（默认 `机构A`，可选 `机构B`、`机构C自主实施`） |
| `task` | LLM 任务：`brief`（简报）/`plan`（计划书）/`summary`（总结报告）/`supervision`（监督记录）/`notice`（活动通知正文）。支持与 `suite` 组合按套解析模板，各 task 的输出字段见 5.3 |
| `style` | 文风：`务实`（默认）/`平实`/`党建`/`轻松活泼`（详见 5.3.1） |
| `data` | 覆盖字段，key 就是占位符名，不带 `{{}}`（显式传 `活动编号` 不会被覆盖；模板不存在的 key 会记入 `warnings`） |
| `output` | 输出文件名；默认按「序号-模板名」命名（如 `01-计划书.docx`），无序号登记时退回 `<模板名>.docx` |
| `dry_run` | `true` 不落盘，只返回预览 |
| `force` | `true` 允许覆盖已存在且可能被人工改过的文件（见下） |

**返回**：

```json
{"ok":true,"path":"活动/11-共治行动-第一期/活动目录.docx",
 "filled":6,"missing":["归档人"],
 "preview":"共治行动（第一期）管理\n归档目录\n项目编号CDXXA2026008-C-1110002\n...",
 "self_check":{"ok":true,"score":100,"words":704,"rewrites":0}}
```

- `missing`：模板里没被填上的占位符（**不报错，只提示**）
- `warnings`：仅在 `data` 传入了模板不存在的占位符 key 时返回，便于调用方核对字段名
- `self_check`：仅 `task` 模式有，**文风**自检（用词、字数）
- `delivery`：仅 `task` 模式有，**交付完整性**。以 task 的字段清单为白名单：

```json
"delivery": {
  "complete": true,
  "expected": ["简报导语", "诉求描述", "达到目标"],
  "unfilled": [],
  "other_missing": ["图注_1", "图注_2"]
}
```

| 字段 | 含义 |
|---|---|
| `complete` | 本次 task 该填的是否都填上了 |
| `unfilled` | 该填但没填的（非空即 `complete=false`） |
| `other_missing` | 别的环节负责的占位符（如图注归 caption），**不算失败** |

`self_check.ok` 只查文风，查不出「生成了但没填进模板」。**判交付看 `delivery.complete`。**

### 5.2 覆盖保护（重要）

`render` 直接覆盖目标文件，**没有覆盖就没有了**。为防止 Agent 静默盖掉人工修改过的材料，约定：

| 目标文件 | 活动 `activity.yaml` 的 `status` | 行为 |
|---|---|---|
| 不存在 | 任意 | 直接写 |
| 已存在 | `generated` 或未标注 | 直接写（纯生成件） |
| 已存在 | `reviewed` / `signed` / `edited` / `imported` | **409 `NEED_FORCE`** |

```json
{"error":{"code":"NEED_FORCE",
  "message":"目标文件已存在且活动状态为 reviewed，覆盖会丢失人工修改内容；确认覆盖请传 force=true",
  "hint":"确认无人工修改后重发请求并带上 force=true"}}
```

**调用方处理**：确认要覆盖时重发请求并带 `"force": true`。`dry_run=true` 不受此限制（它写临时目录）。

### 5.3 各 task 的输出字段

**字段名 = 模板占位符名**，所以 `task` 模式必须配 `template`（或用默认映射）：

| task | 默认模板 | 输出字段 |
|---|---|---|
| `brief` | 简报.docx | `简报导语` `诉求描述` `达到目标` |
| `plan` | 计划书.docx | `活动背景内容` `活动目的内容` `活动目标内容` `目标人群` `宣传方式` `筛选方式` `环节`（数组）`预计困难`（数组）`物资`（数组） |
| `summary` | 总结报告.docx | 19 个：`策划目标` `策划问题` `策划行动` `准备目标` `准备问题` `准备行动` `执行目标` `执行内容` `执行表现` `执行挑战` `执行行动` `宣传目标` `宣传成效` `总结目标` `总结挑战` `总结行动` `工作员表现` `工作员反思` `跟进工作` |
| `supervision` | 监督记录.docx | `活动内容` |
| `notice` | 活动通知.docx | `活动简介` |

**数组字段**（`环节` / `预计困难` / `物资`）由代码展开成带序号的 key：

```json
{"环节": [{"内容": "...", "物资": "...", "人员": "..."}],
 "预计困难": [{"困难": "...", "方案": "..."}],
 "物资": [{"类别": "广告宣传费", "名称": "横幅", "规格": "5米", "单价": 12}]}
```

展开后对应 `{{环节内容_1}}`…`{{环节内容_5}}`、`{{预计困难_1}}`…、`{{物资名称_1}}`…。
**超出模板行数会截断**并在 `missing` 里体现。

#### 5.3.1 文风一览（`style`）

| 文风 | 适用 | 说明 |
|---|---|---|
| `务实`（默认） | 全部 task | 开门见山讲问题和做法，带具体数字与场景，不喊口号 |
| `平实` | 全部 task | 日期开头、白话叙述，像向邻居汇报 |
| `党建` | 全部 task | 政治站位在前、句式工整；导语「为…」起句、成效段带「下一步」展望（`overwrite_skeleton`） |
| `轻松活泼`（2026-12-22 新增） | 简报为主，其他 task 也可用 | 从现场具体物象切入、以意象收尾，适合直接发公众号推文；**该文风会覆盖 `brief` 的三段骨架**（换成「先给画面 → 过程顺叙 → 意象收束」），并把简报到 700 字 |

文风定义在 `config/llm_style.yaml`（`SOCIAL_WORK_LLM_STYLE` 可指到别处）：

| 键 | 作用 |
|---|---|
| `desc` | 拼进 prompt 的一行定位 |
| `examples` | 真实样例（few-shot），路径相对 `engine/llm_styles/` |
| `extra` | 写作要求正文，拼在样例之前 |
| `check` | 生成后规则自检（`forbidden` / `required_all` / `required_any` / `min_words` / `max_words`） |
| `overwrite_skeleton` | 文风要求优先于段落骨架（末位再强调一次） |
| `schema` | **按 task 覆盖**骨架字段说明，如 `schema.brief.简报导语`；未列的字段与 task 不受影响 |
| `rules` | **按 task 追加**硬性规则，排在任务规则之后（越靠后权重越高） |

新增文风只需加一段 yaml + 一个样例文件，`GET /api/sw/capabilities` 的 `llm.styles` 与 Web 端下拉会自动跟上；传未配置的名字返回 400 `未知文风：X；可用：…`。

### 5.4 数据来源

`data` 不传时，engine 自动从项目 yaml + `activity.yaml` 组装：

| 字段 | 来源 |
|---|---|
| 项目名称、项目社工、项目负责人、账号、开户行 | 项目 yaml |
| 项目编号、活动名称 | `activity.yaml` |
| 归档人 | 当前用户的 `real_name` |
| 年月日、填表日期 | 当天 |

### 5.5 材料生成与维护（活动级）

以下端点都在 `/api/projects/{p}/activities/{a}/` 下，`{p}`/`{a}` 为 URL 编码的项目名与活动目录名。
除标注「读」外均需项目 write 权限（只读 API Key 一律 403 `READONLY`）。

| 端点 | 权限 | 说明 / 请求体 |
|---|---|---|
| `GET .../check` | 读 | 15 项核对结果（已合并人工签字）；支持 `?ai_decide=true` 开启决策模型二次判定（带 3 层失效兜底，返回 `decision_meta`） |
| `PATCH .../check` | write | 标记不适用：`{"not_applicable":[15,3]}`（序号 1–15） |
| `POST .../review` | write | 标记核对/签字：`{"item":1,"note":"","signed":false,"scan":"","clear":false}` |
| `PATCH .../code` | write | 补写编号：`{"code":"CDXXA…"}` / `{"code":"CDXXB…"}` 或 `{"auto":true}`（按项目 `code_rules.prefix` 或承接机构自动分配前缀） |
| `POST .../fill` | write | 模板填充：`{"template":"计划书","suite"?,"data":{...},"dry_run"?:false}` → 写盘，返回 `{path,filled,missing,warnings?}`；`dry_run:true` 不落盘并附 `preview` |
| `POST .../llm` | write | LLM 生成，**只返回不落盘**：`{"task":"summary","style":"务实"}`。实测 2–4 分钟 |
| `GET .../llm-progress` | 读 | 生成进度：`{running, stage, percent}`。前端轮询它显示阶段 |
| `GET .../llm-cache?task=` | 读 | 读上次生成结果（留档在 `_llm/<task>.json`）。不传 task 列出全部留档 |
| `POST .../llm-fill` | write | LLM 生成后合并进模板并落盘：`{"task","template","suite"?,"style"?,"dry_run"?:false}`；`dry_run:true` 不落盘并附 `preview` |
| `POST .../captions` | write | 生成图注：`{"sub","style","picked"}`；`picked` 为空时按文件名挑图 |
| `POST .../captions/fill` | write | 把图注填进模板 `{{图注_N}}`：`{"captions":[{file,caption}],"template","picked"?,"merge"?:true}`。默认 `merge=true` 时自动加载 `_llm/<stem>.merged.json` 缓存，保留已有正文并完整填充图注与插图（简报/监督记录自动插图） |
| `POST .../images/fill` | write | 插图落盘：`{"template","picked"?,"materials"?,"captions"?,"data"?,"output"?}` → `{path,filled,missing,images}`。只有 docx 有图位的模板可用，xlsx → 400 |
| `POST .../readme` | write | 重生成单个活动的索引 md；内容没变返回 `written=false` |
| `GET .../files?sub=` | 读 | 列目录一级条目（`name/size/mtime/is_dir`） |
| `POST .../mkdir` | write | 幂等创建活动子目录（支持多级 `/` 分隔）：`{"sub":"13-其他佐证"}` → `{ok,path,created}`；非法路径/隐藏目录/同名文件冲突返回 `400` |
| `POST .../upload` | write | multipart：`file`、`sub`（目标子目录）、`create_sub`（可选 bool，默认 `false`；传 `true` 时若 `sub` 不存在则自动创建）；返回 `{path,size,sha256}`，重名 409 |
| `GET .../download?path=` | 读 | 下载活动内文件；`path` 相对活动目录，越界 → 400 |
| `GET .../preview?path=` | 读 | 预览；Office 转 PDF，压缩包 415 |
| `DELETE .../files` | write | 软删到 `.trash/`：`{"path":"..."}`（Web 端点不需要 `confirm`） |
| `GET .../tidy` | 读 | 出整理方案 |
| `POST .../tidy` | write | 执行整理：`{"actions":[...]}`；不传则先现算方案 |
| `POST .../invoice/scan` | write | 三表校验（决算 / 报销 / 发票） |
| `POST .../invoice/report` | write | 生成发票明细表：`{"output":"..."}`，返回 `{path,count,total}` |
| `GET .../photos?sub=` | 读 | 列照片：文件名/大小/mtime/缩略图/是否默认选中 |
| `POST .../satisfaction/list` | write | 仅扫描 `04-满意度调查表资料/` 下的图片（`.jpg`/`.jpeg`/`.png`/`.bmp`/`.webp`，不认 PDF、不看 `11-活动照片资料/` 或 `scene`；问卷请用 `POST .../upload` 传 `sub=04-满意度调查表资料`）；生成/更新 `scores.json`（保留已录分数），目录无图片时返回 `400` |
| `GET .../satisfaction` | 读 | 读 `scores.json` |
| `PUT .../satisfaction` | write | 写回分数：`{"scores":[{"file","score","satisfied","opinion"?,"dims"?,"gains"?}]}`（保留可选主观意见、逐题维度分与收获勾选） |
| `POST .../satisfaction/fill` | write | 把分数统计填进汇总表模板；返回 `明细`（按分前 4 份）、`意见条数`/`意见摘要` 与 `missing`（应为空列表） |
| `GET .../trash` | 读 | 列回收站：`{trash,original,deleted_at,size,mtime}` |
| `POST .../trash/restore` | write | 恢复：`{"trash":".trash/20261121-120000/01-计划书.docx"}`；同名 409 |

> **满意度测评汇总表（2026-12-24 改版）**：纯黑白 A4 单页表格版，无饼图/彩图/机构 LOGO，确保黑白打印复印清晰锐利。
> 版式：标题区 → 一、基本信息 → **二、主观意见与建议摘要（统计表前置摘要）** → 三、核心测评指标 → 四、分数段与评定等第分布统计（全数值表，含份数/占比/累计占比） → 五、评价维度与活动收获统计 → 六、问卷分数明细（按得分降序最多 8 份，含主观意见摘录） → 七、测评结论与归档签字栏（底部保留隐藏取数表供 `06 总结报告` 解析）。
> 占位符全自动（`charts=0`、`missing=[]`）；支持从 `scores.json` 自动汇总 `opinion`/`comment`/`suggestion`/`feedback`/`意见`/`建议` 字段。模板源文件：`scripts/build_sat_summary_template.py`。

`POST .../fill` 的补充约定：

- **缺字段清空**（2026-11-23）：成品里绝不留 `{{占位符}}`；缺了什么只在 `missing` 里报告
- **默认命名带序号**（2026-11-23）：不给 `output` 时按「序号-模板名」命名，如 `01-计划书.docx`
- **统一 `dry_run` 语义与字段告警（2026-12-14）**：`fill`、`llm-fill`、`/api/sw/run` 三入口传 `dry_run: true` 均渲染到临时目录后删除、**不写盘也不改状态**，返回 `preview`/`filled`/`missing`；若 `data` 中传入了模板不存在的 key，返回 `warnings` 列表；显式传入 `data.活动编号` 时不会被 `build_data` 覆盖。
- **多模板套兼容与表格空行裁剪（2026-12-14）**：`suite=机构B` 与 `suite=机构C自主实施` 均支持按逻辑名（`计划书`/`签到表`/`简报`/`总结报告`/`决算表`/`监督记录`等）自动映射到对应模板文件（如 `01计划书`/`08新闻稿模板` 与 `01活动计划书`/`05活动简报`）；计划书同时展开 `环节*_N` 与 `安排*_N`（`01计划书` 支持 10 行安排、11 行物资），渲染时自动裁剪填充后全空的表格数据行（保留表头、合计行与含图/合并单元格行）。
- **OOXML 完整性自愈与页眉制表符保护（2026-12-17）**：`fill.render_docx` 写盘后自动调用 `sanitize_docx_ooxml`，将任意 `ns0`/`ns1`/`ns2` 前缀还原为标准 OOXML 前缀、补齐 `mc:Ignorable` 引用的命名空间声明并按 ECMA-376 `xsd:sequence` 规范修正 `<w:pPr>`/`<w:rPr>`/`<w:tcBorders>` 子元素顺序，防止 Word 报“文件已损坏”；段落重写时保留独立 `<w:tab/>` run（避免吞并页眉右对齐制表符与文本字体格式）。

**插图（2026-12-10）**：`fill` / `llm-fill` / `captions/fill` / `images/fill` 都接受 `images={占位符: 图片路径}`，
规则只有一条——**段落整段就是一个占位符**时才插图，正文句子里夹的占位符仍走文字替换。

| 项 | 取值 |
|---|---|
| 活动图位 | 简报 `图注_1..8`，监督记录 `活动图片_1..4` |
| 物资图位 | 简报 `物资图注_1..3`（文件名带 物资/水果/手套/劳保 的图自动挑） |
| 显示尺寸 | 正文最宽 12cm、最高 9cm；表格单元格最宽 6.5cm、最高 8cm（等比缩放） |
| 尺寸配置 | 模板旁放 `<模板名>.layout.json` 可覆盖上表（`body_w_cm`/`body_h_cm`/`cell_w_cm`/`cell_h_cm`），改尺寸不用改代码 |
| 图示 | 简报图片区是 2 列网格表（活动 4 行 × 2 列、物资 2 行 × 2 列），`简报.layout.json` 的 `cell_h_cm` 5.6 ≈ 一页 6 张，7.2 ≈ 一页 4 张 |
| 图片来源 | `picked` / `materials` 传文件名或相对路径，解析不到直接跳过，不让整篇失败 |
| 自动带图 | `captions/fill`、`llm-fill`、`/api/sw/run`（`with_images:true`）遇到 简报 / 监督记录 / 总结报告（含机构B `08新闻稿模板` / `10监督记录表` / `09总结报告`）自动插图；其它模板没有图位，不传 |

**活动日期兜底（2026-12-10，2026-12-14 扩展多机构前缀，2026-12-17 统一表头纯日期）**：`activity.yaml` 没写活动时间时，`活动时间_cn` 由活动编号反推——
`CDXXA2026006-C-1209001` / `CDXXB2026008-C-1209001` → `2026年12月9日`（格式不对或月日非法则不猜，留空）。
渲染模板时（非给 LLM 写正文的 `for_llm=True` facts），所有模板表头/基本信息栏的 `{{活动时间}}` / `{{活动时间_cn}}`，以及满意度/简报/活动决算表类表单（`服务对象满意度调查表` / `满意度测评汇总表` / `满意度调查表` / `活动满意度调查表` / `简报` / `活动简报` / `新闻稿模板` / `活动决算表`）的 `{{年月日}}` 均统一只留纯活动日期（自动剥离 `9:30-11:30` 等具体钟点，优先级：`activity.yaml` → 计划书回读 → 活动编号日期）；给 LLM 写正文的 `facts` 与正文流程环节时间仍保留完整具体时间。

**不可生成的模板**（`api/shared/paths.py` 的 `NO_GENERATE`）：

| 模板 | 原因 |
|---|---|
| 决算表 | 需按实际票据人工填写，系统只做校验不生成 |
| 报销单 | 同上 |

`GET /api/templates` 每项返回 `fillable` + `reason`；`POST .../fill`、
`POST .../llm-fill`、`POST /api/sw/run` **三个入口都会 400 `TEMPLATE_NOT_GENERATABLE` 拒绝**——
只在界面隐藏不够，API 仍能造出空壳让人拿去归档。

**模板 → 默认文件名**（`api/shared/paths.py` 的 `TEMPLATE_SERIAL`）：

| 模板 | 默认名 | 模板 | 默认名 |
|---|---|---|---|
| 计划书 | `01-计划书.docx` | 决算表 | `08-决算表.docx` |
| 活动通知 | `02-活动通知.docx` | 监督记录 | `09-监督记录.docx` |
| 签到表 | `03-签到表.docx` | 报销单 | `21-报销单.xlsx` |
| 服务对象满意度调查表 | `04-...docx` | 发票明细表 | `22-...xlsx` |
| 满意度测评汇总表 | `05-...docx` | 劳务领取表 | `23-...docx` |
| 总结报告 | `06-总结报告.docx` | 志愿者补贴领取表 | `24-...docx` |
| 简报 | `07-简报.docx` | 物资领取表 | `25-...docx` |
| 支出证明单 | `26-...xlsx` | 对公付款申请单 | `27-...docx` |

模板存放路径是 **`<库根>/<模板套>/<模板名>.docx`**，默认套名 `机构A`（`api/shared/domain.py` 的 `DEFAULT_TEMPLATE_SUITE`）；
放在 `library/` 根下会被 `template_suite_dir()` 绕过，报「模板不存在」（2026-12-10 修过测试夹具）。

活动目录 / 项目管理目录 是归档索引，不带序号。传了 `output` 就完全按它来。

**活动通知**（2026-11-23 新增）：11 个占位符自动填，`missing` 为空。
**签到表**（2026-11-23 新增）：5 个占位符（活动名称两处 / 活动编号 / 活动时间 / 项目社工 / 页眉项目名称）。

#### 5.5.1 LLM 端点的两个形态

- `.../llm` 用来**预览**：生成结果直接返回，用户看过再决定落不落盘。
- `.../llm-fill` 直接写盘。两者都用同一个 `engine.llm.write()`。

真实调一次 **100~240 秒**（2026-11-23 实测：生成 ~100s + 文风自检不达标再重写 ~60s），
**调用方超时至少设 300 秒**。

生成期间轮询 `GET .../llm-progress` 拿阶段：

```json
{"running": true, "stage": "rewriting", "percent": 70, "task": "plan"}
```

stage 依次为 `generating`（首次生成，约占 2/3 时间）→ `checking`（自检）→
`rewriting`（不达标重写）→ 完成后 `{"running": false}`。
没有正在跑的任务也是 `{"running": false}`。

#### 5.5.2 活动通知模板

`templates/library/活动通知.docx`，11 个占位符：

| 占位符 | 数据来源 |
|---|---|
| `{{项目名称}}` | 项目 yaml `project.name` |
| `{{活动名称}}` | activity.yaml 活动名称 / 目录名 |
| `{{社区名称}}` | `parties.funder.name` 去掉省市区街道前缀 →「A社区居民委员会」 |
| `{{活动时间}}` / `{{活动时间_cn}}` | activity.yaml 活动时间；后者转成「2026年11月11日」 |
| `{{活动地点}}` / `{{服务对象}}` | activity.yaml 同名字段，没填就留空 |
| `{{活动简介}}` / `{{活动简介_suffix}}` | 可选；有内容时 suffix 自动补「，」 |
| `{{项目社工}}` / `{{联系电话}}` / `{{年月日}}` | 项目 yaml / activity.yaml / 当天 |

**社区名与电话是本次新增的数据字段**：`build_data` 之前只读 `parties.executer`，
现在补了 `funder`（社区全称）+ `staff.leader.phone`（项目 yaml 里的电话），
没有 phone 时回退到活动里的「联系电话」。

#### 5.5.3 签到表模板

`templates/library/签到表.docx`，正文 24 行 5 列（序号/姓名/联系电话/单位/备注）。

| 占位符 | 出现位置 | 来源 |
|---|---|---|
| `{{活动名称}}` | 标题 + 「活动名称：」两处 | activity.yaml 活动名称 |
| `{{活动时间}}` | 日期/时间栏 | activity.yaml 活动时间 |
| `{{项目社工}}` | 负责社工栏 | activity.yaml 执行社工 / 项目 yaml |
| `{{活动编号}}` | 档案编号行 | activity.yaml `code`（与「项目编号」同一个值，别名） |
| `{{项目名称}}` | 页眉（右对齐） | 项目 yaml `project.name` |

**注意**：页眉原来是 67 个空格做右对齐，项目名长时会顶破版心；
改成段落右对齐（`WD_ALIGN_PARAGRAPH.RIGHT`），`test_template_layout` 的
前导空格与宽度检查才通过。

#### 5.5.4 计划书物资（必备内容）

`plan` 任务的 schema 本来就要求输出「物资」列表（类别/名称/规格/单价），
但 `PLAN_ROW_SPECS` 里没有物资项，导致模板的 28 个物资占位符填不上。

2026-11-23 补上：

| 占位符 | 来源 |
|---|---|
| `{{物资类别_1..5}}` / `{{物资名称_N}}` / `{{物资规格_N}}` / `{{物资单价_N}}` | LLM 输出的物资列表 |
| `{{物资小计_N}}` | **代码算**：单价 × 规格开头的数量（不让模型算） |
| `{{环节阶段_N}}` / `{{环节时间_N}}` / `{{环节备注_N}}` | LLM 环节子字段（2026-11-23 补，原来 `lists.环节.item` 白名单只有内容/物资/人员，模型生成的阶段时间会被丢弃） |
| `{{合计金额}}` | 各行小计之和 |

实测：横幅 2条×60 + KT板 4个×80 + 矿泉水 3箱×45 → 小计 120/320/135，
合计 575。

**项目书指标预算自动参考（2026-12-17）**：`activity.build_data` 自动按活动序号区间或指标名称匹配 `project.yaml` 的 `indicators` 折算单期 `预算上限` 与 `项目书活动预算参考`，同时 `/api/sw/run` 补齐项目申报书 `context_block` 冷化注入；`plan` 任务 Prompt 引导物资预算合计围绕项目书对应活动单期预算上下浮动约 10% 以内，仅在项目书未标明（为 0 或空）时按市场价合理估算。

#### 5.5.5 字段回读（生成材料不再空壳）

`activity.yaml` 通常只有 `code` / `活动时间` / 执行社工 几个键，
地点、对象、人数、背景、目的都**不在里面**——但在已归档的计划书和总结报告里。

`build_data` 生成前会调 `backfill_from_materials()` 从原件回读：

| 来源 | 回读字段 |
|---|---|
| `01-计划书`（首份） | 活动地点、服务对象、预计人数、活动背景内容、活动目的内容 |
| `06-总结报告` | 实际人数 |

**优先级：`activity.yaml` > 原件回读**，人工填过的值不被覆盖。

标签匹配允许字符间有散空格（真实模板用 `人　　数：` `对　　象：` 全角对齐）。

实测 13-爱邻议事会：回读前四项全空，回读后
`某物业二楼党群办公室 / 社区议事代表… / 11 / 11`。

#### 5.5.6 活动编号：补写 / 自动分配

活动缺 `code` 时所有生成接口返回 400 `CODE_MISSING`。三个修编号的入口：

```http
PATCH /api/projects/{name}/activities/{dirname}/code
      {"code": "CDXXA2026008-C-1111004"}      # 显式指定
      {"auto": true}                          # 按项目规则自动生成
POST  /api/projects/{name}/activities/backfill-code
      {"dry_run": true}                       # 预演；false 才真写
```

`backfill-code` 扫本项目下所有缺 code 的活动，按编号规则批量补齐，
预演模式返回 `would_fill` 列表。

**流水号全机构共用（2026-12-09 起，2026-12-14 扩展至跨机构前缀共享）**：编号最后 3 位按「立项年 + 活动月日」
在全机构内连续，**不再按项目或机构前缀（`CDXXA` / `CDXXB`）各算各的**。以前两个项目同一天办活动各发
`…-1209001`，现在 006 项目拿了 001，007 项目（或机构B套 `CDXXB` 项目）当天下一场就是 002 起。
号池落在 DB 表 `activity_codes`（`api/code_pool.py`）：分配先占号再建目录，
并发下靠 `code` 主键冲突重试，不会撞号；磁盘上已有编号会幂等补登记进池。
`GET /api/projects/{name}/code` 返回的是「全机构下一个可用流水」（只算不占），
所以不同项目同一天会看到同一个流水号，这是预期行为。

**存量重复流水已重排（2026-12-09）**：C社区自主实施项目按老规则发出的
14 条 12-09 编号 `1209001`–`1209014` 与A社区保障资金的 `1209001` 撞了，
已统一后移一位改为 `1209002`–`1209015`（A社区保持 001，不动的理由是它的
编号已经对外发过）。改动落在三处：DB `activity_codes` 14 行、
各活动 `activity.yaml` 的 `code`、`_X-资料索引.md` 与
`_项目名-项目资料索引.md` 里的编号；序号目录名（`01-…`）与编号无关，未动。
12-09 当天全机构已用流水 001–015，下一场是 `016`。已下载的旧文档里若写着
`1209001`，那是重排前的快照，重新生成即可。

**`PATCH .../activities/{dirname}` 是重命名端点**（`new_name` 必填），
不能用来改编号——这是 2026-11-24 客户端踩的坑，已把 `CODE_MISSING`
的 hint 改指向 `/code`。

**新建活动自动带编号**：`POST .../activities/split` 建目录时会写最小
`activity.yaml`（含 code + `status: created`），不再产出无编号活动。
编号生成失败不阻断建目录，可事后用 `/code` 补。

**`act_year` 口径**：编号格式只存活动年**个位**（`act_year % 10`），
所以 `parsed.act_year` 是 `6` 不是 `2026`——这是格式约束不是截断。
API 另返回 `act_year_full`（完整年份）与 `act_year_note` 说明。
传 `2026` / `26` / `0`（取当前年）三种写法都接受。

#### 5.5.7 新建项目（必须上传项目书）

```http
POST /api/projects/from-docx      multipart/form-data + query
  file=<项目书.docx|pdf|md>      必填（multipart 字段）
  ?project_name=<目录名>          可选，覆盖解析出的项目名
  ?short=<项目简称>               可选，默认同 project_name
  ?dry_run=true                   可选，只解析不落盘（Web 预览用）
```

> `project_name` / `short` / `dry_run` 是 **query 参数**，不是 multipart 字段；
> `file` 才是 multipart 字段。

**权限**：editor / admin 即可，Web 会话（`x-token`）与 API Key（`x-api-key`
或 `Authorization: Bearer sk-sw-…`）都认，只读 Key 仍拦 403 `READONLY`。
（2026-12-09 起放开：以前是 admin 专属，机构里负责建项的项目负责人
不必再借管理员的令牌。）

**必须上传项目书**，缺失返回 400。流程：转 Markdown → 正则抽字段 →
校验简称 → 建目录骨架（`方案/协议/报告/活动/其他`）→ 写项目 yaml，
项目书原件存入 `方案/`。

**解析到的字段**：项目名称、类别、级别、立项单位（funder）、申报单位（executer）、
负责人+电话、项目周期、指标列表、预算、税与管费。

**解析不到关键字段**（项目名称/立项单位/申报单位）→ **400**，`detail.missing`
列出缺哪几个，可带 query 参数补后重试。其它字段解析不到一律留空并写进
`warnings`——**不编造数据**。

**简称 `short` 校验**：不能以 `.` 开头、不含路径分隔符、≤40 字符、
与现有项目重名 → **409**。它是目录名、Cognee 数据集名、API 路径参数，
必须唯一。

**建项目时顺手建活动目录**（2026-11-25 起）：按项目书的指标列表，
**每个指标建 1 个活动**（`01-主题课程培训-第一期`…），编号自动分配并写进
各活动的 `activity.yaml`。返回体带 `activities` 与 `activity_count`。

只建 1 期是刻意的：项目书的 `target`（「3期」「6次」「120人次」）是
**服务量指标不是目录数**，按它拆会凭空多建（实测B社区激励 11 个活动会被
拆成 13 个）。要补剩余期数，用 `POST .../activities/split`，
或在项目 yaml 的指标里显式写 `count` / `periods`。

建活动失败**不回滚已建的项目**，只在 `warnings` 里说明，可事后补建。

**创建者自动获得该项目 write**（2026-12-09 起；admin 另说，admin 恒有全部权限），
不再需要建完再让管理员勾一遍。其他同事要访问，去「用户管理」（`#/admin/users`）
→ 编辑用户 → 勾选该项目 write/readonly；返回体里的 `permissions.audit_url`
（`GET /api/projects/{name}/permissions-audit`，admin 端点）能列出还缺权限的账号。

新项目**会自动被 Cognee 索引扫到**（`index_cognee.scan()` 扫磁盘 `projects/`，
不看 `config/api.yaml` 的 projects 清单——那份是历史遗留，无代码读取）。

#### 5.5.8 新建活动目录（开放的建目录 API）

```http
POST /api/projects/{name}/activities
{"dirname": "12-安全隐患专项排查-某小区B1",
 "code": "CDXXA2026005-C-16010017",          // 可选，不给就自动分配
 "fields": {"活动时间": "2026-12-01 下午"}}   // 可选，写进 activity.yaml
```

**命名由服务端强校验**，不合规直接 400、不建目录：

| 规则 | 要求 | 违反 |
|---|---|---|
| 三段式 | `<两位序号>-<活动名>-<期次或小区>` | 400「格式不符」 |
| 序号 | 恰好两位数字（`12-` 可以，`1-` 不行） | 400 |
| 活动名 / 期次段 | 不能为空 | 400 |
| 路径安全 | 不含 `/` `\` `..` | 400 |
| 非法字符 | 不含 `:*?"<>\|` 与制表换行 | 400 |
| 长度 | ≤ 80 字符 | 400「过长」 |

**重复检测**（2026-11-25 收紧为硬性拒绝）：

| 情况 | 返回 |
|---|---|
| 目录名完全相同 | **409**「活动目录已存在：…」 |
| 去掉序号后同活动已存在（如已有 `12-x-B1`，再建 `13-x-B1`） | **409**「同活动已存在：…」 |
| 序号已被其它目录使用，但活动不同 | 200 + `warnings` 提示 |

同一活动在不同序号下仍是同一个活动，重复建会让归档与核对全部错乱，
所以换序号重建也拒绝；确需重建请先删除旧目录。

**软性告警**（返回 `warnings`，不拒绝）：序号已被其它目录使用。

返回 `{ok, dirname, code, warnings, activity_yaml}`。目录已存在返回 **409**。
`PATCH .../activities/{dirname}`（改名）同样受这套命名规则约束。

**期数与小区**：在项目 yaml 的指标里登记 `count` 与可选 `periods`
（每期 `{period, community, placeholder}`），`POST .../activities/split`
即可按小区名批量生成目录名，不再只产出「第N期」。

#### 5.5.9 `POST .../activities/split` 的匹配规则（方案 A）

**按「去掉序号后的活动名」配对，序号不参与比对。**

```http
POST /api/projects/{name}/activities/split
{"dry_run": true}      // 默认 true，只预演
```

返回：

| 字段 | 含义 |
|---|---|
| `would_create` | 计划里有、磁盘上没有的目录名 |
| `would_skip` | 计划里有、磁盘上已存在（活动名对上）的目录名 |
| `extra_on_disk` | 磁盘上有、指标里没登记的人工活动目录 |

**为什么忽略序号**：已有目录的序号是历史遗留，与按指标顺序算出的序号未必一致。
同一个活动可能叫 `12-安全隐患专项排查-某小区B1`（手建）或
`13-安全隐患专项排查-某小区B1`（按序算出）。比全名会把已有活动判成新的、
重复建目录——实测曾一次建议新建 10 个，其中 7 个已存在。

**用精确匹配不用模糊包含**：`爱邻议事会-第一期` 与 `爱邻议事会-第十期`
必须是两个活动，包含匹配会让它们互相误配。

对应实现：`engine.activities.activity_key()` 去序号、
`match_existing()` 配对，split 端点两处（预演与执行）都走它。

#### 5.5.10 三表校验（决算 / 报销 / 发票）

```http
POST /api/projects/{name}/activities/{dirname}/invoice/scan    # 校验并返回结果
POST /api/projects/{name}/activities/{dirname}/invoice/report  # 写明细表
```

三份材料交叉比对，返回中文键：

| 字段 | 含义 |
|---|---|
| `决算` / `报销` / `发票` | `{value, source, count}`，各自合计金额与来源 |
| `diff` | `{"决算-报销": 0.0, "报销-发票": 260.9}` |
| `amount_consistent` | 三表金额是否两两相等 |
| `evidence_valid` | 票据证据是否可信（格式/金额冲突） |
| `issues` | 中文问题清单，直接展示给用户 |

**支持的票据格式**（2026-11-24 补）：

| 类型 | 命名示例 | 说明 |
|---|---|---|
| 标准电子发票 | `2026-11-13_电子发票_160元_听澜集益_茶饮服务_26512000005052287086` | 20 位票号 |
| 定额发票 | `12-1-20261104_联园水果店_水果收据及定额发票01786710_100.00元_...` | 8 位票号 |
| 收据 / 采购订单 | `12-3-20261105_..._毛线采购订单_恒源祥_37.90元` | 无票号也认 |

日期支持三种写法：`2026-11-04` / `20261104` / `12-1-20261104`（归档序号前缀）。
**有日期 + 金额即可提取**，票号缺失不阻断。

**决算表 `.doc` 也支持**：真实数据约四成是老 `.doc`，走 soffice 转换后解析
（原先只认 `.docx`，这些活动的三表校验永远 `amount_consistent=False`）。

**金额大写校验**：报销单若有「人民币大写」栏，按合计金额转大写比对，
不一致写进 `issues`。实测 13-爱邻议事会：合计 340.90，大写写
「叁佰肆拾元玖角肆分」(340.94)，差 0.04 被检出。

#### 5.5.11 自动整理（材料归位）

```http
GET  /api/projects/{name}/activities/{dirname}/tidy   # 出方案（只读）
POST /api/projects/{name}/activities/{dirname}/tidy   # 执行 {"actions":[...]}
```

判定复用 `engine.checks` 的核对结果——「核对认为该在哪」就是「整理该搬到哪」：

| 情况 | 动作 |
|---|---|
| 根目录 + 规范名 | 不动 |
| 文件名对得上但缺序号前缀 | 改名到根目录规范名 |
| 放在子目录里 | 移到根目录并改名 |
| 已带补充编号（21-/25-…） | **不动**，列进 skipped |
| 目标名被占用 | 不覆盖，加 `-2` 后缀 |

只搬动和改名，**不改内容**；同目录同名 `.md` 跟着搬。执行前必定先出方案给用户确认。

**三种不搬的情况**（2026-11-24 补，前两种原来会破坏数据）：

| 情况 | 原因 |
|---|---|
| 已在 `03-签到表/` 这类**编号目录**内 | 多页扫描件放目录里是正常做法，文件不必再带序号 |
| 同目录有 **≥2 份同类扫描件**（成套件） | 单搬一份会把整套拆散（实测 10 份问卷只搬第 7 份） |
| 已带补充编号 `21-`~`27-` | 那是补充编号，本身就规范 |

补齐后全仓 45 个活动的待整理动作数为 **0**——文件原本就在合理位置。

**散落图片语义归类与目录复用（2026-12-24 升级）**：

- 优先复用活动内已有的同前缀子目录（如已有 `10-物资照片资料/`、`11-活动照片资料/`、`12-发票照片/`、`13-其他佐证/` 时直接归入，不重复新建同名目录）；
- `checks_scan._match` 对 `kind == "file"` 优先命中 `.docx`/`.pdf`/`.doc`/`.xlsx`/`.xls`，防止 `02-活动通知-截图1.jpg` 抢占 `02-活动通知.docx`；
- 根目录散落图片统一交给 `engine.tidy._classify_loose_images()` 按语义归类（不再被目录类项的宽松关键词先抢改成根目录 `11-活动照片.jpg`）：
  - 发票/票据/收据/电子票/付款截图/转账截图/支付凭证 → **`12-发票照片/`**
  - 物资/物料/横幅/背心/手套/礼品/奖品/采购/提示卡/宣传单/易拉宝/展板/条幅/实物 → **`10-物资照片资料/`**（或 `10-物资照片/`）
  - `02-` 通知截图（当存在通知文档或含截图/宣传词时）、通知/截图/微信/群/海报/宣传/招募/公告/佐证/证明/资质/名册/报名/电话记录/朋友圈/推文/kt板 → **`13-其他佐证/`**
  - 其余不带 `01-`..`09-` 业务主件前缀的根目录图片 → **`11-活动照片资料/`**（或 `11-活动照片/`）
- **保护规则（原地保留）**：带补充编号 `21-`~`27-` 的图片、`03-`/`04-`/`09-` 或含「签到/满意度/问卷/监督」的签字主件图片、无通知文档且不含截图/宣传词的唯一 `02-` 图片；目标重名自动追加 `-2`/`-3` 不覆盖。
- 响应体 `TidyActionItem.item` 兼容 `int | str | None`（修复清单整数编号 `12`/`13` 触发 `ResponseValidationError` 的 500 报错）。

实测：`02-活动通知-截图1~3.jpg`、`通知图片.jpg` → `13-其他佐证/`；`6.jpg`、`某小区1~2.jpg` → `11-活动照片资料/`。

#### 5.5.12 LLM 冷化（项目级隔离）

`/llm` 与 `/llm-fill` 生成前自动取事实注入 prompt，避免模型凭空编内容：

| 来源 | 路径 | 上限 |
|---|---|---|
| 项目书/协议/报告 | `projects/<项目>/{方案,协议,报告}/*.docx\|md` | 2500 字 |
| 知识库 | Cognee 数据集（**数据集名 = 项目名**，不跨项目） | 2000 字 |

**只读项目级目录，不读 `活动/`** —— 单场材料不该混进产出的依据。
两个来源都失败时返回空，生成照常进行（冷化是增强，不阻塞主流程）。
返回体带 `grounding` 字段说明用了多少材料。

#### 5.5.13 生成入口已合并

「生成材料」页内的**「使用 LLM 生成内容」勾选框**取代了原来的独立「LLM 生成」按钮：

| 模板 | 勾选框 |
|---|---|
| 计划书 / 简报 / 总结报告 / 监督记录 | 默认勾选且**置灰不可取消**（共 4 个 task：plan / brief / summary / supervision） |
| 其余 16 个模板 | 可自由勾选 |

勾选 → 必然走 LLM。改过字段时先读 `_llm` 留档补 LLM 内容段（秒出），
没有留档才真调 LLM。不勾选 → 纯数据填充。

**`LLM_TASK_BY_TPL` 必须与后端 task 一一对应**：漏了哪个模板，它会被
`|| 'plan'` 静默降级成计划书任务，生成一堆填不进模板的字段。

#### 5.5.14 文件预览（Web 界面）

活动页点文件名 → 弹窗预览；点行内「下载」按钮才下载。

| 扩展名 | 行为 |
|---|---|
| jpg/jpeg/png/gif/bmp/webp | `<img>` 预览 |
| pdf | `<iframe>` 预览 |
| md / markdown | 轻量渲染（标题/列表/代码块） |
| txt | `<pre>` 原样 |
| docx / xlsx / doc / xls / ppt | **服务端 LibreOffice 转 PDF 预览**（版式 100% 保真） |
| zip / rar / 7z | 不预览，直接下载 |

实现复用 `fetch` + `x-token` + `URL.createObjectURL`，**前端零第三方依赖**
（不引入 mammoth/SheetJS/pdf.js，md 渲染自写），关闭时 `revokeObjectURL`。

Office 预览走 `GET .../preview`：服务端用 LibreOffice 转 PDF，浏览器 iframe
原生显示。选这个方案而不是前端库，是因为：版式完全一致（mammoth 会丢页眉
页脚/分栏/编号）、新增体积为 0、Excel 合并单元格与公式都保留。

实测：455KB docx → 4 页 PDF **1.0s**（缓存命中 0.03s）；xlsx → 1 页 0.7s；
独立 profile 并发 3 个 1.8s 内完成。

转好的 PDF 缓存到活动目录 `.preview/`，键含 `(mtime, size)`，源文件一改自动失效；
每次转换顺带清理旧缓存（保留最近 20 个）。

#### 5.5.15 活动文件列表的显示规则

前后端已统一收口（后端 `api/services/activity_files.py::is_user_visible_entry` + 前端 `web/modules/activity.js::renderFileRows`），对活动详情（`GET .../activities/{dirname}`）、目录列表（`GET .../files`）、子目录文件计数及 Copilot `check_activity_gaps` 一致过滤下列条目，避免向终端使用者暴露内部或摘要文件：

| 过滤类型 | 规则 | 原因 |
|---|---|---|
| 点开头隐藏项 | `.` 开头的文件/目录（`.trash/` `.preview/` `.activity.lock` 等） | 回收站、并发锁与预览缓存 |
| 下划线内部项 | `_` 开头的文件/目录（`_llm/`、`_photos.json`、`_X-资料索引.md` 等） | AI 缓存、内部索引与元数据 |
| 摘要与临时文件 | `.md` / `.markdown` / `.tmp` / `.bak` / `*.bak-*` / `*.bak.*` / `~$*` | 摘要镜像、备份与 Office 锁文件 |
| 系统与配置杂项 | `activity.yaml`、`scores.json`、`Thumbs.db`、`desktop.ini`、`__pycache__/` | 非业务展示文件 |

**覆盖上传防膨胀备份策略（2026-12-24 起）**：`POST .../upload` 传入 `overwrite=true` 时，统一调用 `backup_file_before_overwrite()`：
1. **相同内容去重**：与当前文件 `sha256` 一致时不新建备份；
2. **10 分钟冷却合并**：同文件 10 分钟内连续保存复用本轮编辑会话前的第一份快照（返回 `backup_reused: true`，仍支持一键撤回旧版）；
3. **数量上限裁剪**：同文件上传覆盖最多保留最近 **3** 份（AI/Copilot 覆盖 `cooldown=0`，最多保留 **5** 份），超出的自动清理最早的覆盖备份，且不碰用户手动软删除的 `.trash/<时间戳>/<原路径>` 子目录。

索引脚本生成物判定仍收敛在 `engine/readme.py::is_generated_nav()` **一处**；`mirror` 字段与 `↗ md` 徽标已随 Obsidian 退役（2026-12-04）移除。

#### 5.5.16 侧边栏导航（菜单-子菜单）

项目做成**可折叠子菜单**：3 个项目 × 2 个子项平铺太乱。

| 行为 | 说明 |
|---|---|
| 默认 | 全部收起，只显示项目名 + `▸` |
| 点击 `▸/▾` | 展开/收起该项目的「概览 / 活动列表」 |
| 折叠状态 | 存 `localStorage['sw_nav_fold']`，刷新后保持 |
| 进入项目页 | 该项目**强制展开**（不管折叠状态），离开后恢复用户设置 |

侧边栏渲染在 `route()` 之前，所以当前项目的展开判断放在 `updateActiveNav()`
里补一次 —— 那里 hash 已就绪。

#### 5.5.17 占位符清理（所有生成的文档通用）

`fill.render` 的 `_substitute` 对**找不到值的占位符**一律替换成空串，
不再原样留在成品里。docx / xlsx 共用这段逻辑，所以对全部生成文档生效。

| 情况 | 成品 | `missing` |
|---|---|---|
| 字段有值 | 写入值 | 不含该字段 |
| 字段缺失 | 清空 | 含该字段名 |
| 字段值为 `None` / 空串 | 清空 | 不含（视为「显式清空」） |

docx 额外做一步：**填完变空的顶层段落直接删除**（例如整行只有一个
`{{环节备注_1}}` 而它没值）。只删「本来有占位符、替换后空了」的段落；
模板自带空行、表格单元格里的空段落、含图片/分页符的段落都不动。

实测：计划书模板用 `{'活动名称': '测试活动'}` 渲染 → 原本残留 80 个占位符，
现在 0 个，段落 31→28；真实活动数据 filled=73 时残留同样为 0，
`志愿者人数：` 标签保留、值清空。xlsx 同样 0 残留。

## 6. 照片上传

**完整约定见 [照片上传协议](照片上传协议.md)。** 本节只列端点契约。

核心：**一次上传 = 一个批次 = 一个活动**，归属由调用方指定；服务端不读 EXIF、不 OCR、不做图片识别。

### 6.1 哈希预检

```
POST /api/sw/photos/precheck
```

```json
{"project":"...","activity":"...","hashes":["9f86d0...","3c59dc..."]}
```

```json
{"new":62,"duplicated":["9f86d0..."],"duplicate_batch":null}
```

只比对不落盘。**建议先预检再上传**，避免传完才发现全是重复。
可选带 `shot_date` + `scene`，预检会顺带算一次 L3 整批重复并返回 `duplicate_batch`。

### 6.2 批量上传

```
POST /api/sw/photos/upload
Content-Type: multipart/form-data
```

| 字段 | 必填 | 说明 |
|---|---|---|
| `project` | ✅ | 项目名 |
| `activity` | ✅ | 活动目录名 |
| `shot_date` | ✅ | 拍摄日期 `YYYY-MM-DD`，不得晚于今天 |
| `scene` | 可选 | 场景，如「主会场」 |
| `note` | 可选 | 批次备注 |
| `files` | ✅ | 同名字段重复 N 次，**最多 60 张，单张 ≤20MB，整批 ≤120MB**（§11.3） |
| `allow_duplicate` | 可选 | `true` 跳过 L2/L3 去重 |
| `compress` | 可选 | 默认 `true`，压缩到 2560px q95；`false` 保留原图 |

```json
{"ok":true,"batch_id":"20261120-143025","activity":"11-共治行动-第一期",
 "received":62,"saved":62,"compressed":62,
 "skipped":[{"original":"IMG_001.jpg","reason":"duplicate","existing":"20261110_005.jpg"}],
 "paths":["11-活动照片资料/20261110_062.jpg"],"total_bytes":123456}
```

文件由服务端重命名为 `{shot_date}_{序号:03d}.jpg`，原名记入 `_photos.json`。

**三层去重**：

| 层 | 依据 | 结果 |
|---|---|---|
| L1 | 目标路径同名 | `skipped`，reason=`exists` |
| L2 | **sha256 内容相同** | `skipped`，reason=`duplicate`，带 `existing` |
| L3 | 24h 内同活动+同日期+同场景 | **409 `DUPLICATE_BATCH`** |

### 6.3 压缩包上传

```
POST /api/sw/photos/upload-archive
Content-Type: multipart/form-data
```

| 字段 | 说明 |
|---|---|
| `project` | ✅ |
| `archive` | ✅ `.zip` 文件，**只收 zip** |
| `shot_date` | 可选（缺省用当天，不得晚于今天） |
| `allow_duplicate` | 可选，`true` 跳过 L3 整批去重 |

压缩包**一级目录名即活动目录名**（支持前缀匹配，`11` 可匹配 `11-共治行动-第一期`；
前缀同时命中多个活动 → **409 `AMBIGUOUS_ACTIVITY`**，请改用完整目录名）。

预算（读取前按 zip 中央目录校验，超限直接 400/413，不解压）：
压缩包本身 **≤20 MB**、条目 **≤2000**、解压后总量 **≤500 MB**；单条压缩比 >200 且原始大小 >10MB
视为可疑压缩炸弹，返回 `ARCHIVE_SUSPICIOUS`。

**图片像素闸门同样生效**：逐条读取后、落盘前会做像素检查，
超过 8000 万像素返回 400 `IMAGE_TOO_LARGE`。这项针对「小体积巨图」——
一张 9000×9000 的纯色 PNG 压缩后只有几十 KB，字节预算拦不住，
只能靠像素判定。zip 与直接上传走同一套校验。

```json
{"ok":true,"matched":{"11-共治行动-第一期":42},"unmatched":{"其他照片":8},"total_saved":42}
```

## 7. 项目资料上传

不属于任何活动的项目级文档（中期评估、管理制度、合同等）。

```
POST /api/sw/project-files/upload
Content-Type: multipart/form-data
```

| 字段 | 必填 |
|---|---|
| `project` | ✅ |
| `file` | ✅ 单文件 |

**二元判断**：命中 19 项清单就归到对应项，落在 `报告/`；不命中落 `其他/` 并给改名建议。

```json
{"stored":"报告/B社区保障资金中期质效评估报告.docx","size":3450883,
 "matched":{"item":17,"name":"项目中期（结项）自评报告"}}
```

不命中时：

```json
{"stored":"其他/工作总结.docx","size":12,"matched":null,
 "suggestion":{"item":null,"item_name":null,
               "rename_to":"清单项名称-工作总结-20261120.docx",
               "keywords":[],
               "hint":"文件名未命中任何清单项关键词，请按「清单项关键词-内容-日期」命名"}}
```

**不拒绝、不猜、不自动分类。** 文件名（2026-11-20 放宽后第 17 项关键词）：
`自评报告` `中期质效评估` `中期评估` `质效评估` `中期检查` `结项自评`

## 8. 批量操作

```bash
curl -X POST -H "Authorization: Bearer sk-sw-xxx" -H "Content-Type: application/json" \
  -d '{"action":"check","project":"A社区保障资金项目","activities":[]}' \
  https://<host>/sw-api/api/sw/batch
```

| action | 说明 |
|---|---|
| `check` | 批量 15 项核对与缺编号预检（返回 `generatable` 与 `issues`） |
| `generate` | 批量按模板生成（`params.template` 指定，支持 `params.dry_run` 预演） |
| `readme` | 批量生成/刷新各活动目录说明文件 `README.md` |
| `backfill_code` | 批量自动补齐缺失的活动编号（支持 `params.dry_run` 预演，默认 `false`） |
| `tidy` | 批量自动整理活动目录文件（支持 `params.dry_run` 预演，默认 `true` 防误操作） |
| `upload` | 批量上传：`params.files` 是 `[{name, content_base64}]`，可选 `params.sub` 指定子目录；同名 → 409 `FILE_EXISTS` |

返回：

```json
{"action":"check","total":17,"ok":3,"failed":0,
 "results":[{"activity":"01-走访调研-第一期","status":"ok","detail":{
   "complete":false,"generatable":false,
   "issues":[{"code":"CODE_MISSING","message":"activity.yaml 缺 code，无法生成材料"}]}}]}
```

**`generatable`**：活动有没有编号。缺编号时 `generate` 必然失败，据此可预判。
`issues` 现在也带生成前置条件，不只是 15 项缺失。

## 9. 异步任务

长耗时生成（如带图简报、LLM 写作）支持在 `POST /api/sw/run` 传入 `"async": true`，服务端立即返回 `202` 与 `task_id`，任务持久化至 PostgreSQL `sw_tasks` 表（单元测试回退 SQLite）：

```bash
# 1) 提交异步任务
curl -X POST -H "Authorization: Bearer sk-sw-xxx" -H "Content-Type: application/json" \
  -d '{"project":"A社区保障资金项目","activity":"11-共治行动-第一期","task":"brief","with_images":true,"async":true}' \
  https://<host>/sw-api/api/sw/run
# → HTTP 202: {"task_id": "6ff1361cfaad", "status": "pending"}

# 2) 轮询任务状态（仅 admin 或任务发起人可见）
curl -H "Authorization: Bearer sk-sw-xxx" https://<host>/sw-api/api/sw/tasks/{task_id}
```

返回包含 `task_id`、`status`（`pending` / `running` / `done` / `failed`）、`stage`（中文阶段说明）、`percent`（`0–100`）、`result`、`error`、`created_at`、`updated_at`。服务重启时自动回收遗留的 `pending`/`running` 孤儿任务；超时任务自动收敛为 `failed`。

## 10. 典型工作流

### 10.1 办完一场活动，生成全部材料

```bash
# 1. 看活动现状
curl -H "Authorization: Bearer sk-sw-xxx" \
  "$BASE/api/sw/projects/A社区保障资金项目/activities/11-共治行动-第一期"

# 2. 生成简报
curl -X POST -H "Authorization: Bearer sk-sw-xxx" -H "Content-Type: application/json" \
  -d '{"project":"A社区保障资金项目","activity":"11-共治行动-第一期","task":"brief","style":"务实"}' \
  "$BASE/api/sw/run"

# 3. 生成总结报告
curl -X POST ... -d '{"...":"...","task":"summary","style":"务实"}' "$BASE/api/sw/run"

# 4. 生成活动目录（填模板）
curl -X POST ... -d '{"...":"...","template":"活动目录"}' "$BASE/api/sw/run"

# 5. 核对 15 项
curl -H "Authorization: Bearer sk-sw-xxx" \
  "$BASE/api/sw/projects/A社区保障资金项目/activities/11-共治行动-第一期"
```

### 10.2 新项目立项

```bash
# 1. 建项目目录
curl -X POST -H "x-token: <管理员>" -H "Content-Type: application/json" \
  -d '{"name":"项目名","short":"项目名","code_rules":{"establish_month":8}}' \
  "$BASE/api/projects"

# 2. 按指标建活动目录
curl -X POST -H "x-token: <管理员>" -H "Content-Type: application/json" \
  -d '{"dry_run":false}' "$BASE/api/projects/项目名/activities/split"
```

## 11. 运维

```bash
# 部署（改完代码必跑）
cd /home/ubuntu/DSH/social-worker && ./deploy.sh

# 预演
./deploy.sh --dry-run

# 测试
python3 -m pytest tests/ -q

# 资产验收（部署机必跑；模板/项目数据不入库，跳过不算通过）
python3 scripts/verify_assets.py
```

`deploy.sh` 已内置两道门禁：路由数 ≥30、资产验收无跳过。
资产类测试在干净检出环境会因为缺模板/样本而 skip，`pytest` 仍显示通过；
`verify_assets.py` 把跳过当失败，避免「全绿」假象。详见
[服务器部署](服务器部署.md) 的「为什么资产验收要单独一道」。

**注意**：仓库 `/home/ubuntu/DSH/social-worker` 是开发目录，生产服务跑 `/srv/social-work` 副本。
**改代码不同步就没生效**——必须跑 `deploy.sh`。

### 11.1 管理与系统端点

#### 11.1.1 认证

| 端点 | 说明 |
|---|---|
| `POST /api/login` | `{"username","password"}` → `{token, username, role}`。同一账号 + IP 15 分钟内失败 10 次后，下一次请求返回 429 `TOO_MANY_ATTEMPTS`（带 `Retry-After`） |
| `POST /api/logout` | 吊销当前 session（服务端删 token） |
| `GET  /api/me` | 当前用户与项目权限：`{id, username, real_name, role, projects}` |

#### 11.1.2 用户管理（仅 admin）

| 端点 | 说明 |
|---|---|
| `GET  /api/admin/users` | 用户列表（含 `real_name`、`projects` 字典） |
| `POST /api/admin/users` | 建用户：`{username,password,role,real_name,projects}`；`role` 为 `admin/editor/viewer` |
| `PATCH /api/admin/users/{uid}` | 改 `username` / `real_name` / `role` / `enabled` / `password` / `projects`；改密会清掉该用户全部会话 |
| `DELETE /api/admin/users/{uid}` | 删用户（不能删自己、不能删最后一个 admin） |
| `DELETE /api/admin/users/{uid}/sessions` | 踢掉该用户全部会话 |
| `GET /api/admin/users/{uid}/credentials` | 读取用户级凭据（`llm` / `decision_llm` / `embedding` / `ima` / `feishu`，敏感字段脱敏，含生效来源 `sources`: `user`/`admin`/`empty`），仅 admin |
| `PUT /api/admin/users/{uid}/credentials` | 更新用户级凭据（`llm` / `decision_llm` / `embedding` / `ima` / `feishu`，加密存储；未配默认回退 admin），仅 admin |
| `DELETE /api/admin/users/{uid}/credentials/{provider}` | 清空指定用户凭据（恢复回退 admin），仅 admin |
| `GET  /api/admin/audit` | 审计日志查询，`limit` 1–500（默认 100） |

**API Key 不能访问 `/api/admin/*`**（403，错误信息含「API Key」），必须用 session。
`PATCH` 还有两条保护：不能改自己的管理员角色、不能禁用自己。

#### 11.1.3 文档归档（/api/docs）

| 端点 | 鉴权 | 说明 |
|---|---|---|
| `GET  /api/docs` | 登录 | 文档列表；query `project` / `category` / `q` |
| `POST /api/docs` | write | multipart：`file`、`project`（可空）、`category`（可空）。同内容幂等返回原 token；**跨项目不泄露** |
| `GET  /api/docs/{token}` | 登录 | 文档详情与 Markdown 正文（`content`） |
| `PATCH /api/docs/{token}` | write | 改正文与元数据（`content/title/summary/category/project`，改类别/项目自动迁移文件并复核权限），随后触发索引重建 |
| `DELETE /api/docs/{token}?purge=true` | **仅 admin** | 下架（默认进回收站）或彻底删除 |
| `GET  /api/docs/{token}/source` | 登录 | 下载原件 |
| `GET  /api/docs/health` | 登录 | 各项目归档健康度；query `project` |

**上传自动归属项目**（`project` 省略时）要求当前账号**对全部项目都有 write 权限**，
否则 400「请指定项目（project）」——只读项目也算「没有全部写权限」。
显式传 `project` 时按该项目 write 校验；归档完成后还会按实际落到的项目**复核写权限**。

**归档是同步执行**：正常返回最终 `status`（`done` / `pending`）；归档超时会返回
**202** `{"ok":false,"accepted":true,"token":"…","status":"unknown"}`，可用该 token
再查 `GET /api/docs/{token}`。大文件走飞书上传，实测 30KB 约 10 秒、7MB 约 140 秒，
**客户端超时建议 300 秒**。

**`project` 参数两种写法都认**（2026-12-02 起）：
- 中文项目名，取自 `projects/` 目录名：`A社区保障资金项目`、`B社区保障资金项目`、
  `B社区激励资金项目`、`共享参考资料`；
- 配置 key（`config/feishu-flow.yaml`）：`项目甲`、`项目乙_baozhang`、`项目乙_jili`、`共享参考资料`。

权限按中文项目名授权（`/api/me` 的 `projects`）。内部会归一到 key 再归档，原件落
`sources/projects/<中文项目名>/<类别>/`。查询类端点（`GET /api/docs`、`/api/docs/health`）
的项目过滤同样两种写法都认。

**动态项目归档（2026-12-11 起，D1 修复）**：`projects/<目录名>/<目录名>.yaml` 里的
**任何新建项目**都自动获得归档规则，不必先改 `config/feishu-flow.yaml`：

| 项 | 规则 |
|---|---|
| 归档 key | 项目 yaml 的 `project.short`（缺省用目录名） |
| 中文名 / 台账 `project` | 目录名（即项目全名） |
| 原件目录 | `sources/projects/<项目名>/<类别>/` |
| Markdown | `vault-<short>/md/<类别>/…` |
| 飞书 | **不推**（新项目没配目录；只落本地，`feishu_token` 为 null） |

上传示例：

```bash
curl -X POST -H "X-Token: $TOKEN" \
  -F "file=@项目计划-20261211-走访调研.docx" \
  -F "project=E2E-A主链路" -F "category=项目计划" \
  https://<host>/sw-api/api/docs
```

返回里 `project` 是中文项目名，`md` 指向 `vault-<short>/…`。`GET /api/docs` 的列表项
同时给出 `project`（中文名）与 `project_key`（归档 key），项目过滤传中文名即可。
动态项目与历史项目（项目甲 / 项目乙_*）可以并存，历史项目的行为不变。

#### 11.1.4 系统维护（仅 admin，`dashboard` 除外）

| 端点 | 说明 |
|---|---|
| `GET  /api/dashboard` | 仪表盘：项目/活动数、完整性、最近活动，以及优先级 `todos`（督导退回 / 结项临期 / 滞后未齐 / 待审阅 / 通讯录待跟进）；内置 15s TTL 内存缓存并在写操作后即时失效（登录即可，不要求 admin） |
| `GET  /api/template-suites` | 可用模板套列表与默认套（默认 `机构A`，已内置第二套 `机构C自主实施`、第三套 `机构B`） |
| `GET  /api/templates?suite=<套名>` | 指定模板套下的模板清单：`name` / `suite` / `kind` / `placeholders` / `fillable` / `reason`（不传 `suite` 默认 `机构A`，支持 `机构C自主实施`、`机构B`） |
| `POST /api/template-suites` | 新建模板套（仅 `admin`），body: `{"name": "第二套"}` |
| `POST /api/template-suites/{suite}/templates` | 上传 `.docx`/`.xlsx` 模板到指定套（仅 `admin`），`multipart/form-data` 字段 `file` |
| `POST /api/readme/refresh` | 全量重写所有活动索引 md。**有全局副作用**，耗时长 |
| `POST /api/sync/feishu` | 启动飞书镜像后台任务，返回 `{started:true}`；body `{"project":"…"}` 可选 |
| `POST /api/cognee/index` | 启动 Cognee 入库后台任务，返回 `{started:true}`；body `{"project":"…"}` 可选 |
| `GET  /api/cognee/datasets` | Cognee 数据集列表（按当前用户有权限的项目过滤） |

`sync/feishu`、`cognee/index` 是**后台任务**：端点只受理并返回 `started`，进度与结果看服务日志。
`dashboard` 与 `templates` 只要求登录，不限 admin。

#### 11.1.5 检索与文书生成

| 端点 | 说明 |
|---|---|
| `GET /api/search` | 知识库检索：query `q`、`project`（可选）；返回 `{ok, output, datasets}`，全部超时返回空结果 + note |
| `POST /api/generate` | LLM 生成文书：`{"type":"…","context":"…","project":"…"}`。**必须带 `project` 且对该项目有写权限**；返回 `{ok, content, truncated, finish_reason}` |

`type` 取值见 `api/state.py` 的 `TYPE_MAP`：`个案记录` / `家访提纲` / `服务计划` /
`活动方案` / `项目申报` / `评估报告`。生成会消耗 LLM 额度，只读 Key / viewer 一律 403。

#### 11.1.6 仪表盘的完整性口径

`GET /api/dashboard` 的 `activity_complete` 与活动页 `/check` 使用**同一个口径**
（`merge_review_status` 之后的结果），即签字确认过的项按齐备计入。

如果两处不一致，说明有一方漏了合并 reviews —— 2026-11-23 仪表盘就漏过，
导致活动页显示完整、仪表盘「已完整活动」恒为 0。

### 11.2 删除文件与回收站（Agent API）

```http
DELETE /api/sw/projects/{p}/activities/{a}/files
{"path": "09-监督记录.docx", "confirm": "DELETE"}
```

| 检查 | 行为 |
|---|---|
| `confirm` 不是 `DELETE` | 400 CONFIRM_REQUIRED（防误删） |
| 无删除权限 / 只读 API Key | 403 |
| 文件不存在 | 404 |
| 路径在 `.trash/` 里 | 400（回收站文件不能再删） |

成功后文件移到 `.trash/<时间戳>/<原相对路径>`，**可恢复**：

```http
GET  /api/sw/projects/{p}/activities/{a}/trash     # 列回收站（Agent）
POST /api/projects/{name}/activities/{dirname}/trash/restore  # 恢复（Web 端点）
```

> 两个「列回收站」返回结构不同：
> - Agent `GET /api/sw/.../trash`：`{total, items:[{trash_path, deleted_at, size}]}`；
> - Web `GET /api/projects/.../trash`：`{items:[{trash, original, deleted_at, size, mtime}]}`
>   （`trash` 可直接回传给 restore，见 §4.3.2）。

**API Key 权限（2026-11-23 修复）**：`api_keys.scopes` 列此前从未被读取，
标了 `readonly` 的 key 实际拥有 owner 的全部权限。现在 `scopes` 含
`readonly` 的 key 一切写操作与删除都返回 403；**空 scopes 保持继承 owner**
（历史行为不变）。现有 2 个活跃 key 均为空 scopes，不受影响。

**2026-12-05 补充**：`scopes` 读取失败时 **fail closed**（按 `readonly` 处理），
不再因查库异常放大权限。

### 11.3 上传限制（2026-11-23 收紧，2026-12-05 复核）

| 接口 | 单文件 | 单次总量 | 条数 | 其他 |
|---|---|---|---|---|
| 活动文件上传 | **20MB**（原 50） | — | — | 同名 409、sha256 |
| 照片上传 | **20MB**（原 50） | **120MB**（原 500） | **60 张**（原 200） | 像素 8000 万 |
| zip 上传 | **20MB（包体，原 500MB）** | **解压后 500MB（原 2GB）** | **2000 条** | 压缩比 200x |

收紧理由（2026-11-23）：项目方明确「那么多图片不上传」，一次活动实际照片
在 50 张上下；单次几千张散图不是支持场景，超了应先筛选或打 zip 走归档。
单文件 20MB 对活动材料足够——实测最大的计划书/总结报告在 600KB 量级，
扫描件 PDF 也远小于 20MB。

超限响应：API 回 `413`（`FILE_TOO_LARGE` / `PAYLOAD_TOO_LARGE` /
`TOO_MANY_FILES`），不会留半截文件。

> 条目数上限原先在 `api/state.py` 硬写 5000、在 `scripts/config.py` 写 2000，
> 而 `_ARCHIVE_MAX_ENTRIES` 从没被 API 实际引用过，等于文档、API、命令行三处口径漂移。
> 2026-12-05 已统一：`api/state.py` 改为引用 `MAX_EXTRACT_ENTRIES`，全链路 **2000 条**。

## 12. 已知限制

| 限制 | 说明 |
|---|---|
| 删除只到文件级 | 可删单个文件（软删到 `.trash`，见 §11.2）；**不能删整个活动目录** |
| `tasks` 端点返回 501 | 无真实异步任务，所有操作同步完成 |
| 照片只收 zip | `.7z`/`.rar` 需客户端先解压 |
| 照片默认压缩 | 默认压到 2560px q95（约 1/3 体积）；传 `compress=false` 可保留原图 |
| 旧项目键歧义 | `项目乙` 可能指激励或保障，读旧台账时按列表顺序落到保障资金 |
| 满意度分数需人工录 | 手写体不 OCR，Agent 可读写 `scores.json` |

## 13. Agent 常见误判（实测踩过的）

| 误判 | 实际情况 |
|---|---|
| 以为 `PATCH .../activities/{dirname}` 能改编号 | 那是**重命名**端点，`new_name` 必填。改编号用 `PATCH .../code`（§5.5.6） |
| 以为 `ok_count` 是"有效齐备数" | `ok_count` 是**物理**计数；签字补位的项只在 `effective_ok_count` 里体现（§4.3） |
| 以为 `deliverable=false` 说明缺材料 | 它只表示必需项没全齐；核对进度看 `reviewed_required_count` |
| 以为决算表/报销单能生成 | 两者 `fillable=false`，三个生成入口都返回 400（§5.5.13） |
| 以为 `act_year` 是四位数 | 编号只存活动年**个位**（`6` 不是 `2026`）；完整年份看 `act_year_full` |
| 以为 `其他/` 目录的资料搜不到 | 已入 Cognee（§5.5.12 的数据源含项目级 `其他/`） |
| 用 `GET` 调三表校验 | 是 `POST .../invoice/scan`，`GET .../invoice` 不存在 |
| 以为 `.doc` 不支持 | 决算表/票据都支持 `.doc`（走 soffice 转换，§5.5.10） |
| 以为索引页会进知识库 | `_X-资料索引.md`、`活动目录.docx`、支出证明一律排除 |
| 以为 `split` 会按序号比对 | 按**活动名**比对、忽略序号（方案 A），否则已有活动会被重复建 |
| 以为编号能手工指定任意值 | `POST /activities` 可传 `code`，但全项目必须唯一；不给则自动分配 |
| 以为目录名可随意起 | 必须 `两位序号-活动名-期次或小区`，服务端 400 拒绝（§5.5.8） |

## 14. 完整端点清单（2026-12-24 与线上 openapi.json 对账）

> 本节按 `api/routes/*.py`、`api/auth.py`、`api/admin.py` 里的 `@router` 装饰器逐条列出，
> 共 **157 个路径 / 188 个操作**（2026-12-24 与 `app.openapi()` 对账）。鉴权列含义：
>
> - **公开**：无需认证；
> - **登录**：已认证（`x-token` 或 API Key 均可）；项目级读写仍按各端点要求校验；
> - **写**：登录 + `editor/admin` + 项目 `write`；只读 API Key 一律 403；
> - **admin**：仅 Web 登录会话（API Key 一律 403）；
> - **共享写**：对「共享参考资料」有 write 权限（editor/admin）。
>
> 请求体只列关键字段；未列出的字段以各章节说明为准。

### 14.1 认证与 Key

| 方法 | 路径 | 鉴权 | 用途 | 请求体 / 参数 |
|---|---|---|---|---|
| POST | `/api/login` | 公开 | 登录换 session | `{username,password}` |
| POST | `/api/logout` | 登录 | 吊销当前 session | — |
| GET | `/api/me` | 登录 | 当前用户与项目权限 | — |
| GET | `/api/sw/me` | 登录 | 当前身份 + `auth_type` | — |
| POST | `/api/sw/keys` | **admin（仅 Web）** | 签发 API Key | `{user?,name,expires_days?,scopes?}` |
| GET | `/api/sw/keys` | **仅 Web** | 列 Key（`secret` 恒 null） | — |
| DELETE | `/api/sw/keys/{key_id}` | **仅 Web** | 吊销 Key | — |
| POST | `/api/sw/keys/{key_id}/reveal` | **admin（仅 Web）** | 查看 Key 明文（需二次确认） | body 可空 |

> `reveal` 的两个 409（前端据此把格子换成「重新签发」）：
> `LEGACY_KEY`＝加密改造前签发、`secret_enc` 为空；`SECRET_UNREADABLE`＝
> 加密所用的 `ROOT/.apikey-secret` 已更换，库里密文解不开。两者都只影响
> 「查看明文」，认证仍走 `key_hash`，客户端手里的 Key 照常可用。

### 14.2 用户管理（仅 Web admin）

| 方法 | 路径 | 用途 | 请求体 / 参数 |
|---|---|---|---|
| GET | `/api/admin/users` | 用户列表 | — |
| POST | `/api/admin/users` | 建用户 | `{username,password,role,real_name,projects}` |
| PATCH | `/api/admin/users/{uid}` | 改用户 | `{real_name?,role?,enabled?,password?,projects?}` |
| DELETE | `/api/admin/users/{uid}` | 删用户 | — |
| DELETE | `/api/admin/users/{uid}/sessions` | 踢会话 | — |
| GET | `/api/admin/users/{uid}/credentials` | 读用户凭据（脱敏） | — |
| PUT | `/api/admin/users/{uid}/credentials` | 改用户凭据 | `{llm?,decision_llm?,embedding?,ima?,feishu?}` |
| DELETE | `/api/admin/users/{uid}/credentials/{provider}` | 清空用户凭据 | — |
| GET | `/api/me/credentials` | 读当前用户自己的凭据（脱敏，含 `sources`: `user`/`admin`/`env`/`empty`；`get_system_default_creds()` 统一探测 `os.environ`、`config/api.yaml`、`kb-vector/.env` 与 `~/.config/ima/`） | — |
| PUT | `/api/me/credentials` | 改当前用户自己的凭据（**仅 Web 会话**，拒绝 API Key / `feishu_bridge`） | `{llm?,decision_llm?,embedding?,ima?,feishu?}` |
| DELETE | `/api/me/credentials/{provider}` | 清空当前用户自己的凭据（**仅 Web 会话**，回退 admin） | — |
| GET | `/api/admin/users/{uid}/copilot-skill` | 读取指定用户隔离的 Copilot Skill 画像与进化事件 | `limit?`（默认 30） |
| POST | `/api/admin/users/{uid}/copilot-skill/reset` | 清空并重置指定用户的 Copilot Skill 画像（记审计日志） | — |
| PUT | `/api/admin/users/{uid}/copilot-skill/evolution` | 开关指定用户的 Copilot Skill 自动自进化（记审计日志） | `{enabled: bool}` |
| GET | `/api/admin/audit` | 审计日志 | `limit` 1–500 |

### 14.3 项目

| 方法 | 路径 | 鉴权 | 用途 | 请求体 / 参数 |
|---|---|---|---|---|
| GET | `/api/projects` | 登录 | 列项目（含 `community`） | — |
| GET | `/api/projects/{name}` | 登录 | 单项目主数据 | — |
| GET | `/api/projects/{name}/activities` | 登录 | 计划/已有/缺失/多余活动 | — |
| POST | `/api/projects` | **admin** | 建空项目骨架 | `{name,short?,code_rules?}` |
| PUT | `/api/projects/{name}` | **admin** | 整体覆盖项目 yaml | 完整 yaml 对象 |
| DELETE | `/api/projects/{name}` | **admin** | 删项目（整目录移入 `.trash/projects/`，可手工恢复） | query `confirm=<项目名>`，必须相等 |
| POST | `/api/projects/from-docx` | **editor/admin** | 按项目书建项目（建者自动获 write） | multipart `file`；query `project_name?`,`short?`,`dry_run?` |
| GET | `/api/projects/{name}/permissions-audit` | **admin** | 授权缺口清单 | — |
| GET | `/api/projects/{name}/check` | 登录 | 项目级 19 项核对 | — |
| GET | `/api/projects/{name}/code` | 登录 | 生成项目编号（只算不占号） | query `act_month,act_day`（**必填**，缺一即 422）、`serial?`（0/缺省=从全机构号池取当天下一号）；项目没配 `code_rules.establish_month` 时 400 |

### 14.4 活动目录

| 方法 | 路径 | 鉴权 | 用途 | 请求体 / 参数 |
|---|---|---|---|---|
| POST | `/api/projects/{name}/activities` | 写 | 新建活动目录 | `{dirname,code?,fields?}` |
| POST | `/api/projects/{name}/activities/split` | 写 | 按指标批量建目录 | `{dry_run?}`（默认 true） |
| PATCH | `/api/projects/{name}/activities/{dirname}` | 写 | **重命名 / 改字段**（写入 `activity.yaml`） | `{new_name?, fields?}`（至少传其一） |
| GET | `/api/projects/{name}/activities/{dirname}` | 登录 | 活动详情 + 核对 | — |

### 14.5 活动材料（`/api/projects/{p}/activities/{a}/…`）

| 方法 | 路径后缀 | 鉴权 | 用途 | 请求体 / 参数 |
|---|---|---|---|---|
| GET | `check` | 登录 | 15 项核对 | — |
| PATCH | `check` | 写 | 标记不适用 | `{not_applicable:[1..15]}` |
| POST | `review` | 写 | 标记核对/签字 | `{item,note?,signed?,scan?,clear?}` |
| PATCH | `code` | 写 | 补写活动编号 | `{code}` 或 `{auto:true}` |
| POST | `fill` | 写 | 模板填充 | `{template,data?,output?}` |
| POST | `llm` | 写 | LLM 生成（不落盘） | `{task,style?}` |
| GET | `llm-progress` | 登录 | 生成进度 | — |
| GET | `llm-cache` | 登录 | 读生成留档 | `task?` |
| POST | `llm-fill` | 写 | LLM 生成并落盘（支持 `dry_run:true` 不落盘） | `{task,template,suite?,style?,dry_run?}` |
| POST | `captions` | 写 | 生成图注 | `{sub?,style?,picked?}` |
| POST | `captions/fill` | 写 | 图注增量合并填模板（默认 `merge=true` 保留正文，简报/监督记录自动带图） | `{captions:[{file,caption}],template,picked?,merge?}` |
| POST | `images/fill` | 写 | 插图落盘（docx） | `{template,picked?,materials?,captions?,data?,output?}` |
| POST | `readme` | 写 | 重生成活动索引 | — |
| GET | `files` | 登录 | 列目录条目 | `sub?` |
| POST | `mkdir` | 写 | 创建活动子目录（幂等） | `{sub}` |
| POST | `upload` | 写 | 上传活动文件（`overwrite=true` 防膨胀自动备份至 `.trash/`：相同内容去重 + 10 分钟冷却合并 + 单文件最多保留 3 份，返回 `backup_path` / `backup_reused?`） | multipart `file`,`sub?`,`create_sub?`,`overwrite?` |
| GET | `download` | 登录 | 下载文件 | `path` |
| GET | `export` | 登录 | 整活动打包 ZIP 流式下载 | — |
| GET | `preview` | 登录 | 预览（Office 转 PDF） | `path` |
| DELETE | `files` | 写 | 软删到回收站 | `{path}`（Web 端不需 confirm） |
| GET | `tidy` | 登录 | 整理方案（含散落图片语义归类与目录复用；`item` 支持 `int \| str`） | — |
| POST | `tidy` | 写 | 执行整理 | `{actions?}` |
| POST | `invoice/scan` | 写 | 三表校验 | — |
| POST | `invoice/report` | 写 | 生成发票明细表 | `{output?}` |
| GET | `photos` | 登录 | 列照片 + 缩略图 | `sub?` |
| POST | `satisfaction/list` | 写 | 扫问卷生成 `scores.json` | — |
| GET | `satisfaction` | 登录 | 读分数 | — |
| PUT | `satisfaction` | 写 | 写回分数 | `{scores:[{file,score,satisfied}]}` |
| POST | `satisfaction/fill` | 写 | 填满意度汇总表 | — |
| GET | `satisfaction/export-xlsx` | 登录 | 导出满意度评分为 `.xlsx`（供 WPS 表格编辑） | — |
| POST | `satisfaction/import-xlsx` | 写 | 导入编辑后的 `.xlsx` 回写满意度评分 | multipart `file` |
| GET | `people/export-xlsx` | 登录 | 导出活动参与人员 `.xlsx` | — |
| POST | `people/import-xlsx` | 写 | 导入 `.xlsx` 同步活动参与人员 | multipart `file` |
| POST | `send-feishu` | 登录 | 发送活动文件至绑定的飞书（或指定 `open_id`）；`99992361` 提示应用与绑定账号跨应用不匹配 | `{path,open_id?}` |
| POST | `field-notes/import-minutes` | 写 | 导入飞书妙记/会议纪要入现场速记（自动拦截证件号并掩码手机号） | `{title?,content,url?}` |
| GET | `trash` | 登录 | 列回收站（Web 结构） | — |
| POST | `trash/restore` | 写 | 从回收站恢复 | `{trash}` |

另有项目级批量补编号：`POST /api/projects/{name}/activities/backfill-code`，
鉴权「写」，请求体 `{dry_run?}`（默认 true）。

### 14.5.1 公开端点（免鉴权）

| 方法 | 路径 | 鉴权 | 用途 |
|---|---|---|---|
| GET | `/api/public/api-doc.md` | 免鉴权 | 返回本文档 Markdown 原文（即本文件，`text/markdown`） |
| GET | `/api/public/skill.md` | 免鉴权 | 返回官方参考 Skill（`docs/SKILL.md`，别名 `/api/sw/skill`） |

### 14.6 Agent（`/api/sw/*`）

| 方法 | 路径 | 鉴权 | 用途 | 请求体 / 参数 |
|---|---|---|---|---|
| GET | `/api/sw/capabilities` | **公开** | 能力自述（含 `git_sha`、`started_at`、`llm.styles` 文风清单、`llm.tasks` 与 `docs`） | — |
| GET | `/api/sw/skill` | **公开** | 返回官方参考 Skill（`docs/SKILL.md`） | — |
| GET | `/api/sw/activities` | 登录 | 跨项目一步检索活动（免逐个遍历项目） | `q?,project?,code?,status?,include_planned?,limit?` |
| GET | `/api/sw/projects` | 登录 | 列可见项目 + `access` | — |
| GET | `/api/sw/projects/{p}/activities` | 登录 | 列活动 | — |
| GET | `/api/sw/projects/{p}/activities/{a}` | 登录 | 活动详情 + 核对 | — |
| POST | `/api/sw/run` | 写 | 一步生成（支持 `suite` 套名逻辑映射、一键配图 `with_images` 与后台异步 `async: true` 返回 202） | `{project,activity,template?,suite?,task?,style?,data?,output?,dry_run?,force?,with_images?,photo_sub?,picked?,captions?,async?}` |
| POST | `/api/sw/batch` | 登录 | 批量 `check`/`generate`/`readme`/`backfill_code`/`tidy`/`upload` | `{action,project?,activities?,params?}` |
| GET | `/api/sw/tasks/{task_id}` | 登录 | 查询 SQLite 持久化异步任务状态（仅 admin 或发起人可见，越权 403、不存在 404） | — |
| GET | `/api/sw/search` | 登录 | 文档 + Cognee 检索 | `q,project?,limit?`（≤50） |
| POST | `/api/sw/classify` | 登录 | 统一智能分类（照片/文档目录判定，可选用决策模型二次确认） | `{kind?,filename?,ocr_text?,caption?,use_decision?}` |
| POST | `/api/sw/ask` | 登录 | 移动端知识问答（知识库检索 + 可选 LLM 摘要，失败降级） | `{question,project?,max_chars?,top_k?}` |
| POST | `/api/sw/project-files/upload` | 写 | 项目级资料上传 | multipart `project`,`file` |
| POST | `/api/sw/photos/precheck` | 登录 | 照片哈希预检 | `{project,activity,hashes,shot_date?,scene?}` |
| POST | `/api/sw/photos/upload` | 写 | 照片批量上传 | multipart `project,activity,shot_date,files[],scene?,note?,allow_duplicate?,compress?` |
| POST | `/api/sw/photos/upload-archive` | 写 | zip 上传 | multipart `project,archive,shot_date?,allow_duplicate?` |
| DELETE | `/api/sw/projects/{p}/activities/{a}/files` | 删除 | 软删单文件 | `{path,confirm:"DELETE"}` |
| GET | `/api/sw/projects/{p}/activities/{a}/trash` | 登录 | 列回收站（Agent 结构） | — |

### 14.7 知识库、公众号、文档

| 方法 | 路径 | 鉴权 | 用途 | 请求体 / 参数 |
|---|---|---|---|---|
| GET | `/api/kb/public/stats` | 登录 | 共享库统计 | — |
| GET | `/api/kb/public/docs` | 登录 | 共享库列表 | `category?,q?,limit?,offset?` |
| GET | `/api/kb/public/doc/{token}` | 登录 | 单篇全文 | — |
| GET | `/api/kb/public/search` | 登录 | 语义检索 | `q,limit?`（≤50） |
| POST | `/api/kb/public/ingest` | 共享写 | 按 URL 入库 | `{url,category?}` |
| POST | `/api/kb/public/text-ingest` | 共享写 | 文本入库 | `{title,content,source_url?,account?,publish_date?,category?}` |
| POST | `/api/kb/public/upload` | 共享写 | 直接上传文档归档入公共知识库（共享参考资料） | multipart `file,category?` |
| GET | `/api/wx/status` | 登录 | 抓取状态 | — |
| GET | `/api/wx/settings` | 登录 | 运行参数 | — |
| PUT | `/api/wx/settings` | **admin（仅 Web）** | 改运行参数 | `{categories?,push_feishu?,cognee_now?,schedule?}` |
| POST | `/api/wx/run` | 共享写 | 立即跑一次 | — |
| GET | `/api/wx/runs` | 登录 | 运行记录 | `limit` 1–100 |
| GET | `/api/wx/queue` | 登录 | 列队列（最多 100 条） | — |
| POST | `/api/wx/queue` | 共享写 | 加 URL（≤50 条） | `{urls:[…]}` 或 `{url}` |
| DELETE | `/api/wx/queue` | 共享写 | 删 URL / 清 done+failed | `{urls?:[…]}` |
| POST | `/api/wx/queue/run` | 共享写 | 后台抓 pending | — |
| GET | `/api/docs` | 登录 | 文档列表 | `project?,category?,q?` |
| GET | `/api/docs/health` | 登录 | 归档健康度 | `project?` |
| GET | `/api/docs/{token}` | 登录 | 文档详情 + 正文 | — |
| GET | `/api/docs/{token}/source` | 登录 | 下载原件 | — |
| POST | `/api/docs` | 写 | 上传归档 | multipart `file,project?,category?` |
| PATCH | `/api/docs/{token}` | 写 | 改正文/标题/摘要/类别/项目 | `{content?,title?,summary?,category?,project?}` |
| DELETE | `/api/docs/{token}` | **admin** | 下架/彻底删除 | query `purge?` |

### 14.8 检索、生成与运维

| 方法 | 路径 | 鉴权 | 用途 | 请求体 / 参数 |
|---|---|---|---|---|
| GET | `/api/search` | 登录 | 知识库检索 | `q,project?` |
| POST | `/api/generate` | 写 | LLM 生成文书 | `{type,context,project}` |
| GET | `/api/template-suites` | 登录 | 可用模板套列表与默认套 | — |
| GET | `/api/templates` | 登录 | 模板清单（支持 `?suite=`，默认 `机构A`） | — |
| POST | `/api/template-suites` | admin | 新建模板套 | — |
| POST | `/api/template-suites/{suite}/templates` | admin | 上传模板到指定套（单文件上限 20MB，超限返回 413） | — |
| POST | `/api/readme/refresh` | **admin** | 全量重写索引 | — |
| POST | `/api/sync/feishu` | **admin** | 后台飞书同步 | `{project?}` |
| POST | `/api/cognee/index` | **admin** | 后台 Cognee 入库 | `{project?}` |
| GET | `/api/cognee/datasets` | 登录 | 数据集列表 | — |
| GET | `/api/dashboard` | 登录 | 仪表盘（含 `projects` / `recent` / `alerts` / `todos`，15s 缓存） | — |
| POST | `/api/ai-tone/detect` | 登录 | AI 腔调检测（单文本） | `{text,doc_type}` |
| POST | `/api/ai-tone/rewrite` | 登录 | AI 腔调改写（单文本） | `{text,doc_type,findings}` |
| POST | `/api/materials/ai-tone/detect` | 登录 | 材料级腔调检测（带项目/活动上下文） | `{text,doc_type,project,activity}` |
| POST | `/api/materials/ai-tone/rewrite` | 登录 | 材料级腔调改写 | `{text,doc_type,findings,project,activity}` |
| POST | `/api/materials/ai-tone/adopt` | 写 | 采纳改写结果并落盘 | `{choice,text,doc_type,project,activity}` |
| GET | `/api/backup/plan` | **admin** | 备份计划（项目清单 / 估算） | `projects?,skip_top?` |
| GET | `/api/backup/remote` | **admin** | 远端存储状态 | — |
| POST | `/api/backup/run` | **admin** | 触发备份 | body 可空 |
| GET | `/api/backup/runs` | **admin** | 备份历史 | `limit` |
| GET | `/api/backup/status` | **admin** | 备份状态 | — |

> 备份接口一律 `require_admin`：**只用 Web 登录会话**，API Key（含 admin 的）
> 会被 403 挡掉 —— 它们会列出全部项目的文件清单、云端目录与服务端路径，
> 按「管理接口不认 Key」的统一规则处理。2026-12-12 之前这五个端点只挂了
> `current_user`/`require_write`，editor 的会话或任意 Key 都能读，属于实现漏挂。

### 14.9 v3 新增端点（现场速记、督导审阅、验收包、飞书现场与质量账本）

| 方法 | 路径 | 鉴权 | 用途 | 请求体 / 参数 |
|---|---|---|---|---|
| GET | `/api/projects/{name}/export-pack` | 登录 | 导出整项目评估验收包 ZIP（含《00-项目材料完备度自评报告.md》） | — |
| GET | `/api/projects/{name}/activities/{dirname}/workflow` | 登录 | 查询活动督导审阅状态与批注历史 | — |
| POST | `/api/projects/{name}/activities/{dirname}/workflow` | 写 / **admin** | 督导审阅流转（`submit` 可传 `ai_precheck=true` 触发 AI 预审；`request_changes` 触发飞书提醒） | `{action,comment?,ai_precheck?}` |
| GET | `/api/projects/{name}/activities/{dirname}/field-notes` | 登录 | 读取活动一线现场速记列表 | — |
| POST | `/api/projects/{name}/activities/{dirname}/field-notes` | 写 | 追加活动一线现场速记（自动反哺 LLM 写作） | `{text,source?,tag?}` |
| GET | `/api/template-suites/{suite}/schema` | 登录 | 查询模板套 `suite.yaml` 配置、校验结果与占位符清单 | — |
| GET | `/api/admin/llm-metrics` | **admin** | LLM 调用质量、耗时与自检分汇总 | `days`（默认 30） |
| GET | `/api/admin/ai-tone/feedback` | **admin** | 去 AI 味采纳率与高误报候选规则汇总（受控进化审批依据） | `days`（默认 30） |
| GET | `/api/feishu/binding` | 登录 | 查询当前用户已绑定的飞书 `open_id` | — |
| POST | `/api/sw/feishu/bind-token` | **admin / 受信桥接** | 为未绑定飞书用户签发 15 分钟一次性绑定 token | `{open_id,tenant_key?}` |
| POST | `/api/feishu/bind` | **仅 Web** | 绑定当前用户与飞书 `open_id`（普通用户须传一次性 `token`，裸 `open_id` 仅限 admin；抢绑他人返回 409） | `{token?\|open_id?,tenant_key?}` |
| DELETE | `/api/feishu/binding` | **仅 Web** | 解绑飞书 `open_id` | `open_id?` |
| POST | `/api/sw/feishu/login-token` | **admin / 受信桥接** | 为已绑定且启用的飞书用户签发 60 秒一次性 Web 免登票据（未绑定/禁用返回 403） | `{open_id}` |
| POST | `/api/feishu/login-by-token` | 公开 | 单次消费免登票据换取 7 天 Web 会话（过期/重放返回 401，审计 `feishu_sso_login` 不记票据明文） | `{token}` |

> 飞书事件订阅与互动卡片回调的长连接已统一归口至独立服务 `sw-bridge`，本服务不再提供 `/api/feishu/events` 与 `/api/feishu/card` 回调端点。

> `/api/sw/run` 同步新增质量防护参数与字段：纯模板填充叙事类模板缺核心正文时返回 `incomplete_content: true` 与 `warnings`，传 `strict_content: true` 则返回 `400 INCOMPLETE_CONTENT` 拒落盘；活动编号机构前缀或立项月与项目规则不一致时自动写入 `warnings`；写作类任务自动附带轻量 `ai_tone` 检测提示。  
> `/api/sw/run` 支持可选参数 `extra_instructions`（社工口语补充要求，透传至 LLM Prompt）与 `auto_backup: true`（覆盖前自动备份旧版至活动 `.trash/` 并返回 `backup_path`，配合 `POST /api/copilot/undo` 一键恢复）。  
> `POST /api/projects/{name}/activities/{dirname}/upload` 支持可选表单参数 `overwrite=true`（同名文件覆盖前按「相同内容去重 + 10 分钟冷却合并 + 单文件最多保留 3 份」策略自动备份至 `.trash/`，返回 `backup_path` 与可选 `backup_reused: true`，供桌面端 WPS/Word 修改后静默回传与一键撤回）。  
> `engine/feishu_client.py::resolve_app_credentials()` 按 **环境变量 > 管理员 Web 凭据（`user_credentials`） > `config/api.yaml`** 顺序解析直连飞书 OpenAPI 凭据；若遇到 `code=99992361 (open_id cross app)`，服务端会返回明确中文排查提示（请使用与绑定 `open_id` 所属机器人 `sw-bridge` 一致的 App ID / App Secret）。  
> 受信桥接（如 `sw-bridge`）持 `admin` API Key 携带 `X-Feishu-Open-Id: ou_xxx` 时，自动按 `user_feishu_bindings` 切换为对应飞书社工的真实身份与项目权限（未绑定返回 403），`auth_type` 记为 `feishu_bridge`；所有 `require_web_session` / `require_admin` 接口均按 `auth_type == "session"` 白名单校验，统一拒绝 `api_key` 与 `feishu_bridge`。  
> `/api/ai-tone/detect` 与 `/api/materials/ai-tone/detect` 支持 `use_decision: true` 开启决策模型二次过滤规范政务表述误报。

### 14.10 人员通讯录（`/api/people*`）

详细权限矩阵、字段分级、导入模板与隐私约束见 [`人员通讯录使用说明.md`](人员通讯录使用说明.md)。所有列表/详情默认只返回脱敏手机号，查看明文须走 `POST /api/people/{person_id}/reveal`；无项目归属人员属于「公共库」；预留 `sensitive` 槽位当前版本不读写不导出。

| 方法 | 路径 | 鉴权 | 用途 | 请求体 / 参数 |
|---|---|---|---|---|
| GET | `/api/people` | 登录 | 列表与检索（按项目范围裁剪，越权不可见） | `q?,category?,tag?,status?,project?,building?,overdue?,follow_due?,mine?,sort?,limit?,offset?` |
| GET | `/api/people/stats` | 登录 | 统计汇总（待跟进/超期仅 editor/admin 返回） | `overdue?`（默认 30） |
| GET | `/api/people/by-activity` | 登录 | 按活动查询关联人员 | `project,activity` |
| GET | `/api/people/export` | **admin（仅 Web）** | 导出 CSV（公式注入防护 + `no-store` + 审计） | `status?`（默认 `active`） |
| POST | `/api/people/import` | **仅 Web（editor/admin）** | CSV/xlsx 两步导入 | multipart `file,projects?,dry_run?,on_duplicate?` |
| POST | `/api/people/merge` | 写（项目内 `write`） | 合并重复人员（保留源记录原项目归属） | `{target_id,source_ids}` |
| POST | `/api/people` | 写（项目内 `write`） | 新增人员（疑似重复返回 409 `DUPLICATE`） | `{name,category?,phone?,...,projects?,force?}` |
| GET | `/api/people/{person_id}` | 登录（无权 404） | 人员详情（viewer 仅 L1 字段） | — |
| PATCH | `/api/people/{person_id}` | 写（项目内 `write`） | 编辑人员 | 部分字段 dict |
| POST | `/api/people/{person_id}/status` | 写（项目内 `write`） | 状态变更（归档/搬离/离职/已故/恢复） | `{status,reason?}` |
| POST | `/api/people/{person_id}/reveal` | **仅 Web（editor/admin）** | 查看明文电话（`no-store` + 审计） | — |
| DELETE | `/api/people/{person_id}` | **admin（仅 Web）** | 彻底删除并级联清理（须传 `confirm=yes`） | `confirm=yes` |
| GET | `/api/people/{person_id}/notes` | 登录（editor/admin） | 查看互动记录 | — |
| POST | `/api/people/{person_id}/notes` | 写（项目内 `write`） | 追加互动记录（自动推进 `last_contact_at`） | `{content,noted_at?,next_follow_at?,activity_project?,activity_dir?,source?}` |
| PATCH | `/api/people/{person_id}/notes/{note_id}` | 写（仅本人或 admin） | 修改互动记录 | `{content}` |
| POST | `/api/people/{person_id}/activities` | 写（项目内 `write`） | 关联活动 | `{project,activity_dir,role?}` |
| DELETE | `/api/people/{person_id}/activities` | 写（项目内 `write`） | 取消活动关联 | `project,activity_dir` |

### 14.11 垂直业务 Copilot（`/api/copilot/*`）

面向非技术一线社工的对话即入口（Chat-First）后端：零新增第三方依赖纯 Python Tool-Calling Agent Loop，直接复用用户级 LLM 凭据、RBAC 权限与 `llm_metrics`。详见 [`copilot-服务端改造方案.md`](copilot-服务端改造方案.md)。

| 方法 | 路径 | 鉴权 | 用途 | 请求体 / 参数 |
|---|---|---|---|---|
| GET | `/api/copilot/sessions` | 登录 | 查询当前用户的 Copilot 对话会话列表 | `limit?`（默认 30） |
| POST | `/api/copilot/sessions` | 登录 | 新建会话 | `{title?,active_project?,active_activity?}` |
| GET | `/api/copilot/sessions/{session_id}` | 登录（仅本人/admin） | 获取会话详情与历史消息 | — |
| DELETE | `/api/copilot/sessions/{session_id}` | 登录（仅本人/admin） | 删除会话 | — |
| GET | `/api/copilot/suggestions` | 登录 | 基于用户真实待办动态返回最多 3 条开场快捷气泡 | — |
| GET | `/api/copilot/my-skill` | 登录 | **只读**查看本人隔离的 Copilot Skill 画像、版本与进化记录（固定 `editable: false`，暂不开放普通用户修改；仅管理员可通过 `/api/admin/users/{uid}/copilot-skill/*` 重置或开关进化） | `limit?`（默认 20） |
| POST | `/api/copilot/chat` | 登录 | 对话主入口（内置三层护栏与正常轮次双轨自进化；`stream: true` 默认 SSE，事件：`session`/`status`/`tool_start`/`tool_done`/`card`/`delta`/`done`/`error`；`stream: false` 返回 JSON） | `{message,session_id?,active_project?,active_activity?,stream?}` |
| POST | `/api/copilot/actions/{action_id}/confirm` | 登录（仅本人/admin） | 确认或取消高风险操作（`submit_review`/`create_activity`/`delete_file`；已处理返回 409） | `{decision:"confirm"|"cancel"}` |
| POST | `/api/copilot/undo` | 写 | 从活动 `.trash/` 备份原子恢复覆盖前旧版 | `{project,activity,backup_path,target_path}` |

### 14.12 桌面客户端日志、安全远程调试与自动更新（`/api/client/*`、`/api/sw/client-*`、`/api/public/desktop/*`）

| 方法 | 路径 | 鉴权 | 用途 | 请求体 / 参数 |
|---|---|---|---|---|
| POST | `/api/client/logs` | 登录 | 接收客户端自动上报的脱敏日志（单批 ≤ 100 条） | `{client_id,app_version?,os_info?,entries:[{level,category,message,detail?}]}` |
| GET | `/api/sw/client-logs` | **admin** | 检索客户端上报日志（支持 Web 会话或 admin API Key） | `client_id?,level?,category?,limit?` |
| GET | `/api/client/debug/poll` | 登录 | 客户端主动轮询白名单诊断指令并上报心跳 | `client_id,app_version?,os_info?` |
| POST | `/api/client/debug/report/{command_id}` | 登录 | 回传诊断指令执行结果 | `{status:"done"|"failed",result}` |
| POST | `/api/sw/client-debug/dispatch` | **admin** | 下发白名单指令（仅 `dump_logs`/`health_check`/`reload_ui`/`check_update`） | `{client_id,command,payload?}` |
| GET | `/api/sw/client-debug/commands` | **admin** | 查看近期诊断指令与在线客户端心跳 | `client_id?,limit?` |
| GET | `/api/client/events/poll` | 登录 | 桌面客户端轮询实时业务提醒（飞书速记、督导驳回、审批通过、待审卡片）并消费已读 | `limit?`（默认 10） |
| GET | `/api/public/desktop/latest.json` | 公开 | Tauri 2 Updater 更新清单（无更新返回 204） | — |
| GET | `/api/public/desktop/download/{filename}` | 公开 | 下载已签名安装包或 `.sig`（严格防目录穿越） | — |

---

## 15. 官方参考 Skill（独立文件，在线免鉴权获取）

官方参考 Skill 已拆分为独立文件 [`docs/SKILL.md`](SKILL.md)，客户端/AI Agent 可直接免鉴权下载使用（无需复制粘贴本说明中的长文本）：

- 仓库路径：`docs/SKILL.md`
- 在线接口：`GET /api/public/skill.md`（别名：`GET /api/sw/skill`，返回 `text/markdown; charset=utf-8`）
- 能力自描述入口：`GET /api/sw/capabilities` 返回体的 `docs.skill`

```bash
curl -fsSL https://<host>/sw-api/api/public/skill.md -o SKILL.md
```

