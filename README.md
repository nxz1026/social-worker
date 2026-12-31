# social-worker · 社工工作台 v7

> 项目书进，整套材料出，核对完自动归档。  
> 面向一线社工、项目督导和机构管理员的活动材料生产线。

## 这是什么

你写项目书，它自动生成计划、通知、签到表、满意度汇总、简报、决算表、报销单；  
自动检查重复发票、合同越界、三表不平；  
材料核对完自动归档，不用手动整理。

## 给谁用

- 一线社工
- 项目督导
- 机构管理员
- 需要批量产出项目材料的非营利组织

## 为什么不用 Excel/Word

| 现在常见做法 | 使用 social-worker |
| --- | --- |
| 手动复制粘贴生成材料 | 项目书进，整套材料自动生成 |
| 肉眼查重、查越界 | 自动体检，不合规亮红灯 |
| 材料散落文件夹 | 核对完自动归档 |
| 三表不平靠人工核对 | 自动校验三表平衡 |

## 截图

![Web 工作台](docs/screenshots/web-workbench.png)

![移动端 PWA](docs/screenshots/pwa-mobile.png)

## 快速开始

```bash
# 1. 前端类型检查与构建
pnpm --dir web-src run typecheck && pnpm --dir web-src run build

# 2. 运行测试与资产验收
./scripts/run_tests.sh
pytest tests/test_docs_privacy.py tests/test_repo.py -q
python3 scripts/verify_assets.py

# 3. 部署上线（同步至 /srv/social-work、重启服务并做路由基线校验）
./deploy.sh
```

## English

social-worker is an open-source material production line for frontline social workers: drop in a project proposal and get the full set of activity materials (plans, notices, sign-in sheets, satisfaction summaries, briefs, financial statements, reimbursement forms), with automatic compliance checks and archiving. Stack: FastAPI + Vue 3 + PostgreSQL, with Tauri desktop and PWA mobile clients.

## 文档

- [docs/README.md](docs/README.md) — 全仓文档索引
- [docs/API-使用说明.md](docs/API-使用说明.md) — 122 个路径 / 151 个操作完整 API 参考
- [docs/服务器部署.md](docs/服务器部署.md) — 部署、定时任务、备份与排障
- [docs/SKILL.md](docs/SKILL.md) — Agent 调用速查

## 技术栈

FastAPI / Vue 3 / PostgreSQL / Tauri / PWA

---

## 多端协同架构

| 终端 | 形态 | 说明 |
| --- | --- | --- |
| **Web 工作台** | Vue 3.5 + TypeScript + Vite（`web-src/` → `web/`） | 宽屏三脉冲工作台、项目活账本与非活动支出、督导审阅与批注、日历视图、资料中心、管理员用户/AI 配置 |
| **Windows 桌面端** | Tauri 2 轻壳（`social-worker-desktop` **`v0.7.0`**） | 在线复用 `/app/`，提供 WPS 精修回传（乐观锁冲突保护）、受控本地目录协作、文件/文件夹右键递归投喂收件箱、本地导出与自动更新（已移除桌宠与开屏等待） |
| **移动端（Web PWA）** | `/app/#/m/*` 3-Tab 轻应用（含 `manifest.json` + `sw.js`） | **室外活动采集器**（现场采 / 活动待办 / 居民走访）：可安装到桌面、Canvas 图片压缩与可选水印、逐张上传进度、IndexedDB 离线防丢队列、语音速记与长效会话 |
| **鸿蒙端（维护态）** | `social-worker-harmony` `v0.2.0` | 已冻结业务迭代并停用后台事件轮询，移动端主线统一收敛至 Web PWA |

> 语音转写（`faster-whisper`）与 OCR（`RapidOCR`）已内置至 `social-worker` 主进程；早期 `sw-bridge` 与 `ima-sync` 已退役移除。

## 核心特性

