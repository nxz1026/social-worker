#!/usr/bin/env python3
"""把本地 projects/<项目>/ 镜像到飞书云文档。

飞书结构：
    已分类/益嘉仁/<项目名>/...

用法：
    python3 sync_feishu.py --dry-run              全部项目
    python3 sync_feishu.py 花都社区激励资金项目    单个项目

依赖 lark-cli（已登录 user 身份）。

本文件同时被 API 复用：ensure() 建远端目录，push() 镜像文件，
sync() 串起两者；main() 只负责解析命令行参数，行为与旧版一致。
"""
from __future__ import annotations

import fnmatch
import json
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine.projects import PROJECTS_ROOT  # noqa: E402

# 部署根目录（可用 SOCIAL_WORK_PROJECTS 覆盖，与 engine.projects 保持一致）
ROOT = Path(PROJECTS_ROOT)
# 飞书「已分类/益嘉仁」
FEISHU_YIJIAREN = "CRXgfg1ljlJiUadvmPMcJA0CnLg"

# 不该进飞书的本地元数据（点目录配置 / 同步标记 / 回收站）。
# 之前没排除，导致飞书上出现 .obsidian/、.stfolder/、.stignore 的重名副本。
# ⚠️ 2026-12-19 补 `*.lock`：活动目录里的 `.activity.lock`（活动并发锁）
#    会让 lark-cli `+push` 整批 abort —— 飞书上传该文件名回
#    `code=1061002 invalid_parameters: params error`（点号文件名被拒），
#    于是一个 lock 文件拖垮整个项目镜像（实测 惠民/花都 三个项目全挂）。
FEISHU_SKIP_DIRS = {".obsidian", ".stfolder", ".stversions", ".trash", "__pycache__",
                    ".thumbs"}
FEISHU_SKIP_FILES = {".stignore", ".DS_Store", "Thumbs.db", "*.lock"}

#: 飞书云文档单文件上传上限（超过回 ``code=1061043 file size beyond limit``）。
#: 2026-12-19 实测：43.5MB 的 07-简报.doc 被拒；这里留 1MB 余量按 20MB 卡。
#: 超限文件不再反复重试（retryable=false），改为**跳过 + 打印醒目提示**，
#: 避免一个超大文件把整个项目镜像拖成「失败」。
FEISHU_MAX_UPLOAD_BYTES = 20 * 1024 * 1024

#: 超限文件的**台账**（JSONL，追加写）。用户口径（2026-12-20）：超限不上传，
#: 但必须「记录即可」—— 光在 journal 里 print 不够，15 分钟一轮的 sync 会把
#: 同一行刷成几百条，事后也查不到「到底哪些文件从没进过飞书」。
#: 去重键 = (project, rel_path, size)，同一文件不会因为每轮同步重复记账。
OVERSIZE_LOG = REPO_ROOT / "state" / "feishu-oversize.jsonl"


def _is_skipped(name: str) -> bool:
    """名字是否在排除清单里（``*.lock`` 这类通配按 fnmatch 处理）。"""
    if name in FEISHU_SKIP_DIRS or name in FEISHU_SKIP_FILES:
        return True
    return any(
        fnmatch.fnmatch(name, pat) for pat in FEISHU_SKIP_FILES if any(c in pat for c in "*?[")
    )


def lark(*args, timeout=3600) -> dict:
    """调 lark-cli；返回解析后的 JSON，失败时返回 {"ok": False, "raw": ...}。"""
    r = subprocess.run(["lark-cli", "drive", *args, "--json"],
                       capture_output=True, text=True, timeout=timeout)
    try:
        return json.loads(r.stdout)
    except Exception:
        return {"ok": False, "raw": (r.stdout + r.stderr)[:400]}


def child_folders(parent: str) -> dict[str, str]:
    """列出飞书目录下的子文件夹：{名字: token}。"""
    d = lark("files", "list", "--folder-token", parent, timeout=120)
    return {f["name"]: f["token"]
            for f in d.get("data", {}).get("files", []) if f.get("type") == "folder"}


