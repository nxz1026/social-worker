<p align="center">
  <img src="landing/_shots/desktop-fold.png" alt="社工工作台" width="880">
</p>

<h1 align="center">social-worker · 社工工作台</h1>

<p align="center">
  一线社工的<b>活动材料生产线</b>：项目书进，整套材料出，核对完自动归档。
</p>

<p align="center">
  <img alt="Python" src="https://img.shields.io/badge/Python-3.14-3776AB?logo=python&logoColor=white">
  <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white">
  <img alt="PostgreSQL" src="https://img.shields.io/badge/PostgreSQL-18-4169E1?logo=postgresql&logoColor=white">
  <img alt="tests" src="https://img.shields.io/badge/tests-1256%20passed-brightgreen">
  <img alt="endpoints" src="https://img.shields.io/badge/API-101%20%E4%B8%AA%E8%B7%AF%E5%BE%84%20%C2%B7%20122%20%E4%B8%AA%E6%96%B9%E6%B3%95-blue">
</p>

---

## 解决什么问题

社工最耗时的不是直接服务，是**写材料**。一个项目要写计划书、通知、签到表，活动结束要写简报、总结、图注，报账要做决算、报销单、发票明细三套表对得上，最后还有 15 项核对和归档。

这些活 90% 是**抄数据、改日期、凑格式**，但每次都得从头来一遍。

这个工具把它们变成一条生产线：

```
项目书 ──→ 拆出活动清单 ──→ 活动前：计划书 / 通知 / 签到表
                           活动后：照片 → 简报 / 总结 / 图注
                           报账：  发票 → 三表校验 → 明细表
                           收尾：  15 项核对 → 归档 → 飞书备份
```

**你只填活动信息和拍的照片，其余由程序生成。** 数字（金额、编号、日期、计数）一律由代码计算，文字（简报正文、总结、图注）才交给大模型，并且只在你的项目资料范围内写，不会编造项目里没发生过的事。

## 谁在用

- 一线社工：不想再为一份简报改 8 遍格式
- 项目负责人：月末要交整套台账，不想再手工核对金额
- 机构管理员：要保证每个项目的材料齐、能过检查

## 看一眼效果

| 你要做 | 以前 | 现在 |
|---|---|---|
| 一场活动前的材料 | 找上次的计划书改，改 40 分钟 | 填 6 个字段，生成计划书 + 通知 + 签到表 |
| 一场活动后的简报 / 监督记录 | 从 42 张照片里挑 8 张，写导语再手动插图 | 传照片，自动挑图配文**并把照片嵌进模板**，你只改措辞 |
| 报账 | 决算、报销、发票三张表对一遍 | 三表自动校验，差异列出来 |
| 归档 | 翻清单逐项对 | 15 项核对一键跑，缺哪项直接告诉你 |

## 怎么开始

需要 Python 3.14、PostgreSQL 18、LibreOffice、Docker（跑 Cognee 检索）。

```bash
pip install -r requirements.txt
python3 -m pytest tests/ -q      # 2026-12-11 基线：1256 passed / 73 skipped
                                       # 另有 10 个模板套化前的老测试依赖生产模板，基线即红
./deploy.sh                      # 同步到生产并重启（内含两道门禁）
```

部署完在 Agent（比如 WorkBuddy）里配一个 Bearer Key 就能用：

```bash
curl -H "Authorization: Bearer sk-sw-xxx" https://<host>/sw-api/api/sw/capabilities
```

也可以直接用仓库里的 [`skill/SKILL.md`](skill/SKILL.md) 把整套能力交给任意支持 skill 的 Agent。

## 代码结构

