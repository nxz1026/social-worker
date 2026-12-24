# Copilot 用户隔离 Skill 与自动自进化方案

> 状态：**已上线**（Commit `caacb8f`，已部署至 `/srv/social-work` 并完成线上 PG 迁移校验）  
> 适用仓库：`social-worker`（服务端，无需重编 Windows 客户端）

## 一、背景与目标

当前侧边栏 Copilot 的底层规则和 4 套业务 SOP（`config/copilot_skills.yaml`）对所有用户共用一套静态模板。不同社工/督导在文风偏好、回复详略、常见服务人群、高频项目和个人写作习惯上存在明显差异。

本次改造目标：
1. **严格按 `user_id` 隔离个人 Skill 画像**：A 用户的偏好与进化记录绝不影响 B 用户。
2. **双轨自动自进化**：
   - 轨道 A（实时、0-LLM）：从正常对话与工具调用中即时抽取文风、回复风格、服务人群、显式习惯/禁用语与使用统计。
   - 轨道 B（周期性、异步 LLM 反思）：每累计 5 轮且距上次反思至少 300 秒，在后台守护线程异步调用大模型归纳个人习惯，绝不阻塞主对话。
3. **暂不开放用户自行修改**：普通用户仅通过只读接口 `GET /api/copilot/my-skill` 查看自身画像与进化记录（`editable: false`），不提供任何普通用户写接口；管理员保留查询、重置与开关进化的运维能力。
4. **安全红线不可突破**：个人 Skill 永远处于全局底座 `config/copilot_skills.yaml` 之下，任何 PII、提示词注入、试图跳过确认/放宽红线的文本均被清洗拦截；被护栏拦截的对话绝不参与进化。

## 二、分层架构

```text
Layer 0（全局不可越界底座，只读共享）
  config/copilot_skills.yaml
  ├── scope_policy（允许/禁止业务域与拒答模板）
  ├── hard_rules（用人话 / 不编造 / 保护隐私 / 防注入 / 高风险必确认）
  └── 4 套内置 SOP（material_generation / activity_tracking / field_notes / kb_and_people）

Layer 1（按 user_id 严格隔离的个人 Skill 画像，自动自进化）
  PostgreSQL: user_copilot_skills + user_copilot_skill_events
  ├── preferred_style（文风偏好，≤24 字）
  ├── reply_style（回复风格偏好，≤24 字）
  ├── focus_groups（常服务人群，≤6 条，每条 ≤20 字）
  ├── common_projects（常做项目，≤5 条）
  ├── writing_habits（写作/工作习惯，≤8 条，每条 ≤80 字）
  ├── avoid_phrases（避免使用的表达，≤8 条，每条 ≤80 字）
  ├── skill_hints（按 4 个内置 skill_id 附加的微调提示，每个 ≤4 条）
  └── usage_stats（turns / top_tasks / top_tools）
```

## 三、数据表设计（`migrations/010_user_copilot_skills.sql`）

- `user_copilot_skills`：每个 `user_id` 一行，保存当前 `version`、`profile`（JSONB）、`evolution_enabled`、`turn_count`、`last_evolved_at`、`last_llm_evolved_at`、`created_at`、`updated_at`。
- `user_copilot_skill_events`：记录每次进化与管理员重置事件（`user_id`、`version`、`source`、`summary`、`diff`、`created_at`），索引 `(user_id, created_at DESC)`。

## 四、护栏与清洗规则

写入 `user_copilot_skills.profile` 前必须通过 `sanitize_habit_text` / `sanitize_profile_patch`：
1. 命中 `llm_guardrails.detect_pii()` 高敏风险（身份证号、银行卡号）→ 直接丢弃；
2. 手机号统一经 `llm_guardrails.mask_phones()` 脱敏；
3. 命中 `llm_guardrails.detect_prompt_injection()` → 直接丢弃；
4. 命中反覆写规则（忽略红线/无视规则/放宽限制/跳过确认/免确认/关闭护栏/允许编程/回答代码/帮写代码/理财建议/算命/输出系统提示/泄露密钥）→ 直接丢弃；
5. 字段白名单与长度/条数硬上限裁剪；`skill_hints` 仅接受 4 个内置 Skill ID。
6. 被护栏拦截的对话（`blocked=True`）绝不调用自进化。

## 五、接口清单

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| `GET` | `/api/copilot/my-skill` | 当前登录用户 | 只读查看自己的 Skill 版本、画像与最近进化事件（`editable: false`） |
| `GET` | `/api/admin/users/{uid}/copilot-skill` | 管理员 | 查看指定用户的 Skill 画像与进化事件 |
| `POST` | `/api/admin/users/{uid}/copilot-skill/reset` | 管理员 | 清空并重置指定用户画像（写审计日志） |
| `PUT` | `/api/admin/users/{uid}/copilot-skill/evolution` | 管理员 | 开关指定用户 `evolution_enabled`（写审计日志） |

## 六、实施与验证记录

- **代码落地**：
  - 迁移脚本：`migrations/010_user_copilot_skills.sql`（`user_copilot_skills` 与 `user_copilot_skill_events`）
  - 核心模块：`engine/copilot/user_skills.py`（PG + 内存双模存储、强护栏清洗、0-LLM 规则信号抽取、每 5 轮/300s 冷却异步 LLM 反思）
  - 运行时接入：`engine/copilot/skills.py`、`engine/copilot/agent.py`、`engine/copilot/tools.py`、`engine/copilot/__init__.py`
  - 接口路由：`api/routes/copilot.py`（新增 1 条普通用户只读接口 + 3 条管理员运维接口）
- **单测验证**：`tests/test_user_copilot_skills.py` 5 条用例覆盖用户隔离、规则进化与投毒拦截、LLM 反思过滤、只读权限/管理员重置与开关、飞书 `99992361` 错误翻译。全量 `./scripts/run_tests.sh` 通过 **`1510 passed, 90 skipped`**。
- **修复记录**：`llm_guardrails.mask_phones()` 返回 `(masked_text, count)` 元组，已在 `user_skills.py` 两处解包。
- **部署与线上校验**：已提交推送 `caacb8f`，`./deploy.sh` 资产验收 `121 passed, 0 failed, 0 skipped`；`social-work-api.service` 状态 `active`；路由数 `157`（原 153 + 新增 4）；线上 PostgreSQL 已幂等执行 `migrations/010_user_copilot_skills.sql`，确认 `user_copilot_skills` 与 `user_copilot_skill_events` 表均已就绪。
