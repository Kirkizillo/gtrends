"""
Tests de identidades (app_identity.py) y oportunidades (opportunities.py).
Sin red: Google Play y Uptodown se simulan.

Ejecutar: pytest tests/test_opportunities.py -v
"""
import json
import os
import sqlite3
import sys
from collections import Counter
from datetime import date, timedelta
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import digest
import opportunities as opp
import review
from app_identity import (AMBIGUOUS, EXTERNAL, MISSING, ON_UPTODOWN, PAID, REDIRECTED, RETIRED,
                          LookupFailed, Resolver, parse_query, title_match)
from database import TrendsDatabase

DAYS = [(date(2026, 11, 14) - timedelta(days=i)).isoformat() for i in range(28)]


# =============================================================================
# Búsqueda → nombre
# =============================================================================

@pytest.mark.parametrize("query,name", [
    ("minecraft", "minecraft"),
    ("minecraft apk indir 2026", "minecraft"),
    ("minecraft 1.21.114 apk tiếng việt", "minecraft"),
    ("vidmatе app download apk", "vidmate"),          # е cirílica
    ("roblox apk indir son sürüm", "roblox"),
    ("free fire apk download latest version", "free fire"),
    ("apk pure", "apkpure"),
    ("duolingo premium apk mundoperfecto", "duolingo"),
    ("movie box old version apk download uptodown", "movie box"),
    ("happy mod apk indir", "happymod"),
    ("download apk", ""),
])
def test_query_name(query, name):
    assert parse_query(query).name == name


def test_query_intents_and_versions():
    q = parse_query("movie box old version 3.2.1 apk uptodown for pc")
    assert {"uptodown", "version antigua", "pc"} <= q.intents
    assert q.versions == ["3.2.1"]


@pytest.mark.parametrize("name,title,expected", [
    ("minecraft", "Minecraft: Dream it, Build it!", "exact"),
    ("gta san andreas", "Grand Theft Auto: San Andreas", "exact"),
    ("moviebox", "Movie Box", "exact"),
    ("hill climb", "Hill Climb Racing", "prefix"),
    ("fornite", "Fortnite", "typo"),
    ("chrome", "Google Chrome: Fast & Secure", "exact"),
    ("chrome", "Chrome Beta", "prefix"),
    ("okbet", "Battleship Ultra", None),
    ("bluestacks", "BlueStacks For Android [GUIDE]", None),
    ("super", "Super Bear Adventure", None),
    ("hillclimb", "Hillclimb Racing Pro", "prefix"),
    ("football", "eFootball™", None),
])
def test_title_match(name, title, expected):
    assert title_match(name, title) == expected


# =============================================================================
# Identificación
# =============================================================================

def play(title, installs=10_000_000, paid=False, updated="2026-12-10"):
    return {"title": title, "installs": installs, "updated": updated, "category": "TOOLS", "paid": paid}


class FakeWeb(Resolver):
    """play_apps: {package: datos}; listings: {url: ficha}. El buscador de Uptodown, como el real,
    devuelve todo lo que tiene aunque no venga a cuento."""

    def __init__(self, play_apps=None, listings=None, pages=None):
        super().__init__()
        self.pages = pages or {}  # {slug: contenido} para uptodown_by_address; sin ella, 404
        self.play_apps, self.listings = play_apps or {}, listings or {}

    def play_search(self, name, country):
        return list(self.play_apps)

    def play_app(self, package, country):
        return self.play_apps.get(package)

    def _get(self, url, params=None, follow=True):
        return self.pages.get(url.split("/")[2].split(".")[0], "")

    def uptodown_search(self, query):
        return [{"name": v["name"], "url": u} for u, v in self.listings.items()]

    def uptodown_app(self, url):
        v = self.listings.get(url)
        if v is None:  # ficha retirada
            return {"package": "", "downloads": 0, "updated": None, "version": ""}
        return {"package": v["package"], "downloads": v["downloads"],
                "updated": v.get("updated", "2026-12-01"), "version": v.get("version", "1.0")}


def listing(name, package, downloads=1_000_000, **extra):
    return {"name": name, "package": package, "downloads": downloads, **extra}