```
api/                 FastAPI 服务（唯一写入仲裁）
  app.py             应用装配、中间件、启动迁移
  auth.py/admin.py   登录、会话、API Key；用户与审计
  routes/            端点按业务域拆分（projects / activities / materials /
                     assets / agent / docs / kb / queue / wx / misc）
  shared/            跨路由复用的业务逻辑
    photos.py        照片校验、三层去重预检、多文件与 zip 上传落盘
    agent_ops.py     一步生成、批量执行、统一检索、资料上传与软删除
    domain.py        活动/项目领域对象与权限判定
    paths.py         路径归一、越界防护、生成件覆盖保护
engine/              纯逻辑引擎（不依赖 FastAPI）
  llm.py             LLM 统一出口（门面）
  llm_client.py      模型配置、HTTP 请求、重试、JSON 解析与归一化
  llm_prompts.py     TASKS 注册表、文风解析、Prompt 组装、规则自检
  checks.py          核对报告门面
  checks_scan.py     15 项清单常量、磁盘扫描与内容校验
  project_parse.py   项目书解析门面（向后兼容 re-export）
  project_docx.py    .docx 转换、表格/段落/标签抽取
  project_fields.py  项目书字段解析、活动清单/指标拆分
  photos.py          照片压缩、去重、索引（纯逻辑）
web/                 原生 JS 单页应用（ES Module：app.js 入口 + modules/*.js；
                     core.js / admin-projects.js 等经典脚本经 window 桥接）
scripts/             运维脚本（archive / cognee / reconcile / stats 等）
tests/               pytest 回归
config/              api.yaml / llm_style.yaml（含凭据，不入库）
```

关键模块的分工：`api/shared/*` 承载 HTTP 层的校验、编排与审计，个别函数为打破循环依赖才延迟 import `app.py`；`engine/*` 是纯逻辑，不依赖 FastAPI。`engine/llm.py`、`engine/checks.py`、`engine/project_parse.py` 是门面，分别从 `llm_client`/`llm_prompts`、`checks_scan`、`project_docx`/`project_fields` 重新导出，旧导入路径保持可用。

前端公共知识库已接入 `GET /api/kb/public/search`，语义检索页在 `#/kb/search`；侧边栏「管理」分组仅管理员可见，非管理员看不到用户/审计入口。

## 适合谁、不适合谁

**适合**：用固定模板、按项目批量出材料的社会服务机构；材料要经得起检查、有追溯链的团队。

**不适合**：想找个知识库把文件全丢进去做全文检索的——那样不如直接上 Obsidian 或语雀。这个工具的立场是**文件是为办活动产生的，不是先堆着等检索**。

## 文档

> 文档按「接口 / 运维 / 设计」分类，入口见 [`docs/README.md`](docs/README.md)。
> API 文档只有一份：`docs/API-使用说明.md`。`GET /api/public/api-doc.md`、`GET /api/docs`（含租户镜像）
> 都读这个文件；改文档只改它，`./deploy.sh` 同步后对外生效。别再新建 `api-doc.md` 之类的副本。

