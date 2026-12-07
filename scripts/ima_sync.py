#!/usr/bin/env python3
"""IMA 单向备份：工作台 projects/ 必要文档 → IMA 知识库「社工」。

只推不读、不删、不覆盖；对账靠「相对路径 + 文件名 + 字节数」，不依赖时间戳。
IMA 侧目录严格镜像工作台：项目/协议|方案|报告|其他、项目/活动/活动目录。

只同步「有写权限」的项目：user_projects 里至少有一个账号对该项目 access='write'。
没授权给任何人的项目（新建未分配、纯只读共享）不进 IMA；写权限查不到时
本轮整体不同步（fail closed），交给 OnFailure 告警。

用法:
  python3 scripts/ima_sync.py --list
  python3 scripts/ima_sync.py --dry-run
  python3 scripts/ima_sync.py [--project 项目名] [--force]
                             [--ledger PATH] [--root PATH] [--kb-id ID] [--all]
"""
import argparse
import hashlib
import json
import os
import shutil
import tempfile
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

TZ = timezone(timedelta(hours=8))
DEFAULT_ROOT = Path("/srv/social-work")
DEFAULT_KB = "ima_kb_1J2W4UyY"
SKILL_DIR = Path("/home/ubuntu/.dsh/skills/ima-skill")
IMA_API = SKILL_DIR / "ima_api.cjs"
COS_UPLOAD = SKILL_DIR / "knowledge-base" / "scripts" / "cos-upload.cjs"
CRED_DIR = Path.home() / ".config" / "ima"

PROJECT_DIRS = ("协议", "方案", "报告", "其他")
ACTIVITY_DIR = "活动"
ACTIVITY_PREFIXES = ("01-", "02-", "05-", "06-", "07-", "08-", "21-")

EXT_MEDIA = {".pdf": 1, ".docx": 3, ".doc": 3, ".xlsx": 5, ".xls": 5}
CONTENT_TYPES = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".doc": "application/msword",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".xls": "application/vnd.ms-excel",
}
MB = 1024 * 1024
SIZE_LIMITS = {1: 200 * MB, 3: 200 * MB, 5: 10 * MB}


def log(msg):
    print(f"[{datetime.now(TZ):%Y-%m-%d %H:%M:%S}] {msg}", file=sys.stderr, flush=True)


def now_iso():
    return datetime.now(TZ).isoformat(timespec="seconds")


# ---------- 扫描 ----------

def _scan_dir(d, parts, items, skipped, prefixes=None):
    for f in sorted(d.iterdir()):
        if not f.is_file():
            continue
        name = f.name
        ext = f.suffix.lower()
        if name.startswith(("_", ".")):
            if ext in EXT_MEDIA:
                skipped.append({"key": "/".join(parts + [name]), "reason": "文件名以 _ 或 . 开头"})
            continue
        if prefixes is not None and not name.startswith(prefixes):
            if ext in EXT_MEDIA:
                skipped.append({"key": "/".join(parts + [name]), "reason": "活动层前缀不在白名单"})
            continue
        if ext not in EXT_MEDIA:
            continue
        size = f.stat().st_size
        media_type = EXT_MEDIA[ext]
        if size <= 0:
            skipped.append({"key": "/".join(parts + [name]), "reason": "空文件"})
            continue
        limit = SIZE_LIMITS[media_type]
        if size > limit:
            skipped.append({"key": "/".join(parts + [name]), "reason": f"超过 {limit // MB} MB 上限"})
            continue
        items.append({
            "key": "/".join(parts + [name]),
            "path": str(f),
            "size": size,
            # 2026-12-05 审计 P2：只比 size 时「内容变了但字节数相同」会永久漏同步
            "sha256": _sha256(f),
            "media_type": media_type,
            "parts": parts + [name],
        })


def _sha256(path, chunk=1 << 20):
    """流式算文件摘要，不整文件进内存。"""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def collect(root, project=None, allowed=None):
    """返回 (应推 items, 跳过 skipped)；只扫白名单层级，不递归子目录。

    allowed: 允许同步的项目名集合（None = 不过滤）。不在集合里的项目
    整目录跳过，并在 skipped 里留一条原因，方便 --list 对账。
    """
    items, skipped = [], []
    projects_dir = Path(root) / "projects"
    if not projects_dir.is_dir():
        return items, skipped
    for pdir in sorted(projects_dir.iterdir()):
        if not pdir.is_dir() or pdir.name.startswith("."):
            continue
        if project and pdir.name != project:
            continue
        if allowed is not None and pdir.name not in allowed:
            skipped.append({"key": pdir.name, "reason": "项目无写权限授权，整项目不同步"})
            continue
        for sub in PROJECT_DIRS:
            d = pdir / sub
            if d.is_dir():
                _scan_dir(d, [pdir.name, sub], items, skipped)
        act_root = pdir / ACTIVITY_DIR
        if act_root.is_dir():
            for ad in sorted(act_root.iterdir()):
                if not ad.is_dir() or ad.name.startswith("."):
                    continue
                _scan_dir(ad, [pdir.name, ACTIVITY_DIR, ad.name], items, skipped,
                          prefixes=ACTIVITY_PREFIXES)
    return items, skipped


