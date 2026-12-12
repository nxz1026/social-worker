"""活动照片预检、三层去重、上传落盘与 zip 批量上传业务逻辑。"""
from __future__ import annotations

import contextlib
import io
import os
import shutil
import sys
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path

from fastapi import UploadFile
from PIL import Image

from api.errors import ApiError
from api.shared import audit as _audit_mod
from api.state import (TZ, _ARCHIVE_MAX_BYTES, _ARCHIVE_MAX_ENTRIES,
                       _ARCHIVE_MAX_UNCOMPRESSED, _ARCHIVE_RATIO_LIMIT,
                       _ARCHIVE_RATIO_MIN_BYTES, _PHOTO_EXTS, _PHOTO_MAX_BYTES,
                       _PHOTO_MAX_FILES, _PHOTO_MAX_PIXELS,
                       _PHOTO_MAX_TOTAL_BYTES)
from engine import photos as _photos
from engine import projects as _projects


def _limit(name: str, default: int) -> int:
    """优先读取 api.routes.agent 上的同名属性，兼容测试 monkeypatch。"""
    mod = sys.modules.get("api.routes.agent")
    return getattr(mod, name, default) if mod is not None else default


def _photo_shot_date(raw: str, *, required: bool = True) -> str:
    """校验拍摄日期：必填、YYYY-MM-DD、不晚于今天。返回原字符串。"""
    text = str(raw or "").strip()
    if not text:
        if required:
            raise ApiError(400, "VALIDATION", "拍摄日期必填",
                           "格式 YYYY-MM-DD，例如 2026-11-10")
        return datetime.now(TZ).strftime("%Y-%m-%d")
    try:
        day = datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        raise ApiError(400, "VALIDATION", f"拍摄日期格式应为 YYYY-MM-DD：{text}")
    if day > datetime.now(TZ).date():
        raise ApiError(400, "VALIDATION", f"拍摄日期不能晚于今天：{text}")
    return text


def _check_photo_pixels(name: str, data: bytes) -> None:
    """只读图片头校验像素数，不解码整图。

    ``Image.open`` 只解析头；随后立刻 ``verify()`` 并关闭，避免把整张图
    decode 进内存（压缩比极高的小文件可以解出巨图，即解压炸弹）。
    """
    try:
        with Image.open(io.BytesIO(data)) as img:
            width, height = img.size
            img.verify()
    except Exception:
        raise ApiError(400, "NOT_AN_IMAGE", f"图片无法解析：{name}",
                       "文件可能损坏，或扩展名与实际格式不符")
    max_pixels = _limit("_PHOTO_MAX_PIXELS", _PHOTO_MAX_PIXELS)
    if width * height > max_pixels:
        raise ApiError(
            400, "IMAGE_TOO_LARGE",
            f"图片像素过大：{name}（{width}×{height}，上限 "
            f"{max_pixels // 1_000_000} 百万像素）",
            "先缩小图片再上传")


def _photo_payloads(files: list[UploadFile]) -> list[tuple[str, bytes]]:
    """把上传文件读成 [(原文件名, 字节)]，顺带做张数/扩展名/大小/像素校验。"""
    if not files:
        raise ApiError(400, "VALIDATION", "没有收到照片文件")
    if len(files) > _PHOTO_MAX_FILES:
        raise ApiError(400, "TOO_MANY_FILES",
                       f"单次最多 {_PHOTO_MAX_FILES} 张，本次 {len(files)} 张",
                       "分批上传，或打 zip 走 /api/sw/photos/upload-archive")
    out: list[tuple[str, bytes]] = []
    total = 0
    for item in files:
        name = str(item.filename or "")
        suffix = Path(name).suffix.lower()
        if suffix not in _PHOTO_EXTS:
            raise ApiError(400, "NOT_AN_IMAGE",
                           f"不是图片：{name or '（无文件名）'}",
                           "只收 jpg/jpeg/png/gif/bmp/webp")
        data = item.file.read()
        if len(data) > _PHOTO_MAX_BYTES:
            raise ApiError(413, "FILE_TOO_LARGE",
                           f"单张超过 {_PHOTO_MAX_BYTES // 1024 // 1024} MB："
                           f"{name}（{len(data) // 1024 // 1024} MB）")
        total += len(data)
        max_total = _limit("_PHOTO_MAX_TOTAL_BYTES", _PHOTO_MAX_TOTAL_BYTES)
        if total > max_total:
            raise ApiError(413, "PAYLOAD_TOO_LARGE",
                           f"单次上传总量超过 "
                           f"{max_total // 1024 // 1024} MB",
                           "分批上传，或打 zip 走 /api/sw/photos/upload-archive")
        _check_photo_pixels(name, data)
        out.append((name, data))
    return out


