# 飞书日历同步功能设计文档

## 1. 需求背景

### 1.1 问题陈述
用户希望在 Google 日历的基础上，实现飞书日历的同步功能，使其能够：
- 将计划书中的活动自动同步到飞书日历
- 支持双写模式（Google Calendar + 飞书日历）
- 保持现有 Google 日历同步功能不受影响
- 提供最佳实践的实现方式

### 1.2 业务价值
- 使用飞书移动端查看和管理日历，提高日历使用体验
- 通过 lark-cli 实现自动化同步，减少手动操作
- 为企业级日历管理提供更完整的解决方案

## 2. 设计原则

### 2.1 最佳实践
- **Best-effort 设计**：飞书同步失败不影响 Google 日历同步结果
- **独立于 Google backend**：无论 Google 同步使用 mirror 还是 cli，飞书同步均独立进行
- **状态持久化**：通过 .calendar_sync.json 文件记录同步状态
- **错误容错**：飞书同步失败时记录错误信息，不抛出异常
- **幂等更新**：已有 `feishu_event_id` 时优先 `+update`，避免重复创建
- **静默同步**：`--notify=false` 避免给参与者发日历通知

### 2.2 架构设计
- **新增函数**：`_sync_via_feishu()` - 负责飞书日历同步
- **修改现有函数**：`sync_activity_calendar()` - 在 Google 同步后添加飞书同步步骤
- **状态管理**：在 state 文件中记录 feishu 相关信息

## 3. 实现细节

### 3.1 _sync_via_feishu() 函数设计

#### 3.1.1 功能描述
使用 `lark-cli calendar +create` 或 `+update` 命令将事件同步到飞书日历，支持幂等更新：若已有 `feishu_event_id`，优先调用 `+update`。

#### 3.1.2 关键参数
- `--summary`: 活动标题（精简格式：`时间 · 地点 · 活动名`，去掉目录序号前缀与冗长项目名前缀）
- `--start`: 开始时间
  - 定时事件：ISO 8601 格式，含 +08:00 时区（如 `2026-12-20T09:00:00+08:00`）
  - 全天事件：显式午夜 ISO（如 `2026-12-22T00:00:00+08:00`），避免 lark-cli 把裸日期转成跨天定时事件
- `--end`: 结束时间（同 start 格式；全天事件 end 为排他日界，即次日 0 点）
- `--description`: 活动描述（可选，精简为三行：时间/地点/事情）
- `--notify=false`: 静默同步，不发送日历通知给参与者
- `--location`: 活动地点（lark-cli calendar +create/+update 不支持此参数）

#### 3.1.3 错误处理
- 失败时记录错误信息，不抛出异常
- 返回包含 `event_id`、`html_link`、`action` 和 `error` 的字典
- JSON 解析失败时记录解析错误到 `error` 字段

### 3.2 sync_activity_calendar() 修改

#### 3.2.1 修改点
- 在 Google 同步完成后，始终尝试飞书同步
- 将飞书同步结果整合到 state 文件中
- 返回字典新增飞书相关字段（包括 `feishu_error`）
- Google 同步失败时仍保存飞书同步结果到状态文件

#### 3.2.2 关键逻辑
```python
# Feishu sync (best-effort, independent of Google backend)
try:
    feishu_res = _sync_via_feishu(event, existing)
except Exception as feishu_exc:
    log.warning("飞书日历同步失败: %s", feishu_exc)
    feishu_res = {"backend": "feishu", "event_id": "", "html_link": "", "error": str(feishu_exc)}

# Update state with feishu info (成功和失败路径都保存)
state = {
    # ... existing fields ...
    "feishu_event_id": feishu_res.get("event_id", ""),
    "feishu_html_link": feishu_res.get("html_link", ""),
    "feishu_error": feishu_res.get("error", ""),
}
```

### 3.3 辅助函数

#### 3.3.1 _normalize_all_day_end(start, end)
全天事件 end 归一为排他日界：当天事件 end = 次日（如 start=2026-12-22, end=2026-12-22 → end=2026-12-23）。

#### 3.3.2 _feishu_ts(ts)
定时事件时间参数：统一补 +08:00 偏移（如 `2026-12-20T09:00:00` → `2026-12-20T09:00:00+08:00`）。

#### 3.3.3 _feishu_all_day_ts(date_str)
全天事件时间参数：转显式午夜 ISO（如 `2026-12-22` → `2026-12-22T00:00:00+08:00`），避免 lark-cli 把裸日期转成跨天定时事件。

## 4. 配置说明

### 4.1 环境变量

| 变量名 | 描述 | 默认值 | 说明 |
|--------|------|--------|------|
| `SW_GCAL_SYNC` | 是否开启日历同步 | "1" | "1"/"true"/"on" 表示开启，"0"/"false"/"off"/"no" 表示禁用 |
| `SW_GCAL_BACKEND` | Google 日历同步后端 | "auto" | "mirror" - 直接调用 gcal_mirror API<br>"cli" - 使用 gcalendar CLI<br>"auto" - 默认，先尝试 mirror，失败降级到 cli |
| `SW_FEISHU_CAL_SYNC` | 是否开启飞书日历同步 | "1" | "1"/"true"/"on" 表示开启，"0"/"false"/"off"/"no" 表示禁用 |

### 4.2 飞书同步配置
飞书同步使用 `lark-cli` 命令行工具，默认使用系统 PATH 中的 `lark-cli` 执行文件。飞书同步独立于 Google 同步，可通过 `SW_FEISHU_CAL_SYNC` 环境变量单独控制开关。

