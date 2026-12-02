"""
Certificate analysis (amplify.agent.common.util.ssl) against real openssl output.
"""

import calendar
import os
import shutil
import subprocess
import time
from unittest import mock

import pytest

from amplify.agent.common.context import context
from amplify.agent.common.util import ssl as ssl_util

if shutil.which("openssl") is None:
    pytest.skip("openssl binary not available", allow_module_level=True)


@pytest.fixture(autouse=True)
def log(monkeypatch):
    """context.log is None until the agent configures logging."""
    fake = mock.MagicMock()
    monkeypatch.setattr(context, "default_log", fake)
    return fake


def _make_cert(directory, subj, san=None, name="cert.pem"):
    directory = str(directory)
    os.makedirs(directory, exist_ok=True)
    key, crt = os.path.join(directory, "key.pem"), os.path.join(directory, name)
    conf = os.path.join(directory, "openssl.cnf")
    # a config file instead of -addext, which needs openssl 1.1.1+
    lines = ["[req]", "distinguished_name = dn", "prompt = no", "x509_extensions = ext", "[dn]"]
    lines += [f"{k} = {v}" for k, v in subj] or ["# empty subject"]
    lines += ["[ext]"]
    if san:
        lines.append("subjectAltName = %s" % san)
    with open(conf, "w") as f:
        f.write("\n".join(lines) + "\n")
    cmd = [
        "openssl",
        "req",
        "-x509",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-keyout",
        key,
        "-out",
        crt,
        "-days",
        "30",
        "-config",
        conf,
    ]
    if not subj:
        cmd += ["-subj", "/"]
    subprocess.run(cmd, check=True, capture_output=True)
    return crt


def _openssl_enddate_epoch(crt):
    out = subprocess.check_output(["openssl", "x509", "-noout", "-enddate", "-in", crt]).decode()
    value = out.strip().split("=", 1)[1]
    return calendar.timegm(time.strptime(value, "%b %d %H:%M:%S %Y %Z"))


@pytest.fixture
def jakarta_tz(monkeypatch):
    monkeypatch.setenv("TZ", "Asia/Jakarta")
    time.tzset()
    yield
    monkeypatch.undo()  # restore TZ before re-reading it
    time.tzset()


def test_normal_cert(tmp_path, jakarta_tz):
    crt = _make_cert(tmp_path, [("CN", "example.test")], "DNS:example.test,DNS:www.example.test")
    result = ssl_util.ssl_analysis(crt)

    assert result is not None
    assert result["subject"]["common_name"] == "example.test"
    assert "example.test" in result["names"] and "www.example.test" in result["names"]
    assert isinstance(result["length"], int) and result["length"] == 2048
    assert result["dates"]["end"] == _openssl_enddate_epoch(crt)
    assert result["dates"]["end"] - result["dates"]["start"] == 30 * 86400


def test_san_only_cert_is_kept(tmp_path):
    crt = _make_cert(tmp_path, [], "DNS:san-only.test")
    result = ssl_util.ssl_analysis(crt)

    assert result is not None
    assert result["names"] == ["san-only.test"]


def test_path_with_space(tmp_path):
    crt = _make_cert(tmp_path / "dir with space", [("CN", "spaced.test")], "DNS:spaced.test")
    result = ssl_util.ssl_analysis(crt)

    assert result is not None
    assert result["subject"]["common_name"] == "spaced.test"
    assert result["names"] == ["spaced.test"]


def test_path_with_shell_metacharacters_does_not_inject(tmp_path):
    marker = tmp_path / "pwned"
    crt = _make_cert(tmp_path / ("x; touch %s #" % marker), [("CN", "inj.test")])
    assert ssl_util.ssl_analysis(crt) is not None
    assert not marker.exists()


def test_unreadable_path_warns(tmp_path, log):
    assert ssl_util.ssl_analysis(str(tmp_path / "missing.pem")) is None
    assert log.warning.called
    assert "could not read" in log.warning.call_args[0][0]


def test_analysis_failure_warns_and_logs_traceback_at_debug(tmp_path, log):
    crt = _make_cert(tmp_path, [("CN", "boom.test")])
    with mock.patch.object(ssl_util, "certificate_dates", side_effect=ValueError("boom")):
        assert ssl_util.ssl_analysis(crt) is None
    assert "failed to analyze certificate" in log.warning.call_args[0][0]
    assert "ValueError" in log.warning.call_args[0][0]
    assert any(c.kwargs.get("exc_info") for c in log.debug.call_args_list)


def test_ocsp_uri_empty_output_is_none(tmp_path):
    crt = _make_cert(tmp_path, [("CN", "noocsp.test")])
    assert ssl_util.certificate_ocsp_uri(crt) is None
    with mock.patch.object(ssl_util.subp, "call", return_value=([], [])):
        assert ssl_util.certificate_ocsp_uri(crt) is None
