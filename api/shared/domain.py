"""项目与活动的领域辅助：定位、编号、模板解析。

被 /api/projects/*、/api/sw/*、/api/dashboard 共用，所以独立在 shared，
不放 routes 里，避免路由之间互相 import。
"""
from __future__ import annotations

import importlib.util
import logging
import os
import sys
from datetime import datetime
from pathlib import Path

import yaml
from fastapi import HTTPException

from .. import apikey  # noqa: F401  # 凭据模块随 app 一起加载，保持原有初始化顺序

from ..deps import project_access, project_short, require_project_write
from ..state import (REPO_ROOT, ROOT, SCRIPTS, TZ, _API_OCR_EXTS,
                     _SCRIPT_CACHE, _root)

# scripts/ 不在包里；name_parse 按裸模块名加载，与 app.py 共用同一份。
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import name_parse as _np  # noqa: E402

# engine 是仓库根下的包；这里按需延迟导入，避免与 api.app 互相 import。

log = logging.getLogger("socialwork.api")

# 活动上传文件名校验用的扩展名/字符集常量，与 app.py 原值一致。
_ACTIVITY_UPLOAD_EXTS = {
    ".docx", ".xlsx", ".doc", ".xls", ".ppt", ".pptx", ".pdf",
    ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp",
    ".txt", ".md", ".zip", ".7z",
}
_ACTIVITY_BAD_NAME_CHARS = set('/\\:*?"<>|')
_ACTIVITY_NAME_MAX = 120


def project_allowed(user, item: dict) -> bool:
    """admin 看全部；其余账号按 user_projects 授权（项目名 / short 均可命中）。"""
    if user["role"] == "admin":
        return True
    return project_access(user, str(item.get("name") or "")) is not None


def project_meta_or_404(name: str) -> dict:
    """取项目元数据：目录 / yaml 缺失按 404，yaml 损坏按 400。"""
    from engine import projects as _projects

    try:
        meta = _projects.project_meta(name)
    except FileNotFoundError:
        raise HTTPException(404, f"项目不存在：{name}")
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    if not meta["has_config"]:
        raise HTTPException(404, f"项目没有 yaml：{name}")
    return meta


def project_year(name: str) -> int:
    """立项年份取 project.period.start 的年份，缺失时退回当前年。"""
    from engine import projects as _projects

    try:
        data = _projects.load_project(name)
    except (FileNotFoundError, ValueError):
        return datetime.now(TZ).year
    period = data.get("period") if isinstance(data.get("period"), dict) else {}
    start = str(period.get("start") or "")
    if len(start) >= 4 and start[:4].isdigit():
        return int(start[:4])
    return datetime.now(TZ).year


def allocate_activity_code(conn, name: str, *, act_month: int, act_day: int,
                           activity: str = "", suite: str | None = None) -> str:
    """按全机构号池分配一个活动编号（流水跨项目连续，见 api/code_pool.py）。

    conn 为 None 时退回「只算磁盘、不占号」，供直调端点的测试使用。
    项目缺 code_rules.establish_month 抛 ValueError。
    """
    from engine import coding as _coding
    from engine import projects as _projects
    from .. import code_pool as _code_pool

    meta = project_meta_or_404(name)
    establish_month = meta.get("establish_month")
    if not establish_month:
        raise ValueError("项目没有配置 code_rules.establish_month")
    try:
        proj_data = _projects.load_project(name)
    except Exception:
        proj_data = {}
    prefix = _coding.prefix_for_project(proj_data, suite=suite)
    return _code_pool.allocate(conn, project=name, activity=activity,
                               year=project_year(name),
                               establish_month=establish_month,
                               act_month=act_month, act_day=act_day,
                               prefix=prefix)


def _load_script(name: str):
    """按仓库 scripts/ 的路径加载脚本模块。

    部署根的 scripts/ 可能还是旧版（例如 sync_feishu 没有 ensure/push），
    新端点要用仓库里的实现，所以显式按文件路径加载，避免被 sys.path 抢先。
    """
    path = REPO_ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_sw_{name}", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载脚本：{path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def script(name: str):
    """加载并缓存 scripts/<name>.py，同一进程内只 exec 一次。"""
    module = _SCRIPT_CACHE.get(name)
    if module is None:
        module = _load_script(name)
        _SCRIPT_CACHE[name] = module
    return module


