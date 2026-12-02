"""
Tests for the syslog pipeline module.
"""


def test_syslog_module_imports():
    """Test that syslog module can be imported."""
    from amplify.agent.pipelines import syslog

    assert syslog is not None


def test_syslog_tail_class_exists():
    """Test that SyslogTail class is available."""
    from amplify.agent.pipelines.syslog import SyslogTail

    assert SyslogTail is not None


def test_syslog_server_class_exists():
    """Test that SyslogServer class is available."""
    from amplify.agent.pipelines.syslog import SyslogServer

    assert SyslogServer is not None


def test_syslog_listener_class_exists():
    """Test that SyslogListener class is available."""
    from amplify.agent.pipelines.syslog import SyslogListener

    assert SyslogListener is not None


# --- SyslogServer behaviour (UDP and unix datagram) ---

import os
import shutil
import socket
import tempfile
from collections import deque
from unittest import mock

import pytest

from amplify.agent.common.context import context
from amplify.agent.pipelines import syslog as syslog_module
from amplify.agent.pipelines.syslog import SyslogServer

DATAGRAM = b'<190>Dec  3 10:00:00 host amplify: 1.2.3.4 - - "GET / HTTP/1.1" 200'
RECORD = '1.2.3.4 - - "GET / HTTP/1.1" 200'


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    monkeypatch.setattr(context, "default_log", mock.MagicMock())
    monkeypatch.setattr(syslog_module, "SYSLOG_ADDRESSES", set())


@pytest.fixture
def sockdir():
    # AF_UNIX paths are limited to ~100 bytes; pytest's tmp_path can exceed that on macOS
    d = tempfile.mkdtemp(dir="/tmp")
    yield d
    shutil.rmtree(d, ignore_errors=True)


def _poll_until(server, cache, tries=20):
    for _ in range(tries):
        server.poll(timeout=0.1)
        if cache:
            break


def test_udp_datagram_is_cached_without_tag_prefix():
    cache = deque()
    server = SyslogServer(cache, ("127.0.0.1", 0))
    try:
        client = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        client.sendto(DATAGRAM, server.address)
        client.close()
        _poll_until(server, cache)
    finally:
        server.close()
    assert list(cache) == [RECORD]


def test_unix_datagram_is_cached_without_tag_prefix(sockdir):
    path = os.path.join(sockdir, "s.sock")
    cache = deque()
    server = SyslogServer(cache, "unix:" + path)
    try:
        assert server.address == "unix:" + path
        assert oct(os.stat(path).st_mode & 0o777) == oct(0o660)
        client = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        client.connect(path)
        client.send(DATAGRAM)
        client.close()
        _poll_until(server, cache)
    finally:
        server.close()
    assert list(cache) == [RECORD]


def test_datagram_without_tag_is_not_cached(sockdir):
    path = os.path.join(sockdir, "s.sock")
    cache = deque()
    server = SyslogServer(cache, "unix:" + path)
    try:
        client = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        client.connect(path)
        client.send(b"<190>Dec  3 10:00:00 host other: not ours")
        client.close()
        for _ in range(3):
            server.poll(timeout=0.1)
    finally:
        server.close()
    assert list(cache) == []


def test_stale_socket_is_replaced(sockdir):
    path = os.path.join(sockdir, "s.sock")
    stale = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    stale.bind(path)
    stale.close()  # leaves the socket file behind
    assert os.path.exists(path)

    server = SyslogServer(deque(), "unix:" + path)
    server.close()


def test_regular_file_at_path_is_left_untouched(sockdir):
    path = os.path.join(sockdir, "s.sock")
    with open(path, "w") as f:
        f.write("precious")

    with pytest.raises(OSError):
        SyslogServer(deque(), "unix:" + path)

    with open(path) as f:
        assert f.read() == "precious"


def test_close_removes_socket_file(sockdir):
    path = os.path.join(sockdir, "s.sock")
    server = SyslogServer(deque(), "unix:" + path)
    assert os.path.exists(path)
    server.close()
    assert not os.path.exists(path)
    server.close()  # idempotent


def test_live_socket_is_not_taken_over(sockdir):
    path = os.path.join(sockdir, "s.sock")
    cache = deque()
    first = SyslogServer(cache, "unix:" + path)
    try:
        with pytest.raises(OSError):
            SyslogServer(deque(), "unix:" + path)

        client = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        client.sendto(DATAGRAM, path)
        client.close()
        _poll_until(first, cache)
        assert list(cache) == [RECORD]
    finally:
        first.close()


def test_tail_that_lost_the_address_does_not_free_it(sockdir, monkeypatch):
    """Two access_log lines can name one listener; only the tail that got it may release it."""
    monkeypatch.setattr(syslog_module, "spawn", lambda target: mock.MagicMock())
    monkeypatch.setattr(context, "app_config", {"credentials": {"imagename": ""}})
    path = os.path.join(sockdir, "s.sock")
    address = "unix:" + path

    winner = syslog_module.SyslogTail(address=address)
    loser = syslog_module.SyslogTail(address=address)
    assert winner.listener is not None
    assert loser.listener is None

    loser.stop()
    assert address in syslog_module.SYSLOG_ADDRESSES

    late = syslog_module.SyslogTail(address=address)
    assert late.listener is None
    assert os.path.exists(path)

    winner.stop()
    late.stop()
    assert address not in syslog_module.SYSLOG_ADDRESSES
    assert not os.path.exists(path)


def test_failed_bind_does_not_leave_the_address_reserved(sockdir, monkeypatch):
    monkeypatch.setattr(syslog_module, "spawn", lambda target: mock.MagicMock())
    monkeypatch.setattr(context, "app_config", {"credentials": {"imagename": ""}})
    path = os.path.join(sockdir, "s.sock")
    with open(path, "w") as f:
        f.write("precious")

    with pytest.raises(OSError):
        syslog_module.SyslogTail(address="unix:" + path)
    assert "unix:" + path not in syslog_module.SYSLOG_ADDRESSES
