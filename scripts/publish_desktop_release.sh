#!/usr/bin/env bash
# 从 GitHub Actions 拉取已签名的桌面客户端 NSIS 包与 .sig，并发布到服务端更新源。
#
# 用法：
#   ./scripts/publish_desktop_release.sh <version> <gh_run_id> [notes]
set -euo pipefail

VERSION="${1:?用法: $0 <version> <gh_run_id> [notes]}"
RUN_ID="${2:?用法: $0 <version> <gh_run_id> [notes]}"
NOTES="${3:-桌面客户端更新至 v${VERSION}}"
REPO="${SW_DESKTOP_REPO:-nxz1026/social-worker-desktop}"
PUBLIC_BASE="${SOCIALWORK_PUBLIC_URL:-https://shegong.me}"
REL_DIR="/srv/social-work/state/desktop-releases"

TMP="$(mktemp -d /tmp/sw-desktop-rel-XXXXXX)"
trap 'rm -rf "$TMP"' EXIT

gh run download "$RUN_ID" --repo "$REPO" -n social-worker-desktop-windows-nsis -D "$TMP"
EXE_PATH="$(find "$TMP" -maxdepth 2 -name '*.exe' ! -name '*.sig' -print -quit)"
SIG_PATH="$(find "$TMP" -maxdepth 2 -name '*.exe.sig' -print -quit)"

if [ -z "$EXE_PATH" ]; then
    echo "错误：未在 run $RUN_ID 的产物中找到 .exe" >&2
    exit 1
fi
if [ -z "$SIG_PATH" ]; then
    echo "错误：未在 run $RUN_ID 的产物中找到 .exe.sig（请检查 TAURI_SIGNING_PRIVATE_KEY Secret）" >&2
    exit 1
fi

mkdir -p "$REL_DIR"
EXE_NAME="$(basename "$EXE_PATH")"
# 先原子替换二进制与签名，最后原子替换 latest.json，防止并发客户端读到残包/截断清单
cp -f "$EXE_PATH" "$REL_DIR/.${EXE_NAME}.tmp.$$"
chmod 644 "$REL_DIR/.${EXE_NAME}.tmp.$$"
mv -f "$REL_DIR/.${EXE_NAME}.tmp.$$" "$REL_DIR/$EXE_NAME"
cp -f "$SIG_PATH" "$REL_DIR/.${EXE_NAME}.sig.tmp.$$"
chmod 644 "$REL_DIR/.${EXE_NAME}.sig.tmp.$$"
mv -f "$REL_DIR/.${EXE_NAME}.sig.tmp.$$" "$REL_DIR/${EXE_NAME}.sig"

python3 - "$VERSION" "$EXE_NAME" "$REL_DIR/${EXE_NAME}.sig" "$PUBLIC_BASE" "$NOTES" "$REL_DIR/latest.json" <<'PY'
import json, os, sys, tempfile, urllib.parse
from datetime import datetime, timezone
from pathlib import Path

version, exe_name, sig_file, base_url, notes, out_file = sys.argv[1:7]
sig = Path(sig_file).read_text(encoding="utf-8").strip()
dl_url = f"{base_url.rstrip('/')}/sw-api/api/public/desktop/download/{urllib.parse.quote(exe_name, safe='')}"
manifest = {
    "version": version,
    "notes": notes,
    "pub_date": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "platforms": {
        "windows-x86_64": {
            "signature": sig,
            "url": dl_url,
        }
    },
}
out_path = Path(out_file)
fd, tmp_name = tempfile.mkstemp(prefix=".latest.", suffix=".json.tmp", dir=str(out_path.parent))
try:
    os.chmod(tmp_name, 0o644)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, ensure_ascii=False, indent=2)
    os.replace(tmp_name, out_path)
except Exception:
    try:
        os.unlink(tmp_name)
    except OSError:
        pass
    raise
print("已写入更新清单:", out_file)
print(json.dumps(manifest, ensure_ascii=False, indent=2))
PY
