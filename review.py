"""
Segunda revisión: lo que el monitor no puede saber solo con fichas.

El digest identifica nombres contra Google Play y Uptodown. Este módulo prepara
la lista de nombres que ahí quedan en duda, para que una persona (o un agente)
los busque en la web, y guarda lo que concluya en el registro de identidades.

    python review.py pending --limit 40 --out cola.json
    python review.py apply veredictos.json

Nunca ejecutar en GitHub Actions: imprime nombres de apps y los logs son públicos.

Veredictos, una lista de objetos:
    key         clave de la cola (obligatoria)
    what        app | herramienta | web | casino | generico | desconocido
    summary     una frase: qué es y por qué se busca
    sources     direcciones que lo demuestran (no hacen falta con generico, desconocido,
                same_as o package, que se comprueba solo)
    package     la app concreta; se comprueba antes de guardarlo. Si es el que ya
                tenía el monitor, queda confirmado
    wrong_app   true si la app que ha encontrado el monitor no es la que se busca
                (imitaciones en Google Play, otra app que se llama igual)
    same_as     clave de la app de la que es solo otro nombre ("ff" → freefire)
    related_to  app con la que tiene relación siendo otra cosa
    official_url  web del autor, si es una app legítima que no está en Google Play
    risk        aviso para el equipo: sin derechos, malware...
"""
import argparse
import json
import logging
import sys
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

import opportunities as opp
from app_identity import AMBIGUOUS, EXTERNAL, MISSING, ON_UPTODOWN, LookupFailed, Resolver

logger = logging.getLogger(__name__)

KINDS = ("app", "herramienta", "web", "casino", "generico", "desconocido")
RETRY_DAYS = 60   # un "desconocido" se vuelve a mirar pasado este tiempo


def needs_review(identity: Optional[dict], today: str) -> bool:
    """Nombres dudosos que nadie ha mirado todavía."""
    if not identity or identity.get("pinned") or "descart" in (identity.get("decision") or "").lower():
        return False
    review = identity.get("review")
    if review:
        limit = (datetime.strptime(today, "%Y-%m-%d") - timedelta(days=RETRY_DAYS)).strftime("%Y-%m-%d")
        return review.get("what") == "desconocido" and review.get("day", "") <= limit
    # Lo que se va a proponer añadir se comprueba aunque el nombre encaje
    return identity.get("status") in (EXTERNAL, AMBIGUOUS, MISSING) or (
        identity.get("status") == ON_UPTODOWN and not identity.get("sure"))


