"""
Identidad de las apps: de una búsqueda ("minecraft apk indir 2026") a una app
concreta, con su package, su ficha de Google Play y su ficha de Uptodown.

1. parse_query() limpia la búsqueda y separa la INTENCIÓN (versión antigua, PC,
   mod, "uptodown"...) del NOMBRE.
2. Resolver.resolve() identifica el nombre. La prueba fuerte es el package
   (nombre → Google Play → package → Uptodown), como en el proyecto `soft`:
   el buscador de Uptodown es difuso y siempre devuelve algo, así que un
   resultado solo vale si coincide el package o, en apps que no están en
   Google Play, el nombre exacto y sin ambigüedad.

El resultado se guarda en la tabla app_registry (ver opportunities.py): un
nombre identificado no se vuelve a buscar hasta que caduca.
"""
import difflib
import html
import logging
import re
import time
import unicodedata
from datetime import datetime
from typing import Dict, List, NamedTuple, Optional, Set

import requests

logger = logging.getLogger(__name__)

# Estados de una identidad
ON_UPTODOWN = "en_uptodown"    # tiene ficha
MISSING = "falta"              # gratis en Google Play y sin rastro de ficha en Uptodown
RETIRED = "desactivada"        # tuvo ficha y ya no (DMCA, petición del autor...) o está sin descarga
PAID = "de_pago"               # de pago en Google Play: no se puede publicar
EXTERNAL = "externa"           # ni en Google Play ni en Uptodown (APK de terceros o ruido)
AMBIGUOUS = "ambigua"          # varias apps posibles: decide una persona

# =============================================================================
# 1. Búsqueda → nombre + intención
# =============================================================================

# Cirílico que se usa como latino ("vidmatе" con е cirílica es la variante más buscada)
_HOMOGLYPHS = str.maketrans("аеорсухіАЕОРСУХ", "aeopcyxiAEOPCYX")

_INTENTS = [(name, re.compile(pattern)) for name, pattern in (
    ("uptodown", r"\bup ?to ?down\b"),
    ("version antigua", r"\b(old(er)? version|versi(on|ones) (antigua|anterior)(es)?|versi lama|"
                        r"eski surum|versao antiga|antigua|antiga)\b"),
    ("ultima version", r"\b(latest( version)?|new version|newest|update[ds]?|ultima versi?on|"
                       r"ultima versao|nueva version|son surum|guncel|atualizad[oa]|"
                       r"actualizad[oa]|versi terbaru|terbaru|новая версия|последняя версия)\b"),
    ("mod", r"\b(mod(ded|s)?( menu)?|hack(ed)?|hile(li)?|unlocked|unlimited|cracked|"
            r"desbloquead[oa]|todo desbloqueado|premium|kilitsiz|взлом)\b"),
    ("pc", r"\b((for|para) )?(pc|windows( \d+)?|laptop|bilgisayar)\b"),
    ("ios", r"\b(ios|iphone|ipad|ipa)\b"),
    ("tv", r"\b((for|para) )?(smart tv|android tv|fire ?stick|fire tv|tv box)\b"),
    ("login", r"\b(log ?in|sign ?in|register|registration|password reset|daftar)\b"),
)]
_VERSION = re.compile(r"\bv?(\d+(?:\.\d+){1,4})\b")
_YEAR = re.compile(r"\b20[12]\d\b")
_STORES = re.compile(
    r"\b(uptodown|up to down|apkpure|apkmirror|aptoide|apkcombo|malavida|mediafire|liteapks?|"
    r"apkmody|modyolo|apkdone|apkvision|mundoperfecto|getmodsapk|an1|google play( store)?|"
    r"play store|app store)\b")
_STOP = re.compile(
    r"\b(apks?|xapk|apps?|aplicativos?|aplicacion|aplikasi|uygulama(si)?|application|"
    r"downloads?|descargar|descarga|baixar|unduh|indir|yukle|install|instalar|free|gratis|"
    r"ucretsiz|for|para|de|do|on|from|android|mobile|version|versi|versao|surum|official|"
    r"oficial|original|file|full|latest|tieng viet|tai|ve|com|net|www|link|anti blokir|"
    r"how to|como|no|all new|new|скачать|на|андроид|бесплатно)\b"
    r"|ดาวน์โหลด|โหลด|แอ[ปพ]|ฟรี|应用|下载")
