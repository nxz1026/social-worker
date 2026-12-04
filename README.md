# social-worker · 社工工作台

> **仓库描述 / Repository description**
>
> 中文：一线社工的活动材料生产线——从项目书拆出活动清单，活动前生成计划书、通知、签到表，活动后把现场照片变成简报、总结与图注，报账做三表校验，最后归档与飞书备份。
>
> English: An activity-driven document production line for frontline social workers — turn a project application into an activity plan, generate pre-event documents, turn photos into briefs and captions, reconcile reimbursement tables, and archive everything and back it up to Feishu.

一线社工的**活动材料生产线**：输入少量信息 → 出整套材料 → 归档。

不是知识库。核心链路是「项目 → 活动 → 材料」，检索是副产品。

## 一句话流程

```
项目书 → 建项目 → 拆活动清单 → 按指标建活动目录
                                      ↓
活动前：填活动信息 → 生成计划书 / 通知 / 签到表
活动后：传照片     → 生成简报 / 总结 / 图注
报账：  传发票     → 三表校验（决算 = 报销 = 发票）→ 生成明细表
收尾：  15 项核对  → 归档 → 飞书备份
旁路：  共享资料 / 公众号推文 → 公共知识库（只读检索）
随身：  每日 21:40 → 必要文档单向备份到 IMA（只推不删）
```

## 为什么不是知识库

早期版本是「飞书丢文件 → 自动分类 → 转 md → 建索引」，结果**归档完就不再打开**。
现在改成活动驱动：文件是为办活动产生的，不是先堆着等检索。

## 仓库结构

