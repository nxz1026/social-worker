# Repository Conventions

## 快捷口令约定
- **「发布」**（或 **`ship`**）= 自动执行以下完整收尾流程：
  1. 更新相关文档（如 `docs/API-使用说明.md` 等）
  2. 运行相关测试并确认通过
  3. 只暂存本次改动文件（不顺带提交无关的未暂存改动），`git commit` 并 `git push`
  4. 执行 `./deploy.sh` 同步到 `/srv/social-work` 并校验服务健康与路由数
  5. 若涉及模板脚本改动，提醒或同步重生成 `/srv/social-work/templates/library/` 对应模板（先备份）