def _project_dirs(project: str | list[str] | None = "") -> list[Path]:
    """待同步的项目目录。project 为空 = 全部；支持单个名字或名字列表。"""
    if isinstance(project, str):
        wanted = [project] if project.strip() else []
    else:
        wanted = [str(p).strip() for p in (project or []) if str(p).strip()]
    dirs = [p for p in sorted(ROOT.iterdir())
            if p.is_dir() and not p.name.startswith(".")]
    if wanted:
        dirs = [p for p in dirs if p.name in wanted]
    return dirs


def ensure(project: str, dry_run: bool = False) -> dict:
    """确保飞书「益嘉仁/<项目名>」目录存在。

    返回 {"name", "created_dir", "folder_token"}；dry_run 时不写飞书，
    folder_token 为 None。
    """
    name = str(project).strip()
    folders = child_folders(FEISHU_YIJIAREN)
    if name in folders:
        return {"name": name, "created_dir": False,
                "folder_token": folders[name]}
    if dry_run:
        print(f"    [dry-run] 将创建目录 {name}")
        return {"name": name, "created_dir": False, "folder_token": None}
    d = lark("+create-folder", "--folder-token", FEISHU_YIJIAREN,
             "--name", name, timeout=120)
    tok = d.get("data", {}).get("folder_token")
    print(f"    创建目录 {name} → {tok}")
    return {"name": name, "created_dir": bool(tok), "folder_token": tok}


def push(project: str, folder_token: str | None = None,
         dry_run: bool = False, *, resolved: bool = False) -> dict:
    """把本地项目目录镜像到飞书（文件级，增量）。

    folder_token 为空时先调 ensure() 取远端目录；
    resolved=True 表示调用方已经 ensure 过（dry-run 下 token 为 None 是正常的），
    不要再 ensure 一次 —— 否则「将创建目录」会被打印两遍。

    返回 {"name", "pushed", "uploaded", "skipped"}。
    """
    name = str(project).strip()
    if folder_token is None and not resolved:
        folder_token = ensure(name, dry_run=dry_run)["folder_token"]
    if not folder_token:
        return {"name": name, "pushed": False, "uploaded": None, "skipped": None}

    proj_dir = ROOT / name
    if dry_run:
        print(f"    [dry-run] 将镜像 {proj_dir} → {folder_token}")
        return {"name": name, "pushed": False, "uploaded": None, "skipped": None}

    # lark-cli +push 不支持排除清单，直接推会带上 .obsidian/.stfolder/.stignore
    # 并和上一轮推送形成重名副本。改为：先把项目目录硬链/复制到暂存目录，
    # 剔除同步元数据后再推，从源头避免污染。
    staged = _stage_project(proj_dir)
    # ⚠️ 2026-12-19：飞书单文件上传有 20MB 上限（超限回 code=1061043
    #    `file size beyond limit`, retryable=false）。不预先剔掉的话，
    #    一个 43MB 的 07-简报.doc 会让 lark-cli 整批 exit≠0 ⇒ 项目被判「镜像失败」，
    #    后面 500+ 个正常文件全部不推。这里在**入队前**剔除并醒目提示。
    too_big = _drop_oversize(staged)
    if too_big:
        added = _record_oversize(project, too_big)
        print(f"    ⚠️ 跳过 {len(too_big)} 个超大文件（飞书单文件上限 "
              f"{FEISHU_MAX_UPLOAD_BYTES // (1024 * 1024)}MB；"
              f"已记录 {added or '（此前已记）'} 条到 {OVERSIZE_LOG.relative_to(REPO_ROOT)}）：")
        for rel, size in too_big:
            print(f"       - {rel}（{size / (1024 * 1024):.1f}MB）")
    # `--on-duplicate-remote=newest`：远端同一个 rel_path 有多个副本时（历史
    # 上 +push 反复跑出来的），让 lark-cli 按「最新」自动消歧，而不是整批 abort
    # （报错形如 `27 rel_path(s) map to multiple Drive entries`，failed_precondition）。
    # 手工删远端副本既危险又慢：分不清哪份是最新。
    d = lark("+push", "--local-dir", str(staged), "--folder-token", folder_token,
             "--if-exists", "smart", "--on-duplicate-remote", "newest", timeout=7200)
    # 推完再删：+push 返回后不会再读暂存区。之前放 /tmp 且立刻删，
    # 报的是路径解析问题（不是删除时机）；现在路径正确，删除安全。
    shutil.rmtree(staged.parent, ignore_errors=True)
    data = d.get("data") or {}
    # lark-cli 对**单个文件**失败也会整体 exit≠0（ok=false），但 data.summary
    # 里能看出「其余都成了」。这时不能报「镜像失败」——否则值班的人会以为
    # 整个项目没推，实际只差那一两个文件。
    summary = data.get("summary") or {}
    item_failed = summary.get("failed") or summary.get("failed_count") or 0
    item_skipped = summary.get("skipped") or summary.get("skipped_count") or 0
    if "ok" in d and not d["ok"] and not item_failed:
        print(f"    镜像失败：{str(d)[:300]}")
        return {"name": name, "pushed": False, "uploaded": None, "skipped": None}
    if item_failed:
        print(f"    ⚠️ 部分失败：{item_failed} 个文件上传失败（其余 {item_skipped} 个跳过）")
        for item in (data.get("items") or [])[:5]:
            if item.get("action") == "failed":
                print(f"       - {item.get('rel_path')}：{str(item.get('error'))[:120]}")
    # lark-cli 不同版本字段名不一，逐个兜底
    up = (data.get("uploaded") or data.get("uploaded_files")
          or data.get("upload") or data.get("results") or "见上方输出")
    skip = (data.get("skipped") or data.get("skipped_files")
            or data.get("skip") or "")
    note = "（有失败项，未全部推送）" if item_failed else "完成"
    print(f"    镜像{note}：上传 {up} {('跳过 ' + str(skip)) if skip else ''}")
    # 清理历史遗留的同步元数据（暂存已从源头挡住，这里只处理之前推上去的）
    removed = _prune_feishu_meta(folder_token)
    if removed:
        print(f"    清理历史元数据：删掉 {removed} 项")
    return {"name": name, "pushed": True, "uploaded": up, "skipped": skip,
            "pruned": removed}


