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
DIRS=(api engine scripts config web landing docs migrations)
MIN_ROUTES=60
RSYNC_OPTS=(-a --itemize-changes)
[ "${1:-}" = "--dry-run" ] && RSYNC_OPTS+=(--dry-run)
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

STAMP="$(date +%Y%m%d-%H%M%S)"
BACKUP_DIR="$PROD/.deploy-backups"
SNAPSHOT="$BACKUP_DIR/pre-$STAMP.tar.gz"
ROLLBACK_DIRS=(api engine scripts web landing docs migrations)

if [ -z "$DRY" ]; then
    mkdir -p "$BACKUP_DIR"
    EXISTING_DIRS=()
    for d in "${ROLLBACK_DIRS[@]}"; do
        [ -d "$PROD/$d" ] && EXISTING_DIRS+=("$d")
    done
    if [ "${#EXISTING_DIRS[@]}" -gt 0 ]; then
        echo "== 备份当前生产代码快照 → $SNAPSHOT =="
        tar -czf "$SNAPSHOT" -C "$PROD" \
            --exclude='__pycache__' --exclude='*.pyc' \
            "${EXISTING_DIRS[@]}"
        # 只保留最近 5 份快照
        ls -1t "$BACKUP_DIR"/pre-*.tar.gz 2>/dev/null | tail -n +6 | xargs -r rm -f
    fi
fi

rollback_prod() {
    echo "!! 部署健康检查未通过，开始自动回滚生产代码..."
    if [ -f "$SNAPSHOT" ]; then
        tar -xzf "$SNAPSHOT" -C "$PROD"
        systemctl --user restart social-work-api.service || true
        sleep 2
        echo "!! 已回滚至快照 $SNAPSHOT，服务状态：$(systemctl --user is-active social-work-api.service || true)"
    else
        echo "!! 未找到回滚快照 $SNAPSHOT，请人工介入排查"
    fi
}

if [ -z "$DRY" ] && [ -f "$REPO/web-src/package.json" ]; then
    if ! command -v pnpm >/dev/null 2>&1 || [ ! -d "$REPO/web-src/node_modules" ]; then
        echo "  ! 检测到 web-src/package.json，但缺少 pnpm 或 node_modules，已中止部署（生产未改动）"
        exit 1
    fi
    echo "== 构建 v7 前端（web-src → web/）=="
    pnpm --dir "$REPO/web-src" build
fi

echo "== 同步 $REPO → $PROD =="
for d in "${DIRS[@]}"; do
    src="$REPO/$d"
    [ -d "$src" ] || { echo "  跳过 $d（不存在）"; continue; }
    echo "-- $d"
    # config/ 里有部署机专属数据（飞书凭据、通知 webhook、server_endpoint），
    # 全量覆盖会把生产配置冲掉。含凭据/主机信息的文件一律不同步，只同步纯代码用的配置。
    rsync "${RSYNC_OPTS[@]}" \
        --exclude '__pycache__' --exclude '*.pyc' --exclude '*.bak-*' \
        --exclude 'feishu-flow.yaml' --exclude 'notify.yaml' \
        --exclude 'server_endpoint.txt' --exclude 'api.yaml' \
        --exclude '_shots' \
        "$src/" "$PROD/$d/"
done

# 新 index.html 与新 hashed 资源就位后，再清理已不再存在于开发仓的旧 js/css（消除部署窗口白屏）
if [ -z "$DRY" ] && [ -d "$PROD/web/assets" ] && [ -d "$REPO/web/assets" ]; then
    for f in "$PROD/web/assets/"*.js "$PROD/web/assets/"*.css; do
        [ -f "$f" ] || continue
        base="$(basename "$f")"
        [ -f "$REPO/web/assets/$base" ] || rm -f "$f"
    done
fi

# 静态文件权限：rsync 会连权限一起覆盖。开发仓里被脚本重写过的文件可能是 600，
# 同步过去 nginx 直接 403。递归修复 web/ 与 landing/。
if [ -z "$DRY" ]; then
    for sdir in "$PROD/web" "$PROD/landing"; do
        if [ -d "$sdir" ]; then
            find "$sdir" -type d -exec chmod 755 {} +
            find "$sdir" -type f \
                \( -name '*.js' -o -name '*.css' -o -name '*.html' -o -name '*.svg' -o -name '*.png' -o -name '*.webp' -o -name '*.ico' -o -name '*.woff2' -o -name '*.json' -o -name '*.mp4' -o -name '*.webm' \) \
                -exec chmod 644 {} +
        fi
    done
fi

