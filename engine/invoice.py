#!/usr/bin/env python3
"""电子发票解析与三表金额校验。

三表指：08-决算表.docx（决算）、21-/09-报销单.xlsx（报销）、12-发票/ 下的票据（发票）。

解析顺序是「文件名优先，正文交叉校验」：归档时电子发票已按
`日期_票种_金额元_商户_事项_发票号.pdf` 改名，文件名比 PDF 正文规整得多；
正文只在文件名缺字段时兜底，并在两者冲突时把差异写进 parse_error。

本模块只处理决算表、报销单与发票三类材料；不进项目资料的内部表格
登记在 config/excluded_templates.txt，这里不引用。
"""
from __future__ import annotations

import logging
import re

from . import calc as _calc
from pathlib import Path

log = logging.getLogger(__name__)

# 发票所在的活动子目录
INVOICE_SUBDIR = "12-发票"
# 决算表 / 报销单的编号前缀（报销单旧编号 09-，新编号 21-）
DECISION_PREFIX = "08"
REIMBURSE_PREFIXES = ("21", "09")

PDF_EXTS = {".pdf"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}

# 文件名里的四段：日期 / 票种 / 金额 / 发票号
_DATE_NAME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# 归档序号前缀 + 日期：「12-1-20261104」「12-3-20261105」
# 日期三种写法都要认：
#   2026-11-04（标准） / 20261104（紧凑） / 12-1-20261104（归档序号+紧凑）
_SEQ_DATE_RE = re.compile(r"^(?:\d{1,2}-\d{1,2}-)?(\d{4}-?\d{2}-?\d{2})$")
_AMOUNT_NAME_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*元$")
_INVOICE_NO_RE = re.compile(r"^\d{20}$")
# 定额发票常见 6~12 位票号，常写成「定额发票01786710」
_LOOSE_NO_RE = re.compile(r"(?:定额发票|发票号?|NO|No)[:：]?(\d{6,20})")
# 非发票类凭据：收据、采购订单、小票 —— 也算有效支出凭证
_RECEIPT_WORDS = ("收据", "订单", "小票", "清单")

