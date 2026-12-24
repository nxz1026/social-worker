"""零依赖纯 Python Copilot Agent Loop（兼容 OpenAI /chat/completions tool calling）。

直接复用 `engine.llm_client._llm_settings()`（天然支持用户级 `llm_override_ctx` 与多租户配置）
和 `engine.llm_metrics.record_llm_metric()`。
"""
from __future__ import annotations

import json
import logging
import socket
import time
import urllib.error
import urllib.request
from typing import Any, Callable

from engine import llm_client as _llm_client
from .tools import TOOL_SCHEMAS, CopilotToolbox, tool_status_label

log = logging.getLogger("social-work.copilot")

_MAX_ROUNDS = 6


def _friendly_llm_error(exc: Exception) -> str:
    msg = str(exc or "")
    if isinstance(exc, (socket.timeout, TimeoutError)) or "timed out" in msg.lower():
        return "AI 思考超时了，请稍后再试一次。"
    if "未配置" in msg or "base_url" in msg or "model_id" in msg:
        return "系统尚未配置可用的大模型接口，请联系管理员检查「个人中心 / 模型配置」。"
    return f"AI 助手暂时开小差了（{msg[:120] or type(exc).__name__}），请稍后再试。"


def call_chat_completions(
    messages: list[dict[str, Any]],
    *,
    tools: list[dict[str, Any]] | None = None,
    cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """调用 OpenAI 兼容 /chat/completions，返回归一化 `{content, tool_calls, usage}`。"""
    settings = cfg or _llm_client._llm_settings()
    base_url = str(settings.get("base_url") or "").strip()
    api_key = str(settings.get("api_key") or "").strip()
    model_id = str(settings.get("model_id") or "").strip()
    if not base_url or not model_id:
        raise _llm_client.LLMError("LLM 未配置 base_url 或 model_id")

    body: dict[str, Any] = {
        "model": model_id,
        "messages": messages,
        "temperature": 0.2,
        "max_tokens": min(int(settings.get("max_tokens") or 4096), 4096),
    }
    if tools:
        body["tools"] = tools
        body["tool_choice"] = "auto"

    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    req = urllib.request.Request(
        base_url.rstrip("/") + "/chat/completions",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    timeout = min(int(settings.get("timeout_seconds") or 120), 180)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")[:300]
        raise _llm_client.LLMError(f"HTTP {exc.code}: {raw}") from exc
    except Exception as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, socket.timeout):
            raise TimeoutError(str(exc)) from exc
        raise _llm_client.LLMError(str(exc)) from exc

    choice = (data.get("choices") or [{}])[0]
    msg = choice.get("message") or {}
    content = str(msg.get("content") or "")
    raw_tcs = msg.get("tool_calls") or []
    tool_calls: list[dict[str, Any]] = []
    for idx, tc in enumerate(raw_tcs):
        if not isinstance(tc, dict):
            continue
        fn = tc.get("function") or {}
        tool_calls.append({
            "id": str(tc.get("id") or f"call_{idx}"),
            "type": "function",
            "function": {
                "name": str(fn.get("name") or ""),
                "arguments": fn.get("arguments") if isinstance(fn.get("arguments"), str)
                else json.dumps(fn.get("arguments") or {}, ensure_ascii=False),
            },
        })
    return {
        "content": content,
        "tool_calls": tool_calls,
        "usage": data.get("usage") or {},
    }


def _build_system_prompt(user: dict[str, Any], session: dict[str, Any]) -> str:
    name = str(user.get("real_name") or user.get("username") or "社工老师")
    role = str(user.get("role") or "viewer")
    active_proj = str(session.get("active_project") or "").strip()
    active_act = str(session.get("active_activity") or "").strip()
    ctx_line = (
        f"当前对话已绑定的活跃活动：{active_proj} / {active_act}（用户说“把预算改成800”“再出一版”“记一条速记”等省略活动名的话时，默认指向该活动）。"
        if active_proj and active_act
        else "当前对话尚未绑定活跃活动。"
    )
    return "\n".join([
        "你是「社工工作台」的专属 AI 业务副驾，服务的是一线社工与机构督导（绝大多数不懂 IT 技术）。",
        f"当前登录用户：{name}（角色：{role}）。",
        ctx_line,
        "",
        "工作原则：",
        "1. **用人话说话**：简洁、直接、温暖，绝不说 JSON、接口、参数、目录路径、错误码等技术术语。",
        "2. **直接帮干活，少问废话**：",
        "   - 用户说「帮我生成 XX 活动计划书/简报/总结/监督记录/通知」时，先调用 `resolve_activity` 模糊定位；",
        "   - 如果唯一匹配且目录已存在，直接调用 `generate_material`，把用户话里的预算、对象、主题、环节、语气等补充要求放进 `extra_instructions`；",
        "   - 如果匹配到多个相近活动（status=ambiguous），不要猜，直接简短请用户点选下方按钮；",
        "   - 生成前已有旧文件会自动备份（可一键恢复），无需再问“确定覆盖吗”。",
        "3. **严禁编造事实**：数字、金额、人数、编号、政策文号只引用工具返回的数据，绝不虚构。",
        "4. **高风险必确认**：涉及提交督导审阅（submit_review）、新建活动目录（create_activity）、删除文件（delete_file）时，必须调用 `propose_confirm_action` 生成确认卡片，等用户点击确认。",
        "5. 生成成品卡后，只需用 2–3 句人话总结核心亮点与待补提醒（如缺项/提示），不要重复粘贴整篇文档。",
    ])


def _history_to_messages(history: list[dict[str, Any]]) -> list[dict[str, Any]]:
    msgs: list[dict[str, Any]] = []
    for item in history[-16:]:
        role = str(item.get("role") or "")
        if role not in ("user", "assistant"):
            continue
        content = str(item.get("content") or "").strip()
        if not content:
            continue
        msgs.append({"role": role, "content": content})
    return msgs


def run_copilot_turn(
    message: str,
    *,
    user: dict[str, Any],
    conn,
    session: dict[str, Any],
    history: list[dict[str, Any]] | None = None,
    client_ip: str = "",
    on_event: Callable[[str, dict[str, Any]], None] | None = None,
    chat_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """执行一轮 Copilot 对话并返回 `{reply, cards, tool_calls, active_project, active_activity, context_dirty}`。"""
    def _emit(event: str, payload: dict[str, Any]) -> None:
        if on_event is not None:
            try:
                on_event(event, payload)
            except Exception:
                pass

    t0 = time.monotonic()
    call_fn = chat_fn or call_chat_completions
    toolbox = CopilotToolbox(
        user=user,
        conn=conn,
        session=session,
        client_ip=client_ip,
        emit_card=lambda c: _emit("card", c),
    )

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": _build_system_prompt(user, session)},
        *_history_to_messages(list(history or [])),
        {"role": "user", "content": str(message or "").strip()},
    ]

    executed_tools: list[dict[str, Any]] = []
    reply = ""
    status_for_metric = "ok"
    err_for_metric = ""

    try:
        for _round in range(_MAX_ROUNDS):
            _emit("status", {"text": "正在思考…"})
            resp = call_fn(messages, tools=TOOL_SCHEMAS)
            tcs = list(resp.get("tool_calls") or [])
            content = str(resp.get("content") or "")

            if not tcs:
                reply = content.strip() or "已处理完成。"
                break

            assistant_msg: dict[str, Any] = {
                "role": "assistant",
                "content": content,
                "tool_calls": tcs,
            }
            messages.append(assistant_msg)

            for tc in tcs:
                fn = tc.get("function") or {}
                t_name = str(fn.get("name") or "")
                t_args_raw = fn.get("arguments") or "{}"
                try:
                    t_args = json.loads(t_args_raw) if isinstance(t_args_raw, str) else dict(t_args_raw)
                except Exception:
                    t_args = {}
                label = tool_status_label(t_name, t_args)
                _emit("tool_start", {"name": t_name, "label": label})
                result = toolbox.execute(t_name, t_args)
                _emit("tool_done", {
                    "name": t_name,
                    "ok": bool(result.get("ok", False)),
                    "label": label,
                })
                executed_tools.append({
                    "name": t_name,
                    "ok": bool(result.get("ok", False)),
                })
                messages.append({
                    "role": "tool",
                    "tool_call_id": str(tc.get("id") or ""),
                    "content": json.dumps(result, ensure_ascii=False),
                })
        else:
            reply = "已完成主要步骤，但问题有点复杂，你可以换种更简短的说法继续。"
    except Exception as exc:
        status_for_metric = "failed"
        err_for_metric = str(exc)
        log.warning("Copilot 对话执行异常: %s", exc)
        reply = _friendly_llm_error(exc)
        _emit("error", {"message": reply})

    if reply:
        _emit("delta", {"text": reply})

    try:
        from engine import llm_metrics as _llm_metrics

        _llm_metrics.record_llm_metric(
            task="copilot",
            project=toolbox.active_project,
            activity=toolbox.active_activity,
            duration_ms=int((time.monotonic() - t0) * 1000),
            status=status_for_metric,
            error=err_for_metric,
        )
    except Exception:
        pass

    result_out = {
        "reply": reply,
        "cards": toolbox.cards,
        "tool_calls": executed_tools,
        "active_project": toolbox.active_project,
        "active_activity": toolbox.active_activity,
        "context_dirty": toolbox.context_dirty,
    }
    _emit("done", {
        "session_id": session["id"],
        "reply": reply,
        "cards": toolbox.cards,
        "active_project": toolbox.active_project,
        "active_activity": toolbox.active_activity,
    })
    return result_out
