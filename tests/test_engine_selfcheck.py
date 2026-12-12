"""engine/llm.py 的文风自检与自动重写。

不调真实 LLM：_chat 一律 monkeypatch 成假函数。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from docx import Document

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from engine import fill, llm  # noqa: E402

# 党建风样例：命中 required_any 的「为深入贯彻落实」，
# 且含 required_all 的四个短语
_DJ_BASE = (
    "为深入贯彻落实街道党工委关于社区治理的工作部署，惠民社区联同益嘉仁社工机构开展共治行动。"
    "活动前期，社工走访居民32户，梳理出通道堵塞、车辆乱停两类诉求。"
    "活动当天，20名居民与5名志愿者分为两组，清理占道车辆18辆，划定临时停放区2处。"
    "活动在社区内营造出人人参与、共建共享的浓厚氛围，进一步夯实了院落治理的群众基础。"
    "通过此次活动开展，通道从拥堵变为通畅，居民从观望变为主动参与，"
    "社区治理的抓手更加清晰，切实增强了居民的获得感、幸福感、安全感。"
    "下一步，社区将持续以院落议事为抓手，把整治成果固化为常态机制。"
)
_DJ_FILLER = "社工在现场逐户说明整治方案，记录居民意见并当场回应。"

# 务实风样例：不含任何违禁词
_WU_BASE = (
    "民乐北巷的通道长期被乱停车辆占去一半，居民推婴儿车要侧身过，这是本次共治行动要解决的问题。"
    "11月10日上午9点，社工与20名居民、5名志愿者在巷口集合，先按楼栋分组，再逐段清理。"
    "第一组从巷口往里推，登记车主电话，现场挪走12辆；第二组用白漆划出2处临时停放区，"
    "每处6个车位，划完当场有居民把车停进去。"
    "活动结束时通道宽度从1.2米恢复到2.6米，居民反映推车不再侧身。"
    "后续由院落自管小组每周巡查一次，发现乱停先贴提示再联系车主。"
)
_WU_FILLER = "社工把每辆车的车牌与车主电话记在本子上，方便第二天回访。"


def _pad(text: str, filler: str, total: int) -> str:
    """补到至少 total 字（按 llm 的字数口径），用于测字数上下限。"""
    while llm._word_count(text) < total:
        text += filler
    return text


def _brief(text: str) -> dict:
    """把一段文字放进「导语」，其余字段给短句，总字数基本等于 text 的字数。"""
    return {"简报导语": text, "诉求描述": "补充说明。",
            "达到目标": "补充说明。"}


def _style_config() -> dict:
    return llm.load_style_config()


# --------------------------------------------------------------------------
# self_check：规则判断
# --------------------------------------------------------------------------

def test_self_check_passes_with_all_markers():
    text = _pad(_DJ_BASE, _DJ_FILLER, 600)
    check = llm.self_check("brief", _brief(text), "党建", _style_config())

    assert check["ok"] is True, check["issues"]
    assert check["score"] == 100
    assert check["miss"]["required_all"] == []
    assert check["miss"]["required_any"] is False
    assert check["miss"]["forbidden"] == []
    assert "获得感、幸福感、安全感" in check["hits"]["required_all"]
    assert "为深入贯彻落实" in check["hits"]["required_any"]
    assert 550 <= check["words"] <= 900


def test_self_check_reports_missing_required_all():
    text = _pad(_DJ_BASE.replace("获得感、幸福感、安全感", "安全感"), _DJ_FILLER, 600)
    check = llm.self_check("brief", _brief(text), "党建", _style_config())

    assert check["ok"] is False
    assert "获得感、幸福感、安全感" in check["miss"]["required_all"]
    assert check["score"] < 100
    assert any("获得感、幸福感、安全感" in issue for issue in check["issues"])


def test_self_check_flags_forbidden_word():
    text = _pad(_WU_BASE + "这场整治成了社区与居民的双向奔赴。", _WU_FILLER, 600)
    check = llm.self_check("brief", _brief(text), "务实", _style_config())

    assert check["ok"] is False
    assert "双向奔赴" in check["miss"]["forbidden"]
    assert any("双向奔赴" in issue for issue in check["issues"])


def test_self_check_rejects_over_max_words():
    text = _pad(_DJ_BASE, _DJ_FILLER, 950)
    check = llm.self_check("brief", _brief(text), "党建", _style_config())

    assert check["words"] > 900
    assert check["ok"] is False
    assert any("超过上限" in issue for issue in check["issues"])


def test_self_check_ignores_underscore_keys():
    """_check 这类内部键不计入字数与命中统计。"""
    text = _pad(_WU_BASE, _WU_FILLER, 600)
    plain = llm.self_check("brief", _brief(text), "务实", _style_config())
    dirty = llm.self_check("brief", {**_brief(text), "_check": "浓厚氛围" * 50},
                           "务实", _style_config())

    assert dirty["words"] == plain["words"]
    assert dirty["miss"]["forbidden"] == []


def test_self_check_uses_style_scope_for_summary():
    """总结报告只有两段受文风影响：只查这两段，也不按整篇判字数。"""
    result = {field: "按事实陈述的一段内容。" * 3
              for field in llm.TASKS["summary"]["fields"]}
    result["工作员反思"] = _pad(_WU_BASE, _WU_FILLER, 600)

    check = llm.self_check("summary", result, "务实", _style_config())
    assert check["ok"] is True, check["issues"]
    assert check["words"] == llm._word_count(
        result["工作员反思"] + "\n" + result["宣传成效"])


# --------------------------------------------------------------------------
# write：生成 → 自检 → 重写
# --------------------------------------------------------------------------

def _facts() -> dict:
    return {"活动名称": "共治行动（第一期）", "活动地点": "民乐北巷",
            "项目名称": "亲邻惠里项目"}


def test_write_skips_rewrite_when_max_rewrite_zero(monkeypatch):
    calls = {"n": 0}
    short = "社工组织居民清理通道。"          # 远低于 550 字下限

    def fake_chat(prompt, max_tokens=None):
        calls["n"] += 1
        return json.dumps(_brief(short), ensure_ascii=False)

    monkeypatch.setattr(llm, "_chat", fake_chat)
    result = llm.write("brief", _facts(), style="务实", max_rewrite=0)

    assert calls["n"] == 1                  # 不重写就不多调一次 LLM
    assert result["_rewrites"] == 0
    assert result["_check"]["ok"] is False
    assert result["简报导语"] == short


def test_write_rewrites_once_when_check_fails(monkeypatch):
    calls = {"n": 0}
    prompts: list[str] = []
    short = "社工组织居民清理通道。"
    good = _pad(_WU_BASE, _WU_FILLER, 600)

    def fake_chat(prompt, max_tokens=None):
        calls["n"] += 1
        prompts.append(prompt)
        text = short if calls["n"] == 1 else good
        return json.dumps(_brief(text), ensure_ascii=False)

    monkeypatch.setattr(llm, "_chat", fake_chat)
    result = llm.write("brief", _facts(), style="务实", max_rewrite=1)

    assert calls["n"] == 2
    assert result["_rewrites"] == 1
    assert result["_check"]["ok"] is True
    # 重写 prompt 带上了自检意见
    assert "【上一次生成不合格，请修正后重新生成】" in prompts[1]
    assert "低于下限 240 字" in prompts[1]
    assert "请严格按文风要求重写，其余内容保持不变。" in prompts[1]


def test_write_keeps_original_when_rewrite_fails(monkeypatch):
    calls = {"n": 0}
    short = "社工组织居民清理通道。"

    def fake_chat(prompt, max_tokens=None):
        calls["n"] += 1
        if calls["n"] == 1:
            return json.dumps(_brief(short), ensure_ascii=False)
        raise llm.LLMError("上游 500")

    monkeypatch.setattr(llm, "_chat", fake_chat)
    result = llm.write("brief", _facts(), style="务实", max_rewrite=1)

    # 首次 1 次 + 重写的 3 次网络重试，全部失败后保留原稿
    assert calls["n"] == 4
    assert result["简报导语"] == short
    assert result["_check"]["ok"] is False


# --------------------------------------------------------------------------
# fill：忽略 _ 开头的键
# --------------------------------------------------------------------------

def test_render_docx_ignores_underscore_keys(tmp_path):
    src = tmp_path / "tpl.docx"
    doc = Document()
    doc.add_paragraph("{{项目名称}}|{{_check}}")
    doc.save(str(src))

    dst = tmp_path / "out.docx"
    stats = fill.render_docx(src, dst, {"项目名称": "测试项目",
                                        "_check": {"ok": True}})

    text = "\n".join(para.text for para in Document(str(dst)).paragraphs)
    assert "测试项目" in text
    # 内部键（下划线开头）不参与替换：值不写进文档，占位符一并清掉
    assert "_check" not in text
    assert "{{" not in text
    assert stats["missing"] == ["_check"]


# --------------------------------------------------------------------------
# 任务级字数硬约束（notice 的 max_chars / min_chars，2026-11-24）
# --------------------------------------------------------------------------

_NOTICE_OK = ("居民可带上家里快过期的食品包装袋，到现场跟社工和志愿者一起查标签、"
              "学怎么看保质期，还能把自家的旧挂历、旧围巾换成同款新物件。")   # ~60 字


def test_char_count_counts_punctuation_and_skips_whitespace():
    assert llm._char_count("你好，世界。") == 6           # 标点也算
    assert llm._char_count(" 你好 \n 世界 ") == 4          # 空白不算


def test_notice_self_check_passes_in_range():
    check = llm.self_check("notice", {"活动简介": _NOTICE_OK}, "务实")

    assert 40 <= check["chars"] <= 120
    assert check["ok"] is True, check["issues"]
    assert check["score"] == 100


def test_notice_self_check_rejects_over_120_chars():
    """超过 120 字（含标点）算不合格 —— 这是用户要的「废话少」硬闸门。"""
    long_text = _NOTICE_OK * 3
    check = llm.self_check("notice", {"活动简介": long_text}, "务实")

    assert check["chars"] > 120
    assert check["ok"] is False
    assert any("超过上限 120 字" in issue for issue in check["issues"])


def test_notice_self_check_rejects_too_short():
    check = llm.self_check("notice", {"活动简介": "居民可来换东西。"}, "务实")
    assert check["ok"] is False
    assert any("低于下限 40 字" in issue for issue in check["issues"])


def test_brief_self_check_caps_length():
    """简报要「只讲清事情」：超过 700 字（含标点）算不合格，触发重写。"""
    long_brief = {field: "社工与居民一起把通道疏通，把公约贴到墙上。" * 12
                  for field in ("简报导语", "诉求描述", "达到目标")}
    check = llm.self_check("brief", long_brief, "务实")

    assert check["chars"] > 700
    assert check["ok"] is False
    assert any("超过上限 700 字" in issue for issue in check["issues"])


def test_brief_self_check_passes_concise_draft():
    """260~460 字的精简稿应当直接过自检，不被要求扩写。"""
    text = ("民乐北巷电瓶车乱停乱放长期挤占通道，沿线居民多次反映推车绕行、"
            "老人轮椅过不去。本次活动旨在以「公约落地、共同行动」为主题，"
            "通过居民与志愿者亲手挪车、划定临时停放区，把纸面公约变成看得见的街面改变，"
            "消除通道安全隐患，同时回应居民对出行通畅的诉求。")
    body = ("活动伊始，全体人员在巷口集合签到，宣读公约与本次行动范围，"
            "明确「只挪不损、拍照留痕」的要求；随后分组，一组逐户上门提醒车主挪车，"
            "一组在通道两侧张贴禁停提示，一组把长期占道的废旧车辆登记后统一转运；"
            "最后合力把通道清空，并在路面上标出临时停放区与消防通道边界。")
    result = ("通过此次活动开展，原本被挤占的通道恢复通行，居民推车、老人轮椅可正常通过，"
              "公约条款从文本落到街面；居民在共同劳动中看到自身行动对公共环境的实际影响。")
    check = llm.self_check("brief", {"简报导语": text, "诉求描述": body,
                                     "达到目标": result}, "务实")

    assert 240 <= check["chars"] <= 700
    assert check["ok"] is True, check["issues"]


def test_task_check_merges_style_and_task_rules():
    """文风 check 打底，任务级 chars 覆盖 word 口径（避免 900 字宽区间盖掉 120 字）。"""
    check = llm.task_check("notice", "务实")
    assert check["max_chars"] == 120 and check["min_chars"] == 40
    assert "min_words" not in check and "max_words" not in check
    assert "浓厚氛围" in check["forbidden"], "文风的违禁词仍然生效"

    # 简报也有任务级硬约束（用户要求「精简」）：chars 口径盖掉文风的 word 区间
    brief_check = llm.task_check("brief", "务实")
    assert brief_check["max_chars"] == 700 and brief_check["min_chars"] == 240
    assert "min_words" not in brief_check and "max_words" not in brief_check

    # 没有任务级硬约束的任务，保持文风原样（计划书写作长度不受简报区间影响）
    plan_check = llm.task_check("plan", "务实")
    style_check = llm.load_style_config()["styles"]["务实"]["check"]
    assert plan_check["min_words"] == style_check["min_words"]
    assert "max_chars" not in plan_check