def _match_activity_dir(dirname: str, names: list[str]) -> str | None:
    """压缩包一级目录名 → 活动目录名：先精确匹配，再按前缀匹配。"""
    raw = str(dirname or "").strip().strip("/")
    if not raw:
        return None
    if raw in names:
        return raw
    hits = [n for n in names if n.startswith(raw)]
    if len(hits) > 1:
        # 2026-12-05 审计 P2：'11' 同时匹配多个活动时不能猜第一个，否则照片会进错活动
        raise ApiError(409, "AMBIGUOUS_ACTIVITY",
                       f"压缩包目录 {raw} 匹配到多个活动：{'、'.join(hits)}",
                       "请用完整活动目录名作为一级目录")
    return hits[0] if hits else None


def _archive_stream_to_temp(archive: UploadFile) -> Path:
    """压缩包先落临时文件：边读边累计大小，避免把 1GB 一次性读进内存。"""
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".zip")
    tmp_path = Path(tmp.name)
    try:
        size = 0
        while True:
            chunk = archive.file.read(1 << 20)
            if not chunk:
                break
            size += len(chunk)
            max_archive = _limit("_ARCHIVE_MAX_BYTES", _ARCHIVE_MAX_BYTES)
            if size > max_archive:
                raise ApiError(
                    413, "PAYLOAD_TOO_LARGE",
                    f"压缩包超过 {max_archive // 1024 // 1024} MB",
                    "请拆分后分批上传")
            tmp.write(chunk)
        tmp.close()
    except Exception:
        with contextlib.suppress(Exception):
            tmp.close()
        with contextlib.suppress(OSError):
            tmp_path.unlink()
        raise
    return tmp_path


def _archive_check_budget(infos: list[zipfile.ZipInfo]) -> None:
    """预算检查必须挡在任何 zf.read() 之前：中央目录已给出每条的解压后大小。"""
    if len(infos) > _ARCHIVE_MAX_ENTRIES:
        raise ApiError(
            400, "ARCHIVE_TOO_MANY_ENTRIES",
            f"压缩包条目过多：{len(infos)} 个，上限 {_ARCHIVE_MAX_ENTRIES}",
            "请按活动拆分压缩包")
    declared = sum(max(0, info.file_size) for info in infos)
    max_uncompressed = _limit("_ARCHIVE_MAX_UNCOMPRESSED", _ARCHIVE_MAX_UNCOMPRESSED)
    if declared > max_uncompressed:
        raise ApiError(
            400, "ARCHIVE_TOO_LARGE",
            f"压缩包解压后约 {declared // 1024 // 1024} MB，"
            f"超过 {max_uncompressed // 1024 // 1024} MB",
            "请按活动拆分压缩包")
    for info in infos:
        # 单条压缩比异常 + 体积不小 → 典型解压炸弹特征，直接拒绝
        if (info.file_size > _ARCHIVE_RATIO_MIN_BYTES
                and info.compress_size > 0
                and info.file_size / info.compress_size > _ARCHIVE_RATIO_LIMIT):
            raise ApiError(
                400, "ARCHIVE_SUSPICIOUS",
                f"压缩包条目异常：{info.filename}"
                f"（压缩比 {info.file_size // max(info.compress_size, 1)}:1）",
                "疑似压缩炸弹，请检查文件后重新打包")