# ---------- 飞书流程 / 项目别名 / 上传命名 / 台账 ----------
def _flow() -> dict:
    """读取飞书流程配置（$ROOT/feishu-flow.yaml），读不到返回空。

    注意：不再向 sys.modules 里的 app/api.app 转发同名函数。app.py 现在就是
    从本模块再导出 `_flow`，转发会指向自己，触发无限递归（2026-12-10 实测）。
    """
    p = Path(ROOT) / "feishu-flow.yaml"
    if not p.is_file():
        return {}
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _project_alias_maps() -> tuple[dict, dict]:
    """项目别名（config/project_aliases.yaml）+ 项目标签（feishu-flow.yaml）。"""
    aliases: dict[str, list[str]] = {}
    p = ROOT / "config" / "project_aliases.yaml"
    if p.is_file():
        try:
            data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            if isinstance(data, dict):
                aliases = {str(k): [str(w) for w in (v or []) if w]
                           for k, v in data.items() if isinstance(v, list)}
        except Exception:
            aliases = {}
    labels = {str(k): str(v.get("label"))
              for k, v in (_flow().get("projects") or {}).items()
              if isinstance(v, dict) and v.get("label")}
    return aliases, labels


def check_api_upload_name(filename: str) -> str:
    """图片/PDF 命名护栏：缺日期 / 项目名称 / 图片描述任一 → 返回拒收原因。

    只从文件名取信息（name_parse），不读正文、不 OCR、不调视觉模型；
    合规返回空串。文档类（docx/xlsx/md 等）不在此列。
    """
    ext = Path(filename or "").suffix.lower()
    if ext not in _API_OCR_EXTS:
        return ""
    aliases, labels = _project_alias_maps()
    info = _np.parse(filename, aliases, labels)
    missing = [label for key, label in
               (("date", "日期"), ("unit", "项目名称"), ("content", "图片描述"))
               if not info.get(key)]
    if not missing:
        return ""
    return ("文件名不规范（缺少：" + "、".join(missing) + "）。"
            "图片/PDF 经 API 上传必须按「日期-项目名称-图片描述」规范命名"
            "（例：2026-11-05-花都-爱邻议事会第一期活动签到表.jpg）；"
            "请客户端自行 OCR 并规范命名后重新上传，服务端不再对未规范命名的图片/PDF 做 OCR/识图。")


from engine.common import ManifestCorrupt, load_manifest as _common_load_manifest, manifest_file as _common_manifest_file


def _manifest_file() -> Path:
    """台账文件路径：state/manifest.yaml。"""
    return _common_manifest_file(_root())


def _load_manifest() -> dict:
    """读台账。不存在返回空结构；解析失败抛 ManifestCorrupt。"""
    return _common_load_manifest(_root())


DEFAULT_TEMPLATE_SUITE = os.environ.get("SOCIALWORK_DEFAULT_SUITE", "益嘉仁").strip() or "益嘉仁"


def template_library() -> Path:
    """模板库目录：<ROOT>/templates/library（唯一模板来源）。"""
    return _root() / "templates" / "library"


def validate_suite_name(suite: str | None = None) -> str:
    """校验模板套名称；为空时返回默认模板套。"""
    raw = str(suite or "").strip()
    if not raw:
        return DEFAULT_TEMPLATE_SUITE
    if (raw in (".", "..") or "/" in raw or "\\" in raw or ".." in raw
            or any(ch in raw for ch in "*?[]")):
        raise HTTPException(400, f"模板套名称非法：{raw}")
    return raw


def template_suite_dir(suite: str | None = None) -> Path:
    """返回指定模板套目录（未校验是否存在）。"""
    return template_library() / validate_suite_name(suite)


def list_template_suites() -> list[str]:
    """列出模板库下所有可用模板套（非隐藏子目录）。"""
    lib = template_library()
    if not lib.is_dir():
        return []
    return sorted(
        p.name for p in lib.iterdir()
        if p.is_dir() and not p.name.startswith(".")
    )


from engine import suites as _suites

# 各模板套的逻辑名 → 实际模板文件 stem 映射（由 config/suites/*.yaml 及模板套内 suite.yaml 加载）
SUITE_TEMPLATE_ALIASES: dict[str, dict[str, str]] = _suites.all_suite_aliases()


def canonical_template_name(stem: str) -> str:
    """把带序号/机构专属模板名归一成标准逻辑名（如 08新闻稿模板 → 简报）。"""
    return _suites.canonical_template_name(stem, library_dir=template_library())