def test_identified_by_package_not_by_name():
    web = FakeWeb({"com.whatsapp": play("WhatsApp")}, {
        "u/business": listing("WhatsApp Business", "com.whatsapp.w4b"),
        "u/wa": listing("WhatsApp Messenger", "com.whatsapp")})
    found = web.resolve("whatsapp")
    assert (found["status"], found["uptodown_url"], found["sure"]) == (ON_UPTODOWN, "u/wa", True)


def test_paid_app_is_not_an_opportunity():
    web = FakeWeb({"com.mojang.minecraftpe": play("Minecraft: Dream it, Build it!", paid=True)},
                  {"u/edu": listing("Minecraft Education", "com.mojang.minecraftedu")})
    assert web.resolve("minecraft")["status"] == PAID


def test_free_app_without_listing_is_missing():
    web = FakeWeb({"com.acme.pay": play("Acmepay")}, {"u/opal": listing("Acme Travel", "au.acme")})
    found = web.resolve("acmepay", "NG")
    assert found["status"] == MISSING
    assert found["play_url"].endswith("id=com.acme.pay")


def test_retired_listing_is_not_proposed_as_new():
    """Uptodown: 404 = nunca hubo ficha; redirección a la categoría = se retiró."""
    temu = {"com.einnovation.temu": play("Temu: Shop Like a Billionaire", 10 ** 9)}
    assert FakeWeb(temu).resolve("temu")["status"] == MISSING
    assert FakeWeb(temu, pages={"temu": REDIRECTED + "https://en.uptodown.com/android/shopping"})\
        .resolve("temu")["status"] == RETIRED


def test_redirect_to_the_same_package_is_a_renamed_listing():
    web = FakeWeb({"com.new.name": play("New Name")}, {"https://old.en.uptodown.com/android":
                  listing("Old", "com.new.name")},
                  pages={"new-name": REDIRECTED + "https://old.en.uptodown.com/android"})
    web.uptodown_search = lambda query: []   # el buscador no la encuentra
    found = web.resolve("new name")
    assert (found["status"], found["uptodown_url"]) == (ON_UPTODOWN, "https://old.en.uptodown.com/android")


def test_listing_on_another_platform_is_noted():
    web = FakeWeb()
    web._get = lambda url, params=None, follow=True: "<html>" if url.endswith("/windows") else ""
    assert "para Windows, no para Android" in web.resolve("winrar")["note"]


def test_listing_without_download_counts_as_retired():
    web = FakeWeb({"com.supercell.clashofclans": play("Clash of Clans")},
                  pages={"clash-of-clans": "<html>ficha sin versión</html>"})
    found = web.resolve("clash of clans")
    assert found["status"] == RETIRED and "clash-of-clans" in found["uptodown_url"]


def test_play_impostor_does_not_hide_the_real_listing():
    web = FakeWeb({"com.apkpure.apps.games": play("APKPure", installs=50_000)},
                  {"u/apkpure": listing("APKPure", "com.apkpure.aegon", downloads=50_000_000)})
    found = web.resolve("apkpure")
    assert (found["status"], found["package"]) == (ON_UPTODOWN, "com.apkpure.aegon")


def test_exact_listing_beats_a_similar_play_app():
    """En India, "free fire" solo encuentra Free Fire MAX en Google Play."""
    web = FakeWeb({"com.dts.freefiremax": play("Free Fire MAX", 500_000_000)},
                  {"u/ff": listing("Free Fire", "com.dts.freefireth", 400_000_000),
                   "u/max": listing("Free Fire MAX", "com.dts.freefiremax")})
    assert web.resolve("free fire", "IN")["package"] == "com.dts.freefireth"


def test_tiny_app_with_the_same_name_is_not_sure():
    assert FakeWeb({"a.cort": play("Cort", 1_000)}).resolve("cort")["status"] == EXTERNAL
    assert FakeWeb({"a.xh": play("XuperHydra", 10_000)}).resolve("xuper hydra")["sure"] is False


def test_same_name_several_listings_is_ambiguous():
    web = FakeWeb({}, {"https://a.en.uptodown.com/android": listing("Moviebox", "a.a", 900_000),
                       "https://b.en.uptodown.com/android": listing("Moviebox", "b.b", 800_000)})
    assert web.resolve("moviebox")["status"] == AMBIGUOUS


def test_unrelated_search_results_are_not_a_match():
    web = FakeWeb({}, {"u/b": listing("Battleship Ultra", "x.y")})
    assert web.resolve("okbet")["status"] == EXTERNAL


