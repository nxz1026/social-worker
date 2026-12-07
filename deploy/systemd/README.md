# systemd user 单元

社工工作台的定时任务与常驻服务。**这些文件在仓库里，但实际生效的是 `~/.config/systemd/user/` 下的副本。**

## 安装

```bash
cp deploy/systemd/*.service deploy/systemd/*.timer ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now social-work-api.service \
  social-work-readme.timer social-work-reconcile.timer social-work-scan.timer \
  social-work-feishu.timer social-work-audit.timer social-work-index-cognee.timer \
  social-work-cognee-prune.timer wx-news.timer ima-sync.timer
```

## 单元清单

| 单元 | 频率 | 作用 |
|---|---|---|
| `social-work-api.service` | 常驻 | FastAPI 后端（127.0.0.1:8001） |
| `social-work-readme.timer` | 15 分钟 | 刷新活动/项目索引 md（`_…资料索引.md`） |
| `social-work-reconcile.timer` | 15 分钟（`Persistent=true`） | vault → Cognee / 飞书 / 台账 / PG 审计对账 |
| `social-work-scan.timer` | 15 分钟（`Persistent=true`） | 飞书未分类 → 分类 → 转 md → 归档 → Cognee |
| `social-work-feishu.timer` | 1 小时 | 把 `projects/` 镜像到飞书云文档 |
| `social-work-audit.timer` | 每天 22:00 | 审计摘要（`scripts/audit.py --send`） |
| `social-work-index-cognee.timer` | 每天 03:00（`Persistent=true`） | `projects/` 业务材料提交 Cognee 建图（`--no-wait`，`TimeoutStartSec=2h`） |
| `social-work-cognee-prune.timer` | 每天 03:20（`Persistent=true`） | 清 cognee 访问/运行流水账，保留 30 天（`scripts/cognee.py prune --days 30`） |
| `wx-news.timer` + `.service` | 每天 09:10 / 21:10 | 消费「待抓公众号链接」队列，逐条入库（`scripts/wx_news_job.py`），日志 `state/wx-news.log` |
| `ima-sync.timer` + `.service` | 每天 21:40 | 必要文档单向备份到 IMA（`scripts/ima_sync.py`，只推有写权限的项目），日志 `state/ima-sync.log` |
| `social-work-alert@.service` | 由失败触发 | 任意定时单元失败时经 `OnFailure=` 调 `scripts/notify.py --unit %i` 发飞书私信 |

## 注意

- 单元里写死了 `/srv/social-work` 路径，换部署根目录要同步改
- `ima-sync.service` 的 `PATH` 里带了 node（`/home/ubuntu/.nvm/versions/node/v24.22.3/bin`），ima-sync 要调 `node` 跑 IMA OpenAPI 脚本
- 两个公众号/IMA 单元的 `StandardOutput=append:` 都指向 `/srv/social-work/state/*.log`，目录不存在会启动失败
- 手动跑一轮：`XDG_RUNTIME_DIR=/run/user/1001 systemctl --user start ima-sync.service`
- `Persistent=true` 的 timer 在机器关机错过触发时间后会补跑；`false` 的不会
- 所有定时 `.service` 只挂 `OnFailure=social-work-alert@%n.service`：单元非 0 退出才发飞书私信，
  `%n` 原样带进正文当单元名。**不要加 `Wants=`**——`OnFailure=` 本身就会拉起告警实例，
  再加 `Wants=` 会让告警每轮启动都跑一次，`notify.py` 不校验结果、无条件发信，变成每 15 分钟一条误报
  （2026-12-07 事故：scan 成功仍告警 14 次）。新加定时单元只抄 `OnFailure=` 这一行。
- 退出码约定（`scripts/wx_news_job.py`）：0 全部成功 / 4 部分条目失败 / 2 启动前出错；`api/routes/wx.py`
  把 4 解析成 `partial`，不再算成功。
- 手动触发的运行写 `state/wx-news.manual.log`，定时器写 `state/wx-news.log`，`/api/wx/runs` 两份合并按时间倒序返回
- `social-work-feishu` 依赖 `lark-cli` 的 user 身份，token 过期需重新授权：
  `lark-cli auth login --domain drive --no-wait --json`，再把 verification_url 交给用户
