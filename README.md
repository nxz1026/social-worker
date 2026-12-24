<p align="center">
  <img src="landing/_shots/desktop-fold.png" alt="社工工作台" width="880">
</p>

<h1 align="center">social-worker · 社工工作台（v5）</h1>

<p align="center">
  一线社工的<b>全流程活动材料生产线</b>、<b>机构管理驾驶舱</b>、<b>垂直业务 AI 副驾（Copilot）</b>与 <b>Agent-First 业务后端</b>：<br>
  项目书进，现场采集反哺写作，WPS/飞书深度融合，督导在线审阅，整项目验收包一键出。
</p>

<p align="center">
  <img alt="Python" src="https://img.shields.io/badge/Python-3.14-3776AB?logo=python&logoColor=white">
  <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white">
  <img alt="PostgreSQL" src="https://img.shields.io/badge/PostgreSQL-18%20%2F%20pgvector-4169E1?logo=postgresql&logoColor=white">
  <img alt="endpoints" src="https://img.shields.io/badge/API-157%20%E4%B8%AA%E8%B7%AF%E5%BE%84%20%2F%20188%20%E4%B8%AA%E6%93%8D%E4%BD%9C-blue">
  <img alt="architecture" src="https://img.shields.io/badge/version-v5%20%E5%B7%A5%E4%BD%9C%E5%8F%B0%E4%B8%8E%20AI%20%E5%89%AF%E9%A9%BE-1d6f5e">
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

| **UI v5 工作台与统计口径对齐** | 全新扁平导航与 Jade Studio 设计系统（亮/暗双主题），统一 **3-Tab 项目空间** 与 **3-Tab 活动工作台**（材料清单/现场速记/参与人员），SVG 进度环统一按真实 `activity_complete/activity_total` 口径计算（空活动标「未开始（空活动）」，未签字 `partial` 不计入 `effective_ok_count`）；前后端双重过滤隐藏 `_llm/`、`_*`、`.md`、`activity.yaml`、`scores.json`、`~$*`、`*.bak*` 等内部与摘要文件 |
| **垂直业务 Copilot、三层护栏与用户隔离自进化 Skill** | 宽屏右侧常驻可收起 AI 助手侧边栏 + `#/copilot` 全屏页（SSE 流式 Tool Calling）；**三层约束治理**（代码护栏 [`engine/llm_guardrails.py`](engine/llm_guardrails.py) 0-LLM 拦截高敏 PII/注入/越界 + Prompt 边界隔离 + 运行时业务 Skill [`config/copilot_skills.yaml`](config/copilot_skills.yaml)）；**按 `user_id` 严格隔离的双轨自进化 Skill**（[`engine/copilot/user_skills.py`](engine/copilot/user_skills.py) + `migrations/010`，实时 0-LLM 规则学习 + 每 5 轮异步 LLM 反思，普通用户仅只读 `editable: false`，仅管理员可重置或开关） |
| **M2 Office/WPS + 飞书深度融合** | 配合 Windows 桌面端 `v0.3.0`：WPS/Word 本地打开与保存静默自动回传、`WPS 编辑中` 实时占用徽标、一键转换并打印 PDF、拖拽上传、满意度与参与人员 `.xlsx` 双向同步（`openpyxl`）、**发到飞书**（自动回退管理员 Web 凭据并翻译 `99992361` 跨应用报错）、**导入飞书妙记**（自动脱敏手机号/拦截证件号）、`desktop_events` 事件总线（飞书速记/督导驳回/审批通过桌面通知） |
| **覆盖备份防膨胀与智能整理** | [`api/services/activity_files.py`](api/services/activity_files.py) 统一覆盖备份策略：**相同内容 `sha256` 去重 + 10 分钟编辑会话冷却合并（返回 `backup_reused: true`）+ 单文件最多保留最近 3 份自动裁剪**（AI 覆盖最多 5 份，不碰手动软删子目录）；[`engine/tidy.py`](engine/tidy.py) 升级散落图片语义归类（发票 `12-` / 物资 `10-` / 通知截图与海报 `13-` / 现场照片 `11-`）并优先复用已有同前缀编号目录 |
| **客户端运维闭环与凭据源统一** | 内置桌面端自动脱敏日志上报（`client_logs`）、白名单安全远程诊断指令（`dump_logs`/`health_check`/`reload_ui`/`check_update`）与 Ed25519 自动更新源（`/api/public/desktop/*`）；[`api/user_creds.py`](api/user_creds.py) 统一探测 `os.environ`、`config/api.yaml`、`kb-vector/.env` 与 `~/.config/ima/`，个人中心如实展示生效状态 |
| **管理驾驶舱与整项目验收包** | `GET /api/dashboard` 聚合项目进度、预算总额、结项倒计时与督导通过数，自动产出三类预警；`GET /api/projects/{name}/export-pack` 流式打包整项目验收包 ZIP，并自动生成《`00-项目材料完备度自评报告.md`》 |
| **高可用工程底座与安全加固** | [`api/db.py`](api/db.py) 提供零额外依赖的线程安全 PostgreSQL 连接池与带咨询锁的编号 SQL 迁移（`migrations/001`–`010`）；全站落盘统一采用 [`engine/common.py`](engine/common.py) 同目录原子写（`atomic_write_text/bytes`）；Web 会话守卫按 `auth_type == "session"` 白名单拦截 `api_key`/`feishu_bridge` 越权；[`deploy.sh`](deploy.sh) 内置部署前资产门禁、快照备份、静态目录递归权限修复与失败自动回滚；[`Dockerfile.tenant`](Dockerfile.tenant) 内置 LibreOffice 与完整运行配置 |

---

## 三、目录结构

