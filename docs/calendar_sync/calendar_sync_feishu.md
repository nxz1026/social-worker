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

### 2.2 架构设计
- **新增函数**：`_sync_via_feishu()` - 负责飞书日历同步
- **修改现有函数**：`sync_activity_calendar()` - 在 Google 同步后添加飞书同步步骤
- **状态管理**：在 state 文件中记录 feishu 相关信息

## 3. 实现细节

### 3.1 _sync_via_feishu() 函数设计

#### 3.1.1 功能描述
使用 `lark-cli calendar +create` 或 `+update` 命令将事件同步到飞书日历，支持幂等更新：若已有 `feishu_event_id`，优先调用 `+update`。

#### 3.1.2 关键参数
- `--summary`: 活动标题
- `--start`: 开始时间（ISO 8601 格式，含 +08:00 时区；全天事件使用 YYYY-MM-DD 格式）
- `--end`: 结束时间（ISO 8601 格式，含 +08:00 时区；全天事件使用 YYYY-MM-DD 格式）
- `--description`: 活动描述（可选）
- `--location`: 活动地点（lark-cli calendar +create/+update 不支持此参数）

#### 3.1.3 错误处理
- 失败时记录错误信息，不抛出异常
- 返回包含 `event_id`、`html_link`、`action` 和 `error` 的字典
- JSON 解析失败时记录解析错误到 `error` 字段

### 3.2 sync_activity_calendar() 修改

#### 3.2.1 修改点
- 在 Google 同步完成后，始终尝试飞书同步
- 将飞书同步结果整合到 state 文件中
- 返回字典新增飞书相关字段

#### 3.2.2 关键逻辑
```python
# Feishu sync (best-effort, independent of Google backend)
try:
    feishu_res = _sync_via_feishu(event, existing)
except Exception as feishu_exc:
    log.warning("飞书日历同步失败: %s", feishu_exc)
    feishu_res = {"backend": "feishu", "event_id": "", "html_link": "", "error": str(feishu_exc)}

# Update state with feishu info
state = {
    # ... existing fields ...
    "feishu_event_id": feishu_res.get("event_id", ""),
    "feishu_html_link": feishu_res.get("html_link", ""),
    "feishu_error": feishu_res.get("error", ""),
}
```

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
- **仅 Google**：`SW_GCAL_BACKEND=mirror`，关闭飞书同步
- **仅飞书**：`SW_GCAL_BACKEND=feishu`，Google 同步仍受 SW_GCAL_SYNC 控制

## 6. 测试覆盖

### 6.1 新增测试用例
1. `test_sync_via_feishu_backend` - 验证飞书 sync 被调用并正确解析
2. `test_sync_feishu_failure_does_not_break_google` - 飞书失败不影响 Google 同步
3. `test_sync_via_feishu_direct` - 直接调用 _sync_via_feishu 测试命令构造
4. `test_sync_via_feishu_failure_returns_error` - 飞书失败时返回 error 字段

### 6.2 测试通过情况
- 所有 14 项测试通过
- 代码覆盖率提高，新增函数经过单元测试验证

## 7. 限制与注意事项

### 7.1 飞书 CLI 依赖
- 必须安装 `lark-cli` 且能正常执行 `lark-cli calendar +create`
- 命令行参数受 lark-cli 版本限制，需与飞书 API 兼容

### 7.2 时区处理
- 所有时间默认转换为 Asia/Shanghai (+08:00) 时区
- lark-cli 需要显式添加 +08:00 时区偏移

### 7.3 功能限制
- 不支持 `lark-cli calendar +create --location` 参数（lark-cli 不支持）
- 飞书日历同步是 best-effort，失败不影响 Google 同步结果

## 8. 扩展建议

- 支持更多飞书日历操作（如更新、删除）
- 添加飞书日历查询功能
- 支持自定义时区配置
- 提供飞书日历同步日志查看功能