def _archive_collect(zf: zipfile.ZipFile, infos: list[zipfile.ZipInfo],
                     names: list[str], temp_root: Path) -> tuple[dict, dict, int]:
    """按一级目录名分组；返回 (groups, unmatched, total_images)。"""
    # 2026-12-05 审计 P2：不再把图片字节攒进 groups（累加到 2GB 会打爆内存），
    # 每张图立刻写进 temp_root 下的临时文件，groups 只记 (原名, 临时路径)。
    groups: dict[str, list[tuple[str, str]]] = {}
    unmatched: dict[str, int] = {}
    total_images = 0
    read_total = 0
    for info in infos:
        if info.is_dir():
            continue
        parts = [p for p in info.filename.replace("\\", "/").split("/") if p]
        if not parts or parts[0] == "__MACOSX":
            continue
        leaf = parts[-1]
        if leaf.startswith(".") or Path(leaf).suffix.lower() not in _PHOTO_EXTS:
            continue
        if info.file_size > _PHOTO_MAX_BYTES:
            raise ApiError(413, "FILE_TOO_LARGE",
                           f"单张超过 {_PHOTO_MAX_BYTES // 1024 // 1024} MB：{info.filename}")
        total_images += 1
        dirname = parts[0] if len(parts) > 1 else ""
        matched = _match_activity_dir(dirname, names)
        if not matched:
            key = dirname or "（根目录）"
            unmatched[key] = unmatched.get(key, 0) + 1
            continue
        data = zf.read(info)
        if len(data) > _PHOTO_MAX_BYTES:      # 声明大小可能造假，读后再核一次
            raise ApiError(413, "FILE_TOO_LARGE",
                           f"单张超过 {_PHOTO_MAX_BYTES // 1024 // 1024} MB：{info.filename}")
        # 实际字节也累计一遍：声明大小可能造假，读超预算立刻中止
        read_total += len(data)
        if read_total > _limit("_ARCHIVE_MAX_UNCOMPRESSED", _ARCHIVE_MAX_UNCOMPRESSED):
            raise ApiError(
                400, "ARCHIVE_TOO_LARGE",
                f"解压累计超过 "
                f"{_limit('_ARCHIVE_MAX_UNCOMPRESSED', _ARCHIVE_MAX_UNCOMPRESSED) // 1024 // 1024} MB，已中止")
        # 与直接上传走同一套像素闸门：小体积巨图（解压炸弹）必须在这里挡住，
        # 否则 zip 分支会成为绕过路径。
        _check_photo_pixels(leaf, data)
        fd, tmp = tempfile.mkstemp(dir=temp_root, prefix=".sw-photo-",
                                   suffix=Path(leaf).suffix)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        groups.setdefault(matched, []).append((leaf, tmp))
    return groups, unmatched, total_images


def _archive_read(zip_path: Path, tmp_root: Path, meta: dict) -> tuple[Path, dict, dict, int]:
    """读 zip：预算闸门 → 按一级目录分组 → 逐张像素闸门。"""
    try:
        zf = zipfile.ZipFile(zip_path)
    except (zipfile.BadZipFile, OSError) as exc:
        raise ApiError(400, "ARCHIVE_UNSUPPORTED", f"压缩包无法读取：{exc}")

    act_root = Path(_projects.PROJECTS_ROOT) / meta["name"] / "活动"
    names = (sorted(p.name for p in act_root.iterdir() if p.is_dir())
             if act_root.is_dir() else [])

    with zf:
        infos = zf.infolist()
        _archive_check_budget(infos)
        groups, unmatched, total_images = _archive_collect(zf, infos, names, tmp_root)
    return act_root, groups, unmatched, total_images


def _archive_precheck_duplicates(groups: dict, act_root: Path, day: str) -> None:
    """先统一做 L3 预检，避免写了一半才报重复。"""
    for name in groups:
        prev = _photos.batch_duplicate(
            _photos.load_meta(act_root / name), day, "")
        if prev:
            raise ApiError(409, "DUPLICATE_BATCH",
                           f"{name} 24 小时内已上传过同日期批次：{prev}",
                           "确认要再传一遍请带 allow_duplicate=true")


def _archive_save_groups(groups: dict, act_root: Path, day: str, user: dict,
                         allow_duplicate: bool) -> tuple[dict, int]:
    """逐活动落盘，返回 (每个活动保存数, 总保存数)。"""
    matched_count: dict[str, int] = {}
    total_saved = 0
    for name, items in groups.items():
        # 审计 P2：groups 里存的是临时文件路径，落盘时逐张读回，
        # 读完即删，避免整包常驻内存（上限 500MB 解压量 × 并发）。
        payload: list[tuple[str, bytes]] = []
        for leaf, tmp in items:
            try:
                payload.append((leaf, Path(tmp).read_bytes()))
            finally:
                with contextlib.suppress(OSError):
                    Path(tmp).unlink()
        result = _photos.save_photos(
            act_root / name, payload, day,
            uploaded_by=str(user.get("real_name") or user.get("username") or ""),
            allow_duplicate=bool(allow_duplicate))
        matched_count[name] = result["saved"]
        total_saved += result["saved"]
    return matched_count, total_saved