# 正文里的金额：优先「壹仟壹佰玖拾圆整 ¥1190.00」，其次任意 ¥ 金额取最大
_UPPER_AMOUNT_RE = re.compile(r"[¥￥]\s*([\d,]+\.\d{2})")
_CN_DATE_RE = re.compile(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日")
_SELLER_CODE_RE = re.compile(r"^[0-9A-Z]{18}$")
_ITEM_RE = re.compile(r"\*[^*\n]+\*([^\s\n]+)")

# 金额比对容差（分）
_EPS = 0.01


# --------------------------------------------------------------------------
# 文件名解析
# --------------------------------------------------------------------------

def _from_name(stem: str) -> dict:
    """从规范文件名提字段；缺关键字段时返回 {} 交正文兜底。

    规范形如 2026-11-13_电子发票_160元_听澜集益_茶饮服务_26512000005052287086：
    日期 / 票种 / 金额 / 商户 / 事项（可省）/ 发票号。
    """
    parts = [part.strip() for part in str(stem or "").split("_") if part.strip()]
    if len(parts) < 4:
        return {}

    # 真实票据名常带归档序号前缀（「12-1-20261104」「12-3-20261105」），
    # 日期段本身还是 YYYY-MM-DD，先剥掉「NN-N-」再匹配
    def _date_of(token: str) -> str:
        m = _SEQ_DATE_RE.match(token)
        if not m:
            return ""
        raw = m.group(1)
        # 统一成 YYYY-MM-DD（20261104 → 2026-11-04）
        if len(raw) == 8 and raw.isdigit():
            return f"{raw[:4]}-{raw[4:6]}-{raw[6:]}"
        return raw

    date = next((_date_of(p) for p in parts if _date_of(p)), "")
    # 票号：标准电子发票 20 位；定额发票常见 8 位，夹在「定额发票01786710」里。
    # 收据 / 采购订单可能根本没有票号 —— 只要有日期和金额就认，票号留空。
    invoice_no = next((p for p in reversed(parts) if _INVOICE_NO_RE.match(p)), "")
    if not invoice_no:
        for p in reversed(parts):
            m = _LOOSE_NO_RE.search(p)
            if m:
                invoice_no = m.group(1)
                break
    amount_match = next((_AMOUNT_NAME_RE.match(p) for p in parts
                         if _AMOUNT_NAME_RE.match(p)), None)
    if not (date and amount_match):
        return {}

    amount_token = amount_match.group(0)
    # 票种（普票 / 专票 / 电子发票 / 增值税发票等）不是商户，按位置优先 + 词表兜底剔除
    _kind_vocab = {
        "普票", "专票", "电子普票", "电子专票",
        "定额发票", "增值税普通发票", "增值税专用发票", "通用机打发票",
    }
    _kind_re = re.compile(r"^(电子|增值税)?(普通|专用)?发票$")

    def _is_kind(seg: str) -> bool:
        return seg in _kind_vocab or bool(_kind_re.match(seg))

    date_idx = next((i for i, seg in enumerate(parts) if _date_of(seg) == date), None)
    amt_idx = next((i for i, seg in enumerate(parts) if seg == amount_token), None)
    kind = ""
    if date_idx is not None and amt_idx is not None and date_idx + 1 < amt_idx:
        cand = parts[date_idx + 1]
        if cand not in (invoice_no, amount_token) and _is_kind(cand):
            kind = cand
    if not kind:
        kind = next(
            (seg for seg in parts
             if seg not in (invoice_no, amount_token) and _date_of(seg) != date and _is_kind(seg)),
            "",
        )
    # middle 不能含日期段本身（真实票据日期段带序号前缀，与 date 不等）
    middle = [p for p in parts
              if p not in (invoice_no, amount_token, kind) and _date_of(p) != date]
    if not middle:
        return {}

    return {
        "amount": float(amount_match.group(1)),
        "merchant": middle[0],
        "date": date,
        "item": "、".join(middle[1:]),
        "invoice_no": invoice_no,
    }


# --------------------------------------------------------------------------
# 正文解析
# --------------------------------------------------------------------------

def _pdf_text(path: Path) -> str:
    """pypdf 取 PDF 正文；未安装或读不出来返回空串（不抛错）。"""
    if path.suffix.lower() not in PDF_EXTS:
        return ""
    try:
        from pypdf import PdfReader            # 已装则用，未装就只靠文件名
    except ImportError:
        return ""
    try:
        reader = PdfReader(str(path))
        pages = [page.extract_text() or "" for page in reader.pages[:2]]
    except Exception as exc:                   # 损坏 / 加密 / 空文件都不该中断扫描
        log.debug("读取 PDF 发票失败 (%s): %s", path, exc)
        return ""
    return "\n".join(pages).strip()


def _text_amount(text: str) -> float | None:
    """价税合计（小写）：取正文里最大的 ¥ 金额。

    发票各行金额都小于价税合计，取最大最稳；一条都抓不到返回 None。
    """
    values: list[float] = []
    for raw in _UPPER_AMOUNT_RE.findall(text or ""):
        try:
            values.append(float(raw.replace(",", "")))
        except ValueError:
            continue
    return max(values) if values else None


def _text_merchant(text: str) -> str:
    """销售方名称：购买方纳税人识别号（18 位）下一行的非空文本。"""
    lines = [line.strip() for line in (text or "").splitlines()]
    for index, line in enumerate(lines):
        if not _SELLER_CODE_RE.match(line):
            continue
        for following in lines[index + 1:]:
            if following:
                return following
    return ""


def _text_date(text: str) -> str:
    """开票日期 → YYYY-MM-DD；抓不到返回空串。"""
    match = _CN_DATE_RE.search(text or "")
    if not match:
        return ""
    year, month, day = match.groups()
    return f"{year}-{int(month):02d}-{int(day):02d}"


def _text_item(text: str) -> str:
    """开票项目名（*类别*名称 里的名称），去重后顿号连接。"""
    items: list[str] = []
    for raw in _ITEM_RE.findall(text or ""):
        name = raw.strip()
        if name and name not in items:
            items.append(name)
    return "、".join(items)


# --------------------------------------------------------------------------
# 对外接口
# --------------------------------------------------------------------------

def parse_invoice_pdf(path: Path) -> dict:
    """从电子发票 PDF 提字段。

    返回 {amount, merchant, date, item, invoice_no, raw, source, parse_error}：
    - 文件名规整时直接用文件名（source="filename"），正文只做交叉校验
    - 文件名不全时退回正文（source="text"）
    - 都读不出来时 amount 为 None 并带 parse_error

    图片票据没有正文，只会走文件名解析。
    """
    path = Path(path)
    raw = _pdf_text(path)
    result: dict = {
        "amount": None, "merchant": "", "date": "", "item": "",
        "invoice_no": "", "raw": raw, "source": "", "parse_error": "",
    }

    named = _from_name(path.stem)
    if named:
        result.update(named)
        result["source"] = "filename"
        # 正文交叉校验：金额或票号对不上只记问题，仍以文件名为准
        problems: list[str] = []
        text_amount = _text_amount(raw)
        if text_amount is not None and abs(text_amount - named["amount"]) > _EPS:
            problems.append(f"文件名金额 {named['amount']:.2f} 与正文价税合计 "
                            f"{text_amount:.2f} 不一致")
        text_no = next(iter(re.findall(r"\d{20}", raw)), "")
        if text_no and text_no != named["invoice_no"]:
            problems.append(f"文件名票号 {named['invoice_no']} 与正文 {text_no} 不一致")
        if problems:
            result["parse_error"] = "；".join(problems)
        return result

    # 文件名不规范：退回正文
    amount = _text_amount(raw)
    if amount is None:
        result["parse_error"] = ("文件名不符合「日期_票种_金额元_商户_发票号」规范，"
                                 "正文也未取到价税合计")
        return result

    result.update({
        "amount": amount,
        "merchant": _text_merchant(raw),
        "date": _text_date(raw),
        "item": _text_item(raw),
        "invoice_no": next(iter(re.findall(r"\d{20}", raw)), ""),
        "source": "text",
    })
    return result


def scan_invoices(act_dir: Path) -> list[dict]:
    """扫 <act_dir>/12-发票/ 下所有 pdf 与图片，逐个解析。

    返回的每一项在 parse_invoice_pdf 的结果上多一个 "file"（相对发票目录的文件名）。
    目录不存在返回空列表。
    """
    folder = Path(act_dir) / INVOICE_SUBDIR
    if not folder.is_dir():
        return []

    out: list[dict] = []
    for path in sorted(folder.rglob("*")):
        if not path.is_file() or path.name.startswith("."):
            continue
        if path.suffix.lower() not in (PDF_EXTS | IMAGE_EXTS):
            continue
        item = parse_invoice_pdf(path)
        item["file"] = path.relative_to(folder).as_posix()
        out.append(item)
    return out


# --------------------------------------------------------------------------
# 三表校验
# --------------------------------------------------------------------------

def _docx_text(path: Path) -> str:
    """docx 正文 + 表格单元格文本；读失败返回空串。"""
    try:
        from docx import Document
        doc = Document(str(path))
    except Exception as exc:
        log.debug("读取 docx 失败 (%s): %s", path, exc)
        return ""

    parts = [para.text for para in doc.paragraphs]
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                parts.append(cell.text)
    return "\n".join(parts)


def _doc_text(path: Path) -> str:
    """读 .docx / .doc 的纯文本。.doc 走 soffice 转换（已有成熟实现）。

    转换失败返回空串，由调用方按「取不到合计」处理，不让三表校验抛异常。
    """
    path = Path(path)
    if path.suffix.lower() == ".docx":
        return _docx_text(path)
    try:
        from . import markdown as _markdown
        return _markdown.doc_to_md(path)
    except Exception as exc:
        log.debug("转换 doc 失败 (%s): %s", path, exc)
        return ""


def _decision_total(act_dir: Path) -> tuple[float | None, str]:
    """决算合计：08-*.docx 里「合计」后面的金额。

    决算表的合计行写作「合计 | 合计 | … | 1662（元）」，正则跳过中间的
    非数字字符直接取数；同一文档出现多个「合计」时取最后一个（表尾合计行）。
    """
    # 两种命名都要认：规范是「08-决算表.docx」，但 Web 界面生成的是
    # 模板原名「决算表.docx」（无序号前缀），真实活动目录里两种都存在。
    # 原来只 glob「08-*.docx」，遇到无前缀的决算表直接判成缺失，
    # 导致三表校验永远 amount_consistent=False（E2E 实测）。
    act = Path(act_dir)
    # 真实数据里约四成是老的 .doc 格式（实测 40 个 .doc vs 86 个 .docx），
    # 原来只 glob .docx，这些活动的决算合计永远取不到、三表校验永远不一致。
    matches = sorted(act.glob(f"{DECISION_PREFIX}-*.doc*"))
    if not matches:
        matches = sorted(act.glob("决算表*.doc*"))
    if not matches:
        return None, f"{DECISION_PREFIX}-决算表.docx / 决算表.docx"

    text = _doc_text(matches[0])
    found = re.findall(r"合计[^0-9]*([\d.]+)", text)
    for raw in reversed(found):
        try:
            return float(raw), matches[0].name
        except ValueError:
            continue
    return None, matches[0].name


def _reimburse_total(act_dir: Path) -> tuple[float | None, str]:
    """报销合计：报销单里含「合计金额」的行右侧数值。

    只读 openpyxl 的缓存值（data_only=True）——公式单元格没算过就是 None，
    不去猜公式结果，避免把错数当成合计。
    """
    act_dir = Path(act_dir)
    path: Path | None = None
    for prefix in REIMBURSE_PREFIXES:
        matches = sorted(act_dir.glob(f"{prefix}-*.xlsx"))
        if matches:
            path = matches[0]
            break
    if path is None:
        return None, "21-报销单.xlsx"

    try:
        import openpyxl
        workbook = openpyxl.load_workbook(str(path), data_only=True)
    except Exception as exc:
        log.debug("读取报销单 xlsx 失败 (%s): %s", path, exc)
        return None, path.name

    try:
        for sheet in workbook.worksheets:
            for row in sheet.iter_rows():
                label_at = next(
                    (index for index, cell in enumerate(row)
                     if isinstance(cell.value, str) and "合计金额" in cell.value),
                    None)
                if label_at is None:
                    continue
                for cell in row[label_at + 1:]:
                    if isinstance(cell.value, (int, float)) and not isinstance(cell.value, bool):
                        return float(cell.value), path.name
        return None, path.name
    finally:
        workbook.close()


_UPPER_RE = re.compile(r"[零壹贰叁肆伍陆柒捌玖拾佰仟万亿元角分整]{2,}")


def _norm_upper(text: str) -> str:
    """归一化大写金额：去掉空格与「整」（340.90 既可写「…玖角整」也可「…玖角」）。"""
    return re.sub(r"\s+", "", str(text or "")).replace("整", "")


def _reimburse_upper(act_dir: Path) -> tuple[str | None, str]:
    """从报销单里取「人民币大写」的值。找不到返回 (None, 说明)。"""
    act = Path(act_dir)
    matches = []
    for prefix in REIMBURSE_PREFIXES:
        matches.extend(sorted(act.glob(f"{prefix}-*.xlsx")))
    if not matches:
        matches = sorted(act.glob("报销单*.xlsx"))
    if not matches:
        return None, "报销单未找到"
    try:
        import openpyxl
        wb = openpyxl.load_workbook(str(matches[0]), data_only=True)
        for ws in wb.worksheets:
            for row in ws.iter_rows():
                for cell in row:
                    if "大写" not in str(cell.value or ""):
                        continue
                    # 大写值通常在同一行右侧的某个单元格
                    for other in row:
                        if other.column <= cell.column:
                            continue
                        m = _UPPER_RE.search(str(other.value or ""))
                        if m:
                            wb.close()
                            return m.group(0), matches[0].name
        wb.close()
    except Exception as exc:
        log.warning("读取报销单大写金额失败 (%s): %s", act_dir, exc)
        return None, "读取失败"
    return None, "未找到大写栏"


def cross_check(act_dir: Path) -> dict:
    """三表金额校验，返回决算 / 报销 / 发票三个口径与差异。

    consistent 要求三表都能读出金额且两两相等；任一口径缺失都判不一致，
    并把原因写进 issues（脚本据此提示补资料）。
    """
    act_dir = Path(act_dir)
    decision, decision_src = _decision_total(act_dir)
    reimburse, reimburse_src = _reimburse_total(act_dir)

    invoices = scan_invoices(act_dir)
    parsed = [item for item in invoices if item.get("amount") is not None]
    invoice_total = round(sum(item["amount"] for item in parsed), 2) if parsed else None

    issues: list[str] = []
    # 报销单里若有「人民币大写」，核对它与合计是否一致。
    # 实测 13-爱邻议事会：合计 340.90，大写写「叁佰肆拾元玖角肆分」(340.94)，
    # 差 0.04 却无人提示 —— 这是手填表格最常见的笔误。
    if reimburse is not None:
        upper, upper_src = _reimburse_upper(act_dir)
        if upper:
            try:
                expected = _calc.rmb_upper(reimburse)
            except Exception as exc:
                log.debug("转换人民币大写失败 (%s): %s", reimburse, exc)
                expected = ""
            if expected and _norm_upper(upper) != _norm_upper(expected):
                issues.append(
                    f"报销单金额大写与合计不符：合计 {reimburse:g} 元应为"
                    f"「{expected}」，实际写「{upper}」（{upper_src}）")
    if decision is None:
        issues.append(f"决算合计未取到：{decision_src}")
    if reimburse is None:
        issues.append(f"报销合计未取到：{reimburse_src}（公式需先保存缓存值）")
    if not invoices:
        issues.append(f"发票目录为空：{INVOICE_SUBDIR}/ 下没有 PDF 或图片")
    unparsed = [item["file"] for item in invoices if item.get("amount") is None]
    if unparsed:
        issues.append(f"{len(unparsed)} 张发票未能识别金额：{'、'.join(unparsed)}")

    # 证据冲突：文件名与正文金额/票号对不上。金额可能仍相等（用的是文件名口径），
    # 但证据本身矛盾，不能对外说「三表通过」——必须升级为总体不通过。
    conflicts = [item for item in invoices if str(item.get("parse_error") or "").strip()]
    for item in conflicts:
        issues.append(f"证据冲突：{item['file']}——{item['parse_error']}")

    def _diff(left: float | None, right: float | None) -> float | None:
        if left is None or right is None:
            return None
        return round(left - right, 2)

    diff = {"决算-报销": _diff(decision, reimburse),
            "报销-发票": _diff(reimburse, invoice_total)}

    for label, value in diff.items():
        if value is not None and abs(value) > _EPS:
            issues.append(f"{label} 差 {value:+.2f} 元")

    # 两层结论分开：
    #   amount_consistent —— 三个金额口径是否都取到且两两相等（纯算术）
    #   evidence_valid    —— 每张纳入合计的票据证据是否自洽（无解析冲突）
    # 最终 consistent 必须两者同时成立，避免「金额对上但票据矛盾」被判通过。
    amount_consistent = (
        all(value is not None for value in (decision, reimburse, invoice_total))
        and all(abs(value) <= _EPS for value in diff.values() if value is not None)
        and not unparsed)
    evidence_valid = not conflicts
    consistent = amount_consistent and evidence_valid

    return {
        "决算": {"value": decision, "source": decision_src},
        "报销": {"value": reimburse, "source": reimburse_src},
        "发票": {"value": invoice_total, "count": len(invoices), "items": invoices},
        "consistent": consistent,
        "amount_consistent": amount_consistent,
        "evidence_valid": evidence_valid,
        "conflicts": [{"file": it["file"], "reason": it["parse_error"]} for it in conflicts],
        "diff": diff,
        "issues": issues,
    }