# Nombres que contienen palabras que se eliminan
_PROTECTED = {"free fire": "freefire", "no mans sky": "nomanssky"}


class Query(NamedTuple):
    name: str            # "minecraft" ("" si la búsqueda no nombra nada)
    intents: Set[str]
    versions: List[str]

    @property
    def key(self) -> str:
        """Clave sin espacios: "movie box" y "moviebox" son la misma app."""
        return self.name.replace(" ", "")


def fold(text: str) -> str:
    """Minúsculas, sin acentos y con homoglifos cirílicos pasados a latino."""
    words = text.lower().strip().split()
    words = [w.translate(_HOMOGLYPHS)
             if re.search("[a-z]", w) and re.search("[а-яі]", w) else w for w in words]
    text = " ".join(words).replace("ı", "i").replace("đ", "d")
    if re.search("[฀-๿]", text):  # en tailandés las marcas son parte de la letra
        return text
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def parse_query(query: str) -> Query:
    """Separa una búsqueda en nombre de app, intenciones y versiones pedidas."""
    text = re.sub(r"\bapk (pure|mirror|combo)\b", r"apk\1", fold(query))
    text = re.sub(r"\bhappy ?mods?\b", "happymod", text)
    for name, token in _PROTECTED.items():
        text = re.sub(rf"\b{name}\b", token, text)

    intents = {name for name, pattern in _INTENTS if pattern.search(text)}
    versions = _VERSION.findall(text)

    for _, pattern in _INTENTS:
        text = pattern.sub(" ", text)
    text = _YEAR.sub(" ", _VERSION.sub(" ", text))
    without_store = _STORES.sub(" ", text)
    if re.sub(r"[\W_]", "", _STOP.sub(" ", without_store)):
        text = without_store  # "apkpure apk" a secas sí busca la tienda: conserva su nombre
    text = _STOP.sub(" ", re.sub(r"[.\-_|:/]", " ", text))
    text = re.sub(r"\s+", " ", re.sub(r"[^\w\s&+]", " ", text)).strip()
    for name, token in _PROTECTED.items():
        text = text.replace(token, name)
    return Query(text, intents, versions)


# =============================================================================
# 2. Comparación de nombres
# =============================================================================

# Palabras corrientes que también son el nombre de alguna app menor: solo se
# aceptan si la app es enorme ("chess" → Chess.com; "guide" → nadie)
GENERIC_NAMES = {
    "guide", "football", "futbol", "videos", "video", "juegos", "games", "game", "music",
    "musica", "lite", "pure", "happy", "delta", "camera", "photo", "movie", "movies", "film",
    "chess", "car parking", "browser", "downloader", "editor", "player", "radio", "news",
    "bank", "casino", "bingo", "live", "tv", "live tv", "chat", "store", "launcher", "keyboard",
    "plus", "pro", "max", "beta", "start", "time", "weather", "calculator", "scanner",
}
GENERIC_MIN_INSTALLS = 50_000_000
_GUIDE = re.compile(r"\b(guide|guia|tips|walkthrough|wallpapers?|stickers)\b")
ALIASES = {"gta": "grand theft auto"}
# "chrome" es Google Chrome, no Chrome Beta
VENDORS = ("google ", "microsoft ", "garena ", "adobe ", "samsung ")
# Con menos instalaciones, un nombre idéntico puede ser casualidad o un imitador
SURE_INSTALLS, MIN_INSTALLS = 100_000, 5_000


def norm_title(title: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s&+]", " ", fold(title))).strip()


