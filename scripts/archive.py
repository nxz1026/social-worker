#!/usr/bin/env python3
"""M5 一条命令归档。

DSH 侧只调这一条，不再手工分步（落 sources/ + 转 md + 入库 + 写飞书）。
手工分步的漏项（飞书归档 / 台账 / cognify）从架构上消失。

    python3 scripts/archive.py --file <路径> [--project huimin]
                               [--action auto|archive_only|ocr|vision]

流程：校验 → 定项目 → 放进 inbox/ 对应位置（目录即授权）→ 跑 scan-inbox.py
      → 校验结果（台账有记录 / md 存在）
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import config as _cfg
import classify_rules as _cr
import image_policy as _ip
import manifest as _mf

# 仓库根（archive.py 在 scripts/ 下）：动态项目规则在 engine/ 里，三处共用
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from engine import dynamic_projects as _dp  # noqa: E402

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".bmp", ".tiff", ".tif"}


def cheap_preview(path, limit=2000):
    """便宜地取一段正文，只用于定项目。

    不跑完整转换（PDF 走 docling 要几十秒，转两遍太亏）：
    docx → pandoc 纯文本，pdf → pdftotext（扫描件取不到就返回空）。
    """
    cmd = {".docx": ["pandoc", str(path), "-t", "plain"],
           ".pdf": ["pdftotext", str(path), "-"]}.get(Path(path).suffix.lower())
    if not cmd:
        return ""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        return (r.stdout or "")[:limit]
    except Exception:
        return ""


def _resolve_project(value, rules, projects):
    """显式项目名 → 归档 key：先认 key，再认规则表和动态项目里的中文名。"""
    raw = str(value or "").strip()
    if not raw:
        return ""
    if not projects or raw in projects:
        return raw
    for key, meta in (rules.get("projects") or {}).items():
        if isinstance(meta, dict) and str(meta.get("label") or "") == raw:
            return key
    return raw


def decide_project(name, path, rules, projects, explicit):
    """定项目。给了就用；没给先按文件名判，判不了读正文再判；都不行返回 (None, decision)。"""
    if explicit:
        return explicit, None
    decision = _cr.classify_rule(name, "", rules, projects=projects,
                                 require_category=False)
    if decision and decision.get("project"):
        return decision["project"], decision
    preview = cheap_preview(path)
    if preview:
        decision = _cr.classify_rule(name, preview, rules, projects=projects,
                                     require_category=False)
        if decision and decision.get("project"):
            return decision["project"], decision
    return None, decision


def resolve_action(action_arg, ext, policy):
    """把 --action 解析成具体动作。非图片返回 None（图片策略不适用）。"""
    if action_arg and action_arg != "auto":
        return action_arg
    return _ip.decide_action(Path("x"), ext, policy, IMAGE_EXTS)


def dest_rel(action, name):
    """动作 → inbox 里的相对位置（目录即授权）。"""
    if action == "ocr":
        return Path("要OCR") / name
    if action == "vision":
        return Path("要识图") / name
    return Path(name)


def sha256_of(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_result(root, name, digest=None):
    """校验归档结果，返回 (ok, lines, token, entry)。

    同时按文件名 + sha256 匹配，避免同名文件串条目。
    """
    lines, ok = [], True
    entry = token = None
    mpath = root / "state" / "manifest.yaml"
    try:
        manifest = _mf.load(mpath)
    except _mf.ManifestCorrupt as exc:
        return False, [f"台账读取失败：{exc}"], None, None
    for tok, rec in (manifest.get("files") or {}).items():
        if not isinstance(rec, dict):
            continue
        # 图片会被重命名（日期-单位-关键词），所以有 sha256 时优先按内容匹配
        if digest and rec.get("sha256") == digest:
            entry, token = rec, tok
            break
        if not digest and rec.get("name") == name:
            entry, token = rec, tok
            break
    if entry:
        lines.append(f"台账有记录：{entry.get('project')} / {entry.get('category')}")
        md = entry.get("md")
        if md:
            md_abs = root / md
            lines.append(f"md {'存在' if md_abs.is_file() else '缺失'}：{md}")
            ok = ok and md_abs.is_file()
        else:
            lines.append("未生成 md（只存档 / 非文档类）")
    else:
        lines.append("台账里没有这个文件 —— 归档可能失败了，看 scan-inbox 输出")
        ok = False
    return ok, lines, token, entry


def verify(root, name):
    """兼容旧调用：只返回 (ok, lines)。"""
    ok, lines, _, _ = verify_result(root, name)
    return ok, lines


def run_scan(root, extra, timeout):
    """跑 scan-inbox.py，返回 (returncode, stdout, stderr, timed_out)。

    超时要把**整个进程组**一起杀掉：scan-inbox 会派 reconcile.py / cognify，
    subprocess.run 的 timeout 只杀直接子进程，孙子进程会变成孤儿继续跑，
    几个孤儿同时啃 Cognee 就把机器拖死（现场 load 5.31 就是这么来的）。
    """
    cmd = [sys.executable, str(root / "scripts" / "scan-inbox.py"), *extra]
    proc = subprocess.Popen(cmd, cwd=str(root), stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, start_new_session=True)
    try:
        out, err = proc.communicate(timeout=timeout)
        return proc.returncode, out, err, False
    except subprocess.TimeoutExpired:
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(os.getpgid(proc.pid), sig)
            except OSError:
                pass
            try:
                out, err = proc.communicate(timeout=10)
                break
            except subprocess.TimeoutExpired:
                continue
        else:
            out, err = proc.communicate()
        return None, out, err, True


def main(argv=None):
    ap = argparse.ArgumentParser(description="一条命令归档（M5）")
    ap.add_argument("--file", required=True, help="要归档的文件（任意路径）")
    ap.add_argument("--project", help="项目（huadu/huimin）；不给则先按文件名判，判不了读正文再判")
    ap.add_argument("--category", default="",
                    help="类别（发票票据/项目计划/项目执行/日常工作佐证/政策文件/其他）；"
                         "给了就强制用这个类别，不再让规则/模型猜")
    ap.add_argument("--action", default="auto",
                    choices=["auto", "archive_only", "ocr", "vision"],
                    help="图片处置动作；auto=按 config/image_policy.yaml")
    ap.add_argument("--no-cognify", action="store_true",
                    help="归档后不重建索引（上传链路默认走这个，交给 15 分钟对账定时器）")
    ap.add_argument("--only-self", action="store_true",
                    help="只处理刚放进 inbox 的这个文件，不顺手处理别人刚放进去的")
    ap.add_argument("--scan-timeout", type=float, default=600,
                    help="scan-inbox 的超时秒数（默认 600）")
    # 审计 P2：--root 原先把目录直接喂给 load_config（它要的是配置文件），
    # 传目录必 FileNotFoundError。现在拆成两个参数，各司其职。
    ap.add_argument("--root", default=None, help="仓库根目录（默认取配置里的 root）")
    ap.add_argument("--config", default=None,
                    help="配置文件路径（默认自动找 config/social-work.yaml）")
    ap.add_argument("--dry-run", action="store_true", help="只看会做什么，不动文件")
    ap.add_argument("--json", action="store_true",
                    help="最后一行输出 __RESULT__ {json}，供 API 解析回执")
    args = ap.parse_args(argv)

    cfg_path = Path(args.config).expanduser() if args.config else None
    if args.root:
        # 指定的根目录同时作为环境默认值：load_config 没写 root 时就用它
        os.environ.setdefault("SOCIAL_WORK_ROOT", str(Path(args.root).expanduser()))
    try:
        CFG = _cfg.load_config(cfg_path)
    except FileNotFoundError as exc:
        print(f"✗ {exc}")
        return 2
    root = CFG.root
    src = Path(args.file).expanduser()

    print(f"=== 归档：{src} ===")
    if not src.is_file():
        print(f"✗ 文件不存在：{src}")
        return 2
    digest = sha256_of(src)
    if src.parent.resolve() == (root / "inbox").resolve():
        print("· 文件已在 inbox/，跳过复制")

    rules = _cr.load_rules(CFG.path.parent if getattr(CFG, "path", None)
                           else root / "config")
    policy = _ip.load_policy(CFG.path.parent if getattr(CFG, "path", None)
                             else root / "config")
    # D1：把 projects/ 下的动态项目也并进归档规则，否则新项目永远「未知项目」
    _legacy_projects = dict(rules.get("projects") or {})
    dynamic = _dp.dynamic_projects(root, taken=set(_legacy_projects))
    if dynamic:
        rules["projects"] = _dp.merged_projects(_legacy_projects, root,
                                               taken=set(_legacy_projects))
    projects = sorted(rules["projects"]) if isinstance(rules.get("projects"), dict) else None
    categories = sorted(rules["categories"]) if isinstance(rules.get("categories"), dict) else None

    # 显式项目允许传 key 或中文项目名；统一解析成 key（台账 / meta.json 里只存 key）
    if args.project:
        args.project = _resolve_project(args.project, rules, projects)

    # 审计 P2：显式 --project/--category 原先完全绕过校验（非法值 dry-run 也成功），
    # 写盘前必须拒绝未知值；dry-run 走同一套检查。
    if args.project and projects and args.project not in projects:
        print(f"✗ 未知项目：{args.project}")
        print(f"  可选：{', '.join(projects)}")
        return 3
    if args.category and categories and args.category not in categories:
        print(f"✗ 未知类别：{args.category}")
        print(f"  可选：{', '.join(categories)}")
        return 3
    if src.stat().st_size > _cfg.MAX_UPLOAD_BYTES:
        limit = _cfg.MAX_UPLOAD_BYTES // (1024 * 1024)
        print(f"✗ 文件超过上限 {limit} MB：{src.stat().st_size} 字节")
        return 3

    project, decision = decide_project(src.name, src, rules, projects, args.project)
    if not project:
        print(f"✗ 定不了项目（文件名和正文里都没有项目线索）")
        print(f"  请加 --project <项目 key 或项目名>")
        return 3
    print(f"· 项目：{project}" + ("（规则判定）" if decision else "（指定）"))

    action = resolve_action(args.action, src.suffix.lower(), policy)
    if args.action != "auto" and src.suffix.lower() not in IMAGE_EXTS:
        print(f"· 注意：--action {args.action} 对非图片文件没有意义（只有图片走图片策略）")
    rel = dest_rel(action, src.name)
    dest = root / "inbox" / rel
    print(f"· 动作：{action or '（非图片，正常转换）'}")
    print(f"· 放入：inbox/{rel}")

    if args.dry_run:
        print("（dry-run，未执行）")
        return 0

    dest.parent.mkdir(parents=True, exist_ok=True)
    if src.resolve() != dest.resolve():
        shutil.copy2(src, dest)
        print(f"  已复制（{src.stat().st_size} 字节）")

    # 指定项目 / 类别时写元数据，scan-inbox 会尊重它（没指定就让规则/模型判）
    # 每次都重写：同名文件上一次留下的 meta.json 不能继续生效
    meta = {}
    if args.project:
        meta["project"] = args.project
    if args.category:
        meta["category"] = args.category
    meta_path = dest.with_name(dest.name + ".meta.json")
    meta_path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    if meta:
        print(f"  元数据：{meta_path.name}（" +
              " / ".join(f"{k}={v}" for k, v in meta.items()) + "）")

    t0 = time.time()
    print("\n=== 跑 scan-inbox.py ===")
    extra = []
    if args.no_cognify:
        extra.append("--no-cognify")
    if args.only_self:
        # 只处理自己这个文件时不必再拉飞书：拉取由 15 分钟定时扫描负责，
        # 上传链路少一次网络往返，也不会顺带把别人刚传的文件卷进来
        extra += ["--only", rel.as_posix(), "--no-pull"]
    rc, out, err, timed_out = run_scan(root, extra, args.scan_timeout)
    tail = [ln for ln in (out or "").splitlines() if ln.strip()][-12:]
    for ln in tail:
        print(ln)
    if timed_out:
        print(f"✗ scan-inbox 超过 {args.scan_timeout:g}s，已终止整个进程组")
        return 6
    if rc != 0:
        print(f"✗ scan-inbox 退出码 {rc}")
        if (err or "").strip():
            print(err.strip()[-500:])
        return 4

    print(f"\n=== 校验结果（{time.time() - t0:.1f}s）===")
    ok, lines, token, entry = verify_result(root, src.name, digest)
    for ln in lines:
        print(f"  {'✓' if ok else '·'} {ln}")
    if args.json:
        receipt = {
            "ok": ok,
            "token": token,
            "project": (entry or {}).get("project"),
            "category": (entry or {}).get("category"),
            "name": (entry or {}).get("name"),
            "original_name": (entry or {}).get("original_name"),
            "status": (entry or {}).get("status"),
            "md": (entry or {}).get("md"),
            "feishu_token": (entry or {}).get("feishu_token"),
            "lines": lines,
        }
        print("__RESULT__ " + json.dumps(receipt, ensure_ascii=False))
    return 0 if ok else 5


if __name__ == "__main__":
    sys.exit(main())
