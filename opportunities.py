"""
Oportunidades para el equipo de contenidos: qué apps añadir a Uptodown, qué
fichas potenciar y cuáles actualizar, según lo que buscan los usuarios.

Trends → entidades (todas las variantes de una app juntas) → identidad
(app_identity.py, guardada en la tabla app_registry) → acción y prioridad
→ pestañas "Oportunidades" e "Identidades" de Sheets + digest.

Las ventanas se cuentan en DÍAS CON DATOS, no en días de calendario: así un
parón del monitor no convierte en "nuevo" o "disparado" todo lo que vuelve.
"""
import json
import logging
import math
import re
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Dict, Iterable, List, Optional, Tuple

from app_identity import (AMBIGUOUS, EXTERNAL, MISSING, ON_UPTODOWN, PAID, RETIRED, LookupFailed,
                          Resolver, parse_query)

logger = logging.getLogger(__name__)

WINDOW = 28          # días con datos que se analizan
RECENT = 7           # "esta semana"
NEW_DAYS = 14        # vista por primera vez en estos últimos días con datos
MIN_ROWS_DAY = 100   # un día con menos filas no cuenta como día con datos
MAX_MINUTES = 40     # tope de consultas a Google Play y Uptodown por ejecución
MAX_FAILURES = 5     # fallos seguidos: nos bloquean o están caídos, no insistir

# Cada cuánto se vuelve a comprobar una identidad (días)
TTL_DAYS = {ON_UPTODOWN: 7, MISSING: 2, RETIRED: 30, PAID: 60, EXTERNAL: 7, AMBIGUOUS: 30}

ADD, BOOST, UPDATE, REVIEW, WATCH = "AÑADIR", "POTENCIAR", "ACTUALIZAR", "RETIRADA", "VIGILAR"
ACTIONS = (ADD, UPDATE, BOOST, REVIEW, WATCH)
ACTION_TITLES = {
    ADD: "➕ Añadir a Uptodown", UPDATE: "🔄 Actualizar ficha",
    BOOST: "🚀 Potenciar ficha", REVIEW: "🚫 Retiradas con demanda", WATCH: "👀 Vigilar (sin identificar)",
}

# Apuestas que no delatan su nombre en la búsqueda (SportyBet, Football.com)
_BETTING = re.compile(r"\b(betting|bets?|casino|slots?|lottery|poker|sportsbook)\b", re.I)

# Marcas de casino online: patrones demasiado amplios para una app conocida, así
# que solo se aplican a lo que no se ha podido identificar con seguridad
_CASINO_BRAND = re.compile(
    r"\b(ph\w+|\w{2,}ph|\w*bet\d*|\w+win\d*|\w*777\w*|[a-z]{1,4}\d{2,4}|\d{2,4}[a-z]{1,4}|"
    r"([a-z]\d){2}|\w*(lucky|gana|slot|jili|bingo|macao|jackpot)\w*)\b")

# Streaming y mods: a menudo sin derechos. Solo avisa, la decisión es editorial
_RIGHTS = re.compile(r"\b(\w*tv|iptv|\w*flix|movies?|pel[ií]culas?|series|(f[uú]tbol|pelota) libre|"
                     r"anime\w*|xuper\w*|gb|mods?|hack)\b", re.I)

SHEET_OPPORTUNITIES = "Oportunidades"
SHEET_IDENTITIES = "Identidades"
OPPORTUNITY_HEADERS = [
    "Acción", "App", "Prioridad", "Por qué", "Países", "Días activa (de 28)", "Crecimiento",
    "Instalaciones GP", "Piden", "Búsqueda más frecuente", "Google Play", "Uptodown",
    "Vista desde", "Decisión", "Clave"]
IDENTITY_HEADERS = ["Nombre", "Estado", "App", "Package", "Google Play", "Uptodown",
                    "Revisada", "Fijar", "Decisión", "Nota", "Clave"]


# =============================================================================
# 1. Señales
# =============================================================================

