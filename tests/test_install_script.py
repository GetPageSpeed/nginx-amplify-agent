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


@pytest.mark.parametrize(
    "release, arch, supported",
    [("44", "x86_64", True), ("45", "x86_64", True), ("43", "x86_64", False), ("45", "aarch64", False)],
)
def test_fedora_installer(tmp_path, release, arch, supported):
    """Exercise Fedora detection and package selection without installing software."""
    os_release = tmp_path / "os-release"
    os_release.write_text(f'ID=fedora\nVERSION_ID="{release}"\n')
    script = INSTALL_SH.read_text()
    detect = script.split("get_os_name () {", 1)[1].split("\n}", 1)[0]
    install = script.split("# Get OS name and codename", 1)[1].split("# Build config file", 1)[0]
    commands = """
uname() { echo ARCH; }
lsb_release() { echo unused; }
get_os_name () {
DETECT
}
incr_step() { :; }
detect_rpm_pkg_cmd() { rpm_pkg_cmd=dnf; }
check_python() { echo "python $1"; }
add_public_key_rpm() { echo "key $public_key_url_rpm"; }
add_repo_rpm() { echo "repo $1/$os/$release"; }
install_deb_or_rpm() { echo "$install_cmd"; }
public_key_url_rpm_2023=modern
assume_yes=-y
"""
    commands = commands.replace("ARCH", arch).replace("DETECT", detect.replace("/etc/os-release", str(os_release)))
    result = subprocess.run(["/bin/sh", "-c", commands + install], capture_output=True, text=True)
    if supported:
        assert result.returncode == 0
        for message in ("python 3", "key modern", f"repo 3/fedora/{release}", "dnf -y install"):
            assert message in result.stdout
    else:
        assert result.returncode == 1
        assert "repo " not in result.stdout


@pytest.mark.parametrize("codename", ["noble", "resolute"])
def test_ubuntu_installer_uses_python3_and_the_release_suite(tmp_path, codename):
    """Route a supported Ubuntu release to the Python 3 package in its own suite."""
    os_release = tmp_path / "os-release"
    os_release.write_text("ID=ubuntu\n")
    script = INSTALL_SH.read_text()
    detect = script.split("get_os_name () {", 1)[1].split("\n}", 1)[0]
    install = script.split("# Get OS name and codename", 1)[1].split("# Build config file", 1)[0]
    commands = """
lsb_release() { case "$1" in -is) echo Ubuntu ;; -cs) echo CODENAME ;; -rs) echo 26.04 ;; esac; }
get_os_name () {
DETECT
}
incr_step() { :; }
dpkg() { return 0; }
check_python() { echo "python $1"; }
add_public_key_deb() { echo "key deb"; }
add_repo_deb() { echo "repo $1/$os/$codename"; }
install_deb_or_rpm() { echo "$install_cmd"; }
assume_yes=-y
"""
    commands = commands.replace("CODENAME", codename).replace(
        "DETECT", detect.replace("/etc/os-release", str(os_release))
    )
    result = subprocess.run(["/bin/sh", "-c", commands + install], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    for message in ("python 3", "key deb", f"repo 3/ubuntu/{codename}", "apt-get -y install"):
        assert message in result.stdout
