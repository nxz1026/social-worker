#!/usr/bin/env bash
set -euo pipefail

# 方案 A：从 Git 上游拉取最新代码，同步到 /srv/social-work 并重建 ty-app 容器
REPO_DIR="${REPO_DIR:-$(cd "$(dirname "$0")/../.." && pwd)}"
DEPLOY_DIR="/srv/social-work"

echo "[1/3] 拉取最新代码 (${REPO_DIR})..."
git -C "${REPO_DIR}" pull --ff-only

echo "[2/3] 同步业务代码到 ${DEPLOY_DIR}（保留线上 .env / state / projects / inbox / templates）..."
# 2026-12-06 事故：加了 --delete 后，只在生产目录存在的文件被一并删掉
# （.cognee-key / feishu-flow.yaml / config/notify.yaml / config/wechat-news.yaml /
#  scripts/audit_log.py），cognee、通知、scan-inbox、wx-news 全部红灯。
# 与 deploy.sh 保持一致：不加全局 --delete，退役文件走下面的显式清单。
rsync -a \
  --exclude='.git/' \
  --exclude='.env*' \
  --exclude='state/' \
  --exclude='projects/' \
  --exclude='inbox/' \
  --exclude='sources/' \
  --exclude='templates/' \
  --exclude='vault-*/' \
  --exclude='tenant-data/' \
  --exclude='.cognee-key' \
  --exclude='feishu-flow.yaml' \
  --exclude='config/tenant.yaml' \
  --exclude='config/api.yaml' \
  --exclude='config/feishu-flow.yaml' \
  --exclude='config/notify.yaml' \
  --exclude='config/wechat-news.yaml' \
  --exclude='scripts/audit_log.py' \
  --exclude='__pycache__/' \
  --exclude='.pytest_cache/' \
  "${REPO_DIR}/" "${DEPLOY_DIR}/"

echo "[3/3] 重建并重启 ty-app..."
cd "${DEPLOY_DIR}"
docker compose -p social-work-ty -f docker-compose.tenant.yml up -d --build --no-deps app

echo "完成，当前状态："
docker ps --filter name=ty-app --format "table {{.Names}}\t{{.Status}}\t{{.Ports}}"