class Entity:
    """Todas las búsquedas de una misma app."""

    def __init__(self, key: str):
        self.key = key
        self.names: Counter = Counter()
        self.queries: Counter = Counter()
        self.countries: Dict[int, set] = defaultdict(set)   # antigüedad del día → países
        self.hits: Counter = Counter()                       # antigüedad del día → filas
        self.top_days: set = set()
        self.intents: Counter = Counter()
        self.versions: Counter = Counter()
        self.first_seen: Optional[str] = None

    @property
    def name(self) -> str:
        return self.names.most_common(1)[0][0]

    def absorb(self, other: "Entity"):
        self.names.update(other.names)
        self.queries.update(other.queries)
        self.hits.update(other.hits)
        self.intents.update(other.intents)
        self.versions.update(other.versions)
        self.top_days |= other.top_days
        for day, countries in other.countries.items():
            self.countries[day] |= countries
        dates = [d for d in (self.first_seen, other.first_seen) if d]
        self.first_seen = min(dates) if dates else None


def build_entities(rows: Iterable[tuple], first_seen: Dict[str, str],
                   days: List[str]) -> Tuple[Dict[str, Entity], Counter]:
    """
    Agrupa las búsquedas por app.

    Args:
        rows: (fecha, país, título, es_top, filas)
        first_seen: título → primera fecha en la BD
        days: días con datos, del más reciente al más antiguo

    Returns:
        (entidades por clave, filas totales por antigüedad del día)
    """
    age = {day: i for i, day in enumerate(days)}
    parsed, entities, totals = {}, {}, Counter()
    for day, country, title, is_top, count in rows:
        if day not in age:
            continue
        i = age[day]
        totals[i] += count
        if title not in parsed:
            parsed[title] = parse_query(title)
        query = parsed[title]
        if len(query.key) < 3 or query.key.isdigit():
            continue
        e = entities.setdefault(query.key, Entity(query.key))
        e.names[query.name] += count
        e.queries[title] += count
        e.countries[i].add(country)
        e.hits[i] += count
        if is_top:
            e.top_days.add(i)
        for intent in query.intents:
            e.intents[intent] += count
        for version in query.versions:
            e.versions[version] += count
    for title, day in first_seen.items():
        query = parsed.get(title) or parse_query(title)
        e = entities.get(query.key)
        if e and (e.first_seen is None or day < e.first_seen):
            e.first_seen = day
    return entities, totals


def metrics(e: Entity, totals: Counter, days: List[str]) -> dict:
    """Señales de una app. `growth` compara su cuota de esta semana con la de las 3 anteriores."""
    def total(counter, start, end):
        return sum(v for d, v in counter.items() if start <= d < end)
    recent, before = total(e.hits, 0, RECENT), total(e.hits, RECENT, WINDOW)
    rows_recent, rows_before = total(totals, 0, RECENT), total(totals, RECENT, WINDOW)
    expected = before * rows_recent / rows_before if rows_before else 0
    active = [d for d in e.hits if d < WINDOW]
    new_since = days[min(NEW_DAYS, len(days)) - 1] if days else ""
    return {
        "days": len(active),
        "days_recent": sum(d < RECENT for d in active),
        "top_days": sum(d < WINDOW for d in e.top_days),
        "countries": sorted(set().union(*(e.countries[d] for d in active)) if active else ()),
        # +3 en ambos lados: de 0 a 2 apariciones no es "crecer x3", es ruido
        "growth": round((recent + 3) / (expected + 3), 1),
        "new": bool(e.first_seen and e.first_seen >= new_since and len(days) > NEW_DAYS),
    }


def trend_score(m: dict) -> float:
    """
    0-70. Fuerza y solidez de la tendencia. La persistencia pesa más que nada
    porque es lo que mejor predice que siga viva: en ago-nov 2026, de las apps
    nuevas vistas un solo día quedaba el 12% a las 3-5 semanas; con 4+ días,
    más del 50%.
    """
    countries = len([c for c in m["countries"] if c != "WW"])
    return (min(m["days"], 10) / 10 * 25
            + min(m["top_days"], 7) / 7 * 15
            + min(countries, 5) / 5 * 15
            + min(max(math.log2(m["growth"]), 0), 2) / 2 * 15)


