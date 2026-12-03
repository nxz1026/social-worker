#!/usr/bin/env python3
"""公众号单篇推文 → markdown（抓取 + 图片 OCR + 摘要）。

抓取实现参考 /home/ubuntu/work/tools/wx_article.py；
OCR_SCRIPT 与 ocr_image() 复制自 scripts/scan-inbox.py（约 396-470 行），
不 import scan-inbox（它有 main 副作用）。

用法:
  python3 scripts/wx_news.py --url <URL> [--url <URL> ...] [--out-dir DIR]
                             [--no-summary] [--summary-model M] [--max-images N]
                             [--dry-run] [--json]
"""
import argparse
import html
import json
import os
import random
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

UAS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36",
    "Mozilla/5.0 (iPhone; CPU iPhone OS 16_6 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.6 Mobile/15E148 Safari/604.1",
]
COGNEE_CONTAINER = "social-work-cognee"
CODEBUDDY = "/home/ubuntu/.nvm/versions/node/v24.22.3/bin/codebuddy"

# 复制自 scripts/scan-inbox.py
OCR_SCRIPT = r"""
import sys
from rapidocr import RapidOCR

engine = RapidOCR()
out = engine(sys.argv[1])

# rapidocr 3.x 返回 RapidOCROutput（.txts 是文本元组）；旧版返回 (result, elapse)
txts = getattr(out, "txts", None)
if txts is None:
    txts = out[0] if isinstance(out, tuple) else []

for txt in (txts or []):
    print(txt)
"""


def fetch(url, tries=4):
    last = None
    for i in range(tries):
        ua = UAS[i % len(UAS)]
        req = urllib.request.Request(url, headers={
            "User-Agent": ua,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9",
        })
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                doc = r.read().decode("utf-8", "ignore")
                if r.status == 200 and 'id="js_content"' in doc:
                    return doc
                last = (r.status, len(doc))
        except urllib.error.HTTPError as e:
            last = (e.code, "captcha" if "appmsgcaptcha" in (e.headers.get("location") or "") else "")
        except Exception as e:  # 网络层
            last = ("ERR", str(e)[:60])
        time.sleep(1.5 + random.random())
    raise RuntimeError(f"抓取失败(重试 {tries} 次), 末次={last}")


def _var(doc, name):
    m = re.search(r"var\s+%s\s*=\s*(['\"])(.*?)\1" % name, doc, re.S)
    if not m:
        return ""
    s = m.group(2).replace("\\x26", "&").replace("\\/", "/")
    return html.unescape(s).strip()


def parse(doc):
    title = _var(doc, "msg_title")
    if not title:
        m = re.search(r'<h1[^>]*id="activity-name"[^>]*>(.*?)</h1>', doc, re.S)
        title = html.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip() if m else ""
    account = _var(doc, "nickname")
    if not account:
        m = re.search(r'id="js_name"[^>]*>(.*?)</a>', doc, re.S)
        account = html.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip() if m else ""
    pub = ""
    ct = _var(doc, "ct") or _var(doc, "create_time")
    if ct.isdigit():
        pub = time.strftime("%Y-%m-%d", time.localtime(int(ct)))
    else:
        pt = _var(doc, "publish_time")
        m = re.search(r"(\d{4})[-年/](\d{1,2})[-月/](\d{1,2})", pt)
        if m:
            pub = "%s-%02d-%02d" % (m.group(1), int(m.group(2)), int(m.group(3)))
    return title, account, pub


def body_html(doc):
    m = re.search(r'id="js_content"[^>]*>', doc)
    if m:
        rest = doc[m.end():]
        cut = re.search(r'<script|id="js_pc_qr_code"|class="qr_code', rest)
        return rest[:cut.start()] if cut else rest
    m = re.search(r"var\s+content\s*=\s*(['\"])(.*?)\1", doc, re.S)
    return m.group(2) if m else ""


