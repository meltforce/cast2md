"""Tests for the command-line interface."""

from importlib.metadata import version

from click.testing import CliRunner

from cast2md.cli import cli


def test_version_reports_installed_package_version():
    result = CliRunner().invoke(cli, ["--version"])

    assert result.exit_code == 0, result.output
    assert result.output.strip().endswith(f"version {version('cast2md')}")