# =============================================================================
# 2. Identidades (tabla app_registry)
# =============================================================================

def is_casino(entity: Entity, identity: Optional[dict] = None) -> bool:
    from report_generator import CASINO_PATTERNS
    if any(CASINO_PATTERNS.search(q.lower()) for q in entity.queries):
        return True
    if not identity:
        return False
    if identity.get("category") == "GAME_CASINO" or _BETTING.search(identity.get("app_name") or ""):
        return True
    if identity.get("sure"):
        return False
    # Lo sin identificar que se busca con "login" o "register" es casi siempre un casino
    logins = entity.intents.get("login", 0) / max(sum(entity.hits.values()), 1)
    return logins >= 0.15 or bool(_CASINO_BRAND.search(entity.name))


def _is_stale(identity: Optional[dict], today: str) -> bool:
    if not identity or not identity.get("checked"):
        return True
    ttl = TTL_DAYS.get(identity["status"], 7)
    due = (datetime.strptime(identity["checked"], "%Y-%m-%d") + timedelta(days=ttl)).strftime("%Y-%m-%d")
    return due <= today


def identify(entities: List[Entity], registry: Dict[str, dict], resolver: Resolver, today: str,
             max_minutes: float = MAX_MINUTES, save=lambda identities: None) -> dict:
    """
    Completa `registry` para las entidades dadas, en orden de importancia.
    Los nombres ya identificados no se vuelven a buscar: si la identidad es
    segura solo se refrescan sus datos, y solo cuando caducan.

    Returns:
        {"checked", "failed", "pending"}
    """
    deadline = time.monotonic() + max_minutes * 60
    todo = [e for e in entities if _is_stale(registry.get(e.key), today)]
    stats = {"checked": 0, "failed": 0, "pending": 0}
    failures, batch = 0, {}
    for i, e in enumerate(todo):
        if failures >= MAX_FAILURES or time.monotonic() > deadline:
            stats["pending"] = len(todo) - i
            logger.warning(f"Identidades: quedan {stats['pending']} por comprobar "
                           f"({'fallos seguidos' if failures >= MAX_FAILURES else 'tope de tiempo'})")
            break
        old = registry.get(e.key) or {}
        by_country = Counter(c for countries in e.countries.values() for c in countries if c != "WW")
        country = by_country.most_common(1)[0][0] if by_country else "US"
        try:
            known = old.get("pinned") or (old.get("sure") and old.get("status") == ON_UPTODOWN)
            found = resolver.refresh(old, country) if known else resolver.resolve(e.name, country)
        except LookupFailed as error:
            failures += 1
            stats["failed"] += 1
            logger.warning(f"No se pudo comprobar una identidad: {error}")
            continue
        failures = 0
        kept = {k: old[k] for k in ("pinned", "decision") if old.get(k)}
        registry[e.key] = batch[e.key] = {**found, **kept, "name": e.name, "checked": today}
        stats["checked"] += 1
        if len(batch) >= 40:
            save(batch)
            batch = {}
    if batch:
        save(batch)
    return stats


def merge_variants(entities: Dict[str, Entity], registry: Dict[str, dict]) -> Dict[str, Entity]:
    """
    Junta las entidades que son la misma app: mismo package, o un nombre sin
    identificar que empieza por uno seguro ("minecraft bedrock" → minecraft).
    """
    sure = {registry[k]["name"]: k for k in registry
            if registry[k].get("sure") and registry[k].get("name") and len(k) >= 5}
    merged: Dict[str, Entity] = {}
    home: Dict[str, str] = {}   # package → clave principal
    for e in sorted(entities.values(), key=lambda e: -sum(e.hits.values())):
        identity = registry.get(e.key) or {}
        target = e.key
        if identity.get("status") in (None, EXTERNAL, AMBIGUOUS) and not identity.get("pinned"):
            words = e.name.split()
            for n in range(len(words) - 1, 0, -1):
                parent = sure.get(" ".join(words[:n]))
                if parent:
                    target = parent
                    break
        package = (registry.get(target) or {}).get("package")
        if package:
            target = home.setdefault(package, target)
        if target not in merged:
            merged[target] = Entity(target)
            # El nombre de una app es el suyo, no el de una variante que llegue antes
            if target != e.key:
                merged[target].names[registry[target]["name"]] += 10 ** 6
        merged[target].absorb(e)
    return merged