# 2026-12-05 审计：rsync 不带 --delete，开发仓删掉的模块会永远滞留在生产。
# 不加全局 --delete：改为显式清单，删前留 .bak。
RETIRED_FILES=(
    "engine/doc_mirror.py"
    "engine/people.py"
    "engine/dynamic_projects.py"
    "tests/test_engine_doc_mirror.py"
    "api/routes/activities.py"
    "api/routes/agent.py"
    "api/routes/assets.py"
    "api/routes/feishu_field.py"
    "api/routes/materials.py"
    "api/routes/misc.py"
    "api/routes/projects.py"
    "api/shared/agent_ops.py"
    "api/shared/calendar_sync.py"
    "api/shared/dashboard_svc.py"
    "api/shared/delivery.py"
    "api/shared/domain.py"
    "api/shared/parse.py"
    "api/shared/paths.py"
    "api/shared/photos.py"
    "api/shared/sw_tasks.py"
    "api/services/activity_files.py"
    "api/services/__init__.py"
    "api/status.py"
    "api/code_pool.py"
    "engine/satisfaction.py"
    "engine/tidy.py"
    "engine/feishu_client.py"
    "engine/feishu_sync.py"
    "engine/readme.py"
    "engine/plan_sheet.py"
    "engine/plan_parse.py"
    "engine/caption.py"
    "engine/coding.py"
    "engine/grounding.py"
    "engine/project_checks.py"
    "engine/name_parse.py"
    "engine/project_parse.py"
    "engine/activity.py"
    "engine/photos.py"
    "engine/checks.py"
    "engine/checks_scan.py"
    "engine/activity_facts.py"
    "engine/ingest.py"
    "engine/field_notes.py"
    "scripts/migrate_v6_to_v7.py"
    "scripts/verify_v7_migration.py"
    "scripts/build_sat_summary_template.py"
    "scripts/text_ingest.py"
    "scripts/classify_rules.py"
    "scripts/compress_photos.py"
    "scripts/check_activity.py"
    "scripts/stats.py"
    "scripts/satisfaction.py"
    "scripts/sync_feishu.py"
    "scripts/invoice_report.py"
    "scripts/audit_log.py"
    "scripts/image_policy.py"
    "scripts/name_parse.py"
    "engine/ai_tone_corpus.py"
    "engine/ai_tone_eval.py"
    "api/shared/bg_jobs.py"
    "engine/copilot/user_skills.py"
    "engine/copilot/resolver.py"
    "engine/v7/contact_sheet_matcher.py"
    "api/routes/backup.py"
    "scripts/ima_sync.py"
    "landing/style.css"
    "landing/main.js"
    "landing/favicon.svg"
    "web/admin-projects.js"
    "web/admin-user-creds.js"
    "web/app.css"
    "web/app.js"
    "web/core.js"
    "web/feishu-bind.js"
    "web/util.js"
    "web/modules/activity-modals.js"
    "web/modules/activity-stage.js"
    "web/modules/activity-tools.js"
    "web/modules/activity.js"
    "web/modules/admin.js"
    "web/modules/copilot.js"
    "web/modules/credentials.js"
    "web/modules/docs.js"
    "web/modules/events.js"
    "web/modules/kb.js"
    "web/modules/people-activity.js"
    "web/modules/people.js"
    "web/modules/project-wizard.js"
    "web/modules/projects.js"
    "web/modules/shell.js"
    "web/modules/templates-sync.js"
    "web/modules/ui.js"
    "web/modules/workbench-ext.js"
)
RETIRED_BACKUP_DIR="$BACKUP_DIR/retired-$STAMP"
for f in "${RETIRED_FILES[@]}"; do
    if [ -f "$PROD/$f" ]; then
        echo "-- 退役文件 $f"
        if [ -z "$DRY" ]; then
            mkdir -p "$RETIRED_BACKUP_DIR/$(dirname "$f")"
            mv "$PROD/$f" "$RETIRED_BACKUP_DIR/$f"
        fi
    fi
done
if [ -z "$DRY" ]; then
    # 清理之前遗留在公网 web/ 下的 *.bak-* 旧备份
    find "$PROD/web" -name '*.bak-*' -type f -exec sh -c '
        mkdir -p "$1/legacy-web-bak" && mv "$2" "$1/legacy-web-bak/"
    ' _ "$RETIRED_BACKUP_DIR" {} \;
    if [ -d "$PROD/web/modules" ]; then
        rmdir "$PROD/web/modules" 2>/dev/null || true
    fi
fi

if [ -n "$DRY" ]; then
    echo "== dry-run，未重启服务 =="
    exit 0
fi

git -C "$REPO" rev-parse --short HEAD > "$PROD/.git-sha" 2>/dev/null || true

echo "== 重启服务 =="
_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export XDG_RUNTIME_DIR="$_RUNTIME_DIR"
export DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-unix:path=${_RUNTIME_DIR}/bus}"
if ! systemctl --user restart social-work-api.service; then
    rollback_prod
    exit 1
fi

echo "== 端点数与健康校验 =="
n=0
for _ in 1 2 3 4 5 6 7 8 9 10; do
    n=$(curl -sf http://127.0.0.1:8001/openapi.json \
        | python3 -c "import sys,json;print(len(json.load(sys.stdin)['paths']))" 2>/dev/null || echo 0)
    if [ "$n" -ge "$MIN_ROUTES" ]; then
        break
    fi
    sleep 1
done
echo "  服务状态: $(systemctl --user is-active social-work-api.service || true)"
echo "  路由数: $n（基线 >= $MIN_ROUTES）"
if ! systemctl --user is-active --quiet social-work-api.service || [ "$n" -lt "$MIN_ROUTES" ]; then
    echo "  ! 服务未就绪或路由数异常（$n < $MIN_ROUTES）"
    rollback_prod
    exit 1
fi

echo "== 完成：https://<host>/app/ =="
