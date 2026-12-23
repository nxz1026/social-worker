<p align="center">
  <img src="landing/_shots/desktop-fold.png" alt="社工工作台" width="880">
</p>

<h1 align="center">social-worker · 社工工作台（v3）</h1>

<p align="center">
  一线社工的<b>全流程活动材料生产线</b>、<b>机构管理驾驶舱</b>与 <b>Agent-First 业务后端</b>：<br>
  项目书进，现场采集反哺写作，督导在线审阅，整项目验收包一键出。
</p>

<p align="center">
  <img alt="Python" src="https://img.shields.io/badge/Python-3.14-3776AB?logo=python&logoColor=white">
  <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white">
  <img alt="PostgreSQL" src="https://img.shields.io/badge/PostgreSQL-18%20%2F%20pgvector-4169E1?logo=postgresql&logoColor=white">
  <img alt="endpoints" src="https://img.shields.io/badge/API-112%20%E4%B8%AA%E8%B7%AF%E5%BE%84%20%2F%20136%20%E4%B8%AA%E6%93%8D%E4%BD%9C-blue">
  <img alt="architecture" src="https://img.shields.io/badge/version-v3.2%20%E7%B3%BB%E7%BB%9F%E6%80%A7%E9%87%8D%E6%9E%84-1d6f5e">
</p>

---

## 一、解决什么问题

社工机构最耗时的往往不是直接服务，而是**重复性材料生产、现场信息断层、台账核对与结项评估整理**：
活动前要出计划书、通知、签到表；活动现场拍了照、记了零散要点；活动后要挑图、写图注、嵌图出简报/监督记录/总结；报账要核对决算、报销单与发票明细；结项评估前还要逐场做 15 项核对、督导审阅与整项目打包交付。

`social-worker` 将全流程收敛为一条**确定性计算 + 一手现场事实反哺 + 受控 LLM 写作 + 督导审阅闭环**的生产线：

```text
项目书 ──→ 拆解活动清单 ──→ ① 活动前：计划书 / 通知 / 签到表（动态多机构编号池）
                           ② 现场采：照片压缩去重 + 语音/文字速记（field_notes 一手事实）
                           ③ 活动后：图注 + 一键配图 → 简报 / 监督记录 / 总结（去 AI 味）
                           ④ 报账核：发票扫描 → 三表校验 → 明细表生成
                           ⑤ 审阅归：15 项核对 + 督导在线审阅批注 → 整项目验收包（含自评报告）
                           ⑥ 驾驶舱：临期履约/滞后/待审预警 + LLM 质量账本 + 飞书在线告警
```

**核心原则**：数字（金额、编号、日期、人数、台账）全部由确定性代码计算；文字（导语、总结、图注）交由大模型起草，且优先引用社工现场速记与项目已有事实，留给人审阅定稿。

---

## 二、核心能力全景