# =============================================================================
# 3. Acción y prioridad
# =============================================================================

def _version_tuple(text: str) -> tuple:
    return tuple(int(n) for n in re.findall(r"\d+", text or "")[:4])


def _requested_newer(e: Entity, current: str) -> Optional[str]:
    """Versión que piden los usuarios y que la ficha aún no tiene."""
    have = _version_tuple(current)
    for version, _ in e.versions.most_common(3):
        want = _version_tuple(version)
        # Numeraciones incomparables (2.713 frente a 0.35) o inventadas: fuera
        if have and want[0] - have[0] in (0, 1) and len(have) >= 2 and want > have[:len(want)]:
            return version
    return None


def _days_between(older: Optional[str], newer: Optional[str]) -> int:
    if not older or not newer:
        return 0
    return (datetime.strptime(newer, "%Y-%m-%d") - datetime.strptime(older, "%Y-%m-%d")).days


def classify(e: Entity, identity: Optional[dict], m: dict) -> Optional[dict]:
    """Acción recomendada para una app, o None si no hay nada que hacer."""
    identity = identity or {}
    status = identity.get("status")
    if "descart" in (identity.get("decision") or "").lower() or is_casino(e, identity):
        return None
    score, reasons = trend_score(m), []
    if m["new"]:
        reasons.append("nueva en las búsquedas")
    if m["growth"] >= 1.5:
        reasons.append(f"esta semana se busca x{m['growth']} más")
    asks_us = e.intents.get("uptodown", 0)
    if asks_us:
        reasons.append("la buscan con «uptodown»")

    if status == MISSING:
        action = ADD
        installs = identity.get("installs") or 0
        # 10K → 0 puntos, 100M → 25
        score += min(max(math.log10(max(installs, 1)) - 4, 0), 4) / 4 * 25
        reasons.insert(0, "está en Google Play y no hay rastro de ficha en Uptodown")
        if installs < 50_000:
            score -= 15
            reasons.append("muy pocas instalaciones")
    elif status == RETIRED and m["days"] >= 5:
        action = REVIEW
        reasons.insert(0, "su ficha está retirada: solo si el motivo ya no aplica")
    elif status == ON_UPTODOWN:
        wanted = _requested_newer(e, identity.get("uptodown_version"))
        behind = _days_between(identity.get("uptodown_updated"), identity.get("play_updated"))
        if wanted or behind >= 21:
            action = UPDATE
            # Una ficha casi sin descargas no es lo que buscan, aunque se llame igual
            score += 15 if (identity.get("uptodown_downloads") or 0) >= 10_000 else -15
            if behind >= 21:
                reasons.insert(0, f"Google Play va {behind} días por delante de la ficha")
            if wanted:
                reasons.insert(0, f"piden la {wanted} y la ficha tiene la {identity['uptodown_version']}")
        elif m["growth"] >= 1.5 and m["days_recent"] >= 3 or m["new"] or asks_us:
            action = BOOST
            score += 10
        else:
            return None
    elif status in (EXTERNAL, AMBIGUOUS) and (m["new"] or m["growth"] >= 2 or asks_us) and m["days"] >= 3:
        action = WATCH
        reasons.insert(0, "varias apps posibles" if status == AMBIGUOUS
                       else "no está en Google Play ni en Uptodown")
    else:
        return None
    if asks_us:
        score += 10
    if action in (ADD, WATCH) and _RIGHTS.search(f"{e.name} {identity.get('app_name') or ''}"):
        score -= 15
        reasons.append("⚠ revisar derechos")
    if identity.get("note"):
        reasons.append(identity["note"])
    if not identity.get("sure") and action in (ADD, UPDATE, BOOST):
        reasons.append("identidad probable: confírmala")
    return {
        "key": e.key, "action": action, "app": identity.get("app_name") or e.name,
        "score": max(min(round(score), 100), 0), "why": "; ".join(reasons), **m,
        "installs": identity.get("installs") or "",
        "intents": [i for i, _ in e.intents.most_common(3) if i != "uptodown"],
        "query": e.queries.most_common(1)[0][0],
        "play_url": identity.get("play_url", ""), "uptodown_url": identity.get("uptodown_url", ""),
        "first_seen": e.first_seen or "", "decision": identity.get("decision", ""),
    }


