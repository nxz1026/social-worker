# systemd user 单元

社工工作台的定时任务与常驻服务。**仓库中的单元文件仅供参考，实际生效的是 `~/.config/systemd/user/` 下的副本。**

## 安装

```bash
cp deploy/systemd/social-work-api.service \
   deploy/systemd/social-work-nightly.{service,timer} \
   deploy/systemd/social-work-people-followup.{service,timer} \
   deploy/systemd/social-work-alert@.service \
   ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now \
  social-work-api.service \
  social-work-nightly.timer \
  social-work-people-followup.timer
```

> 若宿主环境已配置 `sw-drive-watch.{service,timer}`（检测 Google Drive OAuth `refresh_token` 有效性），一并保持启用。

## 在用单元清单

| 单元 | 频率 | 作用 |
| --- | --- | --- |
| `social-work-api.service` | 常驻 | FastAPI v7 后端（`127.0.0.1:8001`）+ `/app/` PWA 静态前端（内置 ASR/OCR） |
| `social-work-nightly.timer` | 每天 22:00（`Persistent=true`） | 夜间串行任务：v7 日报审计 → Google Drive 备份（`audit.py --send → sw_backup_job.py --mode upload`） |
| `social-work-people-followup.timer` | 每天 09:00 | 人员待跟进人数汇总提醒（`scripts/people_followup_notify.py`，不含隐私明细） |
| `sw-drive-watch.timer` | 每 30 分钟 | 检测 Google Drive OAuth `refresh_token` 临期/失效（`scripts/sw_drive_watch.py`） |
| `social-work-alert@.service` | 由失败触发 | 任意定时单元失败时经 `OnFailure=` 调 `scripts/notify.py --unit %i` 发飞书私信 |

> **已退役单元**：`ima-sync.timer` / `ima-sync.service` 已随 `scripts/ima_sync.py` 一并退役，**不要再安装或启用**；原 `sw-bridge.service` 亦已退役（ASR/OCR 已迁入主服务）。

## 注意

- 单元里写死了 `/srv/social-work` 路径，换部署根目录要同步改。
- `Persistent=true` 的 timer 在机器关机错过触发时间后会补跑；`false` 的不会。
- 所有定时 `.service` 只挂 `OnFailure=social-work-alert@%n.service`：单元非 0 退出才发飞书私信，`%n` 原样带进正文当单元名。**不要加 `Wants=`**——`OnFailure=` 本身就会拉起告警实例，再加 `Wants=` 会让告警每轮启动都无条件发信造成误报。新加定时单元只抄 `OnFailure=` 这一行。