def _drop_oversize(staged: Path) -> list[tuple[str, int]]:
    """把暂存区里超过飞书单文件上限的文件删掉，返回 [(相对路径, 字节)]。

    飞书云文档单文件上传上限实测 ~20MB（超限回 code=1061043
    ``file size beyond limit``，retryable=false）。在 +push 之前剔除，
    否则 lark-cli 整批 exit≠0，一个 43MB 的 .doc 拖垮 500+ 个正常文件。
    """
    dropped: list[tuple[str, int]] = []
    for path in staged.rglob("*"):
        if not path.is_file():
            continue
        size = path.stat().st_size
        if size > FEISHU_MAX_UPLOAD_BYTES:
            rel = path.relative_to(staged).as_posix()
            path.unlink(missing_ok=True)
            dropped.append((rel, size))
    return dropped


def _record_oversize(project: str, dropped: list[tuple[str, int]]) -> int:
    """把本轮跳过的超限文件记进台账（去重后返回新增条数）。

    台账是 JSONL 追加写：一行一个 (时间, 项目, 相对路径, 字节)。
    已有同 (project, rel, size) 的记录就不再追加 —— sync 每 15 分钟一轮，
    不去重的话同一个文件会刷成几百行，台账就废了。
    """
    if not dropped:
        return 0
    seen: set[tuple[str, str, int]] = set()
    if OVERSIZE_LOG.is_file():
        for line in OVERSIZE_LOG.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            seen.add((str(row.get("project")), str(row.get("rel_path")), int(row.get("size_bytes") or 0)))
    new_rows = []
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    for rel, size in dropped:
        key = (project, rel, int(size))
        if key in seen:
            continue
        seen.add(key)
        new_rows.append({"ts": now, "project": project, "rel_path": rel, "size_bytes": int(size)})
    if new_rows:
        OVERSIZE_LOG.parent.mkdir(parents=True, exist_ok=True)
        with OVERSIZE_LOG.open("a", encoding="utf-8") as fh:
            for row in new_rows:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return len(new_rows)


