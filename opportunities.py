"""
Oportunidades para el equipo de contenidos: qué apps añadir a Uptodown, qué
fichas potenciar y cuáles actualizar, según lo que buscan los usuarios.

Trends → entidades (todas las variantes de una app juntas) → identidad
(app_identity.py, guardada en la tabla app_registry) → acción y prioridad
→ pestañas "Oportunidades" e "Identidades" de Sheets + digest.

Las ventanas se cuentan en DÍAS CON DATOS, no en días de calendario: así un
parón del monitor no convierte en "nuevo" o "disparado" todo lo que vuelve.
"""
import logging
import math
import re
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Dict, Iterable, List, Optional, Tuple

import term_history
from app_identity import (AMBIGUOUS, EXTERNAL, MISSING, ON_UPTODOWN, PAID, RETIRED, SAME_NAME, LookupFailed,
                          Resolver, parse_query)

logger = logging.getLogger(__name__)

WINDOW = 28          # días con datos que se analizan
RECENT = 7           # "esta semana"
NEW_DAYS = 14        # vista por primera vez en estos últimos días con datos
MIN_ROWS_DAY = 100   # un día con menos filas no cuenta como día con datos
MAX_MINUTES = 40     # tope de consultas a Google Play y Uptodown por ejecución
MAX_FAILURES = 5     # fallos seguidos: nos bloquean o están caídos, no insistir

# Cada cuánto se vuelve a comprobar una identidad (días)
TTL_DAYS = {ON_UPTODOWN: 7, MISSING: 2, RETIRED: 30, PAID: 60, EXTERNAL: 14, AMBIGUOUS: 30}

ADD, BOOST, UPDATE, REVIEW, WATCH = "AÑADIR", "POTENCIAR", "ACTUALIZAR", "DESACTIVADA", "VIGILAR"
ACTIONS = (ADD, UPDATE, BOOST, REVIEW, WATCH)
ACTION_TITLES = {
    ADD: "➕ Añadir a Uptodown", UPDATE: "🔄 Actualizar ficha",
    BOOST: "🚀 Potenciar ficha", REVIEW: "🚫 Desactivadas con demanda", WATCH: "👀 Vigilar (sin identificar)",
}

# Restos de búsquedas que no nombran una app
GENERIC_KEYS = {"store", "pro", "lite", "android", "apps", "playstore", "google", "game", "games", "video",
                "movie", "videos", "juegos", "maker", "installer", "mod", "premium", "editor"}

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
SHEET_COUNTRIES = "Países"
SHEET_HISTORY = "Historial"
COUNTRY_TOP = 25     # apps por país
OPPORTUNITY_HEADERS = [
    "Acción", "App", "Prioridad", "Por qué", "Países", "Días activa (de 28)", "Crecimiento",
    "Instalaciones GP", "Piden", "Versiones", "Búsqueda más frecuente", "Google Play", "Uptodown",
    "Vista desde", "Revisión", "Decisión", "Clave"]
COUNTRY_HEADERS = ["País", "Puesto", "App", "Evolución", "Días activa (de 7)", "Estado", "Versiones",
                   "Búsqueda más frecuente", "Google Play", "Uptodown"]
HISTORY_HEADERS = ["Día", "Acción", "App", "Prioridad", "Por qué", "Países", "Días activa (de 28)",
                   "Crecimiento", "Nueva", "Clave"]
IDENTITY_HEADERS = ["Nombre", "Estado", "App", "Package", "Google Play", "Uptodown",
                    "Revisada", "Fijar", "Decisión", "Nota", "Revisión", "Primera vez", "Última vez",
                    "Días vista", "Mejor mes", "Países", "Búsqueda más frecuente", "Clave"]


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
        self.country_hits: Counter = Counter()               # (país, antigüedad del día) → filas
        self.top_days: set = set()
        self.intents: Counter = Counter()
        self.versions: Counter = Counter()
        self.first_seen: Optional[str] = None
        self.past: set = set()                               # todos los días en que se ha visto

    @property
    def name(self) -> str:
        return self.names.most_common(1)[0][0]

    def absorb(self, other: "Entity"):
        self.names.update(other.names)
        self.queries.update(other.queries)
        self.hits.update(other.hits)
        self.country_hits.update(other.country_hits)
        self.intents.update(other.intents)
        self.versions.update(other.versions)
        self.top_days |= other.top_days
        self.past |= other.past
        for day, countries in other.countries.items():
            self.countries[day] |= countries
        dates = [d for d in (self.first_seen, other.first_seen) if d]
        self.first_seen = min(dates) if dates else None