def title_match(name: str, title: str) -> Optional[str]:
    """Cómo coincide un nombre buscado con el título de una app: exact, prefix, typo o None."""
    full = norm_title(title)
    if _GUIDE.search(full) and not _GUIDE.search(name):
        return None  # "BlueStacks For Android [GUIDE]" no es BlueStacks
    short = norm_title(re.split(r"\s*[:：(|–—]\s*|\s+-\s+", title)[0])
    names = {name}
    first, _, rest = name.partition(" ")
    if first in ALIASES:
        names.add(f"{ALIASES[first]} {rest}".strip())
    titles = {full, short} | {short[len(v):] for v in VENDORS if short.startswith(v)}
    titles = {t.replace(" ", "") for t in titles}
    if any(n.replace(" ", "") in titles for n in names):
        return "exact"
    for n in names:
        # Una palabra corta suelta es el principio de demasiados títulos ("super")
        if (" " in n or len(n) >= 6) and (full + " ").startswith(n + " "):
            return "prefix"
    if len(name) >= 6 and difflib.SequenceMatcher(None, name, short).ratio() >= 0.88:
        return "typo"
    return None


def parse_installs(text: str) -> int:
    """'100M+' → 100000000"""
    m = re.match(r"([\d.,]+)\s*([KMB]?)", text or "")
    if not m:
        return 0
    return int(float(m.group(1).replace(",", "")) * {"": 1, "K": 1e3, "M": 1e6, "B": 1e9}[m.group(2)])


def parse_date(text: str) -> Optional[str]:
    """'Dec 16, 2026' → '2026-12-16'"""
    try:
        return datetime.strptime((text or "").strip(), "%b %d, %Y").strftime("%Y-%m-%d")
    except ValueError:
        return None


# =============================================================================
# 3. Consultas a Google Play y Uptodown (páginas públicas)
# =============================================================================

SAME_NAME = "hay una ficha con ese nombre y otro package, comprueba si es la misma"
REDIRECTED = "<redirect>"


class LookupFailed(Exception):
    """No se pudo comprobar. No es lo mismo que "no está"."""