| **管理驾驶舱与整项目验收包** | `GET /api/dashboard` 聚合项目进度、预算总额、结项倒计时与督导通过数，自动产出三类预警（结项临期履约预警、活动开展超 7 天滞后预警、待督导审阅提醒）；`GET /api/projects/{name}/export-pack` 流式打包整项目验收包 ZIP，并自动生成《`00-项目材料完备度自评报告.md`》 |
| **声明式模板套（`suite.yaml`）** | [`engine/suites.py`](engine/suites.py) 实现双层加载（`<templates_library>/<套名>/suite.yaml` 覆盖 `config/suites/<套名>.yaml`），将机构全称、动态编码前缀、逻辑名映射、表格扩展行数从代码彻底解耦——**新增机构零 Python 代码接入**；提供 `GET /api/template-suites/{suite}/schema` 自助校验接口 |
| **防空壳与数据质量防护** | `/api/sw/run` 对叙事类模板（计划书/简报/总结/监督记录）自动校验核心正文字段，缺失时返回 `incomplete_content: true` + `warnings`，支持 `strict_content: true` 拒落盘；`engine/fill.py` 写盘后自动执行 OOXML 完整性自愈（还原 `ns1`/`ns2` 前缀、补齐 `mc:Ignorable` 声明、按 ECMA-376 规范重排 `<w:pPr>`/`<w:rPr>`/`<w:tcBorders>`）并保护页眉独立 `<w:tab/>`；自动校验活动编号机构前缀与立项月是否串号、`项目社工人数` 精确推导数字；满意度类表单自动取纯活动日期、计划书自动按 `project.yaml` 指标折算单期预算上限并注入项目申报书冷化材料 |
| **多文风写作与骨架覆盖** | [`engine/llm_prompts.py`](engine/llm_prompts.py) 的 `TASKS` 注册表配合 [`config/llm_style.yaml`](config/llm_style.yaml) 提供 4 种文风（`务实` 默认 / `平实` / `党建` / `轻松活泼`），每种挂 `engine/llm_styles/<文风>/` 下真实样例做 few-shot；文风可用 `schema` / `rules` 按 task 改写骨架（`轻松活泼` 把简报换成「先给画面 → 过程顺叙 → 意象收束」并放宽到 700 字）；`GET /api/sw/capabilities` 的 `llm.styles` 与 Web 端下拉自动同步 |
| **4 阶段引导、Bento 工作台与督导审阅闭环** | Web 前端升级为 5 区 Bento 工作台（今日工作台 / 项目空间 / 知识中心 / 模板与自动化 / 个人中心 + AI 看板与审计），顶栏支持 `/` 快捷键**双模式 Spotlight 检索**（`项目活动检索` 查进度/目录/预警 + `知识库检索`）；活动详情页采用 4 阶段进度条 + 渐进式工具栏（5 个高频操作 + `更多工具` 折叠菜单），生成弹窗按项目套件自动路由模板、支持 `llm.styles` 文风下拉与 `/api/sw/run` 异步队列进度轮询；普通社工个人中心隐藏底层模型/密钥配置卡与运维菜单，仅管理员可见 |
| **现场采集与飞书集成** | [`engine/field_notes.py`](engine/field_notes.py) 并发安全存储现场速记并作为最高优先级一手事实注入 Prompt；[`engine/feishu_client.py`](engine/feishu_client.py) 封装飞书图片/语音下载与自带 `speech_to_text` 语音识别；提供 `/api/feishu/*` 回调与绑定接口，同时可与独立长连接桥接 `sw-bridge` 无缝对接 |
| **飞书日历同步** | [`api/shared/calendar_sync.py`](api/shared/calendar_sync.py) 实现 Google + 飞书双写模式：飞书同步独立于 Google backend，支持幂等更新（`+update` 而非重复 `+create`）；全天事件自动处理时区格式；可通过 `SW_FEISHU_CAL_SYNC` 环境变量单独控制开关；状态持久化至 `.calendar_sync.json` |
| **Agent 接口与 PG 异步队列** | `/api/sw/*` 提供能力自述（含 `git_sha` / `started_at`）、一步生成配图、批量执行（`POST /api/sw/batch` 支持 `check` / `generate` / `readme` / `backfill_code` / `tidy` / `upload` 6 动作与 `dry_run` 预演）；[`api/shared/sw_tasks.py`](api/shared/sw_tasks.py) 生产环境持久化至 PostgreSQL `sw_tasks` 表，支持 `stage`/`percent` 进度、启动孤儿任务自动回收与超时收敛 |
| **模型兜底、自研去 AI 味与质量账本** | `decision_llm` 3 层兜底（接入 15 项不适用判定、督导提交 AI 预审门禁与去 AI 味误报过滤）、[`engine/kb_backend.py`](engine/kb_backend.py) 3 层兜底（`pgvector` 连接池 / `kb-vector`（Cognee HTTP 兼容，New API `bge-m3` 主向量 + 本地 ONNX `bge-small-zh-v1.5` 兜底，[`scripts/cognee.py`](scripts/cognee.py) 全链路纯 HTTP、无 `docker exec` 与图谱建图依赖）/ 关键词检索）、100% 自主可控去 AI 味规则库（[`config/ai_tone_rules.yaml`](config/ai_tone_rules.yaml) + `ai_tone_feedback` 受控进化）；[`engine/llm_metrics.py`](engine/llm_metrics.py) + `GET /api/admin/llm-metrics`；[`engine/alert.py`](engine/alert.py) 7 节点飞书告警 |
| **高可用工程底座与安全加固** | [`api/db.py`](api/db.py) 提供零额外依赖的线程安全 PostgreSQL 连接池与带咨询锁的编号 SQL 迁移（`migrations/001`–`005`）；全站落盘统一采用 [`engine/common.py`](engine/common.py) 同目录原子写（`atomic_write_text/bytes`）消除 `.tmp` 并发竞态；Web 会话守卫采用 `auth_type == "session"` 白名单拦截 `api_key`/`feishu_bridge` 越权，飞书回调默认 fail-closed 且防抢绑；[`deploy.sh`](deploy.sh) 内置部署前资产门禁、代码快照备份、静态目录递归权限修复与健康检查失败自动回滚；[`Dockerfile.tenant`](Dockerfile.tenant) 内置 LibreOffice 与完整运行配置 |