```text
social-worker/
├── .github/workflows/   # CI 门禁（Node 24 actions/v7 + ruff + pytest + scripts/stats.py）
├── migrations/          # 编号 SQL 迁移（001–010：api_key / sw_tasks / feishu / llm_metrics /
│                        # ai_tone_feedback / people / copilot / client_telemetry / desktop_events / user_copilot_skills）
├── api/                 # FastAPI 应用（唯一写入仲裁）
│   ├── app.py           # 应用装配、CORS/中间件、lifespan（自动迁移 + 孤儿回收 + 释放连接池）
│   ├── db.py            # 线程安全 PG 连接池与咨询锁 SQL 迁移器
│   ├── auth.py / apikey.py / admin.py / user_creds.py
│   ├── services/        # activity_files（统一可见性过滤 + 覆盖备份防膨胀）
│   ├── routes/          # projects / activities / materials / assets / agent / copilot / client_ops /
│   │                    # feishu_field / ai_tone / people / docs / kb / backup / queue / wx / misc
│   └── shared/          # domain / agent_ops / sw_tasks / feishu_field / bg_jobs / photos / paths / audit
├── engine/              # 纯业务引擎
│   ├── copilot/         # agent / skills / user_skills（用户隔离双轨自进化）/ tools / resolver / store
│   ├── llm_guardrails.py# 三层护栏（PII 检测脱敏、提示词注入拦截、0-LLM 越界门禁）
│   ├── suites.py        # 声明式 suite.yaml 模板套加载与校验
│   ├── field_notes.py   # 活动现场速记存储（ylock）与 Prompt 格式化
│   ├── feishu_client.py # 飞书 Open API 客户端（语音转文字 / 文件上传发送 / 审阅卡片 / 99992361 中文提示）
│   ├── llm_metrics.py   # LLM 调用质量与耗时账本
│   └── ...              # activity / fill / tidy / llm / caption / checks / invoice / kb_backend / ai_tone / alert / office_convert
├── web/                 # 零构建 ESM 工作台前端（UI v5，Web 与 Tauri 2 桌面端共用）
│   └── modules/         # copilot / activity / activity-stage / activity-modals / people-activity /
│                        # projects / credentials / docs / kb / admin / shell / ui / events
├── config/
│   ├── suites/          # 内置模板套契约（益嘉仁.yaml / 昱辰.yaml / 分水自主实施.yaml）
│   ├── copilot_skills.yaml # 侧边栏运行时业务 Skill 与服务范围红线
│   └── ...              # api.yaml / tenant.yaml.sample / llm_style.yaml / ai_tone_rules.yaml / 分类词典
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

服务启动时自动执行 `migrations/001`–`010`（带 PG 咨询锁幂等执行）并回收重启前遗留的孤儿异步任务。详见 [`docs/服务器部署.md`](docs/服务器部署.md)。

> **与 Windows 桌面端（`social-worker-desktop`）的发布分工**：后端 API、数据库、LLM/Skill 与 `web/` 全部界面改动，只需在本仓 `commit + push + ./deploy.sh`，桌面端刷新即刻生效；只有修改 Rust 原生层（`src-tauri/`）、ACL 权限、托盘/右键菜单或自动更新器时，才需要在桌面端仓打 `v*` tag 触发 GitHub Actions 重编 `.exe`。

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

- **[API 使用说明](docs/API-使用说明.md)** — 全站唯一 API 文档（认证、错误码、157 个路径 / 188 个操作清单、典型工作流）
- **[人员通讯录使用说明](docs/人员通讯录使用说明.md)** — 人员档案、RBAC 与脱敏、活动联动、每日跟进提醒与飞书指令
- **[UI v5 重设计方案](docs/ui-v5-重设计方案.md)** / **[实施记录](docs/ui-v5-实施记录.md)** — 扁平导航、统一项目/活动 3-Tab 工作台与设计系统
- **[Copilot 服务端改造方案](docs/copilot-服务端改造方案.md)** / **[实施记录](docs/copilot-实施记录.md)** — 右侧 AI 助手侧边栏、Tool Calling 与确认卡片
- **[LLM 三层约束治理方案](docs/llm-三层约束治理方案.md)** / **[实施记录](docs/llm-三层约束实施记录.md)** — 代码护栏、Prompt 隔离与运行时 Skill 路由
- **[Copilot 用户隔离 Skill 与自进化方案](docs/copilot-用户隔离skill与自进化方案.md)** — 按 `user_id` 隔离画像、双轨自进化与只读保护
- **[M2 Office/WPS + 飞书深度融合方案](docs/m2-office-feishu-融合方案.md)** / **[实施记录](docs/m2-office-feishu-实施记录.md)** — 静默回传、Excel 双向同步、发到飞书、妙记导入与事件总线
- **[v4 架构瘦身与体验升级方案](docs/v4-架构瘦身与体验升级方案.md)** / **[实施记录](docs/v4-重构实施记录.md)**
- **[v3 系统性重构方案](docs/v3-系统性重构方案.md)** / **[实施记录](docs/v3-重构实施记录.md)**
- **[架构设计 v2](docs/架构设计-v2.md)** — 数据模型、权限矩阵、模块边界与设计取舍
- **[服务器部署](docs/服务器部署.md)** — 服务清单、`deploy.sh` 门禁与自动回滚、数据库与排障手册
- **[实施记录（历史）](docs/实施记录.md)** — v1/v2 版本演进里程碑与 P0–P4 审计销项
- **[照片上传协议](docs/照片上传协议.md)** — 批量/归档上传约定、三层防重与压缩规格
- **[官方参考 Skill（在线）](docs/SKILL.md)** / **[Agent Skill](skill/SKILL.md)** — 让外部 Agent 快速接入本系统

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
