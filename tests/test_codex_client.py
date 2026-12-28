"""本机 Codex 请求使用已选模型。运行 uv run --frozen pytest -q tests/test_codex_client.py。"""
import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

from lalc import codex_client


def test_model_pagination_and_passing_selected_model(monkeypatch, tmp_path):
    requests = []

    class Local:
        """仅验证协议结构，不启动外部模型。"""
        async def request(self, method, params):
            requests.append((method, params))
            if method == "model/list":
                if params["cursor"]:
                    return {"data": [{"model": "a"}]}
                return {"data": [{"model": "hidden", "hidden": True}, {"model": "z"}], "nextCursor": "next"}
            return {"thread": {"id": "thread"}}

        async def receive(self):
            return next(events)

    @asynccontextmanager
    async def connect():
        yield Local()

    monkeypatch.setattr(codex_client, "connect", connect)
    assert asyncio.run(codex_client.model_list()) == [{"id": "z"}, {"id": "a"}]
    events = iter([{"method": "item/completed", "params": {"item": {"type": "agentMessage",
                   "text": '{"revise_success": true, "message": "ok"}'}}},
                   {"method": "turn/completed", "params": {"turn": {"status": "completed"}}}])
    chat = SimpleNamespace(tools=SimpleNamespace(allowed={"read"}, checkpoint=lambda: None),
                           host=SimpleNamespace(candidate=tmp_path), log=SimpleNamespace(), history=[], system_prompt="")
    result = asyncio.run(codex_client.run_codex(chat, {"message": "test"}, {"model": "a"}, tmp_path, None))
    assert result["answer"]["message"] == "ok"
    assert [p["model"] for _, p in requests[-2:]] == ["a", "a"]