- [文档索引](docs/README.md) — 先看这一页，再按角色找文档
- [API 使用说明](docs/API-使用说明.md) — **全站唯一 API 文档**（`/sw-api/api/public/api-doc.md` 与 `/sw-api/docs` 都直接引用本文件，不另存副本）；端点清单、错误码、认证与权限、典型工作流、模板套路径
- [照片上传协议](docs/照片上传协议.md) — 批量上传约定、三层防重复、压缩规格
- [服务器部署](docs/服务器部署.md) — 服务清单、部署流程、数据库、排障、测试凭据隔离
- [架构设计](docs/架构设计-v2.md) — 数据模型、权限矩阵、为什么这样拆
- [Agent Skill](skill/SKILL.md) — 让 Agent 学会调用这套接口
- [在线主页](https://shegong.me/)

## 已知限制

| 限制 | 说明 |
|---|---|
| 只能手工填写满意度分数 | 手写体不 OCR |
| 活动目录没有删除 API | 只能删单个文件（进回收站） |
| 部分批量操作同步完成 | `/api/sw/run` 已支持 `async: true` 后台执行并通过 `GET /api/sw/tasks/{task_id}` 轮询 |

> 端点数与测试数以 `python3 scripts/stats.py` 和 `pytest` 实际输出为准。

## 许可

仓库未附开源许可证，当前仅供内部研究和业务试用；商用请联系作者。

## 多租户 Docker 部署（对外交付）

对外交付给其他机构时，不共用宿主机的 Cognee（保留给主站与日常使用），而是按机构起独立的 `app + pgvector/pgvector:pg16` Compose 栈，实现进程、数据库、向量库、文件卷、飞书/IMA 凭据全隔离：

- **模板文件**：`Dockerfile.tenant`、`requirements.tenant.txt`、`docker-compose.tenant.yml`、`.env.tenant.example`。
- **知识库后端**：通过 `KB_BACKEND=pgvector` 切换为轻量向量检索（500 字/50 字重叠切片 + `kb_chunks` 余弦相似度），默认推荐 `nvidia/nemotron-3.5-embed-1b`（512 维）。
- **启动示例（如 `ty.shegong.me` 监听 `8011`）**：
  ```bash
  docker compose --env-file /home/ubuntu/social-work-ty/.env.tenant -p social-work-ty -f docker-compose.tenant.yml up -d --build
  ```
- **Web 入口与域名分流**：Nginx 按 `server_name` 反代（`/app/` 托管 `web/` 静态前端，`/sw-api/` 转发到对应租户端口如 `127.0.0.1:8011/`），管理界面无需带端口号，与主站 `8001` 互不冲突。
- **API 文档自动同步与租户适配**：`Dockerfile.tenant` 会把 `docs/API-使用说明.md` 打包进镜像；当配置了 `TENANT_DOMAIN` 时，`GET /sw-api/docs` 自动返回该文档并将域名替换为当前租户域名。源码仓库更新文档后，重建容器即可同步。
- **如何复用 Docker 新增下一家公司（如公司 B，端口 `8012`）**：
  1. 新建数据目录与配置：`mkdir -p /home/ubuntu/social-work-b/{state,projects,inbox,templates,credentials,pgdata}`，复制 `.env.tenant.example` 为 `.env.tenant`，修改 `APP_PORT=8012`、`TENANT_NAME=b`、`TENANT_DOMAIN=b.shegong.me`、`TENANT_DATA_DIR=/home/ubuntu/social-work-b` 及独立密钥/飞书/IMA 凭据。
  2. 一条命令拉起：`docker compose --env-file /home/ubuntu/social-work-b/.env.tenant -p social-work-b -f docker-compose.tenant.yml up -d --build`。
  3. Nginx 新增 `b.shegong.me` 反代到 `127.0.0.1:8012` 并执行 `sudo certbot --nginx -d b.shegong.me`。
- **Google Drive 终极备份**：使用 `scripts/backup_tenant_gdrive.sh <compose_project_name> <tenant_dir>` 导出 `pg_dump -Fc`（含 `pgvector` 向量）并打包挂载卷，通过 `/home/ubuntu/bin/rclone` 推送到 `shegong-drive:social-work-backups/`。

## 去 AI 味检测与改写（计划书 / 简报 / 总结）

- **引擎实现**：[`engine/ai_tone.py`](engine/ai_tone.py) 通过 `AI_TONE_DIR`（默认 `/home/ubuntu/opt/lieflat-less-ai-tone`）直接引用上游 `scripts/detect.py`，并做社工公文白名单过滤。
- **双层接口**：[`api/routes/ai_tone.py`](api/routes/ai_tone.py) 提供单点 API（`/api/ai-tone/*`）与工作台封装 API（`/api/materials/ai-tone/*`），支持“只检测、点击才改写、对比后选择采纳”。

## 2026-12-12 实施记录（API 易用性改进）

- **`captions/fill` 增量合并**：[`api/routes/materials.py`](api/routes/materials.py) 新增 `merge` 参数（默认 `true`），目标 `.docx` 已存在时保留已有正文，仅做图注与插图合并。
- **`/api/sw/run` 一键配图**：[`api/shared/agent_ops.py`](api/shared/agent_ops.py) 新增 `with_images`、`photo_sub`、`picked`、`captions` 参数，支持一次生成正文并完成配图。
- **活动目录名统一与兼容**：[`engine/activities.py`](engine/activities.py) 返回 `actual_dirname` 字段；[`api/shared/domain.py`](api/shared/domain.py) 在精确目录不存在时自动按活动名兜底匹配。
- **异步任务与轮询**：新增 [`api/shared/sw_tasks.py`](api/shared/sw_tasks.py)，`/api/sw/run` 支持 `async: true` 返回 `202` + `task_id`，`GET /api/sw/tasks/{task_id}` 开放状态轮询。
