"""九宫格编号拼图单次闭卷视觉连线器（严禁逐张图片烧大模型）。

将最多 12 张候选现场照片拼成 1 张带清晰 `#1`~`#12` 左上角编号角标的 JPEG 拼图（≤ 1280px），
仅发起 1 次多模态闭卷选择题匹配已知报销品名清单；无多模态或调用失败时自动降级本地 ocr_text。
"""
from __future__ import annotations

import base64
import json
import logging
import math
import re
import urllib.request
from io import BytesIO
from typing import Any, Callable

from PIL import Image, ImageDraw, ImageOps

from engine import llm_client as _llm_client
from . import blob_store as _blobs
from . import db as _db

log = logging.getLogger("socialwork.v7.contact_sheet")


def build_numbered_contact_sheet(
    images: list[tuple[int, bytes]],
    *,
    cell_size: int = 360,
    cols: int = 3,
    max_edge: int = 1280,
) -> bytes:
    """将 `(编号, 图片字节)` 列表合成为 1 张带左上角 `#N` 角标的 JPEG 拼图（≤ max_edge px）。"""
    if not images:
        return b""
    c_cols = max(1, int(cols))
    rows = math.ceil(len(images) / c_cols)
    gap = 8
    w = c_cols * cell_size + gap * (c_cols + 1)
    h = rows * cell_size + gap * (rows + 1)
    sheet = Image.new("RGB", (w, h), (255, 255, 255))
    draw = ImageDraw.Draw(sheet)

    for pos, (num, raw) in enumerate(images):
        r, c = divmod(pos, c_cols)
        x0 = gap + c * (cell_size + gap)
        y0 = gap + r * (cell_size + gap)
        tile = Image.new("RGB", (cell_size, cell_size), (242, 244, 247))
        try:
            with Image.open(BytesIO(raw)) as im:
                im = ImageOps.exif_transpose(im).convert("RGB")
                im.thumbnail((cell_size, cell_size), Image.Resampling.LANCZOS)
                tile.paste(im, ((cell_size - im.width) // 2, (cell_size - im.height) // 2))
        except Exception:
            pass
        sheet.paste(tile, (x0, y0))
        # 绘制高对比编号角标
        badge_w = 56 if num < 10 else 68
        draw.rectangle([x0 + 6, y0 + 6, x0 + 6 + badge_w, y0 + 36], fill=(15, 23, 42))
        draw.text((x0 + 14, y0 + 15), f"#{num}", fill=(255, 255, 255))

    if max(sheet.width, sheet.height) > max_edge:
        sheet.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
    buf = BytesIO()
    sheet.save(buf, format="JPEG", quality=82, optimize=True)
    return buf.getvalue()


def _parse_vlm_json(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    text = str(raw or "").strip()
    if not text:
        return {}
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    if fence:
        text = fence.group(1)
    else:
        m = re.search(r"\{.*\}", text, re.S)
        if m:
            text = m.group(0)
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _default_vlm_call(sheet_bytes: bytes, target_items: list[str]) -> dict[str, Any]:
    """发起 1 次标准 OpenAI 兼容多模态 `/chat/completions` 闭卷连线调用。"""
    cfg = _llm_client._llm_settings()
    base_url = str(cfg.get("base_url") or "").strip().rstrip("/")
    api_key = str(cfg.get("api_key") or "").strip()
    model_id = str(cfg.get("model_id") or "").strip()
    if not (base_url and api_key and model_id):
        raise RuntimeError("未配置支持视觉的多模态模型")

    b64 = base64.b64encode(sheet_bytes).decode("ascii")
    items_str = "、".join(target_items)
    prompt = (
        f"请查看这张带 #1~#12 编号角标的拼图，为以下报销物品做闭卷连线：{items_str}。\n"
        "只输出 JSON：{\"matches\": {\"物品名\": [编号]}, \"missing\": [\"未出现的物品名\"]}。\n"
        "规则：看不清或未明显出现的必须放进 missing，严禁猜测或编造清单外物品。"
    )
    payload = {
        "model": model_id,
        "temperature": 0.1,
        "max_tokens": 512,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                ],
            }
        ],
    }
    url = base_url + ("/chat/completions" if not base_url.endswith("/chat/completions") else "")
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=45) as resp:
        data = json.loads(resp.read().decode("utf-8", "replace"))
    content = (((data.get("choices") or [{}])[0].get("message") or {}).get("content")) or ""
    return _parse_vlm_json(content)


