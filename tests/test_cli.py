"""Проверки штатного запуска CLI."""

import sys
from unittest.mock import Mock

import pytest

from atomno_mcp_seo_audit import __version__, server


@pytest.mark.parametrize(
    ("flag", "expected"),
    [
        ("--help", "MCP server for technical SEO audits"),
        ("--version", f"atomno-mcp-seo-audit {__version__}"),
    ],
)
def test_cli_information_exits_without_starting_mcp(flag, expected, monkeypatch, capsys):
    run = Mock()
    monkeypatch.setattr(server.mcp, "run", run)
    monkeypatch.setattr(sys, "argv", ["atomno-mcp-seo-audit", flag])
    with pytest.raises(SystemExit) as result:
        server.main()
    assert result.value.code == 0
    assert expected in capsys.readouterr().out
    run.assert_not_called()


def test_cli_defaults_to_stdio(monkeypatch):
    run = Mock()
    monkeypatch.setattr(server.mcp, "run", run)
    monkeypatch.setattr(sys, "argv", ["atomno-mcp-seo-audit"])
    server.main()
    run.assert_called_once_with(transport="stdio")
