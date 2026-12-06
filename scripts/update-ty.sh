#!/usr/bin/env bash
set -euo pipefail

# 方案 A：从 Git 上游拉取最新代码，同步到 /srv/social-work 并重建 ty-app 容器
REPO_DIR="/home/ubuntu/DSH/social-worker"
DEPLOY_DIR="/srv/social-work"

echo "[1/3] 拉取最新代码 (${REPO_DIR})..."
git -C "${REPO_DIR}" pull --ff-only

echo "[2/3] 同步业务代码到 ${DEPLOY_DIR}（保留线上 .env / state / projects / inbox / templates）..."
rsync -a --delete \
  --exclude='.git/' \
  --exclude='.env*' \
  --exclude='state/' \
  --exclude='projects/' \
  --exclude='inbox/' \
  --exclude='templates/' \
  --exclude='vault-*/' \
  --exclude='tenant-data/' \
  --exclude='config/tenant.yaml' \
  --exclude='config/api.yaml' \
  --exclude='config/feishu-flow.yaml' \
  --exclude='__pycache__/' \
  --exclude='.pytest_cache/' \
  "${REPO_DIR}/" "${DEPLOY_DIR}/"

echo "[3/3] 重建并重启 ty-app..."
cd "${DEPLOY_DIR}"
docker compose -p social-work-ty -f docker-compose.tenant.yml up -d --build --no-deps app

echo "完成，当前状态："
docker ps --filter name=ty-app --format "table {{.Names}}\t{{.Status}}\t{{.Ports}}"
