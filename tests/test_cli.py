from __future__ import annotations

from types import SimpleNamespace

from typer.testing import CliRunner

from verifiable_equity_data.cli import app

runner = CliRunner()


def test_preflight_reports_optional_sources_without_secrets() -> None:
    result = runner.invoke(
        app,
        ["preflight"],
        env={
            "VED_SEC_USER_AGENT": "",
            "VED_ALPACA_API_KEY_ID": "",
            "VED_ALPACA_API_SECRET_KEY": "",
        },
    )
    assert result.exit_code == 0
    assert "configure_VED_SEC_USER_AGENT" in result.stdout
    assert "configure_free_Alpaca_keys" in result.stdout

    required = runner.invoke(
        app,
        ["preflight", "--require-bars"],
        env={
            "VED_ALPACA_API_KEY_ID": "",
            "VED_ALPACA_API_SECRET_KEY": "",
        },
    )
    assert required.exit_code == 2


def test_preflight_rejects_partial_alpaca_credentials() -> None:
    result = runner.invoke(
        app,
        ["preflight"],
        env={
            "VED_ALPACA_API_KEY_ID": "key-only",
            "VED_ALPACA_API_SECRET_KEY": "",
        },
    )
    assert result.exit_code != 0
    assert "both Alpaca credential variables" in result.output


def test_verify_command_prints_the_validated_manifest(monkeypatch, tmp_path) -> None:
    manifest = SimpleNamespace(model_dump_json=lambda indent: '{"bundle_id":"verified"}')
    monkeypatch.setattr("verifiable_equity_data.cli.verify_free_composite", lambda root: manifest)
    result = runner.invoke(app, ["verify", str(tmp_path)])
    assert result.exit_code == 0
    assert '"bundle_id":"verified"' in result.stdout