# ---------- 写权限过滤 ----------

def _load_dsn(root=DEFAULT_ROOT):
    """取 PG 连接串：环境变量 > <root>/.env.service > <root>/.env > config 的 db.dsn。"""
    dsn = os.environ.get("SOCIALWORK_DB_DSN", "").strip()
    if dsn:
        return dsn
    for name in (".env.service", ".env"):
        p = Path(root) / name
        try:
            for line in p.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line.startswith("SOCIALWORK_DB_DSN="):
                    return line.split("=", 1)[1].strip()
        except OSError:
            continue
    return ""


def write_projects(root=DEFAULT_ROOT):
    """有写权限的项目名集合：user_projects 里至少一个账号 access='write'。

    2026-12-07 需求：同事加入后项目按账号隔离，只有「有人能写」的项目才
    单向备份进 IMA；新建未分配、只授了 readonly 的项目不推。
    """
    dsn = _load_dsn(root)
    if not dsn:
        raise RuntimeError("未配置 SOCIALWORK_DB_DSN，无法校验项目写权限")
    import psycopg
    with psycopg.connect(dsn) as conn, conn.cursor() as cur:
        cur.execute("SELECT DISTINCT project FROM user_projects WHERE access = 'write'")
        return {str(row[0]) for row in cur.fetchall()}


# ---------- 账本 ----------

def _unchanged(entry, item) -> bool:
    """账本里记的那份和磁盘上的是不是同一份。

    2026-12-05 审计 P2：旧账本只记 size，内容改了但字节数没变会被永久跳过。
    现在以 sha256 为准；老账本没有 sha256 时退回比 size（升级后首轮会补算）。
    """
    if entry.get("sha256"):
        return entry["sha256"] == item.get("sha256")
    return entry.get("size") == item.get("size")


