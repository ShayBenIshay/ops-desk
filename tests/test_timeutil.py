"""Time zones: the stored data stays UTC; people see (and day-boundaries follow) a local zone."""

from datetime import UTC, datetime

import pytest

from opsdesk.config import load_config
from opsdesk.timeutil import local_day, local_hhmm, local_stamp, today_in, zone, zone_name

JER = zone("Asia/Jerusalem")


def test_winter_and_summer_offsets_follow_the_zone_rules():
    assert local_stamp("2026-11-06T13:18:12.345+00:00", JER) == "2026-11-06 15:18:12"  # UTC+2
    assert local_stamp("2026-07-06T13:18:12.000Z", JER) == "2026-07-06 16:18:12"  # UTC+3


def test_the_day_changes_at_local_midnight():
    assert local_day("2026-11-05T21:59:59.000Z", JER) == "2026-11-05"
    assert local_day("2026-11-05T22:00:00.000Z", JER) == "2026-11-06"


def test_hours_and_minutes():
    assert local_hhmm("2026-11-06T13:18:00.000Z", JER) == "15:18"


def test_utc_is_the_identity():
    assert local_day("2026-11-06T23:59:59.000Z", UTC) == "2026-11-06"
    assert local_stamp("2026-11-06T13:18:12.000Z", UTC) == "2026-11-06 13:18:12"


def test_a_timestamp_with_no_offset_is_taken_as_utc():
    assert local_stamp("2026-11-06T13:18:12", JER) == "2026-11-06 15:18:12"


def test_an_unreadable_timestamp_is_shown_as_it_is_not_crashed_on():
    assert local_stamp("garbage", JER) == "garbage"
    assert local_day("garbage-in", JER) == "garbage-in"[:10]
    assert local_hhmm("garbage", JER) == "garbage"[11:16]


def test_zone_names():
    assert zone_name(JER) == "Asia/Jerusalem"
    assert zone_name(UTC) == "UTC"
    assert zone_name(zone("UTC")) == "UTC"


def test_today_follows_the_zone():
    assert today_in(JER) == datetime.now(JER).date()


def test_an_unknown_zone_is_refused():
    with pytest.raises(ValueError, match="time zone"):
        zone("Mars/Olympus")


def _config(tmp_path, line):
    (tmp_path / "data").mkdir(exist_ok=True)
    cfg = tmp_path / "c.yaml"
    cfg.write_text(
        f"data_dir: data\nself_entity: {{slug: a, profile: a.md}}\n{line}", encoding="utf-8"
    )
    return cfg


def test_config_timezone_defaults_to_utc_and_can_be_set(tmp_path):
    assert zone_name(load_config(_config(tmp_path, "")).tz) == "UTC"
    config = load_config(_config(tmp_path, "timezone: Asia/Jerusalem\n"))
    assert zone_name(config.tz) == "Asia/Jerusalem"


def test_config_rejects_an_unknown_zone_naming_the_field(tmp_path):
    with pytest.raises(ValueError, match="timezone"):
        load_config(_config(tmp_path, "timezone: Mars/Olympus\n"))