def test_network_failure_is_not_absence():
    web = Resolver()
    web.session = MagicMock()
    web.session.get.return_value = MagicMock(status_code=429, text="")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("app_identity.time.sleep", lambda s: None)
        with pytest.raises(LookupFailed):
            web.resolve("acmepay")


def test_refresh_notices_new_and_removed_listings():
    known = {"status": MISSING, "package": "a.b", "play_url": "p", "name": "x", "sure": True}
    web = FakeWeb({"a.b": play("X")}, {"u/x": listing("X", "a.b", version="2.0")})
    assert web.refresh(known)["status"] == ON_UPTODOWN
    gone = {**known, "status": ON_UPTODOWN, "uptodown_url": "u/gone"}
    assert FakeWeb({"a.b": play("X")}).refresh(gone)["status"] == RETIRED


# =============================================================================
# Señales
# =============================================================================

def entity(key="acmepay", ages=range(10), country="NG", queries=None, first_seen="2026-08-01"):
    e = opp.Entity(key)
    e.names[key] += 1
    for q in queries or [key]:
        e.queries[q] += 1
    for a in ages:
        e.hits[a] += 2
        e.country_hits[country, a] += 2
        e.countries[a].add(country)
    e.first_seen = first_seen
    return e


TOTALS = opp.Volumes(Counter({(c, i): 100 for c in ("NG", "GH", "IN", "BR", "MX", "US", "WW") for i in range(28)}))


def test_variants_are_grouped():
    rows = [(DAYS[0], "TR", "minecraft apk indir", True, 1), (DAYS[0], "US", "minecraft", False, 2),
            (DAYS[1], "VN", "minecraft 1.21 apk", False, 1), (DAYS[0], "US", "apk", True, 5)]
    entities, totals = opp.build_entities(rows, {"minecraft": "2026-09-01"}, DAYS)
    assert list(entities) == ["minecraft"]
    e = entities["minecraft"]
    assert sum(e.hits.values()) == 4 and e.countries[0] == {"TR", "US"} and e.first_seen == "2026-09-01"
    assert totals.recent == Counter({"US": 7, "TR": 1, "VN": 1})


def test_growth_is_relative_to_scan_volume():
    """Si el monitor escanea el doble, nadie ha crecido."""
    e = entity(ages=())
    for a in range(28):
        e.country_hits["NG", a] = 20 if a < 7 else 10
    volumes = opp.Volumes(Counter({("NG", a): 2000 if a < 7 else 1000 for a in range(28)}))
    assert opp.metrics(e, volumes, DAYS)["growth"] == 1.0


def test_widening_one_country_does_not_affect_the_signals():
    """Alemania pasa de 2 a 40 filas al día: ni hunde a las demás ni llena de novedades."""
    rows = Counter({("NG", a): 100 for a in range(28)})
    before = opp.metrics(entity(), opp.Volumes(rows), DAYS)
    rows.update({("DE", a): 400 if a < 7 else 2 for a in range(28)})
    assert opp.metrics(entity(), opp.Volumes(rows), DAYS) == before
    german = entity(country="DE", ages=range(5), first_seen=DAYS[4])
    m = opp.metrics(german, opp.Volumes(rows), DAYS)
    assert (m["new"], m["growth"]) == (False, 1.0)


def test_monitor_gap_does_not_make_everything_new():
    days = ["2026-12-17", "2026-12-16"] + DAYS[:26]
    assert not opp.metrics(entity(ages=(0, 1), first_seen=DAYS[20]), TOTALS, days)["new"]
    assert opp.metrics(entity(ages=(0, 1), first_seen="2026-12-16"), TOTALS, days)["new"]


def test_persistent_beats_flash():
    flash = opp.metrics(entity(ages=(0,)), TOTALS, DAYS)
    steady = opp.metrics(entity(ages=range(6)), TOTALS, DAYS)
    assert opp.trend_score(steady) > opp.trend_score(flash)


# =============================================================================
# Registro de identidades
# =============================================================================

def test_known_names_are_not_searched_again():
    registry = {"acmepay": {"status": MISSING, "name": "acmepay", "checked": "2026-12-16"}}
    resolver = MagicMock()
    stats = opp.identify([entity()], registry, resolver, "2026-12-17")
    assert stats["checked"] == 0 and not resolver.method_calls
    opp.identify([entity()], registry, resolver, "2026-12-18")   # MISSING caduca a los 2 días
    resolver.resolve.assert_called_once()