def _ocr_fallback_match(candidates: list[dict[str, Any]], target_items: list[str]) -> dict[str, list[int]]:
    matches: dict[str, list[int]] = {}
    for item in target_items:
        it = item.strip().lower()
        hits: list[int] = []
        for idx, cand in enumerate(candidates, start=1):
            hay = f"{cand.get('orig_filename') or ''}\n{cand.get('ocr_text') or ''}".lower()
            if it and (it in hay or (len(it) >= 2 and it[-2:] in hay)):
                hits.append(idx)
        matches[item] = hits
    return matches


def match_expenses_on_contact_sheet(
    conn: Any,
    unit_id: str,
    target_items: list[str],
    *,
    blobs_root: str | Any = None,
    vlm_fn: Callable[[bytes, list[str]], Any] | None = None,
    max_photos: int = 12,
    apply_tags: bool = True,
) -> dict[str, Any]:
    """生成单张编号拼图并执行 1 次闭卷物资匹配（失败自动降级本地 OCR 关键词）。"""
    items = [str(x).strip() for x in (target_items or []) if str(x).strip()]
    if not items:
        return {"unit_id": unit_id, "matches": {}, "missing": [], "used_fallback": False, "photo_count": 0}

    rows = _db.fetchall_dict(
        conn,
        "SELECT * FROM v7_assets WHERE unit_id = %s AND media_kind = 'photo' ORDER BY orig_filename, created_at, id",
        (unit_id,),
    )
    candidates: list[dict[str, Any]] = []
    img_tuples: list[tuple[int, bytes]] = []
    for r in rows:
        meta = _db.json_loads(r.get("extracted_meta"), {})
        if meta.get("collection_key") == "invoices" or meta.get("signed_for"):
            continue
        try:
            raw = _blobs.read_blob(r["blob_rel_path"], blobs_root=blobs_root)
        except Exception:
            continue
        candidates.append({**r, "extracted_meta": meta})
        img_tuples.append((len(candidates), raw))
        if len(candidates) >= max(1, int(max_photos)):
            break

    if not candidates:
        return {
            "unit_id": unit_id,
            "matches": {it: [] for it in items},
            "missing": list(items),
            "used_fallback": False,
            "photo_count": 0,
        }

    sheet_bytes = build_numbered_contact_sheet(img_tuples)
    used_fallback = False
    raw_matches: dict[str, list[int]] = {}
    try:
        caller = vlm_fn or _default_vlm_call
        parsed = _parse_vlm_json(caller(sheet_bytes, items))
        m_obj = parsed.get("matches")
        if not isinstance(m_obj, dict):
            raise ValueError("视觉模型未返回合法 matches 对象")
        valid_range = set(range(1, len(candidates) + 1))
        for it in items:
            raw_ids = m_obj.get(it) or []
            if not isinstance(raw_ids, list):
                raw_ids = []
            cleaned_ids: list[int] = []
            for x in raw_ids:
                try:
                    n = int(x)
                except (TypeError, ValueError):
                    continue
                if n in valid_range and n not in cleaned_ids:
                    cleaned_ids.append(n)
            raw_matches[it] = cleaned_ids
    except Exception as exc:
        log.debug("九宫格视觉连线降级本地 OCR 匹配: %s", exc)
        used_fallback = True
        raw_matches = _ocr_fallback_match(candidates, items)

    # 转换为 asset_id 并按需合并写回 extracted_meta.matched_items
    asset_matches: dict[str, list[str]] = {}
    missing: list[str] = []
    tags_to_add: dict[str, list[str]] = {}

    for it in items:
        idxs = raw_matches.get(it) or []
        aids = [candidates[i - 1]["id"] for i in idxs]
        asset_matches[it] = aids
        if not aids:
            missing.append(it)
        for aid in aids:
            tags_to_add.setdefault(aid, []).append(it)

    if apply_tags and tags_to_add:
        by_id = {c["id"]: c for c in candidates}
        for aid, new_tags in tags_to_add.items():
            meta = dict(by_id[aid].get("extracted_meta") or {})
            cur_tags = [str(x) for x in (meta.get("matched_items") or []) if str(x).strip()]
            for t in new_tags:
                if t not in cur_tags:
                    cur_tags.append(t)
            meta["matched_items"] = cur_tags
            _db.execute_write(
                conn,
                "UPDATE v7_assets SET extracted_meta = %s WHERE id = %s",
                (_db.json_dumps(meta), aid),
            )
        conn.commit()

    return {
        "unit_id": unit_id,
        "matches": asset_matches,
        "missing": missing,
        "used_fallback": used_fallback,
        "photo_count": len(candidates),
        "sheet_bytes_len": len(sheet_bytes),
    }
