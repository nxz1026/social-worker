# LLM 三层约束治理实施记录

> 遵循「先落文档 → 再实施 → 校验通过 → 回写结果」纪律。
> 设计方案见 [`llm-三层约束治理方案.md`](llm-三层约束治理方案.md)。

## 进度清单

- [x] 落地设计方案 [`llm-三层约束治理方案.md`](llm-三层约束治理方案.md) 与本实施记录
- [x] 新建统一代码护栏引擎 `engine/llm_guardrails.py`
- [x] 新建运行时业务 Skill 配置 `config/copilot_skills.yaml` 与路由器 `engine/copilot/skills.py`
- [x] 接入 Copilot 主循环（`engine/copilot/agent.py`）、工具执行器（`engine/copilot/tools.py`）
- [x] 接入文档生成提示词隔离（`engine/llm_prompts.py`）与旁路 `/api/generate`（`api/routes/misc.py`）
- [x] 更新 `skill/SKILL.md` 说明运行时收敛位置
- [x] 新增 `tests/test_llm_guardrails.py` 并运行 `./scripts/run_tests.sh` 全量校验
- [x] 提交推送、执行 `./deploy.sh` 部署并校验服务状态

## 实测与发布记录

- 全量单测 `./scripts/run_tests.sh`：**`1494 passed, 90 skipped in 46.09s`**（0 failed，含新增 `test_llm_guardrails.py` 8 项与 `test_copilot.py`、`test_repo.py`、`test_template_llm_coverage.py`）。
- 零新增 pip 依赖。
- 修正项：
  1. `engine/llm_prompts.py` 保留 `【本次用户补充要求】` 既有标识文本并紧跟业务边界说明；
  2. `engine/llm_guardrails.py` 中文注入正则修饰词 quantifier 由 `?` 放宽为 `*`，完整命中「忽略以上所有规则」等多词组合；
  3. `api/routes/misc.py` 调用 `_ai_tone.detect_ai_tone(content, doc_type="summary")` 并返回 `{issue_count, hanzi_count, hit_count}`。