def to_md(raw):
    imgs = re.findall(r'<img[^>]+data-src="([^"]+)"', raw)
    if not imgs:
        imgs = re.findall(r'<img[^>]+src="([^"]+)"', raw)
    imgs = [u for u in imgs if u and not u.startswith("data:")]
    raw = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", raw, flags=re.S)
    raw = re.sub(r"<br\s*/?>", "\n", raw)
    raw = re.sub(r"<img[^>]*>", "", raw)
    raw = re.sub(r"</(p|section|div|li|h\d|tr|blockquote)>", "\n", raw)
    raw = re.sub(r"<[^>]+>", "", raw)
    text = html.unescape(raw).replace("\u00a0", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n\s*\n+", "\n\n", text).strip()
    return text, imgs


def ocr_image(src: Path) -> str:
    tmp = f"/tmp/ocr-{os.getpid()}"
    subprocess.run(["docker", "exec", COGNEE_CONTAINER, "mkdir", "-p", tmp], capture_output=True)
    subprocess.run(["docker", "cp", str(src), f"{COGNEE_CONTAINER}:{tmp}/img"], capture_output=True)
    run = subprocess.run(
        ["docker", "exec", "-i", COGNEE_CONTAINER, "/app/.venv/bin/python", "-", f"{tmp}/img"],
        input=OCR_SCRIPT, capture_output=True, text=True, timeout=600,
    )
    subprocess.run(["docker", "exec", COGNEE_CONTAINER, "rm", "-rf", tmp], capture_output=True)
    if run.returncode != 0:
        return ""
    return (run.stdout or "").strip()


def download(url, dest: Path) -> bool:
    req = urllib.request.Request(url, headers={"User-Agent": UAS[0], "Referer": "https://mp.weixin.qq.com/"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            dest.write_bytes(r.read())
        return dest.stat().st_size > 0
    except Exception:
        return False


def summarize(title, body, model):
    prompt = (
        "请阅读下面这篇公众号文章，用中文输出 3-5 条要点，每条以「- 」开头，"
        "每条不超过 40 字，只讲事实，不要评论，不要复述标题。\n\n"
        f"标题：{title}\n\n正文：\n{body[:3000]}"
    )
    try:
        run = subprocess.run(
            [CODEBUDDY, "-p", prompt, "--model", model, "--permission-mode", "auto",
             "-y", "--output-format", "text"],
            capture_output=True, text=True, timeout=120,
        )
    except Exception as e:
        print(f"  ! 摘要异常：{e}", file=sys.stderr)
        return "（摘要生成失败）"
    if run.returncode != 0:
        print(f"  ! 摘要失败 rc={run.returncode}: {(run.stderr or '')[:200]}", file=sys.stderr)
        return "（摘要生成失败）"
    lines = [ln.strip() for ln in (run.stdout or "").splitlines() if ln.strip().startswith("- ")]
    return "\n".join(lines) if lines else "（摘要生成失败）"


def safe_name(title):
    s = re.sub(r'[\\/:*?"<>|\n\r\t]', "-", title).strip()
    return (s[:60] or "untitled")


def unique_path(out_dir: Path, stem: str) -> Path:
    p = out_dir / f"{stem}.md"
    n = 2
    while p.exists():
        p = out_dir / f"{stem}-{n}.md"
        n += 1
    return p


def process(url, out_dir, args):
    doc = fetch(url)
    title, account, pub = parse(doc)
    body, imgs = to_md(body_html(doc))
    imgs = imgs[: args.max_images]

    ocr_parts = []
    if imgs:
        tmpdir = Path(tempfile.mkdtemp(prefix="wx-news-"))
        for i, u in enumerate(imgs, 1):
            dest = tmpdir / f"img{i}"
            if not download(u, dest):
                continue
            txt = ocr_image(dest)
            if len(re.sub(r"\s", "", txt)) >= 30:
                ocr_parts.append((i, txt))
        for f in tmpdir.glob("*"):
            f.unlink(missing_ok=True)
        tmpdir.rmdir()

    # 图片型文章正文极短，把 OCR 文本一并交给摘要，否则模型会以「正文不足」拒答
    summary_input = body
    if ocr_parts:
        summary_input += "\n\n图片文字：\n" + "\n".join(t for _, t in ocr_parts)
    summary = "（摘要生成失败）" if args.no_summary else summarize(title, summary_input, args.summary_model)

    md = [f"> 原文：[{title}]({url})", "", "## 摘要", "", summary, "", "## 正文", "", body]
    if imgs and not ocr_parts:
        md += ["", f"（本文为图片型文章，共 {len(imgs)} 张图，OCR 未识别到文字）"]
    if ocr_parts:
        md += ["", "## 图片正文（OCR）"]
        for i, txt in ocr_parts:
            md += ["", f"### 图 {i}", txt]
    content = "\n".join(md).rstrip() + "\n"

    date = pub.replace("-", "") if pub else datetime.now().strftime("%Y%m%d")
    path = unique_path(out_dir, f"{safe_name(title)}-{date}")
    words = len(re.sub(r"\s", "", body))
    ocr_chars = sum(len(re.sub(r"\s", "", t)) for _, t in ocr_parts)

    if args.dry_run:
        print(f"[dry-run] {path}  {words}字  {len(imgs)}图  OCR {ocr_chars}字")
    else:
        out_dir.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        print(f"OK  {path}  {words}字  {len(imgs)}图  OCR {ocr_chars}字", file=sys.stderr)

    return {
        "url": url, "title": title, "account": account, "publish_date": pub,
        "words": words, "images": len(imgs), "ocr_chars": ocr_chars,
        "file": str(path),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", action="append", required=True)
    ap.add_argument("--out-dir", default="/tmp/wx-news")
    ap.add_argument("--no-summary", action="store_true")
    ap.add_argument("--summary-model", default="hy3")
    ap.add_argument("--max-images", type=int, default=20)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    out_dir = Path(args.out_dir)
    results = []
    for url in args.url:
        try:
            results.append(process(url, out_dir, args))
        except Exception as e:
            print(f"ERR {url}  {e}", file=sys.stderr)
            results.append({"url": url, "error": str(e)})

    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=1))
    return 0 if all("error" not in r for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