def candidates(entities: Dict[str, Entity], totals: Counter, days: List[str]) -> List[Entity]:
    """Entidades que merece la pena identificar, de más a menos sólidas."""
    from report_generator import ReportGenerator
    generic = ReportGenerator()
    scored = []
    for e in entities.values():
        m = metrics(e, totals, days)
        if m["days"] < (2 if m["new"] else 3) or is_casino(e) or generic._is_generic_term(e.name):
            continue
        scored.append((trend_score(m), e))
    return [e for _, e in sorted(scored, key=lambda pair: -pair[0])]


def rank(entities: Dict[str, Entity], registry: Dict[str, dict], totals: Counter,
         days: List[str]) -> List[dict]:
    found = []
    for e in merge_variants(entities, registry).values():
        m = metrics(e, totals, days)
        if m["days"] >= 2 and e.key in registry:
            item = classify(e, registry[e.key], m)
            if item:
                found.append(item)
    return sorted(found, key=lambda o: (ACTIONS.index(o["action"]), -o["score"]))


# =============================================================================
# 4. Hojas de cálculo
# =============================================================================

def _cell(row: dict, header: str) -> str:
    return str(row.get(header) or "").strip()


def apply_edits(registry: Dict[str, dict], opportunities: List[dict], identities: List[dict]) -> Dict[str, dict]:
    """
    Aplica lo que el equipo haya escrito en las dos pestañas.

    - Decisión (cualquiera de las dos): "descartar" oculta la app para siempre.
    - Fijar = sí (Identidades): manda lo que ponga la fila, el monitor no la toca.

    Returns:
        Las identidades cambiadas
    """
    changed = {}
    before = {key: identity.get("decision") or "" for key, identity in registry.items()}
    for row in opportunities + identities:
        key, decision = _cell(row, "Clave"), _cell(row, "Decisión")
        # Cuenta la celda que ha cambiado; la otra pestaña aún tiene el valor viejo
        if key in registry and decision != before[key]:
            registry[key]["decision"] = decision
            changed[key] = registry[key]
    for row in identities:
        key = _cell(row, "Clave") or parse_query(_cell(row, "Nombre")).key
        pinned = _cell(row, "Fijar").lower() in ("sí", "si", "s", "x", "yes", "true")
        if not key:
            continue
        old = registry.get(key) or {}
        if not pinned:
            if old.get("pinned"):
                old.update(pinned=False, checked="")  # se vuelve a identificar sola
                changed[key] = old
            continue
        play, uptodown = _cell(row, "Google Play"), _cell(row, "Uptodown")
        in_url = re.search(r"[?&]id=([\w.]+)", play)
        package = in_url.group(1) if in_url else _cell(row, "Package")
        if old.get("pinned") and (old.get("play_url") or "", old.get("uptodown_url") or "",
                                  old.get("package") or "") == (play, uptodown, package):
            continue
        status = ON_UPTODOWN if uptodown else (
            PAID if _cell(row, "Estado") == PAID else MISSING if package else EXTERNAL)
        registry[key] = changed[key] = {
            "name": _cell(row, "Nombre"), "status": status, "app_name": _cell(row, "App"),
            "package": package, "play_url": play, "uptodown_url": uptodown, "sure": True,
            "pinned": True, "decision": old.get("decision") or _cell(row, "Decisión"), "checked": ""}
    return changed


