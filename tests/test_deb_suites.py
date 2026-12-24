"""Pin what every DEB suite in the package CI needs to build."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEBIAN = ROOT / "packages/nginx-amplify-agent/deb/debian"


def _ci_config():
    return (ROOT / ".circleci/config.yml").read_text()


def _suites():
    workflows = _ci_config().split("\nworkflows:\n", 1)[1]
    return sorted(set(re.findall(r"^          suite: (?:ubuntu|debian)-([a-z]+)$", workflows, re.MULTILINE)))


def test_each_deb_suite_has_its_own_control_file():
    """Stop a new DEB suite from silently building with the bookworm control file."""
    suites = _suites()
    assert suites == ["bookworm", "focal", "jammy", "noble", "resolute", "trixie"]
    for suite in suites:
        assert (DEBIAN / f"control.{suite}").is_file(), suite


def test_suites_without_asyncore_depend_on_the_backport():
    """Python 3.12 removed asyncore, so noble and later need python3-pyasyncore."""
    for suite in ("noble", "resolute"):
        assert "python3-pyasyncore" in (DEBIAN / f"control.{suite}").read_text(), suite


def test_deb_build_installs_python_headers():
    """Keep Python.h available for the vendored netifaces, which has no current wheels.

    Suites up to trixie received python3-dev as a python3-pip Recommends;
    resolute's apt leaves it out, so the build has to name it.
    """
    assert "               python3-dev,\n" in (DEBIAN / "control.resolute").read_text()
    build = _ci_config().split("  build-deb:\n", 1)[1].split("\n  deploy-deb:\n", 1)[0]
    install = re.search(r"^            apt-get install -y (.+)$", build, re.MULTILINE)
    assert install and "python3-dev" in install.group(1).split()