def find_template(name: str, suite: str | None = None) -> Path:
    """按模板名（不含扩展名）在指定模板套里找 docx/xlsx。

    支持先精确匹配，再按模板套 suite.yaml 逻辑名映射（如 suite=昱辰 时「活动通知」→「02活动通知」），
    最后按去掉前导数字序号兜底。名字非法 → 400；找不到 → 404。
    """
    import re
    raw = str(name or "").strip()
    if (not raw or "/" in raw or "\\" in raw or ".." in raw
            or any(ch in raw for ch in "*?[]")):
        raise HTTPException(400, f"模板名非法：{raw}")
    suite_name = validate_suite_name(suite)
    lib = template_library()
    suite_dir = lib / suite_name
    if not suite_dir.is_dir():
        raise HTTPException(404, f"模板套不存在：{suite_name}")
    candidates = [raw]
    alias = _suites.suite_template_aliases(suite_name, library_dir=lib).get(raw)
    if alias and alias not in candidates:
        candidates.append(alias)
    for cand in candidates:
        hits = sorted(p for p in suite_dir.glob(f"{cand}.*")
                      if p.is_file() and p.suffix.lower() in (".docx", ".xlsx"))
        if hits:
            return hits[0]
        # 真实模板库里存在「名字尾部多一个空格」的文件（如 `对公付款申请单 .docx`），
        # 精确 glob 匹配不到，但列表接口用 glob("*") 能看到——按 stem 去空格兜底。
        hits = sorted(p for p in suite_dir.glob("*")
                      if p.is_file() and p.suffix.lower() in (".docx", ".xlsx")
                      and p.stem.strip() == cand)
        if hits:
            return hits[0]
    # 兜底：忽略模板文件名前导数字序号（如 02活动通知 ↔ 活动通知）
    hits = sorted(p for p in suite_dir.glob("*")
                  if p.is_file() and p.suffix.lower() in (".docx", ".xlsx")
                  and re.sub(r"^\d+[-_.\s]*", "", p.stem.strip()) == raw)
    if hits:
        return hits[0]
    raise HTTPException(404, f"模板不存在：{suite_name}/{raw}")


def activity_meta_or_404(name: str, dirname: str, user, write: bool = False):
    """定位活动目录并校验权限，返回 (活动目录, 项目元数据)。

    读：admin 或项目在授权范围内；写：admin/editor 且项目在授权范围内。
    活动目录不存在 → 404，目录名非法 → 400。
    """
    from engine import projects as _projects

    meta = project_meta_or_404(name)
    if write:
        require_project_write(user, meta)
    elif not project_allowed(user, meta):
        # 2026-12-09 修：原先拿 meta["short"] 去比 scopes_of(user)，
        # 而 user_projects 存的是项目全名（分水惠和（自主实施）），
        # 非 admin 账号一律 403——pyy 的 Key 就是栽在这。
        raise HTTPException(403, f"无项目 {name} 权限")
    try:
        act_dir = _projects.activity_dir(name, dirname)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    if not act_dir.is_dir():
        from engine import activities as _activities
        existing = _activities.list_existing_activities(
            Path(_projects.PROJECTS_ROOT) / name)
        key = _activities.activity_key(dirname)
        matched = next((d for d in existing if _activities.activity_key(d) == key), None)
        if matched:
            act_dir = _projects.activity_dir(name, matched)
    if not act_dir.is_dir():
        raise HTTPException(404, f"活动目录不存在：{dirname}")
    return act_dir, meta


def activity_yaml_data(act_dir: Path) -> dict:
    """读 activity.yaml；解析失败按空 dict 处理，详情页不因此 500。"""
    from engine import ingest as _ingest

    try:
        return _ingest.read_activity_yaml(act_dir)
    except ValueError:
        return {}


