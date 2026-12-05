from types import SimpleNamespace

from app.collectors import runner


def test_market_collectors_stay_disabled_unless_explicitly_enabled(monkeypatch):
    monkeypatch.setattr(
        runner,
        "settings",
        SimpleNamespace(
            market_data_collection_enabled=False,
            aws_access_key_id="key",
            aws_secret_access_key="secret",
            ELECTRICITYMAPS_TOKEN="token",
        ),
    )

    assert runner.configured_collectors() == []


def test_configured_secrets_enable_real_collector_schedules(monkeypatch):
    monkeypatch.setattr(
        runner,
        "settings",
        SimpleNamespace(
            market_data_collection_enabled=True,
            aws_access_key_id="key",
            aws_secret_access_key="secret",
            ELECTRICITYMAPS_TOKEN="token",
        ),
    )
    monkeypatch.setattr(runner, "collect_spot", lambda _region: 0)
    monkeypatch.setattr(runner, "collect_pricing", lambda _region: 0)
    monkeypatch.setattr(runner, "collect_carbon", lambda _region: 0)

    assert [(name, interval) for name, _, interval in runner.configured_collectors()] == [
        ("spot", runner.SPOT_INTERVAL_SECONDS),
        ("pricing", runner.PRICING_INTERVAL_SECONDS),
        ("carbon", runner.CARBON_INTERVAL_SECONDS),
    ]


def test_missing_aws_credentials_skip_spot_and_pricing_but_keep_carbon(monkeypatch):
    monkeypatch.setattr(
        runner,
        "settings",
        SimpleNamespace(
            market_data_collection_enabled=True,
            aws_access_key_id="",
            aws_secret_access_key="",
            ELECTRICITYMAPS_TOKEN="token",
        ),
    )
    monkeypatch.setattr(runner, "collect_carbon", lambda _region: 0)

    assert [name for name, _, _ in runner.configured_collectors()] == ["carbon"]


def test_region_collection_continues_after_a_region_error(monkeypatch, caplog):
    monkeypatch.setattr(runner, "REGIONS", ["region-a", "region-b"])

    def collect(region):
        if region == "region-a":
            raise RuntimeError("collector failure")
        return 3

    with caplog.at_level("ERROR"):
        result = runner._collect_regions("spot", collect)

    assert result == (3, ["region-a"])
    assert "Market-data collector spot failed for region-a." in caplog.text
