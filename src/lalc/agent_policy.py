"""开发模式与入口的固定授权；历史消息不参与权限计算。"""

from dataclasses import dataclass


@dataclass(frozen=True)
class RunAgentPolicy:
    """评测发起方持有的当次 Run 配置，不回写普通用户设置。"""

    enabled: bool
    settings: dict
    key: str
    options: dict
    isolated: bool = False
    excluded_skills: frozenset[str] = frozenset()


BASE_TOOLS = ("read", "edit", "asset_tree", "asset_directory", "asset_images",
              "action_contracts", "game_screenshot", "crop_asset", "add_component", "add_recovery_rule",
              "validate_and_publish", "trial_run", "list_runs", "read_run_log", "search_run_logs", "preview_crop", "remove_asset", "restore_asset",
              "list_manifests", "read_manifest", "read_manifest_source", "search_manifest_source", "restore_candidate",
              "list_game_versions", "search_agent_sessions", "read_agent_session")
KNOWLEDGE_TOOLS = ("knowledge_list", "knowledge_read", "knowledge_search_literal", "knowledge_search_hybrid", "knowledge_git")
GUI_TOOLS = KNOWLEDGE_TOOLS + ("request_feedback", "delete_component", "merge_gift_assets")
PAGE_TOOLS = ("page_list", "page_create", "page_resource", "page_render", "page_preview", "page_set_enabled")
MANIFEST_REFERENCE_TOOLS = ("list_manifests", "read_manifest", "read_manifest_source", "search_manifest_source", "restore_candidate")
HISTORY_TOOLS = ("list_game_versions", "search_agent_sessions", "read_agent_session")
RUNTIME_TOOLS = tuple(name for name in BASE_TOOLS if name not in {"remove_asset", "restore_asset", "trial_run"}) + (
    "knowledge_list", "knowledge_read", "knowledge_search_literal", "knowledge_search_hybrid",
    "request_feedback", "read_run_state", "resume", "report_status")
MODE_TOOLS = {"Construct": frozenset(BASE_TOOLS + GUI_TOOLS + PAGE_TOOLS),
              "Repair": frozenset(BASE_TOOLS + GUI_TOOLS)}
ENTRY_TOOLS = {"gui": frozenset(BASE_TOOLS + GUI_TOOLS + PAGE_TOOLS), "cli": frozenset(BASE_TOOLS),
               "runtime": frozenset(RUNTIME_TOOLS)}


def allowed_tools(mode, entry, *, history_enabled=True, runtime_feedback_enabled=False, knowledge_enabled=True,
                  manifest_reference_enabled=True, isolated=False):
    """入口与模式取交集；CLI 不因保存了 Construct 对话而取得其权限。"""
    if mode not in MODE_TOOLS or entry not in ENTRY_TOOLS or entry in {"cli", "runtime"} and mode != "Repair":
        raise ValueError("CLI 仅能使用 Repair；无效的开发模式或入口。")
    ordered = RUNTIME_TOOLS if entry == "runtime" else BASE_TOOLS + GUI_TOOLS + PAGE_TOOLS
    allowed = ENTRY_TOOLS[entry] if entry == "runtime" else MODE_TOOLS[mode] & ENTRY_TOOLS[entry]
    if not manifest_reference_enabled:
        allowed = allowed - set(MANIFEST_REFERENCE_TOOLS)
        if isolated:
            allowed = allowed | {"restore_candidate"}
    if not history_enabled:
        allowed = allowed - set(HISTORY_TOOLS)
    if not knowledge_enabled:
        allowed = allowed - set(KNOWLEDGE_TOOLS)
    if entry == "runtime" and not runtime_feedback_enabled:
        allowed = allowed - {"request_feedback"}
    return tuple(name for name in ordered if name in allowed)
