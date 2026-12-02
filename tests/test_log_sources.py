"""
Mapping nginx syslog log names to agent listeners (unix socket and ipv4).
"""

from unittest import mock

import pytest

from amplify.agent.common.context import Context, context
from amplify.agent.common.util import net
from amplify.agent.objects.nginx import object as nginx_object
from amplify.agent.objects.nginx.config import config as nginx_config


@pytest.fixture(autouse=True)
def _log(monkeypatch):
    monkeypatch.setattr(context, "default_log", mock.MagicMock())


@pytest.mark.parametrize(
    "name,want",
    [
        ("syslog:server=unix:/run/x.sock,tag=amplify,severity=info,nohostname", "unix:/run/x.sock"),
        ("syslog:server=unix:/run/x.sock", "unix:/run/x.sock"),
        ("syslog:server=127.0.0.1:12000,tag=amplify", "127.0.0.1:12000"),
        ("syslog:tag=amplify,severity=info,server=unix:/run/y.sock", "unix:/run/y.sock"),
        ("syslog:tag=amplify,server=127.0.0.1:12001,severity=info", "127.0.0.1:12001"),
        ("syslog:tag=amplify", None),
        ("syslog:server=unix:relative.sock", None),
        ("syslog:server=", None),
        ("syslog:server=127.0.0.1:notaport", None),
        ("/var/log/nginx/access.log", None),
    ],
)
def test_syslog_listener_key(name, want):
    assert net.syslog_listener_key(name) == want


def test_inet_key_matches_ipv4_address_format():
    _, _, formatted = net.ipv4_address(address="127.0.0.1:12000", full_format=True, silent=True)
    assert net.syslog_listener_key("syslog:server=127.0.0.1:12000,tag=amplify") == formatted


def test_check_logs_marks_syslog_readable(monkeypatch, tmp_path):
    monkeypatch.setattr(context, "listeners", {"unix:/run/x.sock", "127.0.0.1:12000"})
    real = tmp_path / "access.log"
    real.write_text("")
    cfg = nginx_config.NginxConfig("/etc/nginx/nginx.conf")  # constructor does no I/O
    cfg.access_logs = {
        "syslog:server=unix:/run/x.sock,tag=amplify": {"log_format": "main"},
        "syslog:server=127.0.0.1:12000,tag=amplify": {"log_format": "main"},
        "syslog:server=unix:/run/other.sock,tag=amplify": {"log_format": "main"},
        "syslog:tag=amplify": {"log_format": "main"},
        str(real): {"log_format": "main"},
        str(tmp_path / "missing.log"): {"log_format": "main"},
    }
    cfg.error_logs = {}

    cfg._check_logs()

    logs = cfg.access_logs
    assert logs["syslog:server=unix:/run/x.sock,tag=amplify"] == {"log_format": "main", "readable": True}
    assert logs["syslog:server=127.0.0.1:12000,tag=amplify"]["readable"] is True
    assert logs["syslog:server=unix:/run/other.sock,tag=amplify"] == {"log_format": "main", "readable": False}
    assert logs["syslog:tag=amplify"]["readable"] is False
    assert "permissions" not in logs["syslog:server=unix:/run/x.sock,tag=amplify"]
    assert logs[str(real)]["readable"] is True and "permissions" in logs[str(real)]
    assert logs[str(tmp_path / "missing.log")]["readable"] is False


def _context_with(address):
    ctx = Context.__new__(Context)
    ctx.app_config = {"listeners": {"keys": "syslog-default"}, "listener_syslog-default": {"address": address}}
    ctx._setup_app_listeners()
    return ctx.listeners


def test_setup_app_listeners():
    assert _context_with("unix:/run/amplify-agent/syslog.sock") == {"unix:/run/amplify-agent/syslog.sock"}
    assert _context_with("127.0.0.1:12000") == {"127.0.0.1:12000"}
    assert _context_with("") == set()
    assert _context_with("unix:relative.sock") == set()


def test_setup_pipeline_builds_tail_per_address_kind_and_warns_once(monkeypatch):
    monkeypatch.setattr(context, "listeners", {"unix:/run/x.sock", "127.0.0.1:12000"})
    monkeypatch.setattr(nginx_object, "_UNREAD_SYSLOG_WARNED", set())
    tails = []
    monkeypatch.setattr(nginx_object, "SyslogTail", lambda address: tails.append(address) or address)
    obj = nginx_object.NginxObject.__new__(nginx_object.NginxObject)
    setup = obj._NginxObject__setup_pipeline

    setup("syslog:server=unix:/run/x.sock,tag=amplify")
    setup("syslog:tag=amplify,server=127.0.0.1:12000")
    assert tails == ["unix:/run/x.sock", ("127.0.0.1", 12000)]

    foreign = "syslog:server=unix:/run/other.sock,tag=amplify"
    assert setup(foreign) is None
    assert setup(foreign) is None
    warnings = context.log.warning.call_args_list
    assert len(warnings) == 1
    assert warnings[0][0][0] == (
        'not reading "%s": it is not addressed to an agent syslog listener (see [listeners] in agent.conf)' % foreign
    )