def opportunity_rows(items: List[dict]) -> List[list]:
    return [[o["action"], o["app"], o["score"], o["why"], ", ".join(o["countries"]), o["days"],
             o["growth"], o["installs"], ", ".join(o["intents"]), o["query"], o["play_url"],
             o["uptodown_url"], o["first_seen"], o["decision"], o["key"]] for o in items]


def identity_rows(registry: Dict[str, dict]) -> List[list]:
    order = [ON_UPTODOWN, MISSING, RETIRED, PAID, AMBIGUOUS, EXTERNAL]
    items = sorted(registry.items(), key=lambda kv: (
        not kv[1].get("pinned"), order.index(kv[1]["status"]) if kv[1]["status"] in order else 9, kv[0]))
    return [[i.get("name", ""), i["status"], i.get("app_name", ""), i.get("package", ""),
             i.get("play_url", ""), i.get("uptodown_url", ""), i.get("checked", ""),
             "sí" if i.get("pinned") else "", i.get("decision", ""), i.get("note", ""), key]
            for key, i in items]


# =============================================================================
# 5. Secciones del digest
# =============================================================================

DIGEST_CAPS = {ADD: 10, UPDATE: 5, BOOST: 8, REVIEW: 3, WATCH: 5}


def digest_sections(items: List[dict]) -> List[Tuple[str, List[dict], int]]:
    """[(título, apps a mostrar, total)] por acción, sin las vacías."""
    sections = []
    for action in ACTIONS:
        group = [o for o in items if o["action"] == action]
        if group:
            sections.append((ACTION_TITLES[action], group[:DIGEST_CAPS[action]], len(group)))
    return sections


# =============================================================================
# 6. Orquestación
# =============================================================================

def run(db, exporter=None, until: Optional[str] = None, resolver: Optional[Resolver] = None,
        max_minutes: float = MAX_MINUTES) -> List[dict]:
    """
    Calcula las oportunidades y las publica en Sheets.

    Args:
        db: TrendsDatabase conectada
        exporter: GoogleSheetsExporter conectado (sin él no se publica ni se leen decisiones)
        until: último día a analizar, YYYY-MM-DD (default: ayer, el último completo)
    """
    now = datetime.now(timezone.utc)
    until = until or (now - timedelta(days=1)).strftime("%Y-%m-%d")
    days = db.get_data_days(until, WINDOW, MIN_ROWS_DAY)
    if not days:
        logger.warning("Oportunidades: no hay días con datos")
        return []
    entities, totals = build_entities(db.get_daily_queries(days[-1], until), db.get_first_seen(), days)
    registry = db.load_registry()

    def read_edits():
        changed = exporter and apply_edits(registry, exporter.read_table(SHEET_OPPORTUNITIES),
                                           exporter.read_table(SHEET_IDENTITIES))
        if changed:
            db.save_registry(changed)
            logger.info(f"Aplicadas {len(changed)} correcciones del equipo")

    read_edits()
    todo = candidates(entities, totals, days)
    stats = identify(todo, registry, resolver or Resolver(), now.strftime("%Y-%m-%d"),
                     max_minutes, db.save_registry)
    read_edits()  # otra vez: lo escrito durante las consultas se perdería al publicar
    items = rank(entities, registry, totals, days)
    counts = Counter(o["action"] for o in items)
    logger.info(f"Oportunidades: {len(entities)} apps, {len(todo)} candidatas, {stats}, {dict(counts)}")

    if exporter:
        exporter.write_table(SHEET_OPPORTUNITIES, OPPORTUNITY_HEADERS, opportunity_rows(items))
        exporter.write_table(SHEET_IDENTITIES, IDENTITY_HEADERS, identity_rows(registry))
    return items
