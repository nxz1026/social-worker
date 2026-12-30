# 文档索引

仓库文档按用途分类，入口统一在本页。

## 1. 对外接口（Agent / 集成方）

| 文档 | 内容 |
| --- | --- |
| [API-使用说明](API-使用说明.md) | **全站唯一 API 文档**：122 个路径 / 150 个 OpenAPI 操作（含 v7 工作台、活动目录、满意度/签到扫描识别、阶段汇报、日历 `.ics`、财务总台账、统一资料中心、站内通知与活动 AI 配图） |
| [SKILL](SKILL.md) | 官方 Agent Skill 速查（免鉴权 `GET /api/public/skill.md` / `/api/sw/skill`） |
| [照片上传协议](照片上传协议.md) | v7 统一收件箱照片采集、Canvas 压缩水印、去重与表单扫描件例外说明 |
| [人员通讯录使用说明](人员通讯录使用说明.md) | 通讯录表结构、权限脱敏、导入导出、v7 联动与跟进提醒 |

> API 文档免维护副本：`GET /api/public/api-doc.md` 直接返回 `docs/API-使用说明.md` 原文，**不要另建副本**。

## 2. 部署与运维

| 文档 | 内容 |
| --- | --- |
| [服务器部署](服务器部署.md) | 服务与定时器清单、`deploy.sh` 流程、数据库迁移（`000`–`016`）、v7 备份（PG `pg_dump` + `blobs/`）与排障 |
| [deploy/systemd/README](../deploy/systemd/README.md) | systemd user unit 安装与重载 |

## 3. 核心架构与入口

| 文档 | 内容 |
| --- | --- |
| [v7-终局架构重构实施方案](v7-终局架构重构实施方案.md) | v7 架构设计历史归档总案（PG+Blob 单一真相源、多态服务单元、三脉冲工作台、红黄灯体检） |
| [skill/SKILL.md](../skill/SKILL.md) | 供外部 Agent 挂载的 v7 Skill 定义 |
| [README](../README.md) | 项目定位、多端结构与快速开始 |

## 维护约定

1. 接口变更同步更新 `docs/API-使用说明.md`，以线上 `openapi.json` 为准。
2. 部署流程、定时器或备份策略变化同步更新 `docs/服务器部署.md`。
3. 所有入库文档禁止出现真实姓名、机构真实隐私词、生产 IP 或明文口令（由 `tests/test_docs_privacy.py` 与 `tests/test_repo.py` 强制校验）。
