#!/usr/bin/env bash
# 安装「社工工作台」对外站点：shegong.me（或指定域名）
#
# 用法：
#   sudo bash deploy/nginx/install-shegong.sh                 # 用默认域名 shegong.me
#   sudo SHEGONG_DOMAIN=example.com bash deploy/nginx/install-shegong.sh
#   sudo bash deploy/nginx/install-shegong.sh --remove        # 撤掉站点（不动文件）
#
# 做的事：
#   1. 把 landing/ 同步到 /srv/social-work/landing/
#   2. 备份现有配置 → /etc/nginx/backup-shegong-<时间戳>/
#   3. 生成 sites-available/<域名>.conf 并软链到 sites-enabled
#   4. nginx -t 失败自动回滚；成功后 reload
#   5. 用 Host 头本地自检：落地页 200、/app/ 200、/sw-api/openapi.json 200
#
# 前提：域名已解析到本机；证书暂时复用现有自签 /etc/nginx/ssl/dsh.crt，
#       换成 Let's Encrypt 见 docs/服务器部署.md「对外站点」一节。

set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
DOMAIN="${SHEGONG_DOMAIN:-shegong.me}"
CONF_TMPL="$REPO/deploy/nginx/shegong.me.conf"
LANDING_SRC="$REPO/landing"
LANDING_DST="/srv/social-work/landing"
AVAIL="/etc/nginx/sites-available/${DOMAIN}.conf"
ENABLED="/etc/nginx/sites-enabled/${DOMAIN}.conf"
STAMP="$(date +%Y%m%dT%H%M%S)"
BACKUP="/etc/nginx/backup-shegong-${STAMP}"
NGINX="/usr/sbin/nginx"
WITH_TLS_USER="www-data"

