"""覆盖 Agent History 的用量缺项、工具成功和 Skill 显式读取。运行：uv run --frozen pytest -q tests/test_agent_metrics.py"""

from lalc.agent_metrics import summarize_agent_events


def test_agent_metrics_counts_only_observed_usage_and_successful_reads():
    def row(event, *, time="2026-12-07T00:00:00+00:00", round=1):
        return {"time": time, "round": round, "event": event}

    rows = [
        row({"type": "round_started"}),
        row({"type": "lalc_request"}),
        row({"type": "message_end", "message": {"role": "assistant", "usage": {"totalTokens": 120}}}),
        row({"type": "lalc_request"}),
        row({"type": "message_end", "message": {"role": "assistant", "usage": {"totalTokens": 0}}}),
        row({"type": "tool_execution_start", "toolCallId": "a", "toolName": "read",
             "args": {"path": r"C:\work\lalc-skills-123\workflow-repair\SKILL.md"}}),
        row({"type": "tool_execution_end", "toolCallId": "a", "isError": False}),
        row({"type": "tool_execution_start", "toolCallId": "b", "toolName": "read",
             "args": {"path": r"C:\work\lalc-skills-123\limbuscompany-knowledge\SKILL.md"}}),
        row({"type": "tool_execution_end", "toolCallId": "b", "isError": True}),
        row({"type": "tool_execution_start", "toolCallId": "c", "toolName": "knowledge_search_hybrid", "args": {}}),
        row({"type": "tool_execution_end", "toolCallId": "c", "isError": False}),
        row({"type": "round_finished"}, time="2026-12-07T00:00:07+00:00"),
    ]
    result = summarize_agent_events(rows, skill_names=("workflow-repair", "limbuscompany-knowledge"))
    assert result["requests"] == 2
    assert result["reported_tokens"] == 120
    assert result["requests_with_token_usage"] == 1
    assert result["agent_seconds"] == 7
    assert result["tool_calls"] == {"read": 2, "knowledge_search_hybrid": 1}
    assert result["skill_reads"] == {"workflow-repair": 1}
    assert result["knowledge_queries"] == 1