def pending(db, today: str, limit: int = 40, until: Optional[str] = None) -> List[dict]:
    """Nombres por revisar, primero los que más se buscan."""
    until = until or (datetime.strptime(today, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
    days = db.get_data_days(until, opp.WINDOW, opp.MIN_ROWS_DAY)
    if not days:
        return []
    entities, totals = opp.build_entities(db.get_daily_queries(days[-1], until), db.get_first_seen(), days)
    opp.recall(entities, db.load_terms())
    registry = db.load_registry()
    sure = opp.sure_names(registry)
    merged = opp.merge_variants(entities, registry)
    queue = []
    for e in opp.candidates(merged, totals, days):
        identity = registry.get(e.key)
        if not needs_review(identity, today) or opp.is_casino(e, identity):
            continue
        m = opp.metrics(e, totals, days)
        queue.append({
            "key": e.key, "name": e.name, "status": identity["status"],
            "guess": identity.get("app_name", ""), "package": identity.get("package", ""),
            "installs": identity.get("installs", ""), "note": identity.get("note", ""),
            "related_to": opp.related_app(e.name, sure) or "",
            "queries": [q for q, _ in e.queries.most_common(5)],
            "countries": m["countries"], "days": m["days"], "new": m["new"], "growth": m["growth"],
        })
        if len(queue) >= limit:
            break
    return queue


def check(verdict: dict, registry: Dict[str, dict]) -> Optional[str]:
    """Motivo por el que un veredicto no se puede guardar, o None."""
    if verdict.get("key") not in registry:
        return "clave desconocida"
    if verdict.get("what") not in KINDS:
        return f"what debe ser uno de {', '.join(KINDS)}"
    if not (verdict.get("summary") or "").strip():
        return "falta summary"
    proved = verdict["what"] in ("generico", "desconocido") or any(
        verdict.get(k) for k in ("sources", "package", "same_as"))
    if verdict.get("wrong_app") and verdict.get("package") == registry[verdict["key"]].get("package"):
        return "wrong_app y package se contradicen"
    if not proved:
        return "faltan sources"
    same_as = verdict.get("same_as")
    if same_as and (same_as not in registry or same_as == verdict["key"]):
        return "same_as no existe en el registro"
    if registry[verdict["key"]].get("pinned"):
        return "fijada a mano por el equipo: no se toca"
    return None


def apply(db, verdicts: List[dict], today: str, resolver: Optional[Resolver] = None) -> dict:
    """
    Guarda los veredictos. Un package solo se acepta si existe de verdad en
    Google Play o en Uptodown.

    Returns:
        {"saved": [claves], "rejected": [(clave, motivo)]}
    """
    registry, resolver = db.load_registry(), resolver or Resolver()
    saved, rejected = {}, []
    for verdict in verdicts:
        problem = check(verdict, registry)
        if problem:
            rejected.append((verdict.get("key"), problem))
            continue
        key = verdict["key"]
        old = registry[key]
        review = {k: verdict[k] for k in ("what", "summary", "sources", "package", "same_as", "related_to",
                                       "official_url", "risk")
                  if verdict.get(k)}
        review["day"] = today
        identity = {**old, "review": review}
        package = review.get("package")
        kept = {k: old[k] for k in ("decision", "changes") if old.get(k)}
        if package and package == old.get("package"):
            identity["sure"] = True
        elif verdict.get("wrong_app") and old.get("package"):
            review["wrong_package"] = old["package"]
            identity = {"status": EXTERNAL, "sure": False, "name": old["name"], "checked": today,
                        **kept, "review": review}
        if package and package != old.get("package"):
            try:
                found = resolver.resolve_package(old["name"], package)
            except LookupFailed:
                rejected.append((key, "no se pudo comprobar el package: repetir"))
                continue
            if found["status"] == EXTERNAL:
                rejected.append((key, f"{package} no está ni en Google Play ni en Uptodown"))
                continue
            identity = {**found, **kept, "review": review, "name": old["name"], "checked": today}
        if identity["status"] != old["status"]:
            identity["changes"] = old.get("changes", []) + [[today, old["status"], identity["status"]]]
        registry[key] = saved[key] = identity
    if saved:
        db.save_registry(saved)
    return {"saved": list(saved), "rejected": rejected}


def main():
    parser = argparse.ArgumentParser(description="Revisión de nombres dudosos")
    commands = parser.add_subparsers(dest="command", required=True)
    listing = commands.add_parser("pending", help="nombres por revisar, en JSON")
    listing.add_argument("--limit", type=int, default=40)
    listing.add_argument("--out", help="fichero de salida (default: pantalla)")
    saving = commands.add_parser("apply", help="guarda una lista de veredictos")
    saving.add_argument("file")
    args = parser.parse_args()

    from database import TrendsDatabase
    db = TrendsDatabase()
    if not db.connect(remote_only=True):
        sys.exit("No se pudo conectar a Turso")
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if args.command == "pending":
        text = json.dumps(pending(db, today, args.limit), ensure_ascii=False, indent=1)
        if args.out:
            with open(args.out, "w", encoding="utf-8") as f:
                f.write(text)
        else:
            sys.stdout.reconfigure(encoding="utf-8")
            print(text)
    else:
        with open(args.file, encoding="utf-8") as f:
            result = apply(db, json.load(f), today)
        sys.stdout.reconfigure(encoding="utf-8")
        print(f"Guardados: {len(result['saved'])}")
        for key, problem in result["rejected"]:
            print(f"  RECHAZADO {key}: {problem}")


if __name__ == "__main__":
    main()
