"""
Stream servers that use server_name (nginx 1.25.5+) or set must parse cleanly.

The agent bundled nginxinc's crossplane 0.5.8, whose directive table rejected
both as '"server_name" directive is not allowed here': the config was reported
as failed and the lines were dropped from the uploaded tree. The table lives in
our fork, published as ngxparse (still imported as crossplane).
"""

import re
from pathlib import Path
from unittest import mock

import pytest

from amplify.agent.common.context import context
from amplify.agent.objects.nginx.config.parser import NginxConfigParser

REQUIREMENTS = Path(__file__).resolve().parents[1] / "packages/nginx-amplify-agent"

STREAM_CONF = """
events {}
stream {
    server_names_hash_bucket_size 128;
    server {
        listen 993 ssl;
        server_name imap.example.com;
        set $backend imap;
        proxy_pass backend_imap;
    }
    server {
        listen 995 ssl;
        server_name pop.example.com;
        proxy_pass backend_pop;
    }
}
"""


@pytest.fixture(autouse=True)
def _log(monkeypatch):
    monkeypatch.setattr(context, "default_log", mock.MagicMock())


def test_stream_server_name_parses_without_errors(tmp_path):
    conf = tmp_path / "nginx.conf"
    conf.write_text(STREAM_CONF)

    parser = NginxConfigParser(filename=str(conf))
    parser.parse()

    assert parser.errors == []
    assert parser.tree["status"] == "ok"
    stream = [stmt for stmt in parser.tree["config"][0]["parsed"] if stmt["directive"] == "stream"][0]
    servers = [stmt for stmt in stream["block"] if stmt["directive"] == "server"]
    assert [[d["directive"] for d in server["block"]] for server in servers] == [
        ["listen", "server_name", "set", "proxy_pass"],
        ["listen", "server_name", "proxy_pass"],
    ]


def test_requirements_name_our_parser_fork():
    files = sorted(REQUIREMENTS.glob("requirements*.txt"))
    assert files
    for path in files:
        names = [re.split(r"[=<>!~ ]", line, 1)[0] for line in path.read_text().splitlines() if line.strip()]
        assert "ngxparse" in names, f"{path.name} does not install ngxparse"
        assert "crossplane" not in names, f"{path.name} installs nginxinc's crossplane"