---

## 三、目录结构

```text
social-worker/
├── .github/workflows/   # CI 门禁（ruff + pytest + scripts/stats.py）
├── migrations/          # 编号 SQL 迁移（001–005：api_key / sw_tasks / feishu / llm_metrics / ai_tone_feedback）
├── api/                 # FastAPI 应用（唯一写入仲裁）
│   ├── app.py           # 应用装配、CORS/中间件、lifespan（自动迁移 + 孤儿回收 + 释放连接池）
│   ├── db.py            # 线程安全 PG 连接池与咨询锁 SQL 迁移器
│   ├── auth.py / apikey.py / admin.py / user_creds.py
│   ├── routes/          # projects / activities / materials / assets / agent / feishu_field /
│   │                    # ai_tone / docs / kb / backup / queue / wx / misc
│   └── shared/          # domain / agent_ops / sw_tasks / feishu_field / bg_jobs / photos / paths / audit
├── engine/              # 纯业务引擎
│   ├── suites.py        # 声明式 suite.yaml 模板套加载与校验
│   ├── field_notes.py   # 活动现场速记存储（ylock）与 Prompt 格式化
│   ├── feishu_client.py # 飞书 Open API 客户端（含 speech_to_text 语音转文字）
│   ├── llm_metrics.py   # LLM 调用质量与耗时账本
│   └── ...              # activity / fill / llm / caption / checks / invoice / kb_backend / ai_tone / alert / office_convert
├── web/                 # 零构建 ESM Bento 工作台前端
│   └── modules/         # activity / activity-stage / activity-tools / workbench-ext / projects /
│                        # project-wizard / credentials / docs / kb / admin / templates-sync / shell / events
├── config/
│   ├── suites/          # 内置模板套契约（益嘉仁.yaml / 昱辰.yaml / 分水自主实施.yaml）
│   └── ...              # api.yaml / tenant.yaml.sample / llm_style.yaml / 分类词典
├── landing/             # 公开官网（shegong.me，中英文双语 + Nginx 按 IP 自动切换）
├── scripts/             # CLI、飞书通知、巡检、备份、同步、资产验收、长连接 Worker
├── deploy/              # Nginx 配置与 systemd service/timer 清单
├── docs/                # 全站文档（索引见 docs/README.md）
├── skill/               # 外部 Agent Skill 定义（skill/SKILL.md）
└── tests/               # 单元测试、Stage 0–4 回归、文档一致性与前端语法测试
```

---

## 四、快速开始（开发与测试）

环境要求：Python 3.14、PostgreSQL 18（单元测试可用内存 SQLite）、LibreOffice（用于 `.docx/.xlsx → PDF` 在线预览）、Node.js（用于前端 ESM 语法校验）。

```bash
# 1. 安装依赖
pip install -r requirements.txt

# 2. 运行 v3 核心回归（Stage 0–4 + 仓库规范与前端语法）
SOCIALWORK_DB_DSN=sqlite:///:memory: SOCIALWORK_TASKS_DB=:memory: PYTHONPATH=. \
  pytest tests/test_stage0_infra.py tests/test_stage1_suites.py \
         tests/test_stage2_feishu_field.py tests/test_stage3_workflow_and_web.py \
         tests/test_stage4_cockpit.py tests/test_repo.py -v

# 3. 跑全量测试与统计端点数
SOCIALWORK_DB_DSN=sqlite:///:memory: SOCIALWORK_TASKS_DB=:memory: PYTHONPATH=. pytest tests/ -q
python3 scripts/stats.py
```

### 典型 API 调用示例