```
social-worker/
├── api/
│   ├── app.py              FastAPI 实例、CORS、异常处理、路由挂载（467 行）
│   ├── deps.py             认证依赖与权限校验（current_user / require_admin / check_project）
│   ├── auth.py             账号、会话、登录限速、API Key 管理
│   ├── admin.py            用户 CRUD、踢会话、审计查看（仅 admin）
│   ├── state.py            配置派生常量 + 进程内缓存
│   ├── errors.py           ApiError（机器可读错误码）
│   ├── apikey.py           API Key 认证（sk-sw- 前缀，sha256）
│   ├── keysafe.py          Key 明文加密（AESGCM，密钥单独 0600 文件）
│   ├── settings.py         配置加载（唯一配置来源）
│   ├── status.py           文档状态推导
│   ├── shared/             跨域共用的纯逻辑
│   │   ├── paths.py            路径归一、越界防护、生成件覆盖保护
│   │   ├── domain.py           项目/活动定位、编号、模板解析
│   │   ├── audit.py            审计写入与脱敏
│   │   ├── delivery.py         交付完整性判断
│   │   └── parse.py            布尔解析
│   └── routes/             按业务域拆分的端点
│       ├── projects.py         项目 CRUD、建项目、活动清单、核对、编号
│       ├── activities.py       建活动目录、按指标拆分、改名、详情
│       ├── materials.py        核对、索引、模板填充、LLM 生成、图注
│       ├── assets.py           附件、上传下载、发票、照片、满意度、回收站
│       ├── agent.py            /api/sw/* Agent 接口
│       ├── docs.py             /api/docs/* 文档归档与检索
│       ├── kb.py               /api/kb/public/* 知识库（只读）+ 入库 ingest / text-ingest
│       ├── wx.py               /api/wx/* 公众号抓取：队列 + 设置 + 手动触发
│       ├── queue.py            /api/wx/queue* 待抓 URL 队列
│       └── misc.py             检索、生成、模板、飞书同步、Cognee、仪表盘
├── engine/             业务逻辑，不依赖 FastAPI
│   ├── projects.py         项目主数据读写
│   ├── project_parse.py    项目书 docx/pdf/md → 项目 yaml（抓不到留空 + warnings）
│   ├── activities.py       按 indicators 拆活动、建目录
│   ├── activity.py         项目 yaml + activity.yaml + 用户输入 → 填充数据
│   ├── coding.py           编号生成 CDYJR{年}{月:03d}-C-{类型}{活动年}{月}{流水}
│   ├── ingest.py           活动包归档入库
│   ├── fill.py             模板占位符填充（只接数据，不调 LLM）
│   ├── llm.py              LLM 唯一出口（角色 + 文风样例 + facts 骨架）
│   ├── grounding.py        LLM 生成前「冷化」：注入项目资料与知识库事实
│   ├── checks.py           活动 15 项核对
│   ├── project_checks.py   项目 19 项核对
│   ├── invoice.py          发票解析、三表金额校验
│   ├── caption.py          挑图 + 生成图注
│   ├── markdown.py         docx/xlsx/pdf → Markdown
│   ├── readme.py           活动/项目索引 md
│   ├── cognee_index.py     图谱入库
│   ├── office_convert.py   Office → PDF（Web 预览，本机 LibreOffice）
│   ├── photos.py           照片批量上传：压缩、归档、防重复、索引拼图
│   ├── plan_parse.py       从已有计划书解析环节 / 困难 / 物资
│   ├── plan_sheet.py       计划书-填写表.xlsx ↔ fill 的 data dict
│   ├── tidy.py             活动目录自动整理（判定复用 checks）
│   ├── ylock.py            activity.yaml 互斥读写
│   └── llm_styles/         文风样例（务实 / 平实 / 党建）
├── scripts/            运维与归档脚本
│   ├── scan-inbox.py       飞书未分类 → 分类 → 转 md → 归档 → 建图
│   ├── reconcile.py        vault md 是索引源（Obsidian 已停用，vault 仅服务 Cognee/飞书/台账）
│   ├── wx_news_job.py      消费 URL 队列 → 逐条入库（09:10 / 21:10 定时）
│   ├── wx_news.py          单篇推文 → markdown（桌面 UA 抓取 + 图片 OCR + #tags）
│   ├── wx_ingest.py        链接 → 入库，供 /api/kb/public/ingest
│   ├── text_ingest.py      正文直传 → 入库，供 /api/kb/public/text-ingest
│   ├── ima_sync.py         必要文档单向备份到 IMA（路径+名+字节数对账，不删）
│   ├── archive.py          一条命令归档（对外唯一入口）
│   ├── verify_assets.py    资产验收门禁（模板 + 项目样本，跳过算失败）
│   ├── stats.py            端点数 / 测试数现取
│   ├── manifest.py         台账读写（锁 + 原子写）
│   ├── retry.py            可重试调用统一封装（指数退避）
│   ├── error_queue.py      错误队列（state/errors/，不静默失败）
│   ├── notify.py           飞书通知统一出口
│   ├── satisfaction.py     满意度：列照片录分 → 统计填汇总表
│   └── …                  生成 / 校验 / 转换类脚本
├── config/
│   ├── api.yaml            API 配置（LLM、PG DSN；不进 git）
│   ├── config.yaml         部署根目录 / 容器名 / 保留天数（审计 90、cognee 流水账 30）
│   ├── llm_style.yaml      文风规则
│   ├── category_keywords.yaml / rule_weights.yaml   分类规则层
│   ├── image_policy.yaml   图片处置策略（ocr / vision / archive_only）
│   ├── project_aliases.yaml / entities.yaml         项目别名与实体
│   ├── excluded_templates.txt不参与生成与校验的模板
│   ├── feishu-flow.yaml.example / notify.yaml.example / wechat-news.yaml.example
│   └── server_endpoint.txt 对外地址（不进 git）
├── landing/            对外主页（纯静态、零外部请求；发版 = rsync 到 /srv/social-work/landing）
├── deploy/nginx/       对外站点脚本与域名站模板（apply-home.sh / patch_dsh_web.py / shegong.me.conf）
├── templates/library/  18 个模板，占位符统一 {{字段}} 格式
├── projects/           项目资料（不入库）
├── web/                Web 管理界面（纯原生 JS，含公共知识库页）
├── skill/              Agent skill（SKILL.md + api.sh + enabled-skills.yaml）
├── deploy/systemd/     systemd 用户单元（api / readme / feishu / audit / reconcile / scan / cognee-prune / wx-news / ima-sync）
├── tests/              pytest 用例
├── docs/               接口 / 部署 / 架构 / 照片协议 4 份
├── deploy.sh           同步到生产并重启（含路由数 + 资产验收两道门禁）
├── Dockerfile          Cognee 镜像 + OCR / PDF 依赖（钉 digest）
├── docker-compose.yml  Cognee
└── requirements.txt    直接依赖（Python 3.14 锁定）
```

