"""scripts/satisfaction.py：分数录入清单、统计口径与汇总表填充。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from docx import Document

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from scripts import satisfaction  # noqa: E402


def _make_photos(act_dir: Path, count: int = 10) -> Path:
    """造问卷照片目录。"""
    folder = act_dir / satisfaction.SURVEY_SUBDIR
    folder.mkdir(parents=True, exist_ok=True)
    for index in range(1, count + 1):
        (folder / f"微信图片_202611151932{index:02d}_15{index}_107.jpg").write_bytes(b"")
    return folder


def _entries(scores: list, satisfied: list | None = None) -> list[dict]:
    """按分数造 scores.json 内容。"""
    out: list[dict] = []
    for index, score in enumerate(scores, start=1):
        entry = {"file": f"p{index}.jpg", "score": score}
        if satisfied is not None:
            entry["satisfied"] = satisfied[index - 1]
        out.append(entry)
    return out


# --------------------------------------------------------------------------
# 评定等级
# --------------------------------------------------------------------------

def test_grade_boundaries():
    """口径照模板脚注：优秀 90-100、良好 80-89、一般 70-79、合格 60-69、不合格 <60。"""
    assert satisfaction.grade(100) == "优秀"
    assert satisfaction.grade(90) == "优秀"
    assert satisfaction.grade(89.99) == "良好"
    assert satisfaction.grade(80) == "良好"
    assert satisfaction.grade(79.99) == "一般"
    assert satisfaction.grade(70) == "一般"
    assert satisfaction.grade(69.99) == "合格"
    assert satisfaction.grade(60) == "合格"
    assert satisfaction.grade(59.99) == "不合格"
    assert satisfaction.grade(None) == ""


# --------------------------------------------------------------------------
# 统计
# --------------------------------------------------------------------------

def test_summarize_matches_real_data():
    """真实数据：10 份、合计 914、平均 91.40、满意率 100%、优秀。"""
    scores = [91, 92, 90, 93, 91, 90, 92, 91, 92, 92]

    stats = satisfaction.summarize(_entries(scores))

    assert stats["份数"] == 10
    assert stats["总得分"] == 914
    assert stats["平均分"] == 91.4
    assert stats["满意率"] == "100%（10/10）"
    assert stats["评定等级"] == "优秀"
    assert stats["issues"] == []


def test_summarize_skips_empty_scores():
    stats = satisfaction.summarize(_entries([90, None, 80]))

    assert stats["份数"] == 2
    assert stats["总得分"] == 170
    assert stats["平均分"] == 85
    assert any("1 条未录分数" in issue for issue in stats["issues"])


def test_summarize_explicit_satisfied_wins():
    """显式 satisfied=False 的份数不计入满意率，即使分数很高。"""
    stats = satisfaction.summarize(_entries([95, 95, 95, 95],
                                            satisfied=[True, True, True, False]))

    assert stats["满意率"] == "75%（3/4）"
    assert stats["平均分"] == 95
    assert stats["评定等级"] == "优秀"


def test_summarize_default_satisfied_uses_score_band():
    """未录 satisfied 时按 ≥80 推定三题均满意。"""
    stats = satisfaction.summarize(_entries([90, 85, 79]))

    assert stats["满意率"] == "67%（2/3）"


def test_summarize_no_scores():
    stats = satisfaction.summarize(_entries([None, None]))

    assert stats["份数"] == 0
    assert stats["总得分"] is None
    assert stats["评定等级"] == ""


# --------------------------------------------------------------------------
# scores.json
# --------------------------------------------------------------------------

def test_list_photos_only_images(tmp_path: Path):
    act_dir = tmp_path / "活动"
    folder = _make_photos(act_dir, count=2)
    (folder / "04-满意度调查表回收清单.docx").write_bytes(b"")

    photos = satisfaction.list_photos(act_dir)

    assert [path.name for path in photos] == [
        "微信图片_20261115193201_151_107.jpg",
        "微信图片_20261115193202_152_107.jpg",
    ]


def test_build_scores_keeps_recorded_scores(tmp_path: Path):
    """重跑 --list 不覆盖已录分数，新照片补在末尾。"""
    act_dir = tmp_path / "活动"
    folder = _make_photos(act_dir, count=2)
    path = satisfaction.scores_path(act_dir)
    path.write_text(json.dumps(
        [{"file": "微信图片_20261115193201_151_107.jpg", "score": 92, "satisfied": True}],
        ensure_ascii=False), encoding="utf-8")

    (folder / "微信图片_20261115193203_153_107.jpg").write_bytes(b"")
    entries, _ = satisfaction.write_scores(act_dir)

    assert entries[0]["score"] == 92
    assert entries[0]["satisfied"] is True
    assert entries[-1] == {"file": "微信图片_20261115193203_153_107.jpg",
                           "score": None, "satisfied": None}


def test_write_scores_creates_json(tmp_path: Path):
    act_dir = tmp_path / "活动"
    _make_photos(act_dir, count=3)

    entries, path = satisfaction.write_scores(act_dir)

    assert path.is_file()
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert len(saved) == 3
    assert all(item["score"] is None for item in saved)


# --------------------------------------------------------------------------
# 填汇总表
# --------------------------------------------------------------------------

def _template(path: Path) -> Path:
    """造一份带占位符的汇总表模板。"""
    doc = Document()
    doc.add_paragraph("{{项目名称}}{{活动名称}}")
    doc.add_paragraph("{{活动时间}}｜{{活动地点}}｜{{项目社工}}")
    table = doc.add_table(rows=2, cols=4)
    for index, text in enumerate(("参与人数", "接受测评人数", "总得分", "满意率")):
        table.cell(0, index).text = text
    for index, text in enumerate(("{{实际人数}}", "{{测评人数}}",
                                  "{{总得分}}", "{{满意率}}")):
        table.cell(1, index).text = text
    doc.add_paragraph("结论：本次活动满意度测评得分为{{平均分}}分，测评结果为{{评定等级}}")
    doc.add_paragraph("{{年月日}}")
    doc.save(str(path))
    return path


def test_fill_writes_summary_docx(tmp_path: Path, monkeypatch):
    act_dir = tmp_path / "项目" / "活动" / "11-共治行动-第一期"
    _make_photos(act_dir, count=3)
    satisfaction.write_scores(act_dir)
    path = satisfaction.scores_path(act_dir)
    data = json.loads(path.read_text(encoding="utf-8"))
    for entry, score in zip(data, (90, 92, 94)):
        entry["score"] = score
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    template = _template(tmp_path / "汇总模板.docx")
    monkeypatch.setattr(satisfaction, "SUMMARY_TEMPLATE", template)
    monkeypatch.setattr(satisfaction, "_facts", lambda act: {
        "项目名称": "某项目", "活动名称": "共治行动（第一期）",
        "活动时间": "2026年11月10日", "活动地点": "民乐北巷",
        "项目社工": "聂聃", "实际人数": 19, "年月日": "2026年11月19日",
    })

    out = tmp_path / "汇总.docx"
    code = satisfaction.main(["--activity", str(act_dir), "--fill", "--out", str(out)])

    assert code == 0
    text = "\n".join(par.text for par in Document(str(out)).paragraphs)
    assert "某项目共治行动（第一期）" in text
    assert "结论：本次活动满意度测评得分为92.00分，测评结果为优秀" in text
    table = Document(str(out)).tables[0]
    assert table.cell(1, 1).text == "3"
    assert table.cell(1, 2).text == "276 分"
    assert table.cell(1, 3).text == "100%（3/3）"


def test_fill_without_scores_file(tmp_path: Path, capsys):
    act_dir = tmp_path / "活动"
    _make_photos(act_dir, count=1)

    code = satisfaction.main(["--activity", str(act_dir), "--fill"])

    assert code == 1
    assert "先跑 --list" in capsys.readouterr().err


def test_list_cli_prints_and_writes(tmp_path: Path, capsys):
    act_dir = tmp_path / "活动"
    _make_photos(act_dir, count=2)

    code = satisfaction.main(["--activity", str(act_dir), "--list"])

    assert code == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed == [
        {"file": "微信图片_20261115193201_151_107.jpg", "score": None, "satisfied": None},
        {"file": "微信图片_20261115193202_152_107.jpg", "score": None, "satisfied": None},
    ]
    assert satisfaction.scores_path(act_dir).is_file()


# --------------------------------------------------------------------------
# 新问卷（服务对象满意度调查表）：分数明细 + 收获份数
# --------------------------------------------------------------------------

def test_detail_rows_sorted_and_capped():
    """6 份分数只出 4 行，按得分降序；差值带正负号保留两位。"""
    scores = [70, 95, 80, 90, 100, 85]
    entries = [{"file": f"p{index}.jpg", "score": score}
               for index, score in enumerate(scores, start=1)]

    rows = satisfaction.detail_rows(entries)

    assert [row["得分"] for row in rows] == ["100", "95", "90", "85"]
    # 平均分 = 520/6 ≈ 86.67；100 分差值 = +13.33，85 分差值 = -1.67
    assert rows[0]["差值"] == "+13.33"
    assert rows[-1]["差值"] == "-1.67"
    assert all(row["差值"][0] in "+-" for row in rows)


def test_summary_data_detail_placeholders():
    """明细占位符 4 行齐全，不足的行补「—」，不删行。"""
    entries = [
        {"file": "p1.jpg", "score": 94, "dims": {"活动主题": 18, "现场氛围": 15}},
        {"file": "p2.jpg", "score": 92, "dims": [19, 18, 17, 16, 15]},
    ]
    stats = satisfaction.summarize(entries)
    facts = {"项目名称": "某项目", "活动名称": "共治行动（第一期）",
             "活动时间": "2026年11月10日", "活动地点": "民乐北巷",
             "项目社工": "社工甲", "实际人数": 19, "年月日": "2026年11月19日"}

    data = satisfaction.summary_data(stats, facts, entries)

    for index in range(1, 5):
        for field in ("文件", "得分", "等第", "差值", "短板"):
            assert data[f"明细{index}{field}"]
    assert data["明细1得分"] == "94"
    assert data["明细1短板"] == "现场氛围"
    assert data["明细2短板"] == "人员态度"
    # 只有 2 份，3、4 行补「—」
    assert data["明细3文件"] == "—"
    assert data["明细4短板"] == "—"


def test_gain_counts_new_survey():
    """问卷二收获多选：收获份数 = 至少勾了一项的问卷数，勾选率按份数算。"""
    entries = [
        {"file": "p1.jpg", "score": 90, "gains": ["放松心情，开心快乐"]},
        {"file": "p2.jpg", "score": 91, "gains": ["放松心情，开心快乐"]},
        {"file": "p3.jpg", "score": 92,
         "gains": ["认识新朋友/新邻居", "学知识/长技能"]},
    ]

    stats = satisfaction.summarize(entries)
    by_label = {row[0]: row for row in stats["收获"]}

    assert stats["收获份数"] == 3
    assert by_label["放松心情，开心快乐"][2] == 2
    assert by_label["放松心情，开心快乐"][1] == round(2 / 3 * 100, 1)


def _xml_text(path: Path) -> str:
    """把 docx 里所有 XML 部件拼成文本（含页眉页脚），查残留占位符用。"""
    import zipfile

    with zipfile.ZipFile(path) as zf:
        return "\n".join(zf.read(name).decode("utf-8", "ignore")
                         for name in zf.namelist() if name.endswith(".xml"))


def _table_texts(table) -> list[str]:
    """递归收集表格里每个单元格的文字（明细表嵌在外层单元格里）。"""
    out: list[str] = []
    for row in table.rows:
        for cell in row.cells:
            out.append(cell.text)
            for inner in cell.tables:
                out.extend(_table_texts(inner))
    return out


def test_fill_renders_new_template(tmp_path: Path):
    """用新版黑白 A4 单页模板生成：无图表、无缺失、无残留占位符、主观意见摘要前置、明细值落表。"""
    from scripts import build_sat_summary_template as tpl

    tpl_path = tpl.build(tmp_path / "tpl.docx")
    entries = [
        {"file": "p1.jpg", "score": 94, "gains": ["放松心情，开心快乐"],
         "opinion": "活动组织得很好，希望每月都能办一次"},
        {"file": "p2.jpg", "score": 92, "gains": []},
        {"file": "p3.jpg", "score": 90, "gains": ["学知识/长技能"],
         "opinion": "讲解时间可以再长一点"},
    ]
    stats = satisfaction.summarize(entries)
    facts = {"项目名称": "惠民社区保障资金项目", "活动名称": "共治行动（第一期）",
             "活动时间": "2026年11月10日", "活动地点": "民乐北巷",
             "项目社工": "社工甲", "实际人数": 19, "年月日": "2026年11月19日"}

    out = tmp_path / "out.docx"
    result = satisfaction.render_summary(stats, facts, out,
                                         template=tpl_path, entries=entries)

    assert result["charts"] == 0
    assert result["missing"] == []
    xml = _xml_text(out)
    assert "{{" not in xml
    # 主观意见摘要必须出现在统计表（分数段分布）之前
    opinion_pos = xml.index("活动组织得很好，希望每月都能办一次")
    dist_pos = xml.index("分数段与评定等第分布统计")
    assert opinion_pos < dist_pos

    texts = []
    for table in Document(str(out)).tables:
        texts.extend(_table_texts(table))
    assert any("94" in text for text in texts)
    assert any("共收集有效主观意见 2 条" in text for text in texts)


def test_opinion_summary_empty_and_grouped():
    """无主观意见时给出明确说明；相同意见去重并标注提及份数。"""
    empty_stats = satisfaction.summarize([
        {"file": "p1.jpg", "score": 95},
        {"file": "p2.jpg", "score": 90, "opinion": "无"},
    ])
    assert empty_stats["意见条数"] == 0
    assert "未填写主观意见" in empty_stats["意见摘要"]

    grouped_stats = satisfaction.summarize([
        {"file": "p1.jpg", "score": 95, "opinion": "希望增加频次"},
        {"file": "p2.jpg", "score": 92, "opinion": "希望增加频次"},
        {"file": "p3.jpg", "score": 88, "opinion": "场地偏小"},
    ])
    assert grouped_stats["意见条数"] == 3
    assert "2 份提及" in grouped_stats["意见摘要"]
    assert "场地偏小" in grouped_stats["意见摘要"]

