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


LISTENER = "syslog:server=unix:/run/amplify.sock,tag=amplify,severity=info,nohostname"
FOREIGN = "syslog:server=unix:/run/nginx_log.sock,tag=site,severity=info,nohostname"


def _access_log(target, *extra):
    return {"directive": "access_log", "args": [target, "main", *extra]}


def _error_log(target, level=None):
    return {"directive": "error_log", "args": [target] + ([level] if level else [])}


def _server(*stmts):
    return {"directive": "server", "args": [], "block": [{"directive": "listen", "args": ["80"]}, *stmts]}


def _parsed(tmp_path, monkeypatch, tree, unreadable=()):
    """Runs the post-parse log pipeline on a simplified tree; files under tmp_path exist unless unreadable."""
    monkeypatch.setattr(context, "listeners", {"unix:/run/amplify.sock"})
    monkeypatch.setattr(context, "app_config", {"nginx": {}})
    cfg = nginx_config.NginxConfig("/etc/nginx/nginx.conf", prefix="/etc/nginx")
    cfg.subtree = tree
    cfg._handle_parse = lambda: None
    cfg._collect_data(tree)
    for logs in (cfg.access_logs, cfg.error_logs):
        for name in logs:
            if name.startswith("/") and name not in unreadable:
                open(name, "a").close()
    cfg._exclude_logs()
    cfg._check_logs()
    cfg._mark_covered_logs()
    return cfg


def test_listener_covers_sibling_file_and_foreign_syslog(tmp_path, monkeypatch):
    # The Lanet layout (2026-12-07): every server logs to a file, the agent listener and another syslog.
    site, default = str(tmp_path / "site.log"), str(tmp_path / "access.log")
    tree = [
        {
            "directive": "http",
            "args": [],
            "block": [
                _access_log(default),
                _server(_access_log(site), _access_log(LISTENER), _access_log(FOREIGN)),
            ],
        }
    ]
    logs = _parsed(tmp_path, monkeypatch, tree).access_logs

    assert logs[site]["covered_by"] == LISTENER
    assert logs[FOREIGN]["covered_by"] == LISTENER
    assert "covered_by" not in logs[LISTENER]
    assert "covered_by" not in logs[default]  # servers without their own access_log still write it


def test_readable_file_covers_foreign_syslog_but_not_another_file(tmp_path, monkeypatch):
    a, b = str(tmp_path / "a.log"), str(tmp_path / "b.log")
    logs = _parsed(tmp_path, monkeypatch, [_server(_access_log(a), _access_log(b), _access_log(FOREIGN))]).access_logs

    assert logs[FOREIGN]["covered_by"] in (a, b)
    assert "covered_by" not in logs[a] and "covered_by" not in logs[b]


def test_unreadable_file_is_covered_by_listener(tmp_path, monkeypatch):
    locked = str(tmp_path / "locked.log")
    logs = _parsed(
        tmp_path, monkeypatch, [_server(_access_log(locked), _access_log(LISTENER))], unreadable={locked}
    ).access_logs

    assert logs[locked]["readable"] is False
    assert logs[locked]["covered_by"] == LISTENER


def test_conditional_listener_covers_nothing(tmp_path, monkeypatch):
    site = str(tmp_path / "site.log")
    tree = [_server(_access_log(site), _access_log(LISTENER, "if=$loggable"), _access_log(FOREIGN))]
    logs = _parsed(tmp_path, monkeypatch, tree).access_logs

    assert "covered_by" not in logs[site]
    assert logs[FOREIGN]["covered_by"] == site


def test_log_shared_with_an_uncovered_block_stays_read(tmp_path, monkeypatch):
    shared = str(tmp_path / "shared.log")
    tree = [_server(_access_log(shared), _access_log(LISTENER)), _server(_access_log(shared))]
    logs = _parsed(tmp_path, monkeypatch, tree).access_logs

    assert "covered_by" not in logs[shared]


def test_no_listener_no_coverage_of_files(tmp_path, monkeypatch):
    site = str(tmp_path / "site.log")
    logs = _parsed(tmp_path, monkeypatch, [_server(_access_log(site))]).access_logs
    assert "covered_by" not in logs[site]


def test_error_log_coverage_respects_level(tmp_path, monkeypatch):
    site = str(tmp_path / "error.log")
    remote = "syslog:server=10.0.0.1:514,tag=site"
    verbose = [_server(_error_log(site, "warn"), _error_log(remote, "error"))]
    logs = _parsed(tmp_path, monkeypatch, verbose).error_logs
    assert logs[remote]["covered_by"] == site

    quiet = [_server(_error_log(site, "crit"), _error_log(remote, "error"))]
    logs = _parsed(tmp_path, monkeypatch, quiet).error_logs
    assert "covered_by" not in logs[remote]


def test_error_log_listener_covers_file(tmp_path, monkeypatch):
    site = str(tmp_path / "error.log")
    listener = "syslog:server=unix:/run/amplify.sock,tag=amplify"
    logs = _parsed(tmp_path, monkeypatch, [_server(_error_log(site), _error_log(listener, "info"))]).error_logs
    assert logs[site]["covered_by"] == listener


def test_setup_access_logs_skips_covered(monkeypatch):
    obj = nginx_object.NginxObject.__new__(nginx_object.NginxObject)
    config = mock.MagicMock()
    config.access_logs = {
        "/var/log/site.log": {"log_format": "main", "covered_by": LISTENER},
        LISTENER: {"log_format": "main", "readable": True},
    }
    config.error_logs = {
        "/var/log/error.log": {"log_level": "error", "covered_by": LISTENER},
    }
    config.log_formats = {}
    monkeypatch.setattr(nginx_object.NginxObject, "config", config)
    obj.collectors, obj.intervals, obj.eventd = [], {"logs": 10}, mock.MagicMock()
    opened = []
    monkeypatch.setattr(obj, "_NginxObject__setup_pipeline", lambda name: opened.append(name) or None)

    obj._setup_access_logs()
    obj._setup_error_logs()

    assert opened == [LISTENER]
