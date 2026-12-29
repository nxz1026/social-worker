---
name: social-worker-v7
description: 操作社工工作台 v7（项目建项拆分、三脉冲与报销单生成、阶段汇报、收件箱、红黄灯体检、WPS 协同、日历订阅、通讯录与统一资料中心）。
---

# 社工工作台 v7 Skill

在线接口文档：`GET /api/public/api-doc.md`  
鉴权：`Authorization: Bearer <API_KEY>` 或 `x-token: <SESSION_TOKEN>`。

## 标准工作流

1. **查看全局与排期**：`GET /api/v7/dashboard`、`GET /api/v7/projects`、`GET /api/v7/calendar`、`GET /api/notifications`。
2. **建项预览与拆分**：先 `POST /api/v7/projects/parse-proposal` 预览确认，再 `POST /api/v7/projects/from-docx` 建项（自动写入预算科目与指标）；空白项目补传用 `POST /api/v7/projects/{pid}/proposal`。
3. **补料、参与人与财务**：
   - 照片/发票/音频/速记统一进 `POST /api/v7/units/{uid}/inbox`（最多 30 个文件，干净照片/速记自动入账；批量确认走 `inbox/batch-resolve`）；
   - 显式上传原件/签字件走 `POST /api/v7/units/{uid}/deliverables/{key}/upload`（支持 `slot=primary|signed`）；标不适用走 `PATCH .../status`；
   - 非活动公共支出（薪酬/管理费/税费等）走 `/api/v7/projects/{pid}/expenses`。
4. **出稿、阶段汇报与 PPT**：
   - 三脉冲：`POST /api/v7/units/{uid}/packs/{pre_pack|post_pack|finance_pack|case_pack}`（`finance_pack` 自动生成 `21-报销单.xlsx` 与动态扩行 `发票明细表.xlsx`；`post_pack` 含 `满意度测评汇总表.docx`；均尊重 `wps_edited` 锁）；
   - 阶段汇报：`POST /api/v7/projects/{pid}/reports/generate`（季度/中期/结项 `.docx` 与进度表/媒体清单 `.xlsx`）；
   - 汇报 PPT：`POST .../ppt/preview` → `.../ppt/plan` → `.../ppt/jobs`（自动剔除保密个案与重复小组父容器；可选 `ai_cover_image: true` 生成封面配图）；
   - 活动宣传海报/配图：`POST /api/v7/units/{uid}/ai-image`（严格归入 `extra_evidence` 并标 `ai_generated: true`，不混入真实活动照）。
5. **体检、审阅与交付**：无红灯后 `POST .../workflow` 提交；`admin`/`supervisor` 执行通过/驳回并写入 `v7_review_comments`；阶段验收包走 `POST /api/v7/projects/{pid}/export-pack/jobs`（支持 `date_start`/`date_end`/`unit_ids`）。
6. **辅助能力**：`POST /api/copilot/chat`（PII 自动脱敏不硬拒答）、`POST /api/materials/ai-tone/{detect|rewrite|rewrite-docx}`、`GET /api/kb/public/{docs|search}`、`POST /api/kb/public/from-deliverable`、`GET /api/people`。

## 角色边界与红线

- 角色支持 `admin` / `supervisor`（项目督导）/ `editor` / `viewer`；新建项目对 `editor`/`supervisor`/`admin` 开放；删除项目、机构 AI 配置、模板套系、用户/Key/审计管理仅限 `admin`（API Key 一律 `403`）。
- 保密个案（`unit_kind='case'` 且有 `case_owner_id`）仅 `admin`、项目 `supervisor` 与责任社工本人可访问（覆盖列表/驾驶舱/财务/资产/导出包）；严禁发布个案到公共知识库（`403`）；`kb_documents` 仅上传者/`supervisor`/`admin` 可删；`deck_spec` 限 `<= 60` 页且校验资产归属；只读 Key 与 `viewer` 禁调 PPT `use_llm`/`ai_cover_image`；`.ics` 带 `private, no-store`；`approved` 仅 `supervisor`/`admin` 可 `reopen`。
- 严禁调用已退役路由（如 `/api/materials/ai-tone/corpus*`、`/api/copilot/my-skill`、`/api/me/credentials*`、`/audit/match-photos`、同步 `/export-pack` 或 `/ppt/generate`）。
- `PATCH /api/v7/units/{uid}` 禁传 `workflow_stage`/`workflow_note`（422）；`/preview` 严格白名单 MIME 内联；`POST /api/people` 支持 `grid_member`（网格员/微网格员）。
- 桌面端 `v0.7.0` 已移除桌宠与开屏等待，支持文件夹右键一键投喂收件箱；移动端已收敛为 Web PWA（`/app/#/m/field`，鸿蒙端冻结维护态）。