say() { printf '  %s\n' "$*"; }
die() { printf '  ! %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "需要 root：sudo bash $0"

# ---------- 卸载 ----------
if [ "${1:-}" = "--remove" ]; then
    say "移除站点 $DOMAIN"
    rm -f "$ENABLED"
    [ -f "$AVAIL" ] && mv "$AVAIL" "$AVAIL.removed-${STAMP}"
    "$NGINX" -t && systemctl reload nginx
    say "已移除；配置留档 $AVAIL.removed-${STAMP}"
    exit 0
fi

# ---------- 前置检查 ----------
[ -f "$CONF_TMPL" ] || die "找不到模板 $CONF_TMPL"
[ -d "$LANDING_SRC" ] || die "找不到落地页目录 $LANDING_SRC"
[ -x "$NGINX" ] || die "找不到 $NGINX"
[ -f /etc/nginx/ssl/dsh.crt ] || die "找不到现有证书 /etc/nginx/ssl/dsh.crt（换证书见部署文档）"
command -v rsync >/dev/null || die "需要 rsync"

# 2026-12-05 审计 P1-D：现有自签证书 SAN 只有 IP，域名访问会被客户端拒绝。
# 这里只做提醒，不改变安装流程；受信任证书的签发见 docs/服务器部署.md。
if ! openssl x509 -in /etc/nginx/ssl/dsh.crt -noout -text 2>/dev/null \
        | grep -q "$DOMAIN"; then
    printf '  ! 警告：证书 SAN 不含 %s，浏览器会报证书错误。上线前请换受信任证书。\n' "$DOMAIN" >&2
fi

say "域名      : $DOMAIN"
say "落地页    : $LANDING_SRC → $LANDING_DST"
say "应用前端  : /srv/social-work/web/（不动，已存在）"
say "API 上游  : 127.0.0.1:8001"

# ---------- 1. 静态站 ----------
install -d -o ubuntu -g ubuntu -m 755 "$LANDING_DST"
rsync -a --delete --chmod=D755,F644 --exclude '_shots/' "$LANDING_SRC/" "$LANDING_DST/"
chown -R ubuntu:ubuntu "$LANDING_DST"
say "落地页已同步：$(ls "$LANDING_DST" | tr '\n' ' ')"

# ---------- 2. 备份 ----------
# 2026-12-05 审计 P1-C：此前 sites-available/<域名>.conf 与 sites-enabled 同名软链
# 都复制到同一备份路径，软链后拷会覆盖真正的配置备份；回滚时 cp 源目标相同，
# 结果两边全被删。现在分开备份：配置存 <名>.conf.avail，并额外记录软链目标，
# 另存「是否存在」的状态文件，回滚严格按记录还原。
install -d -m 700 "$BACKUP"
STATE="$BACKUP/state.env"
: > "$STATE"
backup_one() {                  # $1=路径 $2=标签 $3=备份文件名
    local path="$1" tag="$2" dst="$3"
    if [ -L "$path" ]; then
        echo "${tag}=link" >> "$STATE"
        readlink "$path" > "$BACKUP/$dst.link"
    elif [ -f "$path" ]; then
        echo "${tag}=file" >> "$STATE"
        cp -a "$path" "$BACKUP/$dst"
    else
        echo "${tag}=absent" >> "$STATE"
    fi
}
backup_one "$AVAIL" AVAIL "$(basename "$AVAIL").avail"
backup_one "$ENABLED" ENABLED "$(basename "$ENABLED").enabled"
DWEB="/etc/nginx/sites-enabled/dsh-web"
if [ -f "$DWEB" ]; then
    echo "DASH=file" >> "$STATE"
    cp -a "$DWEB" "$BACKUP/dsh-web"
else
    echo "DASH=absent" >> "$STATE"
fi
say "配置已备份到 $BACKUP（AVAIL=$(grep '^AVAIL=' "$STATE" | cut -d= -f2) ENABLED=$(grep '^ENABLED=' "$STATE" | cut -d= -f2)）"

restore() {
    local tag path dst kind
    purge "$ENABLED"
    [ "$(sed -n 's/^ENABLED=//p' "$STATE")" = "file" ] \
        && cp -a "$BACKUP/$(basename "$ENABLED").enabled" "$ENABLED" || true
    [ "$(sed -n 's/^ENABLED=//p' "$STATE")" = "link" ] \
        && ln -sfn "$(cat "$BACKUP/$(basename "$ENABLED").enabled.link")" "$ENABLED" || true
    purge "$AVAIL"
    [ "$(sed -n 's/^AVAIL=//p' "$STATE")" = "file" ] \
        && cp -a "$BACKUP/$(basename "$AVAIL").avail" "$AVAIL" || true
}

purge() { rm -f "$1"; }

# ---------- 3. 写入并启用 ----------
sed "s/__DOMAIN__/${DOMAIN}/g" "$CONF_TMPL" > "$AVAIL"
chmod 644 "$AVAIL"
ln -sfn "$AVAIL" "$ENABLED"

# ---------- 4. 校验（失败回滚） ----------
if ! "$NGINX" -t; then
    say "nginx -t 未通过，回滚"
    restore
    if "$NGINX" -t; then
        die "已回滚到安装前状态，nginx 未 reload"
    fi
    die "回滚后 nginx -t 仍失败！原配置在 $BACKUP，请人工检查 /etc/nginx"
fi

systemctl reload nginx
say "nginx 已 reload"

# ---------- 5. 本地自检 ----------
check() {
    local path="$1" want="$2" code
    code="$(curl -k -sS -o /dev/null -w '%{http_code}' -H "Host: ${DOMAIN}" "https://127.0.0.1${path}" || true)"
    if [ "$code" = "$want" ]; then
        say "OK   $path → $code"
    else
        say "FAIL $path → ${code:-无响应}（期望 $want）"
        return 1
    fi
}

sleep 1
fail=0
check / 200 || fail=1
check /app/ 200 || fail=1
check /sw-api/openapi.json 200 || fail=1
grep -qi "社工工作台" <(curl -k -sS -H "Host: ${DOMAIN}" https://127.0.0.1/) || { say "FAIL 首页没抓到品牌名"; fail=1; }

if [ "$fail" -ne 0 ]; then
    # 2026-12-05 审计 P2：自检失败必须把已上线配置撤掉并回滚，不能留着半成品。
    say "自检未全通过，回滚配置"
    restore
    "$NGINX" -t && systemctl reload nginx
    die "自检失败，已回滚到安装前状态（备份 $BACKUP）"
fi

say "完成。域名解析生效后访问 https://${DOMAIN}/"