## 5. 使用指南

### 5.1 基本使用
```bash
# 保持现有设置，自动启用双写模式（Google + 飞书）
export SW_GCAL_SYNC=1
export SW_GCAL_BACKEND=auto
export SW_FEISHU_CAL_SYNC=1

# 仅 Google 同步（关闭飞书）
export SW_GCAL_SYNC=1
export SW_GCAL_BACKEND=auto
export SW_FEISHU_CAL_SYNC=0

# 仅飞书同步（Google 同步仍受 SW_GCAL_SYNC 控制）
export SW_GCAL_SYNC=0  # 关闭 Google 同步
export SW_FEISHU_CAL_SYNC=1  # 开启飞书同步
```

### 5.2 双写模式工作流
1. 计划书生成活动信息
2. 飞书日历同步（通过 lark-cli calendar +create/+update，独立于 Google 同步）
3. Google 日历同步（通过 gcal_mirror 或 gcalendar CLI）
4. 两个日历保持同步，互不影响（飞书失败不影响 Google 结果，反之亦然）

### 5.3 单向同步示例
- **仅 Google**：`SW_FEISHU_CAL_SYNC=0`，关闭飞书同步
- **仅飞书**：`SW_GCAL_SYNC=0`，Google 同步仍受 SW_GCAL_SYNC 控制

## 6. 测试覆盖

### 6.1 测试用例（16 项）
1. `test_is_plan_template` - 判断模板是否为计划书类
2. `test_parse_activity_datetime` - 解析活动日期与时间（参数化 3 例）
3. `test_sync_create_then_update_and_404_recreate` - Google 同步：POST 创建、PATCH 更新、404 自动回退 POST
4. `test_sync_failure_does_not_raise` - Google 同步失败时捕获异常，不抛到上层
5. `test_sync_via_cli_backend` - gcalendar CLI 后端同步
6. `test_sync_via_feishu_backend` - 飞书日历同步：lark-cli +create 被正确调用并解析 event_id
7. `test_sync_feishu_failure_does_not_break_google` - 飞书同步失败不影响 Google 同步结果
8. `test_sync_via_feishu_direct` - 直接调用 _sync_via_feishu 测试命令构造
9. `test_sync_via_feishu_failure_returns_error` - lark-cli 返回非零退出码时返回 error 字段
10. `test_sync_all_day_event_midnight_iso` - 全天事件传显式午夜 ISO，end 为排他日界
11. `test_sync_via_feishu_update_when_event_id_exists` - 已有 feishu_event_id 时走 +update（幂等）
12. `test_sync_google_failure_still_syncs_feishu` - Google 同步失败时飞书照常同步并记录状态
13. `test_sync_feishu_disabled_switch` - SW_FEISHU_CAL_SYNC=0 时完全不调 lark-cli
14. `test_normalize_all_day_end` - 全天 end 归一：同日→次日；已是次日→原样

### 6.2 测试通过情况
- 所有 16 项测试通过
- 代码覆盖率提高，新增函数经过单元测试验证

## 7. 限制与注意事项

### 7.1 飞书 CLI 依赖
- 必须安装 `lark-cli` 且能正常执行 `lark-cli calendar +create`/`+update`
- 命令行参数受 lark-cli 版本限制，需与飞书 API 兼容

### 7.2 时区处理
- 所有时间默认转换为 Asia/Shanghai (+08:00) 时区
- 定时事件：lark-cli 需要显式添加 +08:00 时区偏移
- 全天事件：必须传显式午夜 ISO（`YYYY-MM-DDT00:00:00+08:00`），避免 lark-cli 把裸日期转成跨天定时事件

### 7.3 功能限制
- 不支持 `lark-cli calendar +create --location` 参数（lark-cli 不支持）
- 飞书日历同步是 best-effort，失败不影响 Google 同步结果
- 全天事件在飞书按单日全天渲染（end 为排他日界，即次日 0 点）

## 8. 已知问题与修复记录

### 8.1 全天事件跨天渲染（已修复）
**问题**：lark-cli 把裸日期（`2026-12-22`）当成「当天08:00→次日07:59:59」的定时事件，飞书按含首尾渲染，单日全天活动被显示成横跨 3 天。

**修复**：全天事件改传显式午夜 ISO（`2026-12-22T00:00:00+08:00`），end 为排他日界（次日 0 点），飞书按单日全天渲染。

**验证**：dry-run 实测三种传法确认显式午夜 ISO 时间戳精确；隔离环境走 `_sw_run_impl` 正式代码路径验证飞书侧存储为 `12-22T00:00→12-23T00:00`，不再跨天。

### 8.2 标题过长（已修复）
**问题**：活动名带目录序号前缀（`01-xxx`）与冗长项目名前缀（`【...】xxx`），标题过长。

**修复**：`build_calendar_event()` 去掉活动名的目录序号前缀与冗长项目名前缀，标题只留「时间 · 地点 · 活动名」。

### 8.3 lark-cli +update 命令错误（已修复）
**问题**：event_id 是 `--event-id` 标志参数而非位置参数，原实现 `+update <id>` 必然失败，导致幂等更新形同虚设。

**修复**：改为 `+update --event-id <id>`。

## 9. 扩展建议

- 支持更多飞书日历操作（如删除、搜索）
- 添加飞书日历查询功能
- 支持自定义时区配置
- 提供飞书日历同步日志查看功能
- 支持飞书日历事件的高级属性（如提醒、会议室预订）