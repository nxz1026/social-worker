# 文档索引

仓库文档按用途分类，入口统一在本页。

## 1. 对外接口（Agent / 集成方）

| 文档 | 内容 |
| --- | --- |
| [API-使用说明](API-使用说明.md) | **全站唯一 API 文档**：98 个路径 / 118 个 OpenAPI 操作（含全部 26 个 `/api/v7/*` 路径） |
| [SKILL](SKILL.md) | 官方 Agent Skill 速查（免鉴权 `GET /api/public/skill.md` / `/api/sw/skill`） |
| [照片上传协议](照片上传协议.md) | 照片去重、压缩与表单扫描件例外说明 |
| [人员通讯录使用说明](人员通讯录使用说明.md) | 通讯录表结构、权限脱敏、导入导出与跟进提醒 |

> API 文档免维护副本：`GET /api/public/api-doc.md` 直接返回 `docs/API-使用说明.md` 原文，**不要另建副本**。

## 2. 部署与运维

| 文档 | 内容 |
| --- | --- |
| [服务器部署](服务器部署.md) | 服务与定时器清单、`deploy.sh` 流程、v7 备份（PG `pg_dump` + `blobs/`）、IMA 同步与排障 |
| [deploy/systemd/README](../deploy/systemd/README.md) | systemd unit 安装与重载 |

## 3. 设计与历史方案（归档参考）

| 文档 | 内容 |
| --- | --- |
| [v7-终局架构重构实施方案](v7-终局架构重构实施方案.md) | v7 架构设计总案（PG+Blob 单一真相源、多态服务单元、三脉冲工作台、红黄灯体检） |
| [copilot-用户隔离skill与自进化方案](copilot-用户隔离skill与自进化方案.md) | 按 `user_id` 隔离的个性化 Copilot 技能与双轨自进化 |
| [llm-三层约束治理方案](llm-三层约束治理方案.md) | 大模型三层约束治理 |
| [日历双写同步（飞书）](calendar_sync/README.md) | Google 日历 + 飞书日历双写设计 |
| [实施记录](实施记录.md) | 历史版本里程碑记录 |
| [架构设计-v2](架构设计-v2.md) | 早期架构设计留档 |
| [skill/SKILL.md](../skill/SKILL.md) | 供外部 Agent 挂载的 v7 Skill 定义 |
| [README](../README.md) | 项目定位、结构与快速开始 |

## 维护约定

1. 接口变更同步更新 `docs/API-使用说明.md`，以线上 `openapi.json` 为准。
2. 部署流程、定时器或备份策略变化同步更新 `docs/服务器部署.md`。
3. 所有入库文档禁止出现真实姓名、机构真实隐私词、生产 IP 或明文口令（由 `tests/test_docs_privacy.py` 与 `tests/test_repo.py` 强制校验）。
