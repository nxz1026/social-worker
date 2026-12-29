# social-worker · 社工工作台 v7

面向一线社工与机构的 **v7 三脉冲文档与项目工作台**：以 **PostgreSQL + 内容寻址 `blobs/`** 为唯一真相源，内置项目书自动拆活动、收件箱智能分拣、红黄灯合规体检、文风克隆去 AI 味、用户隔离 AI 副驾技能与三端协同。

## 三端协同架构

| 终端 | 形态 | 说明 |
| --- | --- | --- |
| **Web 工作台** | Vue 3.5 + TypeScript + Vite（`web-src/` → `web/`） | 宽屏三脉冲工作台、项目活账本、模板套系、管理员用户/Token 管理 |
| **Windows 桌面端** | Tauri 2 轻壳（`social-worker-desktop` **`v0.6.11`**） | 在线复用 `/app/`，提供 WPS 精修回传（乐观锁冲突保护）、受控项目目录 + 活动子目录隔离、收件箱直传、本地导出、自动更新 |
| **移动端（H5 & 鸿蒙）** | `#/m/` 3-Tab 轻应用 + `social-worker-harmony` `v0.2.0` | **室外活动采集器**（现场采 / 活动待办 / 居民走访）：防传串上下文、双入口拍照/相册、分拣回执、红黄灯提醒、离线防丢队列、语音速记与 30 天长效会话 |
| **飞书机器人（可选/已停用）** | `sw-bridge`（已退役，按需启停） | 语音（`faster-whisper`）与 OCR（`RapidOCR`）已内聚至 `social-worker` 主进程 |

## 核心特性

- **项目书驱动建项**：`POST /api/v7/projects/from-docx` 自动识别项目周期、预算、指标并拆分活动单元；空白项目持续提醒补传。
- **三脉冲同源生成**：`pre_pack`（计划/通知/空白签到与满意度）、`post_pack`（简报/监督记录/总结，严禁混入未核实拟购物资）、`finance_pack`（决算/发票明细表）与 `case_pack`（个案脱敏档案）。
- **红黄灯合规体检**：跨活动重复发票号、合同期越界、三表不平、真实活动照 `dHash` 重复亮红灯阻断提交；报销物资未见简报亮黄灯（支持按指纹忽略），表单/签字扫描件排除 `dHash` 误报。
- **WPS 精修锁 & 历史回滚**：人工精修回传打标 `wps_edited` 默认不被重新生成覆盖；支持 `expected_sha256` 并发冲突保护与 5 版本历史回滚。
- **保留能力**：文风克隆（`ai_tone`）、用户隔离个性化 Copilot 技能（`user_copilot_skills`）、IMA 知识库单向备份、Google Drive 异地备份（含 PG `pg_dump` + `blobs/`）。
- **独立可开关模块**：`SW_ENABLE_PPT`（异步汇报 PPT v2.1：时间+已开展双过滤、简报 `.docx` 清洗与内嵌图直连 `brief_photo_refs`、手机 `MPO`/大图自动转码与智能选图（降权签到表/物资照）、真母版 ZIP 规范化克隆、扁平锚点卡/分项指标进度条/双图实景版式、纯百分比财务口径、任务中心轮询、`job_id` 越权校验与 `verify` 质检门禁）与 `SW_ENABLE_AI_TONE`（说人话工坊 v2：`/app/#/ai-tone` 投喂对比样例/规则/范文画像、`wps_diff` 自动采集、动态 Top-4 检索、10 题黄金评测与快照回滚）通过 `engine/feature_flags.py` 与 `GET /api/features` 独立开关，关闭任一模块不影响主线。
- **权限边界**：**新建项目已对 `editor` 开放**（自动授予创建者该项目写权限）；**删除项目、模板套系增改、说人话全局规则/范文/审核/回滚、用户与 Key 管理、异地备份、客户端日志排查仅限 `admin`**。
- **活动工作台增强**：单文件单独/重新生成与写作风格选择（默认务实风）、上次生成时间（BJT）、空内容/空照片禁生成简报与总结、上传覆盖（定稿）、收件箱图片缩略图与 OCR 摘要、常驻异步任务中心。

## 代码结构

```
api/                FastAPI 后端（114 个路由）
  routes/           v7_projects / v7_units / v7_inbox_and_packs / v7_ppt / v7_assets /
                    copilot / ai_tone / people / kb / templates / client_ops / backup
engine/             业务引擎
  feature_flags.py  独立模块开关（SW_ENABLE_PPT / SW_ENABLE_AI_TONE）
  v7/               PG+Blob 单一真相源（repo / blob_store / inbox_pipeline /
                    pack_generator / ppt_builder / ppt_jobs / ppt/（collector·skill·planner·renderer·verifier） / audit_engine /
                    contact_sheet_matcher / ledger / exporter）
  suites.py         声明式套系加载器（config/suites/*.yaml）
  fill.py           docx/xlsx 模板填充
  ai_tone.py        文风克隆与去 AI 味
  backup.py         Google Drive 备份（含 v7 PG pg_dump + blobs/）
web-src/            Vue 3.5 + TS + Vite 源码（编译产物输出至 web/）
scripts/            ima_sync.py（v7→IMA）/ audit.py（v7 日报）/ sw_backup*.py /
                    sw_drive_watch.py / publish_desktop_release.sh / verify_assets.py / run_tests.sh
config/suites/      声明式归档套系配置（<suite>.yaml）
migrations/         PostgreSQL schema 迁移（含 011/012 v7 核心表）
docs/               API 文档、部署说明、设计方案与实施记录
tests/              单元测试与隐私/契约守卫
```

## 快速开始

```bash
# 1. 前端类型检查与构建
pnpm --dir web-src run typecheck && pnpm --dir web-src run build

# 2. 运行测试与资产验收
./scripts/run_tests.sh
pytest tests/test_docs_privacy.py tests/test_repo.py tests/test_landing_contract.py -q
python3 scripts/verify_assets.py

# 3. 部署上线（同步至 /srv/social-work、重启服务并做路由基线校验）
./deploy.sh
```

## 文档入口

- [docs/README.md](docs/README.md) — 全仓文档索引
- [docs/API-使用说明.md](docs/API-使用说明.md) — 98 个路径 / 118 个操作完整 API 参考
- [docs/服务器部署.md](docs/服务器部署.md) — 部署、定时任务、备份与排障
- [docs/SKILL.md](docs/SKILL.md) — Agent 调用速查
