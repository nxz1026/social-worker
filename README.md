<p align="center">
  <img src="landing/_shots/desktop-fold.png" alt="社工工作台" width="880">
</p>

<h1 align="center">social-worker · 社工工作台</h1>

<p align="center">
  一线社工的<b>活动材料生产线</b>与 <b>Agent-First 业务后端</b>：项目书进，整套材料出，核对完自动归档。
</p>

<p align="center">
  <img alt="Python" src="https://img.shields.io/badge/Python-3.14-3776AB?logo=python&logoColor=white">
  <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white">
  <img alt="PostgreSQL" src="https://img.shields.io/badge/PostgreSQL-18%20%2F%20pgvector-4169E1?logo=postgresql&logoColor=white">
  <img alt="endpoints" src="https://img.shields.io/badge/API-102%20%E4%B8%AA%E8%B7%AF%E5%BE%84-blue">
  <img alt="tests" src="https://img.shields.io/badge/tests-1314%20passed-brightgreen">
</p>

---

## 一、解决什么问题

社工项目最耗时的不是直接服务，而是**重复性材料生产与台账核对**：
活动前要出计划书、通知、签到表；活动后要挑照片、写图注、嵌图出简报/监督记录/总结；报账要核对决算、报销单与发票明细；收尾还要做 15 项归档核对与外部备份。

`social-worker` 把这些环节收敛成一条**确定性计算 + 受控 LLM 写作**的生产线：

```text
项目书 ──→ 拆解活动清单 ──→ 活动前：计划书 / 通知 / 签到表（自动编号）
                           活动后：照片预检上传 → 图注 + 一键配图 → 简报 / 监督记录 / 总结
                           质量控：去 AI 味检测与改写（社工公文白名单）
                           报账控：发票扫描 → 三表校验 → 明细表生成
                           收尾控：15 项核对 → ZIP 导出 / 归档 → 飞书 & Google Drive 备份
```

**核心原则**：数字（金额、编号、日期、人数、台账）全部由确定性代码计算；文字（导语、总结、图注）才交由大模型生成，且严格限定在项目已有事实与知识库范围内。

---

## 二、核心能力

| 模块 | 能力说明 |
|---|---|
| **项目与活动管理** | 解析项目书生成活动计划清单，支持 `actual_dirname` 精确/模糊配对、自动编码池、整活动 ZIP 流式导出 |
| **模板与材料生成** | 多模板套（`templates/library/<套名>`）渲染 `.docx`/`.xlsx`，支持 `captions/fill` 增量合并保留已有正文 |
| **Agent 接口（`/api/sw/*`）** | 面向 AI Agent 的标准 REST 能力：能力自述、一键生成与配图（`with_images`）、异步任务轮询（`async: true` + `/api/sw/tasks/{task_id}`）、批量执行 |
| **去 AI 味检测与改写** | 集成 [`engine/ai_tone.py`](engine/ai_tone.py) 与 `/api/ai-tone/*`，对计划书/简报/总结进行只检测、点击改写、对比采纳 |
| **照片与发票流水线** | 照片压缩、三层防重上传、自动挑图配文；发票扫描识别与明细表生成 |
| **知识库与检索** | 宿主机支持 Cognee 图谱检索；多租户 Docker 支持轻量 `pgvector` 向量检索 |
| **多端集成与自动化** | 飞书/IMA 同步、微信公众号抓取、定时对账/巡检/备份（`systemd` 11 组 service+timer） |

---

## 三、目录结构

```text
social-worker/
├── api/                 # FastAPI 应用（唯一写入仲裁）
│   ├── app.py           # 应用装配、CORS/中间件、启动迁移
│   ├── auth.py          # 登录、会话、用户管理
│   ├── apikey.py        # Bearer API Key 签发、鉴权与权限作用域
│   ├── routes/          # 按业务域拆分路由（projects / activities / materials /
│   │                    # assets / agent / ai_tone / docs / kb / backup / queue / wx / misc）
│   └── shared/          # 跨路由复用逻辑（domain / agent_ops / sw_tasks / photos / paths / audit）
├── engine/              # 纯业务引擎（项目解析、模板填充、LLM/图注、照片、发票、核对、去 AI 味）
├── web/                 # 零构建 ESM 管理工作台前端（web/modules/*）
├── landing/             # 公开主页与截图资源
├── scripts/             # CLI、巡检、备份、同步、资产验收（verify_assets.py / stats.py）
├── config/              # 默认配置、分类词典、写作风格、多租户样例
├── deploy/              # Nginx 配置与 systemd service/timer 清单
├── docs/                # 全站文档（API 使用说明、架构设计、服务器部署、实施记录）
├── skill/               # 给外部 Agent 加载的 Skill 定义（skill/SKILL.md）
└── tests/               # 单元测试与 API/资产回归测试
```

