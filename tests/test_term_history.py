"""Memoria permanente de términos: si algo vuelve, se reconoce y conserva sus datos."""
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import opportunities as opp
import review
import term_history
from database import TrendsDatabase
from report_generator import ReportGenerator, ReportItem

FREE_FIRE = {"name": "free fire", "status": "en_uptodown", "app_name": "Free Fire", "sure": True,
             "package": "com.dts.freefireth", "uptodown_url": "https://free-fire.example/android"}
PROXY = {"name": "free fire proxy server pro", "status": "externa", "sure": False,
         "review": {"what": "herramienta", "summary": "desvía el tráfico del juego", "day": "2026-01-10",
                    "related_to": "free fire", "sources": ["https://example.org/x"]}}
REGISTRY = {"freefire": FREE_FIRE, "freefireproxyserverpro": PROXY}


def make_db():
    db = TrendsDatabase()
    db._conn = sqlite3.connect(":memory:")
    db._connected = True
    db._sync = lambda: None
    db._create_tables()
    db.create_opportunity_tables()
    return db


def add(db, day, title, country="BR", rows=1):
    for hour in range(rows):
        db.conn.execute(
            "INSERT INTO trends (timestamp, term, country_code, country_name, data_type, title) "
            "VALUES (?, 'apk', ?, ?, 'queries_top', ?)", (f"{day} {hour:02d}:00:00", country, country, title))


class TestMemory:
    def test_survives_the_purge_of_raw_data(self):
        db = make_db()
        add(db, "2026-01-10", "zyxapp apk", "BR", 2)
        add(db, "2026-02-03", "zyxapp 2.1 apk", "MX")
        term_history.update(db, "2026-02-03")
        db.conn.execute("DELETE FROM trends")
        memory = term_history.update(db, "2026-12-01")
        t = term_history.totals(memory["zyxapp"])
        assert (t["first"], t["last"], t["days"]) == ("2026-01-10", "2026-02-03", 2)
        assert t["countries"] == ["BR", "MX"]

    def test_repeating_it_changes_nothing(self):
        db = make_db()
        add(db, "2026-01-10", "zyxapp apk")
        once = term_history.update(db, "2026-01-11")
        assert term_history.update(db, "2026-01-11") == once == db.load_terms()

    def test_late_rows_of_last_month_are_added(self):
        db = make_db()
        add(db, "2026-01-10", "zyxapp apk")
        term_history.update(db, "2026-01-31")
        add(db, "2026-01-31", "zyxapp apk")
        assert term_history.update(db, "2026-02-01")["zyxapp"]["2026-01"]["days"] == [10, 31]

    def test_replace_drops_what_no_longer_exists(self):
        db = make_db()
        month = {"name": "a", "days": [1], "hits": 1, "countries": {}, "queries": ["a"], "versions": []}
        db.save_terms({"vieja": {"2026-01": month}, "sigue": {"2026-01": month, "2026-02": month}})
        db.replace_terms({"sigue": {"2026-02": month}})
        assert db.load_terms() == {"sigue": {"2026-02": month}}


class TestReturn:
    DAYS = [f"2026-11-{d:02d}" for d in range(28, 0, -1)]

    def signals(self, past, seen):
        rows = [(d, "BR", "relleno apk", True, 100) for d in self.DAYS] + [
            (d, "BR", "zyxapp apk", True, 1) for d in seen]
        entities, totals = opp.build_entities(rows, {"zyxapp apk": seen[0]}, self.DAYS)
        memory = {"zyxapp": {day[:7]: {"days": [int(day[8:])], "hits": 1, "countries": {"BR": 1},
                                       "queries": ["zyxapp apk"]} for day in past}}
        opp.recall(entities, memory)
        return entities["zyxapp"], opp.metrics(entities["zyxapp"], totals, self.DAYS)

    def test_back_after_months_is_not_new(self):
        e, m = self.signals(["2026-02-10"], ["2026-11-26", "2026-11-27", "2026-11-28"])
        assert not m["new"] and m["back_since"] == "2026-02-10" and e.first_seen == "2026-02-10"
        item = opp.classify(e, {"status": "falta", "sure": True, "installs": 10 ** 7}, m)
        assert "no aparecía desde el 2026-02-10" in item["why"]

    def test_never_seen_is_new(self):
        _, m = self.signals([], ["2026-11-26", "2026-11-27"])
        assert m["new"] and not m["back_since"]

    def test_always_there_is_neither(self):
        _, m = self.signals(["2026-02-10"], ["2026-11-03", "2026-11-27"])
        assert not m["new"] and not m["back_since"]


class TestKnown:
    known = opp.Known(REGISTRY)

    def test_reviewed_term_is_recognised_however_it_is_typed(self):
        found = self.known.describe("Free Fire Proxy Server Pro APK")
        assert "herramienta: desvía" in found["text"]
        assert "relacionada con free fire, pero es otra cosa" in found["text"]

    def test_known_app_brings_its_listing(self):
        assert self.known.describe("free fire") == {"text": "en Uptodown", "url": FREE_FIRE["uptodown_url"]}

    def test_unknown_says_nothing(self):
        assert self.known.describe("zyxapp") == {"text": "", "url": ""}

    def test_same_app_under_another_name(self):
        registry = {**REGISTRY, "frefire": {"name": "fre fire", "status": "externa",
                                            "review": {"what": "app", "same_as": "freefire"}}}
        assert opp.Known(registry).describe("fre fire")["url"] == FREE_FIRE["uptodown_url"]

    def test_every_scan_report_says_what_it_is(self):
        db = make_db()
        db.save_registry(REGISTRY)
        item = ReportItem(name="Free Fire Proxy Server Pro", original_titles=[], data_type="queries_top",
                          countries=["BR"], max_value="100", is_rising=False, links=[])
        generator = ReportGenerator(db=db)
        generator._enrich_with_db([item])
        assert "herramienta" in item.known
        report = generator.generate([])
        report.potential_apps = [item]
        rows = generator.format_sheet_rows(report)
        assert {len(r) for r in rows} == {8}
        assert any("herramienta" in r[6] for r in rows)

    def test_a_review_is_not_asked_again_when_it_returns(self):
        assert not review.needs_review(PROXY, "2027-12-01")


def test_status_changes_are_kept():
    class Found:
        def resolve(self, name, country="US"):
            return {"status": "en_uptodown", "sure": True}
    e = opp.Entity("zyxapp")
    e.names["zyxapp"] = 1
    registry = {"zyxapp": {"name": "zyxapp", "status": "falta", "checked": "2026-01-01"}}
    opp.identify([e], registry, Found(), "2026-02-01", 1, lambda batch: None)
    assert registry["zyxapp"]["changes"] == [["2026-02-01", "falta", "en_uptodown"]]


def test_card_tells_everything():
    db = make_db()
    db.save_registry(REGISTRY)
    add(db, "2026-01-10", "free fire proxy server pro apk")
    term_history.update(db, "2026-01-10")
    db.save_history("2026-01-10", [{"key": "freefireproxyserverpro", "action": "VIGILAR", "score": 40}])
    text = term_history.card("free fire proxy server pro", db)
    for expected in ("herramienta", "https://example.org/x", "2026-01: 1 días · BR", "VIGILAR (40)"):
        assert expected in text
