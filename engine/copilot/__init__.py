"""垂直业务 Copilot 核心包（零新增第三方依赖）。"""
from .agent import call_chat_completions, run_copilot_turn
from .resolver import resolve_activity, resolve_task
from .store import (
    CopilotStoreError,
    append_message,
    create_pending_action,
    create_session,
    delete_session,
    get_pending_action,
    get_session,
    list_messages,
    list_sessions,
    resolve_pending_action,
    update_session_context,
)
from .tools import TOOL_SCHEMAS, CopilotToolbox, execute_confirmed_action
from .user_skills import (
    get_user_skill,
    list_user_skill_events,
    reset_user_skill,
    set_user_skill_evolution,
)

__all__ = [
    "TOOL_SCHEMAS",
    "CopilotStoreError",
    "CopilotToolbox",
    "append_message",
    "call_chat_completions",
    "create_pending_action",
    "create_session",
    "delete_session",
    "execute_confirmed_action",
    "get_pending_action",
    "get_session",
    "get_user_skill",
    "list_messages",
    "list_sessions",
    "list_user_skill_events",
    "reset_user_skill",
    "resolve_activity",
    "resolve_pending_action",
    "resolve_task",
    "run_copilot_turn",
    "set_user_skill_evolution",
    "update_session_context",
]