---

## 四、快速开始（开发与测试）

环境要求：Python 3.14、PostgreSQL 18（或测试用内存 SQLite）、LibreOffice（可选，用于文档预览/转换）。

```bash
# 1. 安装依赖
pip install -r requirements.txt

# 2. 运行测试（带内存 DB 跑新增/单元测试）
SOCIALWORK_DB_DSN=sqlite:///:memory: PYTHONPATH=. pytest tests/test_api_improvements.py -v

# 3. 跑全量测试与统计端点数
pytest tests/ -q
python3 scripts/stats.py
```

### Agent 调用示例

```bash
# 查询能力清单
curl -H "Authorization: Bearer sk-sw-xxx" https://<host>/sw-api/api/sw/capabilities

# 异步生成带图简报（返回 202 + task_id）
curl -X POST -H "Authorization: Bearer sk-sw-xxx" -H "Content-Type: application/json" \
  -d '{"project":"惠民项目","activity":"01-走访调研","task":"brief","with_images":true,"async":true}' \
  https://<host>/sw-api/api/sw/run

# 轮询任务状态
curl -H "Authorization: Bearer sk-sw-xxx" https://<host>/sw-api/api/sw/tasks/<task_id>
```

---

## 五、部署方式

### 1. 主站宿主机部署（systemd）

```bash
./deploy.sh    # 资产验收门禁 → 同步到 /srv/social-work → 重启服务 → 端点数校验
```

详细服务清单、定时器、凭据隔离与排障见 [`docs/服务器部署.md`](docs/服务器部署.md)。

### 2. 多租户 Docker 部署（对外交付）

对外交付其他机构时，使用独立 `app + pgvector/pgvector:pg16` Compose 栈实现进程、数据库、向量库、文件卷与凭据全隔离：

- 模板文件：`Dockerfile.tenant`、`requirements.tenant.txt`、`docker-compose.tenant.yml`、`.env.tenant.example`
- 知识库后端：设置 `KB_BACKEND=pgvector`（默认推荐 `nvidia/nemotron-3.5-embed-1b`）
- 启动示例：
  ```bash
  docker compose --env-file /home/ubuntu/social-work-ty/.env.tenant \
    -p social-work-ty -f docker-compose.tenant.yml up -d --build
  ```
- API 文档自动同步：`GET /sw-api/docs` 自动读取打包进镜像的 `docs/API-使用说明.md` 并按 `TENANT_DOMAIN` 替换主机名。
- 异地备份：使用 `scripts/backup_tenant_gdrive.sh <compose_project_name> <tenant_dir>` 导出数据库与挂载卷并推送至 Google Drive。

---

## 六、文档导航

全部文档统一在 [`docs/README.md`](docs/README.md) 索引：

- **[API 使用说明](docs/API-使用说明.md)** — 全站唯一 API 文档（认证、错误码、102 个路径清单、典型工作流）
- **[实施记录](docs/实施记录.md)** — 版本演进里程碑、变更记录与架构审计跟踪
- **[架构设计 v2](docs/架构设计-v2.md)** — 数据模型、权限矩阵、模块边界与设计取舍
- **[服务器部署](docs/服务器部署.md)** — 服务清单、`deploy.sh` 门禁、数据库与排障手册
- **[照片上传协议](docs/照片上传协议.md)** — 批量/归档上传约定、三层防重与压缩规格
- **[Agent Skill](skill/SKILL.md)** — 让外部 Agent 快速接入本系统

---

## 七、已知限制

| 限制 | 说明 |
|---|---|
| 满意度分数需手工录入 | 手写纸质满意度表不做 OCR |
| 活动目录无硬删除 API | 仅支持单文件删除（进入活动回收站可恢复） |
| 异步任务当前为内存队列 | `GET /api/sw/tasks/{task_id}` 已开放，但进程重启不持久化（见实施记录 P0/P1 改进计划） |

---

## 许可

仓库未附开源许可证，当前仅供内部研究和业务试用；商用请联系作者。