## 任务闭环

| # | 输入 | 输出 |
|---|---|---|
| T0 立项 | 项目书（docx / pdf / md） | 项目 yaml + 按指标建好的活动目录 |
| T1 活动前 | 活动信息表单 | 计划书、活动通知、签到表、物资清单、预算表 |
| T2 活动后 | 现场照片 | 简报、总结报告、满意度汇总表、图注 |
| T3 报账 | 发票 | 决算表、报销单、发票明细表（含三表校验） |
| T4 归档 | — | 15 项核对 + 归档目录 + 飞书备份 |
| T5 公共知识库 | 共享资料 / 公众号推文（链接或正文） | 只读检索入口（Web + API），每天 09:10 / 21:10 消费队列 |
| T6 随身备份 | 项目/活动必要文档 | IMA 知识库副本，每天 21:40 兜底一次（只推不删） |

**覆盖保护**：`/api/sw/run` 目标文件已存在、且活动 `status` 为 `reviewed`/`signed`/`edited`/`imported`
时返回 409 `NEED_FORCE`，需显式传 `force=true` 才覆盖。纯生成件（`generated` 或未标注）直接覆盖。

## 代码 vs LLM 的分工

**写数字的归代码，写文字的归 LLM。**

| 归代码 | 归 LLM |
|---|---|
| 项目编号、档案编号 | 活动目的、活动目标 |
| 金额、合计、人民币大写 | 简报正文（导语 / 目的 / 过程 / 成效） |
| 15 / 19 项核对 | 总结报告 19 段 |
| 占位符填充 | 监督记录活动内容 |
| 日期、项目名、归档人 | 图注 |
| 项目书 / 计划书字段解析 | 发票字段抽取（需人工核对） |
| 表格行数推算 | — |

**硬约束**：`fill.py` 只接数据不调 LLM。要 LLM 写文字时先由 `llm.py` 产出，塞进 data 再填。
LLM 生成前一律先过 `grounding.py`（项目级隔离），把项目资料与知识库事实注入 prompt。

## 模板

18 个模板文件（17 个参与生成与校验），占位符统一 `{{字段名}}`，多行表格带序号 `{{字段_1}}`/`{{字段_2}}`。

| 类别 | 模板 |
|---|---|
| LLM + 代码生成 | 计划书、活动通知、简报、总结报告、监督记录 |
| 纯代码生成 / 填充 | 活动目录、项目管理目录、签到表、满意度测评汇总表、发票明细表 |
| 人工填写，代码只读 / 校验 | 决算表、报销单、劳务领取表、志愿者补贴领取表、物资领取表、服务对象满意度调查表、对公付款申请单 |
| 不参与生成与校验 | 支出证明单（见 `config/excluded_templates.txt`） |

## 权限

- **项目级**：`readonly` / `write`
- **角色级**：`admin` / `editor` / `viewer`（admin 对所有项目恒为 write）
- **Agent 认证**：`Authorization: Bearer sk-sw-xxx`（长期有效，可吊销）
- **公共知识库**：账号须对「共享参考资料」有读权限，admin 恒有

## 安装

```bash
pip install -r requirements.txt
```

版本已按当前部署环境锁定；OCR / PDF 转换依赖（rapidocr、docling 等）体积较大，只在 Docker 镜像里安装，见 `Dockerfile`。

## 数据保留

两类"流水账"按天清理，文档本体、权限表与资料溯源链**不清理**。