def test_sure_names_are_refreshed_not_identified_again():
    registry = {"capcut": {"status": ON_UPTODOWN, "name": "capcut", "sure": True, "checked": "2026-12-01"}}
    resolver = MagicMock()
    resolver.refresh.return_value = {"status": ON_UPTODOWN}
    opp.identify([entity("capcut")], registry, resolver, "2026-12-17")
    resolver.refresh.assert_called_once()
    resolver.resolve.assert_not_called()


def test_lookups_stop_after_repeated_failures_and_keep_old_data():
    registry = {"app0": {"status": MISSING, "name": "app0", "checked": "2026-01-01"}}
    resolver = MagicMock()
    resolver.resolve.side_effect = LookupFailed("HTTP 429")
    stats = opp.identify([entity(f"app{i}") for i in range(20)], registry, resolver, "2026-12-17")
    assert stats == {"checked": 0, "failed": opp.MAX_FAILURES, "pending": 20 - opp.MAX_FAILURES}
    assert registry == {"app0": {"status": MISSING, "name": "app0", "checked": "2026-01-01"}}


def test_variants_inherit_the_sure_identity():
    registry = {
        "minecraft": {"name": "minecraft", "status": PAID, "sure": True, "package": "com.mojang.minecraftpe"},
        "minecraftbedrock": {"name": "minecraft bedrock", "status": EXTERNAL},
        "fb": {"name": "fb", "status": ON_UPTODOWN, "package": "com.facebook.katana"},
        "facebook": {"name": "facebook", "status": ON_UPTODOWN, "sure": True, "package": "com.facebook.katana"}}
    # Lo que solo comparte el nombre es otra cosa, aunque se relacione con la app
    proxy = entity("minecraftproxyserver")
    proxy.names = Counter({"minecraft proxy server": 1})
    assert len(opp.merge_variants({"minecraft": entity("minecraft"), proxy.key: proxy}, registry)) == 2
    assert opp.related_app("old minecraft proxy", opp.sure_names(registry)) == "minecraft"
    bedrock = opp.Entity("minecraftbedrock")
    bedrock.names["minecraft bedrock"] += 1
    bedrock.hits[0] = 5
    entities = {e.key: e for e in (bedrock, entity("minecraft", ages=(1,)), entity("fb"), entity("facebook"))}
    merged = opp.merge_variants(entities, registry)
    assert len(merged) == 2
    assert merged["minecraft"].name == "minecraft" and sum(merged["minecraft"].hits.values()) == 7


# =============================================================================
# Acciones
# =============================================================================

def action(identity, **kw):
    e = entity(**kw)
    item = opp.classify(e, {"sure": True, **identity}, opp.metrics(e, TOTALS, DAYS))
    return item and item["action"]


def test_actions():
    live = {"status": ON_UPTODOWN, "uptodown_version": "5.2.0", "uptodown_updated": "2026-12-10",
            "play_updated": "2026-12-11"}
    assert action({"status": MISSING, "installs": 50_000_000}) == opp.ADD
    assert action({"status": PAID}) is None
    assert action({"status": RETIRED}) == opp.REVIEW
    assert action({**live, "uptodown_updated": "2026-10-01"}) == opp.UPDATE
    assert action(live, ages=range(6)) == opp.BOOST              # solo esta semana: crece
    assert action(live, ages=range(28)) is None                  # demanda estable y ficha al día
    assert action({"status": EXTERNAL}, ages=range(28)) is None


@pytest.mark.parametrize("name,casino", [
    ("jlbet", True), ("phmacao", True), ("ck44", True), ("d9d9 game", True), ("mexlucky", True),
    ("youcine", False), ("kipas football", False), ("poppy playtime 5", False), ("ssstiktok", False)])
def test_casino_brands_only_among_the_unidentified(name, casino):
    assert opp.is_casino(entity(name), {"status": EXTERNAL, "sure": False}) is casino
    assert not opp.is_casino(entity(name), {"status": ON_UPTODOWN, "sure": True, "app_name": "X"})


def test_login_searches_reveal_a_casino():
    e = entity("pt gaming")
    assert not opp.is_casino(e, {"sure": False})
    e.intents["login"] = 10
    assert opp.is_casino(e, {"sure": False})