```bash
# 1) 查询能力清单（含 git_sha 与 started_at）
curl -H "Authorization: Bearer sk-sw-xxx" https://<host>/sw-api/api/sw/capabilities

# 2) 记录活动现场速记（写简报时自动作为最高优先级一手事实注入）
curl -X POST -H "Authorization: Bearer sk-sw-xxx" -H "Content-Type: application/json" \
  -d '{"text":"今天实到 32 位居民，张阿姨反馈剪纸活动很解压","source":"feishu_voice"}' \
  "https://<host>/sw-api/api/projects/惠民社区保障资金项目/activities/11-共治行动-第一期/field-notes"

# 3) 异步生成带图简报（返回 202 + task_id，持久化至 PG sw_tasks）
curl -X POST -H "Authorization: Bearer sk-sw-xxx" -H "Content-Type: application/json" \
  -d '{"project":"惠民社区保障资金项目","activity":"11-共治行动-第一期","task":"brief","with_images":true,"async":true}' \
  https://<host>/sw-api/api/sw/run

# 4) 轮询异步任务（含 stage / percent / status）
curl -H "Authorization: Bearer sk-sw-xxx" https://<host>/sw-api/api/sw/tasks/<task_id>

# 5) 一键导出整项目评估验收包 ZIP（内含 00-项目材料完备度自评报告.md）
curl -L -H "Authorization: Bearer sk-sw-xxx" \
  -o 验收包.zip "https://<host>/sw-api/api/projects/分水惠和（自主实施）/export-pack"
```

---

## 五、部署方式

### 1. 主站宿主机部署（systemd）

```bash
./deploy.sh            # 资产与 suite.yaml 门禁 → 代码快照备份 → 同步至 /srv/social-work
                       # → 递归修复 web/landing 权限 → 重启服务 → 路由健康校验（失败自动回滚）
./deploy.sh --dry-run  # 预演同步清单，不触生产
```

服务启动时自动执行 `migrations/001`–`006`（带 PG 咨询锁幂等执行）并回收重启前遗留的孤儿异步任务。详见 [`docs/服务器部署.md`](docs/服务器部署.md)。

### 2. 多租户 Docker 部署（对外交付）

对外交付其他机构时，使用独立 `app + pgvector/pgvector:pg16` Compose 栈实现进程、数据库、向量库、文件卷与凭据全隔离：

- 模板文件：`Dockerfile.tenant`（已打包 `migrations/` 与 `config/suites/`）、`requirements.tenant.txt`、`docker-compose.tenant.yml`、`.env.tenant.example`
- 启动示例：
  ```bash
  docker compose --env-file /home/ubuntu/social-work-ty/.env.tenant \
    -p social-work-ty -f docker-compose.tenant.yml up -d --build
  ```
- 异地备份：使用 `scripts/backup_tenant_gdrive.sh <compose_project_name> <tenant_dir>` 导出数据库与挂载卷并推送至 Google Drive。

---

## 六、文档导航

全部文档统一在 [`docs/README.md`](docs/README.md) 索引：

- **[API 使用说明](docs/API-使用说明.md)** — 全站唯一 API 文档（认证、错误码、112 个路径清单、典型工作流）
- **[人员通讯录使用说明](docs/人员通讯录使用说明.md)** — 人员档案、RBAC 与脱敏、活动联动、每日跟进提醒与飞书指令
- **[v3 系统性重构方案](docs/v3-系统性重构方案.md)** — Stage 0–4 五阶段架构与产品升级总方案
- **[v3 重构实施记录](docs/v3-重构实施记录.md)** — Stage 0–4 逐步实施日志、生产端到端实测记录与修订留痕
- **[架构设计 v2](docs/架构设计-v2.md)** — 数据模型、权限矩阵、模块边界与设计取舍
- **[服务器部署](docs/服务器部署.md)** — 服务清单、`deploy.sh` 门禁与自动回滚、数据库与排障手册
- **[实施记录（历史）](docs/实施记录.md)** — v1/v2 版本演进里程碑与 P0–P4 审计销项
- **[照片上传协议](docs/照片上传协议.md)** — 批量/归档上传约定、三层防重与压缩规格
- **[Agent Skill](skill/SKILL.md)** — 让外部 Agent 快速接入本系统

---

## 七、已知限制

| 限制 | 说明 |
|---|---|
| 满意度分数需手工录入 | 手写纸质满意度表不做 OCR |
| 活动目录无硬删除 API | 仅支持单文件删除（进入活动回收站可恢复） |
| 飞书长连接单应用独占 | 若已部署独立长连接桥接 `sw-bridge`，建议通过 `sw-bridge` 调本机 HTTP API，勿与 Webhook 混用 |

---

## 许可

仓库未附开源许可证，当前仅供内部研究和业务试用；商用请联系作者。
