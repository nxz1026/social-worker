<p align="center">
  <img src="landing/_shots/desktop-fold.png" alt="社工工作台" width="880">
</p>

<h1 align="center">social-worker · 社工工作台</h1>

<p align="center">
  一线社工的<b>活动材料生产线</b>：项目书进，整套材料出，核对完自动归档。
</p>

<p align="center">
  <img alt="Python" src="https://img.shields.io/badge/Python-3.14-3776AB?logo=python&logoColor=white">
  <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white">
  <img alt="PostgreSQL" src="https://img.shields.io/badge/PostgreSQL-18-4169E1?logo=postgresql&logoColor=white">
  <img alt="tests" src="https://img.shields.io/badge/tests-1170%20passed-brightgreen">
  <img alt="endpoints" src="https://img.shields.io/badge/API-82%20%E4%B8%AA%E7%AB%AF%E7%82%B9-blue">
</p>

---

## 解决什么问题

社工最耗时的不是直接服务，是**写材料**。一个项目要写计划书、通知、签到表，活动结束要写简报、总结、图注，报账要做决算、报销单、发票明细三套表对得上，最后还有 15 项核对和归档。

这些活 90% 是**抄数据、改日期、凑格式**，但每次都得从头来一遍。

这个工具把它们变成一条生产线：

```
项目书 ──→ 拆出活动清单 ──→ 活动前：计划书 / 通知 / 签到表
                           活动后：照片 → 简报 / 总结 / 图注
                           报账：  发票 → 三表校验 → 明细表
                           收尾：  15 项核对 → 归档 → 飞书备份
```

**你只填活动信息和拍的照片，其余由程序生成。** 数字（金额、编号、日期、计数）一律由代码计算，文字（简报正文、总结、图注）才交给大模型，并且只在你的项目资料范围内写，不会编造项目里没发生过的事。

## 谁在用

- 一线社工：不想再为一份简报改 8 遍格式
- 项目负责人：月末要交整套台账，不想再手工核对金额
- 机构管理员：要保证每个项目的材料齐、能过检查

## 看一眼效果

| 你要做 | 以前 | 现在 |
|---|---|---|
| 一场活动前的材料 | 找上次的计划书改，改 40 分钟 | 填 6 个字段，生成计划书 + 通知 + 签到表 |
| 一场活动后的简报 | 从 42 张照片里挑 8 张，写导语 | 传照片，自动挑图配文，你只改措辞 |
| 报账 | 决算、报销、发票三张表对一遍 | 三表自动校验，差异列出来 |
| 归档 | 翻清单逐项对 | 15 项核对一键跑，缺哪项直接告诉你 |

## 怎么开始

需要 Python 3.14、PostgreSQL 18、LibreOffice、Docker（跑 Cognee 检索）。

```bash
pip install -r requirements.txt
python3 -m pytest tests/ -q      # 1170 passed
./deploy.sh                      # 同步到生产并重启（内含两道门禁）
```

部署完在 Agent（比如 WorkBuddy）里配一个 Bearer Key 就能用：

```bash
curl -H "Authorization: Bearer sk-sw-xxx" https://<host>/sw-api/api/sw/capabilities
```

也可以直接用仓库里的 [`skill/SKILL.md`](skill/SKILL.md) 把整套能力交给任意支持 skill 的 Agent。

## 适合谁、不适合谁

**适合**：用固定模板、按项目批量出材料的社会服务机构；材料要经得起检查、有追溯链的团队。

**不适合**：想找个知识库把文件全丢进去做全文检索的——那样不如直接上 Obsidian 或语雀。这个工具的立场是**文件是为办活动产生的，不是先堆着等检索**。

## 文档

- [API 使用说明](docs/API-使用说明.md) — 82 个端点、错误码、认证与权限、典型工作流
- [照片上传协议](docs/照片上传协议.md) — 批量上传约定、三层防重复、压缩规格
- [服务器部署](docs/服务器部署.md) — 服务清单、部署流程、数据库、排障、测试凭据隔离
- [架构设计](docs/架构设计-v2.md) — 数据模型、权限矩阵、为什么这样拆
- [Agent Skill](skill/SKILL.md) — 让 Agent 学会调用这套接口
- [在线主页](https://xn--fiqs8ksf6c.me/)

## 已知限制

| 限制 | 说明 |
|---|---|
| 只能手工填写满意度分数 | 手写体不 OCR |
| 活动目录没有删除 API | 只能删单个文件（进回收站） |
| 所有操作同步完成 | 没有后台任务队列，大项目批量生成会等一会儿 |

> 端点数与测试数以 `python3 scripts/stats.py` 和 `pytest` 实际输出为准。

## 许可

仓库未附开源许可证，当前仅供内部研究和业务试用；商用请联系作者。