def _stage_project(proj_dir: Path) -> Path:
    """把项目目录复制到临时暂存区，剔除同步元数据后返回暂存路径。

    用复制而不是硬链：硬链跟原文件共享 inode，改一边影响另一边，
    而这里只需要一份干净的推送快照。文件数不多（几十到几百），复制够快。
    """
    # 暂存区必须放在 local-dir 的父级可控位置：lark-cli 会用 ../../ 相对解析
    # --file，放到 /tmp 下会被解析成 /tmp/../../tmp/... 而找不到文件。
    # 放在 state/feishu-stage 下，与 projects 同级。
    import tempfile

    stage_root = REPO_ROOT / "state" / "feishu-stage"
    stage_root.mkdir(parents=True, exist_ok=True)
    staged = Path(tempfile.mkdtemp(prefix="stage-", dir=stage_root)) / proj_dir.name
    shutil.copytree(
        proj_dir, staged,
            ignore=shutil.ignore_patterns(*FEISHU_SKIP_DIRS, *FEISHU_SKIP_FILES),
        symlinks=False,
    )
    return staged


def _lark_api(method: str, path: str, **params) -> dict:
    """调飞书开放 API（lark-cli api 逃生舱）。"""
    cmd = ["lark-cli", "api", method, path, "--json"]
    if params:
        cmd += ["--params", json.dumps(params, ensure_ascii=False)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        return json.loads(r.stdout)
    except Exception:
        return {"ok": False}


def _list_children(folder_token: str) -> list[dict]:
    """列一个目录的直接子项（分页取全）。"""
    out, page = [], ""
    while True:
        params = {"folder_token": folder_token, "page_size": 200}
        if page:
            params["page_token"] = page
        d = _lark_api("GET", "/open-apis/drive/v1/files", **params)
        if not d.get("ok"):
            break
        data = d.get("data") or {}
        out.extend(data.get("files") or [])
        if not data.get("has_more"):
            break
        page = data.get("next_page_token") or ""
        if not page:
            break
    return out


def _prune_feishu_meta(folder_token: str, depth: int = 0) -> int:
    """递归删掉远端的同步元数据目录/文件，返回删除数量。

    depth 上限防目录环；删目录用 type=folder，删文件用 type=file。
    """
    if depth > 8:
        return 0
    removed = 0
    for f in _list_children(folder_token):
        name = str(f.get("name") or "")
        typ = f.get("type")
        tok = f.get("token")
        if not tok:
            continue
        if _is_skipped(name):
            kind = "folder" if typ == "folder" else "file"
            r = subprocess.run(
                ["lark-cli", "drive", "+delete", "--file-token", tok,
                 "--type", kind, "--yes", "--json"],
                capture_output=True, text=True, timeout=120)
            try:
                if json.loads(r.stdout).get("ok"):
                    removed += 1
            except Exception:
                pass
            continue
        if typ == "folder":
            removed += _prune_feishu_meta(tok, depth + 1)
    return removed


def sync(project: str | list[str] | None = "", dry_run: bool = False) -> list[dict]:
    """同步一个 / 多个 / 全部项目，返回逐项目结果。

    结果项：{"name", "created_dir", "pushed"}。
    """
    targets = _project_dirs(project)
    if not targets:
        return []
    if not child_folders(FEISHU_YIJIAREN) and not dry_run:
        raise RuntimeError("飞书「益嘉仁」目录不存在或不可读")

    out: list[dict] = []
    for proj_dir in targets:
        print(f"\n### {proj_dir.name}")
        info = ensure(proj_dir.name, dry_run=dry_run)
        pushed = push(proj_dir.name, info.get("folder_token"), dry_run=dry_run,
                      resolved=True)
        out.append({"name": proj_dir.name,
                    "created_dir": bool(info.get("created_dir")),
                    "pushed": bool(pushed.get("pushed"))})
    return out


def main() -> None:
    dry_run = "--dry-run" in sys.argv
    targets = [a for a in sys.argv[1:] if not a.startswith("--")]
    try:
        sync(targets or "", dry_run=dry_run)
    except RuntimeError as exc:
        raise SystemExit(str(exc))


if __name__ == "__main__":
    main()
FEISHU_MAX_UPLOAD_BYTES = 20 * 1024 * 1024