def activity_sub_dir(act_dir: Path, sub: str, create: bool = False) -> Path:
    """把 sub 解析成活动目录内的目标子目录，逐级校验安全边界。

    sub 为空表示活动根目录；多级用 `/` 分隔（如 13-其他佐证/知识库规范命名照片）。
    含 `..`、`.`、空段、反斜杠、绝对路径、空字节一律 400；
    create=False（默认）时任一级不存在 → 400；
    create=True 时逐级校验合法目录名并自动创建（已存在则幂等复用）。
    """
    raw = str(sub or "").strip()
    base = act_dir.resolve()
    if not raw:
        return base
    if "\x00" in raw:
        raise HTTPException(400, "子目录路径含空字节")
    if "\\" in raw:
        raise HTTPException(400, "子目录路径不能包含反斜杠")
    if raw.startswith("/") or Path(raw).is_absolute():
        raise HTTPException(400, "子目录必须是相对路径")
    parts = raw.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise HTTPException(400, "子目录路径非法（不能包含 ..、. 或空段）")
    cur = act_dir
    for part in parts:
        if create:
            if part.startswith("."):
                raise HTTPException(400, f"不允许创建隐藏目录：{part}")
            if len(part) > _ACTIVITY_NAME_MAX:
                raise HTTPException(400, f"子目录名超过 {_ACTIVITY_NAME_MAX} 字符：{part}")
            if any(ord(ch) < 32 or ord(ch) == 127 for ch in part):
                raise HTTPException(400, f"子目录名含控制字符：{part}")
            if any(ch in _ACTIVITY_BAD_NAME_CHARS for ch in part):
                raise HTTPException(400, '子目录名不能包含 / \\ : * ? " < > |')
        cur = cur / part
        if cur.exists() and not cur.is_dir():
            raise HTTPException(400, f"同名文件已存在，无法作为子目录：{part}")
        if not cur.is_dir():
            if not create:
                raise HTTPException(400, f"子目录不存在：{part}")
            # 创建前先确认父级解析后仍在活动目录内，防符号链接越界
            resolved_parent = cur.parent.resolve()
            try:
                resolved_parent.relative_to(base)
            except ValueError:
                raise HTTPException(400, "子目录越界")
            cur.mkdir(exist_ok=True)
    path = cur.resolve()
    try:
        path.relative_to(base)
    except ValueError:
        raise HTTPException(400, "子目录越界")
    return path


def activity_upload_filename(filename: str) -> str:
    """校验上传文件名：扩展名、长度、隐藏文件、非法字符。返回原文件名。"""
    raw = str(filename or "")
    if not raw.strip():
        raise HTTPException(400, "缺文件名")
    if raw.startswith("."):
        raise HTTPException(400, "不允许上传隐藏文件（文件名不能以 . 开头）")
    if len(raw) > _ACTIVITY_NAME_MAX:
        raise HTTPException(400, f"文件名超过 {_ACTIVITY_NAME_MAX} 字符")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        raise HTTPException(400, "文件名含控制字符")
    if any(ch in _ACTIVITY_BAD_NAME_CHARS for ch in raw):
        raise HTTPException(400, '文件名不能包含 / \\ : * ? " < > |')
    ext = Path(raw).suffix.lower()
    if ext not in _ACTIVITY_UPLOAD_EXTS:
        raise HTTPException(400, f"不允许的扩展名：{ext or '（无扩展名）'}")
    return raw


def activity_require_code(act_dir: Path) -> None:
    """模板填充前置条件：activity.yaml 必须有 code。"""
    code = str(activity_yaml_data(act_dir).get("code") or "").strip()
    if not code:
        raise HTTPException(400, "activity.yaml 缺 code，无法生成材料")

_ALIAS_CACHE: dict[str, dict[str, list[str]]] = {}

# ---------- 项目别名 ----------
def _cached_project_aliases() -> dict[str, list[str]]:
    """项目别名表（config/project_aliases.yaml），按 _root() 缓存。

    别名 key 是历史数据里的 huimin / huadu，值是「惠民 / 花都」等中文关键词；
    用它把旧的英文项目键和真实项目目录名互相对应。
    """
    key = str(_root())
    if key not in _ALIAS_CACHE:
        try:
            _ALIAS_CACHE[key] = _project_alias_maps()[0]
        except Exception as exc:
            log.warning("加载项目别名缓存失败: %s", exc)
            _ALIAS_CACHE[key] = {}
    return _ALIAS_CACHE[key]




def _legacy_project_name(value: str) -> str:
    """把历史台账 / 归档回执里的 huimin、huadu 归一到中文项目名。"""
    from engine import projects as _projects
    raw = str(value or "").strip()
    if not raw:
        return ""
    try:
        for item in _projects.list_projects():
            name = str(item.get("name") or "")
            if raw in (name, project_short(item)):
                return name
    except Exception as exc:
        log.debug("按项目列表归一旧项目名失败 (%s): %s", raw, exc)
    group = _cached_project_aliases().get(raw) or []
    if group:
        try:
            for item in _projects.list_projects():
                name = str(item.get("name") or "")
                short = project_short(item)
                if any(word in name or word in short for word in group):
                    return name
        except Exception as exc:
            log.debug("按旧别名匹配项目名失败 (%s): %s", raw, exc)
    return raw