class Resolver:
    """Identifica nombres. Una instancia por ejecución (sesión y caché en memoria)."""

    PAUSE = 0.5
    HEADERS = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:120.0) Gecko/20100101 Firefox/120.0",
        "Accept-Language": "en-US,en;q=0.8",
    }

    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update(self.HEADERS)
        self.requests_made = 0
        self._cache: Dict[tuple, str] = {}

    def _get(self, url: str, params: dict = None, follow: bool = True) -> str:
        """
        GET con reintentos. '' si la página no existe. LookupFailed si no hay respuesta.
        Con follow=False, una redirección devuelve REDIRECTED + la dirección de destino.
        """
        key = (url, follow, tuple(sorted((params or {}).items())))
        if key in self._cache:
            return self._cache[key]
        error = ""
        for attempt in range(3):
            if attempt:
                time.sleep(3 * attempt)
            self.requests_made += 1
            try:
                resp = self.session.get(url, params=params, timeout=20, allow_redirects=follow)
            except requests.RequestException as e:
                error = type(e).__name__
                continue
            time.sleep(self.PAUSE)
            if not follow and resp.status_code in (301, 302, 308):
                self._cache[key] = REDIRECTED + resp.headers.get("location", "")
                return self._cache[key]
            if resp.status_code == 404:
                self._cache[key] = ""
                return ""
            if resp.status_code == 200:
                self._cache[key] = resp.text
                return resp.text
            error = f"HTTP {resp.status_code}"
        raise LookupFailed(f"{url.split('/')[2]}: {error}")

    # --- Google Play ---

    def play_search(self, name: str, country: str) -> List[str]:
        page = self._get("https://play.google.com/store/search",
                         {"q": name, "c": "apps", "hl": "en", "gl": country.lower()})
        if not page:
            raise LookupFailed("play.google.com: búsqueda vacía")
        return list(dict.fromkeys(re.findall(r"/store/apps/details\?id=([\w.]+)", page)))

    def play_app(self, package: str, country: str) -> Optional[dict]:
        """Datos de Google Play, o None si no está publicada en ese país."""
        page = self._get("https://play.google.com/store/apps/details",
                         {"id": package, "hl": "en", "gl": country.lower()})
        if not page:
            return None

        def find(pattern):
            m = re.search(pattern, page)
            return html.unescape(m.group(1)).strip() if m else ""
        title = find(r"<h1[^>]*>(?:<span[^>]*>)?([^<]+)")
        if not title:
            return None
        price = find(r'"price":"([^"]*)"')
        return {
            "title": title,
            "installs": parse_installs(find(r">([\d.,]+[KMB]?\+)</div><div[^>]*>Downloads")),
            "updated": parse_date(find(r"Updated on</div><div[^>]*>([^<]+)")),
            "category": find(r'"applicationCategory":"([^"]+)'),
            "paid": price not in ("", "0", "0.0", "0.00"),
        }

    # --- Uptodown ---

    def uptodown_search(self, query: str) -> List[dict]:
        page = self._get("https://en.uptodown.com/android/search", {"query": query})
        pattern = r'<a\s+href="(https?://[^"]+\.uptodown\.com/android)"[^>]*>\s*<h2[^>]*>(.*?)</h2>'
        return [{"name": html.unescape(re.sub(r"<[^>]+>", "", name)).strip(), "url": url}
                for url, name in re.findall(pattern, page, re.S)]

    def uptodown_app(self, url: str) -> dict:
        page = self._get(url)
        text = re.sub(r"<script.*?</script>|<style.*?</style>", "", page, flags=re.S)
        text = html.unescape(re.sub(r"(\s*\|\s*)+", "|", re.sub(r"<[^>]+>", "|", text)))

        def field(label):
            m = re.search(rf"\|{label}\|([^|]+)\|", text)
            return m.group(1).strip() if m else ""
        return {
            "package": field("Package Name"),
            "downloads": int(re.sub(r"\D", "", field("Downloads")) or 0),
            "updated": parse_date(field("Date")),
            "version": field("Get the latest version"),
        }

    def uptodown_by_package(self, package: str) -> Optional[dict]:
        for result in self.uptodown_search(package)[:3]:
            app = self.uptodown_app(result["url"])
            if app["package"].lower() == package.lower():
                return {**result, **app}
        return None

    def other_platforms(self, name: str) -> str:
        """'Windows', 'Mac', 'Windows y Mac' o '' según dónde tenga ficha, además de Android."""
        slug = re.sub(r"[\W_]+", "-", name).strip("-")
        if not re.fullmatch(r"[a-z0-9-]{2,63}", slug):
            return ""
        found = []
        for platform in ("windows", "mac"):
            page = self._get(f"https://{slug}.en.uptodown.com/{platform}", follow=False)
            if page and not page.startswith(REDIRECTED):
                found.append(platform.capitalize())
        return " y ".join(found)

    def uptodown_by_address(self, names: List[str], package: str = "") -> Optional[dict]:
        """
        Ficha por su dirección (nombre.en.uptodown.com), que es donde se ve si la
        hubo: una que nunca existió da 404; una retirada redirige a su categoría.

        Returns:
            {"url", ...datos} si existe, {"retired": True, "to": destino} si redirige o no
            tiene descarga, None si nunca existió
        """
        slugs = [re.sub(r"[\W_]+", "-", fold(n)).strip("-") for n in names]
        retired = None
        for slug in dict.fromkeys(s for s in slugs if re.fullmatch(r"[a-z0-9-]{2,63}", s)):
            url = f"https://{slug}.en.uptodown.com/android"
            page = self._get(url, follow=False)
            if page.startswith(REDIRECTED):
                target = page[len(REDIRECTED):]
                # A otra ficha: puede ser la misma app con otro nombre (lo dirá el package)
                # o un desvío; a una categoría: desactivada
                if re.match(r"https?://(?!en\.)[^/]+\.uptodown\.com/android", target):
                    app = self.uptodown_app(target)
                    if app["package"] and app["package"].lower() == (package or "").lower():
                        return {"url": target, "name": slug, **app}
                retired = retired or {"retired": True, "to": target}
            elif page:
                self._cache[(url, True, ())] = page  # la misma página: no pedirla otra vez
                app = self.uptodown_app(url)
                if app["package"] or app["version"]:
                    return {"url": url, "name": slug, **app}
                retired = {"retired": True, "url": url}  # la ficha sigue, pero sin descarga
        return retired

    # --- Identificación ---

    def _find_on_play(self, name: str, country: str) -> Optional[dict]:
        rank = {"exact": 0, "prefix": 1, "typo": 2}
        best = None
        # Si el país no da el nombre exacto se prueba en US: en India "free fire"
        # solo encuentra Free Fire MAX, y en Vietnam "roblox" es Roblox VN
        for where in dict.fromkeys((country, "US")):
            for package in self.play_search(name, where)[:3]:
                app = self.play_app(package, where)
                how = app and title_match(name, app["title"])
                # "port" o "cort" no buscan la app de 5.000 instalaciones que se llama así
                minimum = 1_000_000 if how != "exact" else MIN_INSTALLS if " " in name else SURE_INSTALLS
                if not how or app["installs"] < minimum:
                    continue
                if name in GENERIC_NAMES and (how != "exact" or app["installs"] < GENERIC_MIN_INSTALLS):
                    continue
                if best is None or rank[how] < rank[best["match"]]:
                    best = {**app, "package": package, "match": how}
            if best and best["match"] == "exact":
                break
        return best

    def resolve(self, name: str, country: str = "US") -> dict:
        """
        Identifica un nombre de app ya limpio (parse_query().name).

        Returns:
            dict con status y, según el caso, app_name, package, installs, play_url,
            play_updated, category, uptodown_url, uptodown_version, uptodown_updated,
            uptodown_downloads, sure (True si la identidad no admite dudas) y note.

        Raises:
            LookupFailed si alguna web no respondió: no se puede concluir nada.
        """
        country = "US" if country == "WW" else country
        play = self._find_on_play(name, country)
        if play:
            return self._from_play(name, play)
        found = self._find_on_uptodown(name)
        if found["status"] == EXTERNAL and name not in GENERIC_NAMES:
            address = self.uptodown_by_address([name])
            if address and address.get("retired"):
                return {"sure": False, **self._retired_fields(address)}
            platforms = self.other_platforms(name)
            if platforms:
                found["note"] = f"Está en Uptodown para {platforms}, no para Android"
        return found

    def resolve_package(self, name: str, package: str, country: str = "US") -> dict:
        """Como resolve(), cuando ya se sabe el package (lo ha encontrado la revisión)."""
        for where in dict.fromkeys(("US" if country == "WW" else country, "US")):
            play = self.play_app(package, where)
            if play:
                return self._from_play(name, {**play, "package": package, "match": "exact"})
        listing = self.uptodown_by_package(package)
        if listing:
            return {"status": ON_UPTODOWN, "app_name": listing["name"], "package": package,
                    "sure": True, **self._listing_fields(listing)}
        return {"status": EXTERNAL, "sure": False, "package": package}

    def _from_play(self, name: str, play: dict) -> dict:
        """Identidad de una app encontrada en Google Play."""
        result = {
            "app_name": play["title"], "package": play["package"],
            "installs": play["installs"], "play_updated": play["updated"],
            "category": play["category"], "sure": play["match"] == "exact" and play["installs"] >= SURE_INSTALLS,
            "play_url": f"https://play.google.com/store/apps/details?id={play['package']}",
        }
        # Una ficha asentada con el nombre exacto manda sobre un parecido en Google
        # Play, y sobre los imitadores de apps que no están allí (HappyMod, APKPure)
        named = None
        if play["match"] != "exact":
            named = self._find_on_uptodown(name)
            if named["status"] == ON_UPTODOWN and named["sure"]:
                return named
        listing = self.uptodown_by_package(play["package"])
        if listing:
            return {**result, **self._listing_fields(listing), "status": ON_UPTODOWN}
        if play["paid"]:
            return {**result, "status": PAID}
        named = named or self._find_on_uptodown(name)
        if named["status"] == ON_UPTODOWN and named["sure"]:
            return named
        title = play["title"]
        address = self.uptodown_by_address([
            name, re.split(r"\s*[:：(|–—]\s*|\s+-\s+", title)[0], title, play["package"]],
            play["package"])
        if address and address.get("package", "").lower() == play["package"].lower():
            return {**result, **self._listing_fields(address), "status": ON_UPTODOWN}
        if address and address.get("retired"):
            return {**result, **self._retired_fields(address)}
        note = named.get("note", "")
        if named["status"] == ON_UPTODOWN:
            note = f"{SAME_NAME}: {named['uptodown_url']}"
        return {**result, "status": MISSING, "note": note}

    def _find_on_uptodown(self, name: str) -> dict:
        """Por nombre, para las apps que no están en Google Play (Snaptube, VidMate...)."""
        results = self.uptodown_search(name)
        exact = [r for r in results if title_match(name, r["name"]) == "exact"]
        apps = sorted(({**r, **self.uptodown_app(r["url"])} for r in exact[:4]),
                      key=lambda a: -a["downloads"])
        if not apps and name not in GENERIC_NAMES:
            # "snaptube" → "Snaptube YouTube downloader & MP3 converter": solo si es muy popular
            starts = [r for r in results if title_match(name, r["name"]) == "prefix"]
            apps = [a for a in ({**r, **self.uptodown_app(r["url"])} for r in starts[:1])
                    if a["downloads"] >= 1_000_000]
        if not apps:
            return {"status": EXTERNAL, "sure": False}
        top = apps[0]
        dominant = len(apps) == 1 or top["downloads"] >= 10 * max(apps[1]["downloads"], 1)
        if not dominant or (name in GENERIC_NAMES and top["downloads"] < 5_000_000):
            slugs = [a["url"].split("/")[2].split(".")[0] for a in apps]
            return {"status": AMBIGUOUS, "sure": False, "note": "Fichas posibles: " + ", ".join(slugs)}
        return {"status": ON_UPTODOWN, "app_name": top["name"], "package": top["package"],
                "sure": top["downloads"] >= 100_000, **self._listing_fields(top)}

    def refresh(self, identity: dict, country: str = "US") -> dict:
        """Datos al día de una app ya identificada, sin volver a buscar quién es."""
        country = "US" if country == "WW" else country
        fresh = {k: v for k, v in identity.items() if k not in ("pinned", "decision")}
        if identity.get("play_url") and identity.get("package"):
            play = self.play_app(identity["package"], country)
            if play:
                fresh.update(installs=play["installs"], play_updated=play["updated"],
                             category=play["category"])
        listing = None
        if identity.get("uptodown_url"):
            app = self.uptodown_app(identity["uptodown_url"])
            if app["package"] or app["version"]:
                listing = {"url": identity["uptodown_url"], **app}
        if not listing and identity.get("package"):
            listing = self.uptodown_by_package(identity["package"])
        if listing:
            fresh.update(self._listing_fields(listing), status=ON_UPTODOWN)
        elif identity.get("status") == ON_UPTODOWN:  # la ficha se ha retirado
            fresh.update(status=RETIRED)
        return fresh

    @staticmethod
    def _retired_fields(address: dict) -> dict:
        target = address.get("to", "")
        if not target:
            note = "la ficha existe, pero sin descarga"
        elif re.match(r"https?://(en|www)\.uptodown\.com", target):
            note = "su dirección lleva a una categoría: desactivada (DMCA u otro motivo)"
        else:
            note = f"su dirección lleva a otra ficha, comprueba si es la misma app: {target}"
        return {"status": RETIRED, "uptodown_url": address.get("url", ""), "note": note}

    @staticmethod
    def _listing_fields(listing: dict) -> dict:
        return {
            "uptodown_url": listing["url"], "uptodown_version": listing["version"],
            "uptodown_updated": listing["updated"], "uptodown_downloads": listing["downloads"],
        }