def test_rights_warning_lowers_priority():
    def add(app_name):
        e = entity(ages=range(10))
        return opp.classify(e, {"status": MISSING, "sure": True, "installs": 10 ** 7, "app_name": app_name},
                            opp.metrics(e, TOTALS, DAYS))
    assert "revisar derechos" in add("Yacine TV")["why"] and "derechos" not in add("Acmepay")["why"]
    assert add("Yacine TV")["score"] < add("Acmepay")["score"]


def test_requested_version_triggers_update():
    e = entity(ages=range(28))
    live = {"status": ON_UPTODOWN, "sure": True, "uptodown_version": "5.2.0"}
    for version, expected in (("5.3", opp.UPDATE), ("5.2", None), ("4.9", None), ("2026.1", None)):
        e.versions = Counter({version: 3})
        item = opp.classify(e, live, opp.metrics(e, TOTALS, DAYS))
        assert (item and item["action"]) == expected, version


def test_gambling_and_discarded_are_hidden():
    missing = {"status": MISSING, "installs": 10_000_000}
    assert action({**missing, "app_name": "SportyBet: Sports Betting"}) is None
    assert action({**missing, "decision": "Descartar, es spam"}) is None


# =============================================================================
# Correcciones del equipo en Sheets
# =============================================================================

def test_decision_from_either_tab_wins_over_the_stale_one():
    registry = {"acmepay": {"status": MISSING, "name": "acmepay", "decision": "pendiente"}}
    opp.apply_edits(registry, [{"Clave": "acmepay", "Decisión": "descartar"}],
                    [{"Clave": "acmepay", "Decisión": "pendiente"}])
    assert registry["acmepay"]["decision"] == "descartar"
    changed = opp.apply_edits(registry, [], [{"Clave": "acmepay", "Decisión": ""}])
    assert changed and registry["acmepay"]["decision"] == ""


def test_pinned_row_overrides_and_survives():
    registry = {}
    row = {"Nombre": "Magis TV", "Fijar": "sí", "Uptodown": "https://magis.en.uptodown.com/android",
           "Google Play": "", "Package": "com.magis"}
    assert opp.apply_edits(registry, [], [row])
    pinned = registry["magistv"]
    assert (pinned["status"], pinned["pinned"], pinned["package"]) == (ON_UPTODOWN, True, "com.magis")
    # Segunda lectura sin cambios: nada que guardar
    pinned["checked"] = "2026-12-17"
    assert not opp.apply_edits(registry, [], [{**row, "Clave": "magistv"}])
    # Se refresca, pero nunca se vuelve a identificar
    resolver = MagicMock()
    resolver.refresh.return_value = dict(pinned)
    opp.identify([entity("magistv")], registry, resolver, "2027-01-30")
    resolver.resolve.assert_not_called()
    assert registry["magistv"]["pinned"]


# =============================================================================
# De punta a punta con SQLite
# =============================================================================

@pytest.fixture
def db():
    database = TrendsDatabase()
    database._conn, database._connected, database._remote_only = sqlite3.connect(":memory:"), True, False
    database._sync = lambda: None
    database._create_tables()
    for i, day in enumerate(DAYS):
        rows = [("relleno diario apk", "US")] * 100
        if i < 8:
            rows += [("acmepay apk", "NG"), ("download acmepay app", "WW")]
        if i < 5:
            rows += [("bet365 casino apk", "BR")]
        database._conn.executemany(
            "INSERT INTO trends (timestamp, term, country_code, country_name, data_type, title)"
            " VALUES (?, 'apk', ?, '', 'queries_top', ?)",
            [(f"{day} 10:00:00", country, title) for title, country in rows])
    return database


def test_run_end_to_end(db):
    exporter = MagicMock()
    exporter.read_table.return_value = []
    web = FakeWeb({"com.acme.pay": play("Acmepay", 50_000_000)})
    items = opp.run(db, exporter, until=DAYS[0], resolver=web)
    assert [(o["action"], o["app"]) for o in items] == [(opp.ADD, "Acmepay")]
    assert db.load_registry()["acmepay"]["package"] == "com.acme.pay"
    tabs = {c.args[0]: c.args[1:] for c in exporter.write_table.call_args_list}
    for name in (opp.SHEET_OPPORTUNITIES, opp.SHEET_IDENTITIES, opp.SHEET_COUNTRIES):
        headers, rows = tabs[name]
        assert rows and all(len(r) == len(headers) for r in rows)


