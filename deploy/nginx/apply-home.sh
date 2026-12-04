#!/usr/bin/env bash
# 把默认站点的「根」腾出来给对外主页，门户降到 /portal/。
#
#   站点根  /          → 静态主页（/srv/social-work/landing）
#   门户    /portal/   → 127.0.0.1:8099（保留 auth_basic）
#   工作台  /app/      → /srv/social-work/web/（旧 /sw/ 301 到这里）
#   其他    /dsh/ /sw-api/ /bridge/ /ecpt/ /trade/ /codebuddy/ 不动
#   /sync/             整段删除（Syncthing 容器已删，门户按钮同步移除）
#
# 用法：
#   sudo bash deploy/nginx/apply-home.sh          # 应用（自动备份 + nginx -t 失败回滚）
#   sudo bash deploy/nginx/apply-home.sh --revert # 回滚到最近一次备份
set -euo pipefail

SITE=/etc/nginx/sites-enabled/dsh-web
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PATCHER="$SRC/deploy/nginx/patch_dsh_web.py"
LANDING=/srv/social-work/landing
BACKUP_DIR=/etc/nginx/backup-home
HOST_HEADER=127.0.0.1

log()  { printf '\033[36m[home]\033[0m %s\n' "$*"; }
die()  { printf '\033[31m[home] 错误：%s\033[0m\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "需要 root：sudo bash $0"
[ -f "$SITE" ]      || die "找不到 $SITE"
[ -f "$PATCHER" ]   || die "找不到 $PATCHER"
mkdir -p "$BACKUP_DIR"

# ---------- 回滚 ----------
if [ "${1:-}" = "--revert" ]; then
  latest="$(ls -1t "$BACKUP_DIR"/dsh-web.* 2>/dev/null | head -1 || true)"
  [ -n "$latest" ] || die "没有可回滚的备份"
  cp -a "$latest" "$SITE"
  nginx -t >/dev/null 2>&1 || die "回滚后的配置仍不合法，请人工检查 $SITE"
  systemctl reload nginx
  log "已回滚到 $(basename "$latest")，并 reload"
  exit 0
fi

# ---------- 清掉 sites-enabled 里的旧副本 ----------
# include /etc/nginx/sites-enabled/* 会把 .bak-* 也当站点加载
# ⇒ nginx -t 一直报 two "conflicting server name _"。挪进备份目录，不再参与加载。
shopt -s nullglob
for stale in /etc/nginx/sites-enabled/dsh-web.bak-*; do
  mv "$stale" "$BACKUP_DIR/$(basename "$stale")"
  log "已移出旧副本 $(basename "$stale")（避免被 include 成重复站点）"
done
shopt -u nullglob

# ---------- 备份 ----------
STAMP="$(date +%Y%m%d-%H%M%S)"
cp -a "$SITE" "$BACKUP_DIR/dsh-web.$STAMP"
log "已备份 → $BACKUP_DIR/dsh-web.$STAMP"
ls -1t "$BACKUP_DIR"/dsh-web.* 2>/dev/null | tail -n +6 | xargs -r rm -f

# ---------- 私钥收敛 ----------
if [ -f /etc/nginx/ssl/dsh.key ]; then
  chown root:www-data /etc/nginx/ssl/dsh.key
  chmod 640 /etc/nginx/ssl/dsh.key
  log "私钥收敛：/etc/nginx/ssl/dsh.key → root:www-data 640"
fi

# ---------- 主页同步（worker 需要可读） ----------
rsync -a --chmod=D755,F644 --exclude '_shots' "$SRC/landing/" "$LANDING/"
log "主页已同步 → $LANDING（644）"

# ---------- 改写 ----------
if ! python3 "$PATCHER" "$SITE"; then
  cp -a "$BACKUP_DIR/dsh-web.$STAMP" "$SITE"
  die "改写未命中预期结构，已还原原文件（未动 nginx）"
fi

# ---------- 校验 ----------
if ! nginx -t; then
  cp -a "$BACKUP_DIR/dsh-web.$STAMP" "$SITE"
  die "nginx -t 失败，已还原原文件（未 reload）"
fi
systemctl reload nginx
log "nginx 已 reload"

# ---------- 自检 ----------
# 2026-12-05 审计 P2：此前 check 只打印 ✗，失败不累计，最后照样打印「完成」并 exit 0。
CHECK_FAIL=0
check() {  # $1 路径  $2 期望状态  $3 说明
  local code
  code="$(curl -sk -o /dev/null -w '%{http_code}' -H "Host: $HOST_HEADER" "https://127.0.0.1$1")"
  if [ "$code" = "$2" ]; then printf '  ✓ %-14s %s  %s\n' "$1" "$code" "$3"
  else printf '  ✗ %-14s %s（期望 %s）  %s\n' "$1" "$code" "$2" "$3"; CHECK_FAIL=$((CHECK_FAIL+1)); fi
}

title="$(curl -sk -H "Host: $HOST_HEADER" https://127.0.0.1/ | grep -o '<title>[^<]*' | head -1)"
log "自检："
printf '  根路径标题：%s\n' "${title#<title>}"
check /            200 "对外主页"
check /style.css   200 "主页样式"
check /portal/     401 "门户（Basic Auth 仍生效）"
check /app/        200 "工作台前端"
check /sw/         301 "旧入口跳 /app/"
check /app/app.css 200 "工作台样式"
check /dsh/        401 "DSH 控制台（会话门禁，原有行为）"
check /sync/       404 "Syncthing 残留已移除"
if [ "$CHECK_FAIL" -ne 0 ]; then
  log "自检有 $CHECK_FAIL 项未通过，请按上面 ✗ 排查（配置已写入并 reload，未自动回滚）"
  exit 1
fi
log "完成。清缓存或换标签页：https://<本机IP>/ 现在是主页，门户在 /portal/。"
