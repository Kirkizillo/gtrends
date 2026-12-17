"""
Tests de la recogida por país: qué se busca en cada run y aviso de países sin datos.

Ejecutar: pytest tests/test_scan_plan.py -v
"""
import os
import sqlite3
import sys
from datetime import datetime, timedelta, timezone

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
import digest
from database import TrendsDatabase
from main import terms_due

NOW = datetime(2026, 12, 18, 9, 0)
SHORT, DAY = config.TIMEFRAME, config.TIMEFRAME_DAY


def ago(hours):
    return (NOW - timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S")


class TestPlan:

    def test_every_country_has_a_plan(self):
        assert set(config.SCAN_PLAN) == set(config.REGIONS_FULL)
        assert all(config.SCAN_PLAN.values())

    def test_terms_are_not_repeated(self):
        for geo, plan in config.SCAN_PLAN.items():
            assert len({term for term, _ in plan}) == len(plan), geo

    def test_groups_fit_in_the_timeout(self):
        for group, countries in config.COUNTRY_GROUPS.items():
            requests = sum(len(config.SCAN_PLAN[c]) for c in countries)
            assert requests * config.RATE_LIMIT_SECONDS < 60 * 60, group


class TestTermsDue:

    def test_short_window_always_runs(self):
        assert terms_due("IN", {("IN", "apk"): ago(1)}, NOW) == config.SCAN_PLAN["IN"]

    def test_day_window_runs_once_a_day(self):
        done = {("FR", term): ago(12) for term, _ in config.SCAN_PLAN["FR"]}
        assert terms_due("FR", done, NOW, "pm") == []
        assert terms_due("FR", {k: ago(22) for k in done}, NOW, "am") == config.SCAN_PLAN["FR"]

    def test_lost_or_empty_morning_is_recovered_in_the_afternoon(self):
        assert terms_due("FR", {}, NOW, "pm") == config.SCAN_PLAN["FR"]
        assert terms_due("GB", {("GB", "apk"): ago(10)}, NOW, "pm") == config.SCAN_PLAN["GB"][1:]

    def test_without_database_only_the_morning(self):
        assert terms_due("FR", None, NOW, "am") == config.SCAN_PLAN["FR"]
        # Manda el cron programado aunque arranque tarde o cruce la medianoche
        assert terms_due("FR", None, datetime(2026, 1, 3, 14, 4), "am") == config.SCAN_PLAN["FR"]
        assert terms_due("FR", None, datetime(2026, 1, 3, 0, 30), "pm") == []

    def test_unknown_country_gets_the_base_terms(self):
        assert terms_due("XX", {}, NOW) == [(t, SHORT) for t in config.CURRENT_TERMS]


@pytest.fixture
def db():
    database = TrendsDatabase()
    database._conn, database._connected, database._remote_only = sqlite3.connect(":memory:"), True, False
    database._sync = lambda: None
    database._create_tables()
    return database


def add(db, country, timestamp, rows=1, term="apk"):
    db.conn.executemany(
        "INSERT INTO trends (timestamp, term, country_code, country_name, data_type, title, value) "
        "VALUES (?, ?, ?, '', 'queries_top', ?, '1')", [(timestamp, term, country, f"t{i}") for i in range(rows)])


def test_last_scans_by_country_and_term(db):
    now = datetime.now(timezone.utc)
    old, recent = ((now - timedelta(hours=h)).strftime("%Y-%m-%d %H:%M:%S") for h in (20, 3))
    for when in (old, recent):
        add(db, "FR", when)
    add(db, "BR", old, term="baixar apk")
    assert db.get_last_scans() == {("FR", "apk"): recent, ("BR", "baixar apk"): old}


def test_country_health(db, monkeypatch):
    monkeypatch.setattr(config, "CURRENT_REGIONS", dict.fromkeys(("IN", "FR", "DE", "JP"), ""))
    for day in range(1, 8):
        for country in ("IN", "FR", "DE"):
            add(db, country, f"2026-12-{day:02d} 10:00:00", 40)
    add(db, "IN", "2026-12-08 10:00:00", 35)
    add(db, "FR", "2026-12-08 10:00:00", 5)
    assert digest.country_health(db, "2026-12-08") == [("FR", 5, 40), ("DE", 0, 40), ("JP", 0, 0)]


def test_weak_countries_reach_slack_and_markdown():
    data = {**digest._mock_digest_data("2026-12-08"), "new_apps": [],
            "weak_countries": [("FR", 5, 40)]}
    assert "FR (5 filas, lo normal son 40)" in digest.generate_digest_markdown(data)
    assert "FR (5 filas" in str(digest.build_slack_digest_blocks(data))