def _archive_finish(*, project_meta: dict, fname: str, act_root: Path, groups: dict,
                    unmatched: dict, total_images: int, day: str, user: dict,
                    allow_duplicate: bool, conn) -> dict:
    """校验并落盘（临时图片必须在 rmtree 之前消费完）。"""
    meta = project_meta

    if total_images == 0:
        raise ApiError(400, "ARCHIVE_EMPTY", "压缩包里没有图片")
    if not groups:
        raise ApiError(400, "NO_MATCHED_ACTIVITY",
                       "压缩包内目录都匹配不上活动",
                       "一级目录名用活动目录名或它的前缀，如 11-共治行动-第一期")

    # 先统一做 L3 预检，避免写了一半才报重复
    if not allow_duplicate:
        _archive_precheck_duplicates(groups, act_root, day)

    matched_count, total_saved = _archive_save_groups(
        groups, act_root, day, user, allow_duplicate)

    if total_saved:
        _audit_mod.audit(conn, user["id"], "upload_photos_archive", project=meta["name"],
                         target=fname,
                         detail={"matched": matched_count, "unmatched": unmatched,
                                 "shot_date": day})

    return {"ok": True, "matched": matched_count, "unmatched": unmatched,
            "total_saved": total_saved}


def precheck_photos(act_dir: Path, hashes: list[str], shot_date: str = "",
                    scene: str = "") -> dict:
    """三层去重预检：只比对不落盘。"""
    checked = _photos.dedup_check(_photos.load_meta(act_dir), hashes)

    duplicate_batch = None
    if shot_date:
        try:
            _photos.target_name(shot_date, 1)
        except ValueError as exc:
            raise ApiError(400, "VALIDATION", str(exc))
        duplicate_batch = _photos.batch_duplicate(
            _photos.load_meta(act_dir), shot_date, scene)

    return {"new": len(checked["new"]), "duplicated": checked["duplicated"],
            "duplicate_batch": duplicate_batch}


def upload_photos(act_dir: Path, meta: dict, activity: str,
                  files: list[UploadFile], shot_date: str, scene: str,
                  note: str, allow_duplicate: bool, compress: bool,
                  user: dict, conn) -> dict:
    """多文件批量上传落盘。"""
    day = _photo_shot_date(shot_date)
    payloads = _photo_payloads(files)

    result = _photos.save_photos(
        act_dir, payloads, day, scene=scene, note=note,
        uploaded_by=str(user.get("real_name") or user.get("username") or ""),
        compress=bool(compress), allow_duplicate=bool(allow_duplicate))

    if result.get("duplicate_batch"):
        raise ApiError(
            409, "DUPLICATE_BATCH",
            f"24 小时内已上传过同活动、同日期、同场景的批次：{result['duplicate_batch']}",
            "确认要再传一遍请带 allow_duplicate=true")

    if result["saved"]:
        _audit_mod.audit(conn, user["id"], "upload_photos", project=meta["name"],
                         target=result["batch_id"],
                         detail={"activity": activity, "saved": result["saved"],
                                 "skipped": len(result["skipped"]),
                                 "shot_date": day, "scene": scene})

    return {
        "ok": True,
        "batch_id": result["batch_id"],
        "activity": activity,
        "received": len(payloads),
        "saved": result["saved"],
        "skipped": result["skipped"],
        "compressed": result["saved"] if compress else 0,
        "paths": result["paths"],
        "total_bytes": result["total_bytes"],
    }


def upload_photos_archive(meta: dict, archive: UploadFile, shot_date: str,
                          allow_duplicate: bool, user: dict, conn) -> dict:
    """zip 压缩包批量上传落盘。"""
    day = _photo_shot_date(shot_date, required=False)
    fname = str(archive.filename or "")
    if Path(fname).suffix.lower() != ".zip":
        raise ApiError(400, "ARCHIVE_UNSUPPORTED",
                       f"只支持 zip：{fname or '（无文件名）'}",
                       "7z/rar 请先解压，或改用 /api/sw/photos/upload")

    tmp_path = _archive_stream_to_temp(archive)
    # 解压出来的图片逐张落到同一个临时根目录，读完或失败后整目录清掉。
    tmp_root = Path(tempfile.mkdtemp(prefix="sw-archive-"))
    try:
        act_root, groups, unmatched, total_images = _archive_read(tmp_path, tmp_root, meta)
        return _archive_finish(project_meta=meta, fname=fname, act_root=act_root,
                               groups=groups, unmatched=unmatched,
                               total_images=total_images, day=day, user=user,
                               allow_duplicate=allow_duplicate, conn=conn)
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)
        with contextlib.suppress(OSError):
            tmp_path.unlink()


def parse_captions(raw) -> list[dict[str, str]]:
    """规范化图注数组，过滤空项。"""
    if not isinstance(raw, list):
        return []
    out = [
        {"file": str(item.get("file") or ""),
         "caption": str(item.get("caption") or "").strip()}
        for item in raw if isinstance(item, dict)
    ]
    return [item for item in out if item["caption"]]