class Volumes:
    """
    Filas recogidas por país esta semana y en las tres anteriores.

    Todo se compara dentro de cada país: si se amplía o falla la recogida en uno,
    las apps de los demás no suben ni bajan por ello. Un país del que antes se
    recogía mucho menos no es comparable: allí todo parecería nuevo.
    """

    def __init__(self, rows: Counter):
        self.recent, self.before = Counter(), Counter()
        for (country, day), count in rows.items():
            if day < RECENT:
                self.recent[country] += count
            elif day < WINDOW:
                self.before[country] += count
        self.comparable = {c for c, n in self.before.items() if n >= self.recent[c] and n > 0}


def build_entities(rows: Iterable[tuple], first_seen: Dict[str, str],
                   days: List[str]) -> Tuple[Dict[str, Entity], Volumes]:
    """
    Agrupa las búsquedas por app.

    Args:
        rows: (fecha, país, título, es_top, filas)
        first_seen: título → primera fecha en la BD
        days: días con datos, del más reciente al más antiguo

    Returns:
        (entidades por clave, filas recogidas por país)
    """
    age = {day: i for i, day in enumerate(days)}
    parsed, entities, totals = {}, {}, Counter()
    for day, country, title, is_top, count in rows:
        if day not in age:
            continue
        i = age[day]
        totals[country, i] += count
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
        e.country_hits[country, i] += count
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
    return entities, Volumes(totals)


def recall(entities: Dict[str, Entity], memory: Dict[str, Dict[str, dict]]):
    """Añade a cada app lo que se recuerda de ella de antes de la ventana."""
    for e in entities.values():
        e.past = set(term_history.active_days(memory.get(e.key)))
        if e.past:
            e.first_seen = min(e.past | ({e.first_seen} if e.first_seen else set()))


def _back_since(e: Entity, active: List[int], days: List[str]) -> str:
    """Última vez que se vio antes de volver estos días, o "" si no es un regreso."""
    if len(days) < WINDOW or not active or max(active) >= NEW_DAYS:
        return ""
    return max((d for d in e.past if d < days[-1]), default="")


