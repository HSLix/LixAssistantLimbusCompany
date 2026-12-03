"""按客户端生成 MCP 配置的纯函数测试：Codex TOML 逐字节回归、各家 JSON 结构、GUI 下拉。

在项目根目录运行：
QT_QPA_PLATFORM=offscreen PYTHONPATH=src .venv/bin/python -m pytest -q tests/test_mcp_clients.py
"""

import json
import os
import sys

import pytest

from test_developer_gui import gui

from lalc.mcp_clients import (CLIENTS, HTTP_CLIENTS, STDIO_CLIENTS, TOKEN_ENV,
                              client_configuration, default_stdio_command)

URL = "https://windows.example.ts.net/mcp"


def legacy_codex_configuration(url):
    """基线：master 0d33457 的 `RemoteMcpPage.copy_configuration` 原样逻辑，逐字节比较用。"""
    return ('[mcp_servers.lalc]\nurl = ' + json.dumps(url) +
            '\nbearer_token_env_var = "LALC_MCP_TOKEN"\n')


@pytest.mark.parametrize("url", [URL, "https://a-b.ts.net/mcp", "https://例子.ts.net/mcp",
                                 "https://x.ts.net/mcp?retry=1"])
def test_codex_toml_stays_byte_identical_to_previous_gui_output(url):
    assert client_configuration("codex", url=url) == legacy_codex_configuration(url)


def test_codex_toml_keeps_literal_shape_and_custom_token_env():
    assert client_configuration("codex", url=URL) == (
        '[mcp_servers.lalc]\nurl = "https://windows.example.ts.net/mcp"\n'
        'bearer_token_env_var = "LALC_MCP_TOKEN"\n')
    assert 'bearer_token_env_var = "OTHER_TOKEN"' in client_configuration(
        "codex", url=URL, token_env="OTHER_TOKEN")


@pytest.mark.parametrize("client", [key for key, _ in CLIENTS])
def test_every_client_produces_parseable_configuration(client):
    text = client_configuration(client, url=URL, command=["/opt/lalc/python", "-m", "lalc.mcp_stdio"])
    if client == "codex":
        assert text.startswith("[mcp_servers.lalc]\nurl = ")
        return
    assert text.endswith("\n") and json.loads(text)["mcpServers"]["lalc"]


@pytest.mark.parametrize("client", sorted(STDIO_CLIENTS))
def test_stdio_clients_spawn_current_interpreter_with_absolute_path(client):
    entry = json.loads(client_configuration(client, url=URL))["mcpServers"]["lalc"]
    assert entry["command"] == sys.executable and os.path.isabs(entry["command"])
    assert entry["args"] == ["-m", "lalc.mcp_stdio"]
    assert "url" not in entry and "headers" not in entry
    # Claude Desktop 的本地条目没有 type 字段，其余客户端显式写 stdio。
    assert ("type" not in entry) if client == "claude-desktop" else (entry["type"] == "stdio")


@pytest.mark.parametrize("client", sorted(HTTP_CLIENTS - {"codex"}))
def test_http_clients_carry_connect_url_and_bearer_header(client):
    entry = json.loads(client_configuration(client, url=URL))["mcpServers"]["lalc"]
    assert entry["type"] == "http" and entry["url"] == URL
    assert entry["headers"] == {"Authorization": "Bearer ${" + TOKEN_ENV + "}"}
    assert "command" not in entry and "lalc.mcp_stdio" not in json.dumps(entry)
    assert json.loads(client_configuration(client, url=URL, token_env="OTHER"))["mcpServers"][
        "lalc"]["headers"] == {"Authorization": "Bearer ${OTHER}"}


def test_default_stdio_command_is_absolute_so_windows_path_cannot_hijack_it():
    command = default_stdio_command()
    assert command == [sys.executable, "-m", "lalc.mcp_stdio"]
    assert os.path.isabs(command[0]) and command[1:] == ["-m", "lalc.mcp_stdio"]


@pytest.mark.parametrize("client", ["unknown", "codex-rest", "", "Mac Codex"])
def test_unknown_client_is_rejected_instead_of_returning_a_broken_configuration(client):
    with pytest.raises(ValueError, match="未知 MCP 客户端"):
        client_configuration(client, url=URL)


@pytest.mark.parametrize("client", sorted(HTTP_CLIENTS))
def test_http_clients_require_saved_url(client):
    with pytest.raises(ValueError, match="URL"):
        client_configuration(client)


@pytest.mark.parametrize("client", sorted(STDIO_CLIENTS))
def test_stdio_clients_need_no_url(client):
    assert json.loads(client_configuration(client))["mcpServers"]["lalc"]["command"] == sys.executable


def test_client_table_is_a_partition_with_stable_display_order():
    keys = [key for key, _ in CLIENTS]
    assert keys == ["codex", "claude-code", "claude-desktop", "cursor", "vscode",
                    "continue", "generic-stdio", "generic-http"]
    assert len(set(keys)) == len(keys) and 6 <= len(keys) <= 8
    assert set(keys) == STDIO_CLIENTS | HTTP_CLIENTS and not STDIO_CLIENTS & HTTP_CLIENTS
    assert all(label.strip() for _, label in CLIENTS)


def test_gui_dropdown_generates_configuration_per_selection(gui):
    from PySide6.QtWidgets import QApplication

    app, window = gui
    page = window.remote_mcp_page
    page.remote.configure(page.port.value(), URL)
    page.refresh_state(window.service.status)
    assert [page.client.itemData(index) for index in range(page.client.count())] == [key for key, _ in CLIENTS]

    page.client.setCurrentIndex(page.client.findData("codex"))
    page.copy_configuration()
    assert QApplication.clipboard().text() == legacy_codex_configuration(URL)

    page.client.setCurrentIndex(page.client.findData("generic-stdio"))
    page.copy_configuration()
    assert json.loads(QApplication.clipboard().text())["mcpServers"]["lalc"]["command"] == sys.executable

    # HTTP 客户端没有已保存地址时报错，不把半成品写进剪贴板。
    page.remote.config = {**page.remote.config, "url": ""}
    page.client.setCurrentIndex(page.client.findData("generic-http"))
    with pytest.raises(ValueError, match="HTTP"):
        page.copy_configuration()
    page.client.setCurrentIndex(page.client.findData("claude-desktop"))
    page.copy_configuration()
    assert json.loads(QApplication.clipboard().text())["mcpServers"]["lalc"]["args"] == ["-m", "lalc.mcp_stdio"]