def test_decisions_written_during_the_run_are_not_lost(db):
    exporter = MagicMock()
    exporter.read_table.side_effect = [[], [], [{"Clave": "acmepay", "Decisión": "descartar"}], []]
    items = opp.run(db, exporter, until=DAYS[0], resolver=FakeWeb({"com.acme.pay": play("Acmepay")}))
    assert items == []
    assert db.load_registry()["acmepay"]["decision"] == "descartar"


# =============================================================================
# Digest
# =============================================================================

UNTIL = DAYS[0]


def fake_run(db, exporter=None):
    if exporter is None:
        exporter = MagicMock()
    exporter.read_table.return_value = []
    return opp.run(db, exporter, until=UNTIL, resolver=FakeWeb({"com.acme.pay": play("Acmepay", 50_000_000)}))


def test_daily_history_keeps_what_was_recommended_and_why(db):
    sheets = MagicMock()
    items = fake_run(db, sheets)
    rows = db.conn.execute("SELECT day, key, action, item_json FROM opportunity_history").fetchall()
    assert [(r[0], r[1], r[2]) for r in rows] == [(UNTIL, o["key"], o["action"]) for o in items]
    assert {"why", "growth", "days", "countries", "installs"} <= set(json.loads(rows[0][3]))
    fake_run(db, sheets)   # repetir el digest no duplica el día
    (_, headers, appended), = [c.args for c in sheets.append_table.call_args_list]
    assert len(appended) == len(items) and len(appended[0]) == len(headers)
    assert db.conn.execute("SELECT COUNT(*) FROM opportunity_history").fetchone()[0] == len(items)


def test_track_record_counts_what_lasted():
    alive, dead = entity("acmepay", range(5)), entity("flashapp", [20, 21])
    history = [("2026-11-01", "acmepay", "AÑADIR"), ("2026-11-01", "flashapp", "AÑADIR"),
               ("2026-11-05", "acmepay", "VIGILAR")]   # cuenta la primera recomendación
    record = opp.track_record(history, {e.key: e for e in (alive, dead)},
                              {"acmepay": {"status": ON_UPTODOWN}})
    assert record == {"AÑADIR": {"total": 2, "alive": 1, "added": 1}}


def test_country_ranking_includes_evergreen_apps_and_their_movement():
    def searched(key, hits):
        e = entity(key)
        e.country_hits = Counter({("NG", day): n for day, n in hits.items()})
        return e
    rising, steady = searched("acmepay", {1: 9, 20: 1}), searched("whatsapp", {1: 5, 20: 5})
    casino, new = searched("acmecasino", {1: 99}), searched("freshapp", {2: 1})
    casino.queries = Counter({"acme casino": 1})
    merged = {e.key: e for e in (rising, steady, casino, new)}
    rows = opp.country_ranking(merged, {"whatsapp": {"status": ON_UPTODOWN, "app_name": "WhatsApp"}})
    assert [(r[1], r[2], r[3]) for r in rows] == [(1, "acmepay", "▲ 1"), (2, "WhatsApp", "▼ 1"),
                                                  (3, "freshapp", "nueva")]


# --- Segunda revisión ---

def verdict(**kw):
    return {"key": "acmepay", "what": "app", "summary": "x", "sources": ["https://example.com"], **kw}


def test_review_queue_has_only_doubtful_names_once(db):
    fake_run(db)
    registry = db.load_registry()
    key = next(iter(registry))
    registry[key].update(status=EXTERNAL, sure=False)
    db.save_registry(registry)
    assert key in [q["key"] for q in review.pending(db, "2026-12-17", until=UNTIL)]
    review.apply(db, [verdict(key=key)], "2026-12-17")
    assert key not in [q["key"] for q in review.pending(db, "2026-12-17", until=UNTIL)]


@pytest.mark.parametrize("bad", [
    {"key": "nobody"}, {"what": "virus"}, {"summary": " "}, {"sources": []}, {"same_as": "nobody"},
    {"same_as": "acmepay"}])
def test_invalid_verdicts_are_rejected(bad):
    assert review.check(verdict(**bad), {"acmepay": {"status": EXTERNAL}})