def metrics(e: Entity, volumes: Volumes, days: List[str]) -> dict:
    """Señales de una app. `growth` compara su cuota de esta semana con la de las 3 anteriores."""
    recent, expected = 0, 0.0
    for (country, day), hits in e.country_hits.items():
        if country not in volumes.comparable or day >= WINDOW:
            continue
        if day < RECENT:
            recent += hits
        else:
            expected += hits * volumes.recent[country] / volumes.before[country]
    active = [d for d in e.hits if d < WINDOW]
    new_since = days[min(NEW_DAYS, len(days)) - 1] if days else ""
    return {
        "days": len(active),
        "days_recent": sum(d < RECENT for d in active),
        "top_days": sum(d < WINDOW for d in e.top_days),
        "countries": sorted(set().union(*(e.countries[d] for d in active)) if active else ()),
        # +3 en ambos lados: de 0 a 2 apariciones no es "crecer x3", es ruido
        "growth": round((recent + 3) / (expected + 3), 1),
        "new": bool(e.first_seen and e.first_seen >= new_since and len(days) > NEW_DAYS
                    and any(c in volumes.comparable for c, _ in e.country_hits)),
        "back_since": _back_since(e, active, days),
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
    if identity and identity.get("review"):  # alguien lo ha mirado: manda sobre los patrones
        return identity["review"].get("what") == "casino"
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
    if not identity or not identity.get("checked") or identity["status"] not in TTL_DAYS:
        return True
    ttl = TTL_DAYS[identity["status"]]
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
            reviewed = (old.get("review") or {}).get("package")
            if old.get("pinned") or (old.get("sure") and old.get("status") == ON_UPTODOWN):
                found = resolver.refresh(old, country)
            elif reviewed:
                found = resolver.resolve_package(e.name, reviewed, country)
            else:
                found = resolver.resolve(e.name, country)
                if found.get("package") and found["package"] == (old.get("review") or {}).get("wrong_package"):
                    found = {"status": EXTERNAL, "sure": False}
        except LookupFailed as error:
            failures += 1
            stats["failed"] += 1
            logger.warning(f"No se pudo comprobar una identidad: {error}")
            continue
        failures = 0
        kept = {k: old[k] for k in ("pinned", "decision", "review", "changes") if old.get(k)}
        if old.get("status") and old["status"] != found["status"]:
            kept["changes"] = old.get("changes", []) + [[today, old["status"], found["status"]]]
        registry[e.key] = batch[e.key] = {**found, **kept, "name": e.name, "checked": today}
        stats["checked"] += 1
        if len(batch) >= 40:
            save(batch)
            batch = {}
    if batch:
        save(batch)
    return stats


# Lo único que se puede añadir al nombre de una app sin que pase a ser otra cosa.
# "free fire max" es otra app y "free fire proxy server" una herramienta de terceros.
_SAME_APP = {"global", "app", "game", "pe", "bedrock", "pocket", "edition", "messenger", "terbaru",
             "quoc te", "lengkap", "pocket edition", "bedrock edition", "full version"}


def sure_names(registry: Dict[str, dict]) -> Dict[str, str]:
    """Nombres inequívocos → clave."""
    return {i["name"]: k for k, i in registry.items() if i.get("sure") and i.get("name") and len(k) >= 5}


def related_app(name: str, sure: Dict[str, str]) -> Optional[str]:
    """Nombre seguro más largo contenido en otro: "free fire proxy server pro" → "free fire"."""
    words = name.split()
    for size in range(len(words) - 1, 0, -1):
        for start in range(len(words) - size + 1):
            part = " ".join(words[start:start + size])
            if part in sure:
                return part
    return None


def merge_variants(entities: Dict[str, Entity], registry: Dict[str, dict]) -> Dict[str, Entity]:
    """
    Junta las entidades que son la misma app: mismo package, la misma según la
    revisión (`same_as`), o un nombre seguro más un añadido que no lo cambia
    ("minecraft bedrock"). Con cualquier otro añadido es algo distinto.
    """
    sure = sure_names(registry)
    merged: Dict[str, Entity] = {}
    home: Dict[str, str] = {}   # package → clave principal
    for e in sorted(entities.values(), key=lambda e: -sum(e.hits.values())):
        identity = registry.get(e.key) or {}
        target = e.key
        same_as = (identity.get("review") or {}).get("same_as")
        if same_as in registry:
            target = same_as
        elif identity.get("status") in (None, EXTERNAL, AMBIGUOUS) and not identity.get("pinned"):
            parent = related_app(e.name, sure)
            if parent and e.name.startswith(parent + " ") and e.name[len(parent) + 1:] in _SAME_APP:
                target = sure[parent]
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
    review = identity.get("review") or {}
    if review.get("what") == "generico":
        return None
    score, reasons = trend_score(m), []
    if m["new"]:
        reasons.append("nueva en las búsquedas")
    elif m["back_since"]:
        reasons.append(f"vuelve: no aparecía desde el {m['back_since']}")
    if m["growth"] >= 1.5:
        reasons.append(f"esta semana se busca x{m['growth']} más")
    asks_us = e.intents.get("uptodown", 0)
    if asks_us:
        reasons.append("la buscan con «uptodown»")

    if status == EXTERNAL and review.get("official_url") and not review.get("risk"):
        action = ADD
        score += 10
        reasons.insert(0, "no está en Google Play ni en Uptodown, pero tiene web oficial")
    elif status == MISSING and review.get("risk"):
        action = WATCH
        reasons.insert(0, "está en Google Play y no en Uptodown")
    elif status == MISSING:
        action = ADD
        installs = identity.get("installs") or 0
        # 10K → 0 puntos, 100M → 25
        score += min(max(math.log10(max(installs, 1)) - 4, 0), 4) / 4 * 25
        reasons.insert(0, "está en Google Play y " + (
            "su package no está en Uptodown" if SAME_NAME in (identity.get("note") or "")
            else "no hay rastro de ficha en Uptodown"))
        if installs < 50_000:
            score -= 15
            reasons.append("muy pocas instalaciones")
    elif status == RETIRED and m["days"] >= 5:
        action = REVIEW
        if not identity.get("note"):
            reasons.insert(0, "su ficha está desactivada (DMCA u otro motivo)")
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
    if review.get("risk"):
        score -= 15
        reasons.append(f"⚠ {review['risk']}")
    elif action in (ADD, WATCH) and not review and _RIGHTS.search(f"{e.name} {identity.get('app_name') or ''}"):
        score -= 15
        reasons.append("⚠ revisar derechos")
    if identity.get("note"):
        reasons.append(identity["note"])
    related = review.get("related_to") or identity.get("related")
    if related:
        reasons.append(f"relacionada con {related}, pero es otra cosa")
    if not identity.get("sure") and action in (ADD, UPDATE, BOOST):
        reasons.append("identidad probable: confírmala")
    return {
        "key": e.key, "action": action, "app": identity.get("app_name") or e.name,
        "score": max(min(round(score), 100), 0), "why": "; ".join(reasons), **m,
        "installs": identity.get("installs") or "",
        "intents": [i for i, _ in e.intents.most_common(3) if i != "uptodown"],
        "versions": [v for v, _ in e.versions.most_common(3)],
        "query": e.queries.most_common(1)[0][0],
        "play_url": identity.get("play_url") or review.get("official_url", ""),
        "uptodown_url": identity.get("uptodown_url", ""),
        "review": review_text(identity),
        "related": related or "",
        "first_seen": e.first_seen or "", "decision": identity.get("decision", ""),
    }


def candidates(entities: Dict[str, Entity], totals: Volumes, days: List[str]) -> List[Entity]:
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


def rank(merged: Dict[str, Entity], registry: Dict[str, dict], totals: Volumes,
         days: List[str]) -> List[dict]:
    found = []
    sure = sure_names(registry)
    for e in merged.values():
        m = metrics(e, totals, days)
        if m["days"] >= 2 and e.key in registry:
            identity = registry[e.key]
            if not identity.get("sure"):
                identity = {**identity, "related": related_app(e.name, sure)}
            item = classify(e, identity, m)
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


def review_kind(identity: Optional[dict]) -> str:
    return ((identity or {}).get("review") or {}).get("what", "")


def review_text(identity: dict) -> str:
    """"herramienta: promete ..." — lo que concluyó la segunda revisión."""
    review = identity.get("review") or {}
    return f"{review['what']}: {review.get('summary', '')}" if review else ""


class Known:
    """Qué es un término según lo que ya está guardado, sin consultar nada fuera."""

    LABELS = {ON_UPTODOWN: "en Uptodown", MISSING: "no está en Uptodown", RETIRED: "desactivada en Uptodown",
              PAID: "de pago", AMBIGUOUS: "varias apps posibles",
              EXTERNAL: "no está en Google Play ni en Uptodown"}

    def __init__(self, registry: Dict[str, dict]):
        self.registry = registry
        self.sure = sure_names(registry)

    def describe(self, name: str) -> dict:
        """{"text": qué es, "url": su ficha}; vacíos si no se sabe nada."""
        query = parse_query(name)
        name, identity = query.name, self.registry.get(query.key) or {}
        same_as = self.registry.get((identity.get("review") or {}).get("same_as"))
        parent = related_app(name, self.sure)
        if same_as:
            identity = same_as
        elif not identity and parent and name.startswith(parent + " ") and name[len(parent) + 1:] in _SAME_APP:
            identity = self.registry[self.sure[parent]]
        review = identity.get("review") or {}
        parts = [self.LABELS.get(identity.get("status"), "")]
        app = identity.get("app_name", "")
        if app and app.lower() != name.lower():
            parts.append(app if identity.get("sure") else f"¿{app}?")
        parts.append(review_text(identity))
        related = review.get("related_to") or ("" if identity.get("sure") or identity.get("pinned") else parent)
        if related:
            parts.append(f"relacionada con {related}, pero es otra cosa")
        if review.get("risk"):
            parts.append(f"⚠ {review['risk']}")
        if identity.get("decision"):
            parts.append(f"decisión: {identity['decision']}")
        return {"text": " · ".join(p for p in parts if p),
                "url": identity.get("uptodown_url") or identity.get("play_url") or review.get("official_url", "")}


def opportunity_rows(items: List[dict]) -> List[list]:
    return [[o["action"], o["app"], o["score"], o["why"], ", ".join(o["countries"]), o["days"],
             o["growth"], o["installs"], ", ".join(o["intents"]),
             ", ".join(o["versions"]), o["query"], o["play_url"],
             o["uptodown_url"], o["first_seen"], o["review"], o["decision"], o["key"]] for o in items]


def identity_rows(registry: Dict[str, dict], memory: Dict[str, Dict[str, dict]]) -> List[list]:
    def life(key):
        t = term_history.totals(memory.get(key))
        return [t["first"], t["last"], t["days"], t["best_month"], ", ".join(t["countries"]),
                t["query"]] if t else [""] * 6

    order = [ON_UPTODOWN, MISSING, RETIRED, PAID, AMBIGUOUS, EXTERNAL]
    items = sorted(registry.items(), key=lambda kv: (
        not kv[1].get("pinned"), order.index(kv[1]["status"]) if kv[1]["status"] in order else 9, kv[0]))
    return [[i.get("name", ""), i["status"], i.get("app_name", ""), i.get("package", ""),
             i.get("play_url", ""), i.get("uptodown_url", ""), i.get("checked", ""),
             "sí" if i.get("pinned") else "", i.get("decision", ""), i.get("note", ""),
             review_text(i), *life(key), key]
            for key, i in items]


# =============================================================================
# 5. Lo más buscado por país
# =============================================================================

def country_ranking(merged: Dict[str, Entity], registry: Dict[str, dict]) -> List[list]:
    """
    Filas de la pestaña Países: las apps más buscadas en cada país en los últimos
    7 días con datos, también las de siempre, y cómo han cambiado de puesto
    frente a las tres semanas anteriores. Sin apuestas.
    """
    recent, before = defaultdict(Counter), defaultdict(Counter)
    active = defaultdict(set)
    for e in merged.values():
        if is_casino(e, registry.get(e.key)) or e.key in GENERIC_KEYS \
                or review_kind(registry.get(e.key)) == "generico":
            continue
        for (country, day), hits in e.country_hits.items():
            if day < RECENT:
                recent[country][e.key] += hits
                active[country, e.key].add(day)
            elif day < WINDOW:
                before[country][e.key] += hits
    rows = []
    for country in sorted(recent):
        old = {key: i for i, (key, _) in enumerate(before[country].most_common(), 1)}
        for position, (key, _) in enumerate(recent[country].most_common(COUNTRY_TOP), 1):
            e, identity = merged[key], registry.get(key) or {}
            if not before[country]:
                change = "sin datos previos"
            elif key not in old:
                change = "nueva"
            else:
                moved = old[key] - position
                change = f"▲ {moved}" if moved > 0 else f"▼ {-moved}" if moved < 0 else "="
            rows.append([country, position, identity.get("app_name") or e.name, change,
                         len(active[country, key]), identity.get("status", "sin comprobar"),
                         ", ".join(v for v, _ in e.versions.most_common(2)),
                         e.queries.most_common(1)[0][0], identity.get("play_url", ""),
                         identity.get("uptodown_url", "")])
    return rows


def history_rows(day: str, items: List[dict]) -> List[list]:
    return [[day, o["action"], o["app"], o["score"], o["why"], ", ".join(o["countries"]), o["days"],
             o["growth"], "sí" if o["new"] else "", o["key"]] for o in items]


def track_record(history: List[tuple], entities: Dict[str, Entity], registry: Dict[str, dict]) -> dict:
    """
    Acierto de las recomendaciones pasadas, por acción.

    Returns:
        {acción: {"total", "alive" (se siguen buscando esta semana), "added" (ya en Uptodown)}}
    """
    first = {}
    for day, key, action in sorted(history):
        first.setdefault(key, action)
    record = {}
    for key, action in first.items():
        r = record.setdefault(action, {"total": 0, "alive": 0, "added": 0})
        e = entities.get(key)
        r["total"] += 1
        r["alive"] += bool(e and sum(d < RECENT for d in e.hits) >= 2)
        r["added"] += (registry.get(key) or {}).get("status") == ON_UPTODOWN
    return record


# =============================================================================
# 6. Secciones del digest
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
# 7. Orquestación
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
    db.create_opportunity_tables()
    memory = term_history.update(db, now.strftime("%Y-%m-%d"))
    recall(entities, memory)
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
    merged = merge_variants(entities, registry)
    items = rank(merged, registry, totals, days)
    repeated = bool(db.load_history(until, until))
    db.save_history(until, items)
    if len(days) == WINDOW:
        # De hace 2 a 4 semanas con datos: ya se puede saber si duraron
        record = track_record(db.load_history(days[-1], days[WINDOW // 2]), merged, registry)
        for action, r in record.items():
            logger.info(f"Acierto {action}: {r['alive']}/{r['total']} se siguen buscando, "
                        f"{r['added']} están en Uptodown")
    counts = Counter(o["action"] for o in items)
    logger.info(f"Oportunidades: {len(entities)} apps, {len(todo)} candidatas, {stats}, {dict(counts)}")

    if exporter:
        exporter.write_table(SHEET_OPPORTUNITIES, OPPORTUNITY_HEADERS, opportunity_rows(items))
        exporter.write_table(SHEET_IDENTITIES, IDENTITY_HEADERS, identity_rows(registry, memory))
        exporter.write_table(SHEET_COUNTRIES, COUNTRY_HEADERS, country_ranking(merged, registry))
        if not repeated:
            exporter.append_table(SHEET_HISTORY, HISTORY_HEADERS, history_rows(until, items))
    return items
