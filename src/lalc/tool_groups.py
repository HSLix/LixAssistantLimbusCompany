"""MCP 和内置 Agent 共享分组，授权仍按具体业务方法判断。"""

GROUPS = {
    "assets": {"tree": "asset_tree", "list": "asset_directory", "view": "asset_images",
               "preview": "preview_crop", "crop": "crop_asset", "archive": "remove_asset",
               "restore": "restore_asset", "merge": "merge_gift_assets"},
    "components": {"create": "add_component", "rule": "add_recovery_rule", "delete": "delete_component"},
    "candidate": {"status": "candidate_status", "replace": "replace_candidate", "restore": "restore_candidate"},
    "runs": {"list": "list_runs", "read": "read_run_log", "search": "search_run_logs"},
    "manifests": {"list": "list_manifests", "read": "read_manifest", "source": "read_manifest_source",
                  "search": "search_manifest_source"},
    "history": {"versions": "list_game_versions", "read": "read_agent_session", "search": "search_agent_sessions"},
    "pages": {k: "page_" + k for k in ("list", "read", "create", "update", "resource", "render", "preview", "set_enabled")},
    "tests": {"list": "test_list", "read": "test_read", "save": "test_save", "history": "test_history"},
}


def model_tools(allowed):
    """仅向模型提供当前入口获准的动作，保留独立工具及声明顺序。"""
    groups = {name: {a: method for a, method in actions.items() if method in allowed}
              for name, actions in GROUPS.items()}
    groups = {name: actions for name, actions in groups.items() if actions}
    public = {method: name for name, actions in groups.items() for method in actions.values()}
    return list(dict.fromkeys(public.get(method, method) for method in allowed)), groups