def load_ledger(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    data.setdefault("version", 1)
    data.setdefault("kb_id", DEFAULT_KB)
    if not isinstance(data.get("items"), dict):
        data["items"] = {}
    return data


def save_ledger(path, ledger):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


# ---------- IMA 网络调用（测试可 monkeypatch） ----------

def _read_cred(name):
    try:
        for line in (CRED_DIR / name).read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                return line
    except OSError:
        pass
    return ""


def _api(api_name, body):
    """调 ima_api.cjs，返回解析后的 JSON（业务 code 由调用方判断）。"""
    env = dict(os.environ)
    client_id = _read_cred("client_id")
    api_key = _read_cred("api_key")
    if client_id:
        env["IMA_CLIENT_ID"] = client_id
    if api_key:
        env["IMA_API_KEY"] = api_key
    r = subprocess.run(
        ["node", str(IMA_API), api_name, json.dumps(body, ensure_ascii=False)],
        capture_output=True, text=True, timeout=180, env=env,
    )
    if r.returncode != 0:
        raise RuntimeError(f"{api_name} 调用失败 rc={r.returncode}: {(r.stderr or r.stdout).strip()[:300]}")
    try:
        return json.loads(r.stdout)
    except ValueError:
        raise RuntimeError(f"{api_name} 返回非 JSON: {r.stdout.strip()[:300]}")


_SECRET_ARG_KEYS = {"--secret-id", "--secret-key", "--token"}


def _cos_upload(path, cred, content_type):
    """调 cos-upload.cjs；非零退出抛异常（调用方不得再调 add_knowledge）。

    2026-12-05 审计 P2：凭据走命令行参数时，本机任何用户 `ps`/`/proc/<pid>/cmdline`
    都能读到 COS secret-key。这里把三类机密改为「命令行只留 --<k>-file 指向
    0600 的 proc 替代文件」，文件在子进程退出后立即删除；非机密参数照旧走 argv。
    """
    secret_files = []
    tmpdir = tempfile.mkdtemp(prefix="ima-cos-")
    try:
        cmd = ["node", str(COS_UPLOAD),
               "--file", str(path),
               "--bucket", str(cred.get("bucket_name", "")),
               "--region", str(cred.get("region", "")),
               "--cos-key", str(cred.get("cos_key", "")),
               "--content-type", content_type,
               "--start-time", str(cred.get("start_time", "")),
               "--expired-time", str(cred.get("expired_time", "")),
               "--timeout", "300000"]
        for flag, key in (("--secret-id", "secret_id"), ("--secret-key", "secret_key"),
                          ("--token", "token")):
            fd, fp = tempfile.mkstemp(dir=tmpdir, prefix=flag.lstrip("-") + "-")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(str(cred.get(key, "")))
            os.chmod(fp, 0o600)
            secret_files.append(fp)
            cmd += [flag + "-file", fp]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    finally:
        for fp in secret_files:
            try:
                os.unlink(fp)
            except OSError:
                pass
        shutil.rmtree(tmpdir, ignore_errors=True)
    if r.returncode != 0:
        raise RuntimeError(f"cos-upload 失败 rc={r.returncode}: {(r.stderr or r.stdout).strip()[:300]}")


def _list_children(kb, folder_id):
    """翻页取某层全部条目；folder_id 为空串表示根目录。"""
    out, cursor = [], ""
    while True:
        body = {"knowledge_base_id": kb, "cursor": cursor, "limit": 50}
        if folder_id:
            body["folder_id"] = folder_id
        resp = _api("openapi/wiki/v1/get_knowledge_list", body)
        if resp.get("code") != 0:
            raise RuntimeError(f"get_knowledge_list: {resp.get('msg')}")
        data = resp.get("data") or {}
        out.extend(data.get("knowledge_list") or [])
        if data.get("is_end", True):
            break
        cursor = data.get("next_cursor") or ""
        if not cursor:
            break
    return out


class Folders:
    """按层解析/创建 IMA 文件夹；dry-run 只读不建。"""

    def __init__(self, kb, dry_run=False):
        self.kb = kb
        self.dry_run = dry_run
        self.cache = {}
        self.listed = {}
        self.planned = []

    def ensure(self, parent_id, name, label):
        """parent_id: "" 根目录；None 表示父层不存在/未创建。

        父层为 None 时直接返回 None（不再调接口，也不重复打印）；
        「新建文件夹」只在真正没有该文件夹时打印一次。
        """
        if parent_id is None:
            return None
        key = (parent_id, name)
        if key in self.cache:
            return self.cache[key]
        # 审计 P3：dry-run 也必须读远端目录，否则已有文件夹被报成「将新建」。
        if parent_id not in self.listed:
            self.listed[parent_id] = _list_children(self.kb, parent_id)
        for it in self.listed.get(parent_id) or []:
            if it.get("media_type") == 99 and it.get("title") == name:
                self.cache[key] = it.get("media_id")
                return it.get("media_id")
        if self.dry_run:
            self.planned.append(label)
            log(f"  将新建文件夹 {label}")
            self.cache[key] = None
            return None
        body = {"knowledge_base_id": self.kb, "name": name}
        if parent_id:
            body["folder_id"] = parent_id
        resp = _api("openapi/wiki/v1/create_folder", body)
        if resp.get("code") != 0:
            raise RuntimeError(f"create_folder({label}): {resp.get('msg')}")
        folder_id = (resp.get("data") or {}).get("media_id")
        if not folder_id:
            raise RuntimeError(f"create_folder({label}) 未返回 media_id")
        self.cache[key] = folder_id
        self.listed.setdefault(parent_id, []).append(
            {"title": name, "media_id": folder_id, "media_type": 99})
        log(f"  新建文件夹 {label}")
        return folder_id

    def ensure_chain(self, parts, label):
        parent = ""
        for i, name in enumerate(parts):
            parent = self.ensure(parent, name, "/".join(parts[: i + 1]))
        return parent


# ---------- 单文件同步 ----------

def _check_repeated(kb, folder_id, name, media_type):
    body = {"params": [{"name": name, "media_type": media_type}], "knowledge_base_id": kb}
    if folder_id:
        body["folder_id"] = folder_id
    resp = _api("openapi/wiki/v1/check_repeated_names", body)
    if resp.get("code") != 0:
        raise RuntimeError(f"check_repeated_names: {resp.get('msg')}")
    results = (resp.get("data") or {}).get("results") or []
    return any(r.get("is_repeated") for r in results)


def sync_file(item, folder_id, kb, ledger, dry_run=False):
    """上传单个文件并写账本；失败抛异常。"""
    key = item["key"]
    name = Path(item["path"]).name
    if dry_run:
        log(f"  将上传 {key} ({item['size']} B)")
        return "new"

    if _check_repeated(kb, folder_id, name, item["media_type"]):
        stem, ext = Path(name).stem, Path(name).suffix
        name = f"{stem}_{datetime.now(TZ):%Y%m%d%H%M%S}{ext}"
        log(f"  重名 → 改名 {name}")

    ext = Path(name).suffix.lower()
    content_type = CONTENT_TYPES[ext]
    resp = _api("openapi/wiki/v1/create_media", {
        "file_name": name,
        "file_size": item["size"],
        "content_type": content_type,
        "knowledge_base_id": kb,
        "file_ext": ext.lstrip("."),
    })
    if resp.get("code") != 0:
        raise RuntimeError(f"create_media: {resp.get('msg')}")
    data = resp.get("data") or {}
    media_id = data.get("media_id")
    cred = data.get("cos_credential") or {}
    if not media_id or not cred:
        raise RuntimeError("create_media 未返回 media_id / cos_credential")

    _cos_upload(item["path"], cred, content_type)

    add_body = {
        "media_type": item["media_type"],
        "media_id": media_id,
        "title": name,
        "knowledge_base_id": kb,
        "file_info": {"cos_key": cred.get("cos_key", ""), "file_size": item["size"], "file_name": name},
    }
    if folder_id:
        add_body["folder_id"] = folder_id
    resp = _api("openapi/wiki/v1/add_knowledge", add_body)
    if resp.get("code") != 0:
        raise RuntimeError(f"add_knowledge: {resp.get('msg')}")

    ledger["items"][key] = {
        "path": key,
        "size": item["size"],
        "sha256": item.get("sha256", ""),
        "media_id": media_id,
        "folder_id": folder_id or "",
        "synced_at": now_iso(),
    }
    log(f"  ✓ {key} → {name}")
    return "new"


# ---------- CLI ----------

def main(argv=None):
    ap = argparse.ArgumentParser(description="工作台 projects/ 必要文档单向备份到 IMA 知识库")
    ap.add_argument("--list", action="store_true", help="只列应推清单与跳过原因，不调 API")
    ap.add_argument("--dry-run", action="store_true", help="调只读接口，打印将建文件夹/将上传文件")
    ap.add_argument("--project", help="只同步一个项目")
    ap.add_argument("--force", action="store_true", help="忽略账本大小，全部重推")
    ap.add_argument("--ledger", help="账本路径（默认 <root>/state/ima_sync_ledger.json）")
    ap.add_argument("--root", default=str(DEFAULT_ROOT), help="工作台根（含 projects/）")
    ap.add_argument("--kb-id", default=DEFAULT_KB, help="IMA 知识库 ID")
    ap.add_argument("--all", action="store_true",
                    help="跳过写权限过滤，同步全部项目（应急用）")
    args = ap.parse_args(argv)

    root = Path(args.root)
    ledger_path = Path(args.ledger) if args.ledger else root / "state" / "ima_sync_ledger.json"
    allowed = None
    if not args.all:
        try:
            allowed = write_projects(root)
        except Exception as e:      # 查不到写权限就整轮不同步（fail closed）
            log(f"✗ 写权限校验失败，本轮不同步：{e}")
            return 2
        log(f"有写权限项目 {len(allowed)} 个：{'、'.join(sorted(allowed)) or '（无）'}")
    items, skipped = collect(root, args.project, allowed=allowed)

    if args.list:
        for it in items:
            print(f"应推 {it['key']} ({it['size']} B)")
        for s in skipped:
            print(f"跳过 {s['key']} — {s['reason']}")
        log(f"应推 {len(items)} / 跳过 {len(skipped)}")
        return 0

    ledger = load_ledger(ledger_path)
    ledger["kb_id"] = args.kb_id
    folders = Folders(args.kb_id, dry_run=args.dry_run)
    new = skip = fail = 0

    for it in items:
        entry = ledger["items"].get(it["key"])
        if not args.force and entry and _unchanged(entry, it):
            skip += 1
            continue
        try:
            folder_id = folders.ensure_chain(it["parts"][:-1], it["key"])
            sync_file(it, folder_id, args.kb_id, ledger, dry_run=args.dry_run)
        except Exception as e:  # 单文件失败不中断整批
            fail += 1
            log(f"  ✗ {it['key']}: {e}")
            continue
        new += 1

    if not args.dry_run:
        save_ledger(ledger_path, ledger)

    code = 3 if fail else 0
    log(f"应推 {len(items)} / 新推 {new} / 跳过 {skip} / 失败 {fail} / EXIT={code}")
    return code


if __name__ == "__main__":
    sys.exit(main())
