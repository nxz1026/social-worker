---
name: social-worker-v7
description: 操作社工工作台 v7（项目建项拆分、三脉冲生成文档、收件箱分拣、红黄灯体检、WPS 协同、人员通讯录与公共知识库）。
---

# 社工工作台 v7 Skill

在线接口文档：`GET /api/public/api-doc.md`  
鉴权：`Authorization: Bearer <API_KEY>` 或 `x-token: <SESSION_TOKEN>`。

## 标准工作流

1. **查看全局**：`GET /api/v7/dashboard`、`GET /api/v7/projects`。
2. **建项**：有项目书时优先 `POST /api/v7/projects/from-docx` 自动拆活动；已有空白项目补传用 `POST /api/v7/projects/{project_id}/proposal`。
3. **补料与事实**：
   - 把照片、发票、音频、文字速记统一丢进 `POST /api/v7/units/{unit_id}/inbox`；
   - 或直接 `PATCH /api/v7/units/{unit_id}/facts` / `POST /api/v7/units/{unit_id}/notes`。
4. **三脉冲生成**：`POST /api/v7/units/{unit_id}/packs/{pre_pack|post_pack|finance_pack|case_pack}`（默认尊重 WPS 精修锁）。
5. **体检与交付**：`GET /api/v7/units/{unit_id}/audit`；无红灯后 `POST /api/v7/units/{unit_id}/workflow` 提交审阅；通过 `GET /api/v7/units/{unit_id}/export-zip` 或 `GET /api/v7/projects/{project_id}/export-pack` 导出归档包。
6. **辅助能力**：`POST /api/copilot/chat`（业务副驾）、`POST /api/materials/ai-tone/{detect|rewrite|rewrite-docx}`（文风克隆与去 AI 味）、`GET /api/people`（通讯录）、`GET /api/kb/public/search`（知识库）。

## 红线

- 不调用已删除的旧 v1–v6 路由（如 `/api/sw/run`、`/api/projects/{project}/activities/{activity}/*`）。
- 未经显式确认不覆盖 `source='wps_edited'` 的交付物。
- `.md` 摘要副产物不再作为 Word/Excel 交付物入库。
- 标准化表单/签字扫描件只比对 `sha256` 同字节重复，不做 `dHash` 误报。
