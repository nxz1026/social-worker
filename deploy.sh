#!/usr/bin/env bash
# 部署到生产目录 /srv/social-work 并重启服务。
#
# 背景：仓库 /home/ubuntu/DSH/social-worker 是开发目录，
# 生产服务跑的是 /srv/social-work 下的副本，两者独立。
# 每次改完代码必须跑本脚本，否则 systemd 服务还是旧代码。
#
# 用法：
#   ./deploy.sh            # 同步 + 重启
#   ./deploy.sh --dry-run  # 只列出会改哪些文件
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROD="/srv/social-work"
# landing 以前靠手工 rsync，官网文案改了部署不带过去 → 线上与仓库不一致。
DIRS=(api engine scripts config web landing docs)
DRY=""
[ "${1:-}" = "--dry-run" ] && DRY="--dry-run"

# 资产验收放在同步之前：验收不过就什么都不做，生产仍是旧版本。
# 放在同步之后的话，新代码已经对外服务了，验收失败只能报错、拦不住。
echo "== 部署前资产验收（模板/项目数据不入库，跳过不算通过）=="
# set -e 下不能写 `python3 ...; va=$?`：非零退出会当场终止脚本，
# 后面的 va=$? 与提示语都是死代码，运维看不到「生产未改动」这句关键信息。
if ! SOCIAL_WORK_TEST_REPO="${TEST_REPO:-$REPO}" \
     python3 "$REPO/scripts/verify_assets.py"; then
    echo "  ! 资产验收未通过，已中止部署（生产未改动）"
    exit 1
fi

echo "== 同步 $REPO → $PROD =="
for d in "${DIRS[@]}"; do
    src="$REPO/$d"
    [ -d "$src" ] || { echo "  跳过 $d（不存在）"; continue; }
    echo "-- $d"
    # config/ 里有部署机专属数据（飞书凭据、通知 webhook、server_endpoint），
    # 全量覆盖会把生产配置冲掉。2026-11-24 实测：生产 config/api.yaml 的
    # upload.max_mb 曾被开发仓的旧值覆盖回 50。含凭据/主机信息的文件一律不同步，
    # 只同步纯代码用的配置。
    rsync -a --itemize-changes $DRY \
        --exclude '__pycache__' --exclude '*.pyc' --exclude '*.bak-*' \
        --exclude 'feishu-flow.yaml' --exclude 'notify.yaml' \
        --exclude 'server_endpoint.txt' --exclude 'api.yaml' \
        "$src/" "$PROD/$d/"
done

# 静态文件权限：rsync 会连权限一起覆盖。开发仓里被脚本重写过的文件可能是 600，
# 同步过去 nginx 直接 403（2026-12-08 实测 core.js 变 600 导致前端白屏）。
if [ -z "$DRY" ] && [ -d "$PROD/web" ]; then
    find "$PROD/web" -maxdepth 1 -type f \
        \( -name '*.js' -o -name '*.css' -o -name '*.html' \) -exec chmod 644 {} +
fi

# 2026-12-05 审计：rsync 不带 --delete，开发仓删掉的模块会永远滞留在生产。
# 不加全局 --delete：生产目录有只在那儿存在的文件（如 scripts/audit_log.py，
# scripts/delete.py 与 scan-inbox.py 会 import 它）。改为显式清单，删前留 .bak。
RETIRED_FILES=(
    "engine/doc_mirror.py"
    "tests/test_engine_doc_mirror.py"
)
STAMP="$(date +%Y%m%d-%H%M%S)"
for f in "${RETIRED_FILES[@]}"; do
    if [ -f "$PROD/$f" ]; then
        echo "-- 退役文件 $f"
        if [ -z "$DRY" ]; then
            cp -p "$PROD/$f" "$PROD/$f.bak-$STAMP"
            rm -f "$PROD/$f"
        fi
    fi
done

if [ -n "$DRY" ]; then
    echo "== dry-run，未重启服务 =="
    exit 0
fi

git -C "$REPO" rev-parse --short HEAD > "$PROD/.git-sha" 2>/dev/null || true

echo "== 重启服务 =="
export DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1001/bus
export XDG_RUNTIME_DIR=/run/user/1001
systemctl --user restart social-work-api.service
sleep 4
systemctl --user is-active social-work-api.service

echo "== 端点数校验 =="
n=$(curl -s http://127.0.0.1:8001/openapi.json \
    | python3 -c "import sys,json;print(len(json.load(sys.stdin)['paths']))" 2>/dev/null || echo 0)
echo "  路由数: $n"
[ "$n" -ge 30 ] || { echo "  ! 路由数异常，服务可能没起来"; exit 1; }

echo "== 完成：https://<host>/sw/ =="
