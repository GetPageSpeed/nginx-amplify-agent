"""Pin the RPM package-manager selection in packages/install.sh."""

import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
INSTALL_SH = ROOT / "packages/install.sh"


def _detect_function():
    """Cut detect_rpm_pkg_cmd out of install.sh so it runs without the installer."""
    lines = INSTALL_SH.read_text().splitlines()
    start = lines.index("detect_rpm_pkg_cmd() {")
    end = lines.index("}", start)
    return "\n".join(lines[start : end + 1])


def _run_detect(tmp_path, available):
    for name in available:
        stub = tmp_path / name
        stub.write_text("#!/bin/sh\n")
        stub.chmod(0o755)
    script = _detect_function() + '\ndetect_rpm_pkg_cmd\nprintf "%s" "$rpm_pkg_cmd"\n'
    return subprocess.run(["/bin/bash", "-c", script], env={"PATH": str(tmp_path)}, capture_output=True, text=True)


@pytest.mark.parametrize(
    "available, expected",
    [
        (["dnf"], "dnf"),  # EL8+ image without the yum compat package
        (["yum", "dnf"], "yum"),  # stock EL8+: unchanged command
        (["yum"], "yum"),  # EL7 / Amazon Linux 2
    ],
)
def test_rpm_pkg_cmd_selection(tmp_path, available, expected):
    result = _run_detect(tmp_path, available)
    assert result.returncode == 0, result.stderr
    assert result.stdout == expected


def test_rpm_pkg_cmd_fails_without_yum_or_dnf(tmp_path):
    result = _run_detect(tmp_path, [])
    assert result.returncode == 1
    assert "no yum or dnf found" in result.stdout


def test_no_hardcoded_yum_commands():
    """Every RPM command must go through the detected package manager."""
    assert "yum ${assume_yes}" not in INSTALL_SH.read_text()