| 表 / 目录 | 保留期 | 配置键 | 谁在清 |
|---|---|---|---|
| `state/audit/*.jsonl`（审计） | 90 天 | `audit_retention_days` | `scripts/audit_log.py prune()`，scan timer 顺手调 |
| cognee 访问/运行流水账：`pipeline_runs`、`queries`、`results`、`session_records`、`session_model_usage` | 30 天 | `retention_days` | `scripts/cognee.py prune`，`social-work-cognee-prune.timer` 每天 03:20 |

```bash
# 先看会删多少，不动库
python3 scripts/cognee.py prune --days 30 --dry-run
# 真删（VACUUM 收尾）
python3 scripts/cognee.py prune --days 30
```

`pipeline_runs` 每检索写一行，是涨得最快的表。清理时**每个数据集每条流水线的最新一条、
以及每个数据集整体最新一条永远保留** —— 数据集状态接口（`DATASET_PROCESSING_COMPLETED`
等）读的就是那条，删了状态会变成查不到。`provenance_*`、`graph_metrics`、`data`、
`datasets` 及权限表都不在清理范围。

## 建图（cognify）已默认关闭

2026-12-03 起 `config/config.yaml` 的 `cognify_enabled: false`：检索全部走 CHUNKS 向量，
图（图谱问答）**没有任何调用方**，而建图要 2 条/分钟、还会卡在 classify_documents
让数据集永远停在 PROCESSING_STARTED ⇒ 得不偿失，先关。

要恢复建图：`cognify_enabled: true` + `python3 scripts/cognee.py cognify`
（内存要吃 16G，见 `docs/服务器部署.md` 排障段）。门户社工卡「Cognee 运维」折叠区只有
**重新对账 / 重新入库**两个受控按钮，**没有**建图按钮（见 portal 仓 README）。

## 快速开始

```bash
# 测试
python3 -m pytest tests/ -q

# 资产验收（模板与业务数据不入库，跳过不算通过）
python3 scripts/verify_assets.py

# 部署（改完代码必跑；内含路由数 + 资产验收两道门禁）
./deploy.sh

# Agent 查能力
curl -H "Authorization: Bearer sk-sw-xxx" https://<host>/sw-api/api/sw/capabilities
```

> 模板文件与项目资料**不入 git**（合规要求）。干净检出下资产类测试会 skip，
> `pytest` 仍显示通过——`verify_assets.py` 覆盖 9 个文件，把跳过当失败。
> `deploy.sh` 把它放在**同步之前**：验收不过就不部署。
>
> 实测（2026-12-04）：
> - 端点 **82 个路径**（`python3 scripts/stats.py`，需服务在跑）
> - 测试 **1171 项**；`1124 passed, 47 skipped, 0 failed`
> - 有资产环境：资产类 9 个文件 `106 passed, 0 failed, 0 skipped`

## 文档

| 文档 | 性质 | 内容 |
|---|---|---|
| [API-使用说明](docs/API-使用说明.md) | 当前契约 | Agent 接口：认证、错误码、端点、工作流；含公共知识库、公众号抓取 |
| [照片上传协议](docs/照片上传协议.md) | 当前契约 | 照片批量上传约定、三层防重复、压缩规格 |
| [服务器部署](docs/服务器部署.md) | 当前契约 | 服务清单、部署、数据库、同步、排障 |
| [架构设计-v2](docs/架构设计-v2.md) | 架构参考 | 多用户、权限矩阵、数据模型；含 2026-11 历史实施记录 |

**端点数与测试数会随迭代变化**，以 `python3 scripts/stats.py` 与 `pytest` 输出为准。

## 环境要求

- Python 3.14
- PostgreSQL 18
- LibreOffice（docx 转 PDF 预览）
- Docker（Cognee）
- openpyxl / python-docx / psycopg / cryptography

## 已知限制

| 限制 | 说明 |
|---|---|
| 活动目录无删除 API | 只能删单个文件（移 `.trash`），不能删目录 |
| `tasks` 端点返回 501 | 无真实异步任务，所有操作同步完成 |
| 满意度分数需人工录 | 手写体不 OCR |
| 旧项目键歧义 | `huadu` 可能指激励或保障，读旧台账按列表顺序 |
