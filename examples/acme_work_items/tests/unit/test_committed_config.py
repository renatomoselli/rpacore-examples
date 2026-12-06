from __future__ import annotations

from pathlib import Path
import tomllib


def test_committed_config_sets_zero_queue_retry_delay_and_root_engine_delay() -> None:
    config = tomllib.loads(
        (Path(__file__).resolve().parents[2] / "config.toml").read_text(
            encoding="utf-8"
        )
    )
    assert config["queue"]["retry_delay"] == 0
    assert config["retry_delay"] == 0.25


def test_example_config_fixture_sets_zero_queue_retry_delay(example_config) -> None:
    assert example_config["queue"]["retry_delay"] == 0