def test_review_never_overrides_the_team():
    assert review.check(verdict(), {"acmepay": {"status": EXTERNAL, "pinned": True}})


def test_review_package_is_checked_before_saving(db):
    db.create_opportunity_tables()
    db.save_registry({"acmepay": {"name": "acmepay", "status": EXTERNAL, "checked": "2026-12-01"}})
    web = FakeWeb({"com.acme.pay": play("Acmepay")})
    assert review.apply(db, [verdict(package="com.fake")], "2026-12-17", web)["rejected"]
    review.apply(db, [verdict(package="com.acme.pay")], "2026-12-17", web)
    saved = db.load_registry()["acmepay"]
    assert (saved["status"], saved["package"], saved["review"]["day"]) == (MISSING, "com.acme.pay", "2026-12-17")


def test_review_discards_an_impostor_for_good(db):
    """La app de Google Play se llama igual, pero no es la que se busca."""
    fake = FakeWeb({"com.fake.acme": play("Acmepay")})
    exporter = MagicMock()
    exporter.read_table.return_value = []
    run = lambda: opp.run(db, exporter, until=UNTIL, resolver=fake)
    assert [o["action"] for o in run()] == [opp.ADD]
    review.apply(db, [verdict(wrong_app=True)], "2026-12-17", fake)
    saved = db.load_registry()["acmepay"]
    assert (saved["status"], saved.get("package")) == (EXTERNAL, None)
    db.save_registry({"acmepay": {**saved, "checked": "2026-01-01"}})   # caduca y se vuelve a buscar
    assert not [o for o in run() if o["action"] == opp.ADD]
    assert db.load_registry()["acmepay"]["status"] == EXTERNAL


def test_review_confirms_a_probable_identity(db):
    db.create_opportunity_tables()
    db.save_registry({"acmepay": {"name": "acmepay", "status": MISSING, "package": "com.acme.pay", "sure": False}})
    review.apply(db, [verdict(package="com.acme.pay")], "2026-12-17", FakeWeb())
    assert db.load_registry()["acmepay"]["sure"] is True


def test_review_changes_what_is_recommended():
    def result(**reviewed):
        identity = {"status": EXTERNAL, "name": "acmepay", "review": {"summary": "x", **reviewed}}
        e = entity(first_seen=DAYS[2], ages=range(4))
        return opp.classify(e, identity, opp.metrics(e, TOTALS, DAYS))
    assert result(what="generico") is None
    assert result(what="casino") is None
    official = result(what="app", official_url="https://acme.example")
    assert (official["action"], official["play_url"]) == (opp.ADD, "https://acme.example")
    assert result(what="app", official_url="https://acme.example", risk="malware")["action"] == opp.WATCH


def test_reviewed_alias_is_merged():
    registry = {"acmepay": {"name": "acmepay", "status": MISSING},
                "akmepay": {"name": "akmepay", "status": EXTERNAL, "review": {"what": "app", "same_as": "acmepay"}}}
    assert list(opp.merge_variants({k: entity(k) for k in registry}, registry)) == ["acmepay"]


def test_digest_shows_opportunities(db):
    items = opp.run(db, None, until=DAYS[0], resolver=FakeWeb({"com.acme.pay": play("Acmepay")}))
    data = {**digest._mock_digest_data(DAYS[0]), "opportunities": items}
    for app in data["new_apps"]:
        app["first_seen"] = DAYS[0]
    slack = str(digest.build_slack_digest_blocks(data))
    for text in (slack, digest.generate_digest_html(data), digest.generate_digest_markdown(data)):
        assert "Acmepay" in text and "Añadir a Uptodown" in text
    assert "Apps nuevas hoy" not in slack


def test_failure_does_not_break_the_digest(monkeypatch, caplog):
    monkeypatch.setattr(opp, "run", MagicMock(side_effect=RuntimeError("nombre de app secreto")))
    monkeypatch.setattr("google_sheets_exporter.GoogleSheetsExporter.connect", lambda self: True)
    monkeypatch.setattr("config.LOG_REPORT_CONTENT", False)
    assert digest.compute_opportunities(MagicMock(), DAYS[0]) is None
    assert "secreto" not in caplog.text
    digest.generate_digest_markdown({**digest._mock_digest_data(DAYS[0]), "new_apps": [], "opportunities": None})
