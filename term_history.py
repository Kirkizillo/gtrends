"""
Memoria permanente de cada término: cuándo se ha buscado, dónde y cómo.

La tabla `trends` se vacía a los 180 días; esto no caduca. Guarda un resumen por
término y mes (tabla `term_history`), así que si algo vuelve a buscarse un año
después no pasa por nuevo y sus datos siguen ahí. Qué ES cada término está en
`app_registry`, con la misma clave.

    python term_history.py show "free fire proxy server pro"   # todo lo que sabemos
    python term_history.py rebuild                             # rehacerlo desde Sheets

NO ejecutar en GitHub Actions: muestra nombres de apps y los logs son públicos.
"""
import argparse
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Dict, Iterable, List, Optional

from app_identity import parse_query


def summarize(rows: Iterable[tuple]) -> Dict[str, Dict[str, dict]]:
    """
    Resume búsquedas por término y mes.

    Args:
        rows: (fecha, país, título, es_top, filas), como TrendsDatabase.get_daily_queries

    Returns:
        {clave: {"2026-03": {name, days, hits, countries, queries, versions}}}
    """
    parsed, groups = {}, defaultdict(lambda: defaultdict(Counter))
    for day, country, title, _, count in rows:
        if title not in parsed:
            parsed[title] = parse_query(title)
        query = parsed[title]
        if len(query.key) < 3 or query.key.isdigit():
            continue
        g = groups[query.key, day[:7]]
        g["names"][query.name] += count
        g["days"][int(day[8:10])] += count
        g["countries"][country] += count
        g["queries"][title] += count
        for version in query.versions:
            g["versions"][version] += count
    top = lambda counter, n=None: sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))[:n]
    result: Dict[str, Dict[str, dict]] = defaultdict(dict)
    for (key, month), g in groups.items():
        result[key][month] = {
            "name": top(g["names"], 1)[0][0], "days": sorted(g["days"]), "hits": sum(g["days"].values()),
            "countries": dict(top(g["countries"])), "queries": [q for q, _ in top(g["queries"], 3)],
            "versions": [v for v, _ in top(g["versions"], 3)],
        }
    return dict(result)


def changed(new: Dict[str, Dict[str, dict]], old: Dict[str, Dict[str, dict]]) -> Dict[str, Dict[str, dict]]:
    """Lo que hay que escribir: los meses nuevos o distintos de lo guardado."""
    diff = {key: {m: data for m, data in months.items() if (old.get(key) or {}).get(m) != data}
            for key, months in new.items()}
    return {key: months for key, months in diff.items() if months}


def update(db, today: str) -> Dict[str, Dict[str, dict]]:
    """
    Pone al día el mes en curso y el anterior, y devuelve la memoria completa.
    Se rehacen enteros desde `trends`: repetirlo, o perder unos días, no descuadra nada.
    """
    memory = db.load_terms()
    last_month = (datetime.strptime(today[:8] + "01", "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-01")
    diff = changed(summarize(db.get_daily_queries(last_month, today)), memory)
    db.save_terms(diff)
    for key, months in diff.items():
        memory.setdefault(key, {}).update(months)
    return memory


def active_days(months: Optional[Dict[str, dict]]) -> List[str]:
    """Todos los días en los que se ha visto un término, en orden."""
    return sorted(f"{month}-{day:02d}" for month, data in (months or {}).items() for day in data["days"])


def totals(months: Optional[Dict[str, dict]]) -> dict:
    """Resumen de toda la vida de un término."""
    days = active_days(months)
    if not days:
        return {}
    countries, queries = Counter(), Counter()
    for data in months.values():
        countries.update(data["countries"])
        queries.update({q: data["hits"] for q in data["queries"][:1]})
    return {"first": days[0], "last": days[-1], "days": len(days),
            "best_month": max(sorted(months), key=lambda m: len(months[m]["days"])),
            "countries": [c for c, _ in countries.most_common()],
            "query": queries.most_common(1)[0][0]}


# =============================================================================
def card(name: str, db) -> str:
    """Todo lo que sabemos de un término, en texto."""
    import opportunities as opp
    key = parse_query(name).key
    registry, months = db.load_registry(), db.load_terms(key).get(key, {})
    identity, t = registry.get(key) or {}, totals(months)
    lines = [f"{identity.get('name') or name}  (clave: {key})"]
    lines.append(f"  Qué es: {opp.Known(registry).describe(name)['text'] or 'sin identificar todavía'}")
    for label, field in (("App", "app_name"), ("Package", "package"), ("Google Play", "play_url"),
                         ("Uptodown", "uptodown_url"), ("Comprobado", "checked"), ("Nota", "note"),
                         ("Decisión", "decision")):
        if identity.get(field):
            lines.append(f"  {label}: {identity[field]}")
    for day, before, after in identity.get("changes", []):
        lines.append(f"  Cambio de estado el {day}: {before} → {after}")
    review = identity.get("review")
    if review:
        lines.append(f"  Revisión del {review.get('day')}: {opp.review_text(identity)}")
        lines += [f"    fuente: {s}" for s in review.get("sources", [])]
        if review.get("risk"):
            lines.append(f"    aviso: {review['risk']}")
    if t:
        lines.append(f"  Visto {t['days']} días, del {t['first']} al {t['last']}; mejor mes: {t['best_month']}")
        for month in sorted(months):
            m = months[month]
            lines.append(f"    {month}: {len(m['days'])} días · {', '.join(list(m['countries'])[:8])} · "
                         f"{' / '.join(m['queries'])}")
    else:
        lines.append("  No ha aparecido nunca en Trends")
    advice = db.load_term_advice(key)
    if advice:
        lines.append("  Recomendaciones:")
        lines += [f"    {day}: {action} ({score})" for day, action, score in advice[-10:]]
    return "\n".join(lines)


def sheet_rows(exporter) -> Iterable[tuple]:
    """Histórico completo de Sheets, en el formato de get_daily_queries."""
    for tab in ("Related_Queries_Top", "Related_Queries_Rising"):
        for row in exporter.spreadsheet.worksheet(tab).get("A2:E"):
            if len(row) == 5 and len(row[0]) == 19 and row[0][4] == "-" and row[4].strip():
                yield row[0][:10], row[2], row[4], tab.endswith("Top"), 1


def main():
    parser = argparse.ArgumentParser(description="Memoria de términos")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("show", help="todo lo que sabemos de un término").add_argument("name")
    commands.add_parser("rebuild", help="rehacer la memoria con todo el histórico de Sheets")
    args = parser.parse_args()

    from database import TrendsDatabase
    db = TrendsDatabase()
    if not db.connect(remote_only=True):
        sys.exit("No se pudo conectar a Turso")
    db.create_opportunity_tables()
    sys.stdout.reconfigure(encoding="utf-8")
    if args.command == "show":
        print(card(args.name, db))
        return
    from google_sheets_exporter import GoogleSheetsExporter
    exporter = GoogleSheetsExporter()
    if not exporter.connect():
        sys.exit("No se pudo conectar a Google Sheets")
    new = summarize(sheet_rows(exporter))
    if not new:
        sys.exit("Sheets no ha devuelto datos: no se toca nada")
    db.replace_terms(new)
    update(db, datetime.now(timezone.utc).strftime("%Y-%m-%d"))
    print(f"Guardados {len(new)} términos, {sum(map(len, new.values()))} resúmenes mensuales")


if __name__ == "__main__":
    main()