- **项目书预览与建项拆分**：`POST /api/v7/projects/parse-proposal` 无状态预览拆分，确认后 `from-docx` 建项并自动写入周期、预算科目、指标与活动单元；项目级 19 项档案支持完整上传/标记不适用/删除。
- **三脉冲同源生成与财务闭环**：`pre_pack`（计划/通知/空白签到与满意度）、`post_pack`（简报/监督记录/总结/`05-满意度测评汇总表.docx`，严禁混入未核实拟购物资）、`finance_pack`（决算表/动态扩行发票明细表/`21-报销单.xlsx` 含人民币大写）与 `case_pack`（个案 6 阶段脱敏档案）；项目公共非活动支出（薪酬/管理费/税费等）走 `/api/v7/projects/{id}/expenses` 并自动汇入 `ledger`。
- **阶段汇报与跨项目日历**：一键生成季度/中期/结项 `.docx` 汇报及进度表/媒体清单 `.xlsx`；跨项目日历支持 `/api/v7/calendar` 与 RFC 5545 `.ics` 只读订阅；阶段验收包支持按日期/单元筛选异步导出。
- **红黄灯合规体检**：跨活动重复发票号、合同期越界、三表不平亮红灯阻断提交；跨活动真实活动照 `dHash <= 4` 相似降级为可按指纹忽略的黄灯提醒（标准化表单/签字扫描件排除 `dHash` 误报）；体检结果缓存至 `audit_summary_json`。
- **督导角色、保密个案与小组多态**：新增 `supervisor`（项目督导）角色与持久化审阅批注（`v7_review_comments`）；保密个案（`unit_kind='case'` 且指定 `case_owner_id`）仅 `admin`、项目 `supervisor` 与责任社工本人可访问；小组单元支持动态加节与跨节考勤矩阵（JSON/XLSX）；服务单元支持软删除与恢复。
- **WPS 精修锁 & 历史回滚**：人工精修回传打标 `wps_edited` 默认不被重新生成覆盖；支持 `expected_sha256` 并发冲突保护与历史版本回滚。
- **统一机构资料中心 & 站内通知**：公共资料库迁入 PG `kb_documents`（上传即索引，支持从 v7 交付物一键收录）；持久站内通知（`GET /api/notifications` + `POST /api/notifications/read`）不会因桌面轮询丢消息。
- **独立可开关模块**：`SW_ENABLE_PPT`（异步汇报 PPT v2：自动剔除保密个案与小组父容器、`preview`/`plan`/`jobs` 三步流水线、真母版克隆、`verify` 质检门禁）、`SW_ENABLE_AI_TONE`（去 AI 味：`detect`/`rewrite`/`rewrite-docx`）与 `SW_ENABLE_IMAGE_GEN`（文生图：活动宣传海报/插画与 PPT 封面配图，零硬编码配置，严格隔离至 `extra_evidence` + `ai_generated: true`）通过 `engine/feature_flags.py` 与 `GET /api/features` 独立开关。
- **移动端离线隔离与安全加固**：PWA 离线队列按 `ownerUserId` 严格隔离账号，Service Worker（`sw-shegong-v2`）仅缓存无查询串哈希静态资源，鉴权预览与下载均防竞态泄露。
- **统一权限与机构级 AI 配置**：角色支持 `admin` / `supervisor` / `editor` / `viewer`；新建项目对 `editor`/`supervisor`/`admin` 开放；原每人 5-Provider 凭据已收敛为管理员统一 `/api/admin/ai-config`（Web 会话限定）。

## 代码结构

```
api/                FastAPI 后端（122 个路径 / 151 个 OpenAPI 操作）
  routes/           v7_projects / v7_units / v7_inbox_and_packs / v7_ppt / v7_assets /
                    v7_calendar / copilot / ai_tone / people / kb / templates / client_ops
engine/             业务引擎
  feature_flags.py  独立模块开关（SW_ENABLE_PPT / SW_ENABLE_AI_TONE / SW_ENABLE_IMAGE_GEN）
  image_gen.py      OpenAI 兼容文生图客户端（经 url_guard.safe_urlopen 防 SSRF）
  v7/               PG+Blob 单一真相源（repo / blob_store / async_jobs / inbox_pipeline /
                    pack_generator / stage_reports / series_and_case / local_ocr /
                    ppt_builder / ppt_jobs / ppt/ / audit_engine / ledger / exporter）
  kb_backend.py     统一机构资料中心（PG kb_documents 索引）
  suites.py         声明式套系加载器（config/suites/*.yaml）
  fill.py           docx/xlsx 模板填充
  ai_tone.py        务实文风改写与去 AI 味
  backup.py         Google Drive 异地备份（供夜间定时任务脚本调用）
web-src/            Vue 3.5 + TS + Vite + PWA 源码（含 BaseModal / useInboxUpload，产物输出至 web/）
scripts/            audit.py（v7 日报）/ sw_backup*.py / sw_drive_watch.py /
                    people_followup_notify.py / publish_desktop_release.sh /
                    verify_assets.py / run_tests.sh
config/suites/      声明式归档套系配置（_defaults.yaml 默认基线 + <suite>.yaml）
migrations/         PostgreSQL schema 迁移（000–016，含 014–016 Wave 2–4 表）
docs/               API 文档、部署说明、设计方案与协议文档
tests/              单元测试、资产验证与隐私/契约守卫
```

## License

MIT — see [LICENSE](LICENSE).
