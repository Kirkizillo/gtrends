"""
Configuración del sistema de monitoreo de Google Trends.
"""
import os
from dotenv import load_dotenv

load_dotenv()

# =============================================================================
# Términos a monitorear
# =============================================================================

TERMS_MVP = ["apk"]

TERMS_FULL = [
    "apk",
    "download apk",
    "android apk",
    "apk games",
    "app download",
    "latest apk version",
    "obb file download"
]

# =============================================================================
# Regiones a monitorear
# =============================================================================

REGIONS_MVP = {"IN": "India"}

REGIONS_FULL = {
    "WW": "Worldwide",
    "IN": "India",
    "US": "United States",
    "BR": "Brazil",
    "ID": "Indonesia",
    "MX": "Mexico",
    "GB": "United Kingdom",
    "PH": "Philippines",
    "AU": "Australia",
    "VN": "Vietnam",
    "DE": "Germany",
    "RU": "Russia",
    "TH": "Thailand",
    "FR": "France",
    "IT": "Italy",
    "CO": "Colombia",
    "JP": "Japan",
    "TR": "Turkey",
    "RO": "Romania",
    "NG": "Nigeria"
}

# =============================================================================
# Configuración de Google Trends
# =============================================================================

# Timeframe: últimas 4 horas (términos base)
TIMEFRAME = "now 4-H"

# Ventana de un día para países y términos con menos búsquedas (ver SCAN_PLAN).
# En dic-2026 se comprobó que en 4h Google no devuelve casi nada de ellos y en
# 24h llena las dos listas: Francia pasó de ~4 filas por consulta a 45.
TIMEFRAME_DAY = "now 1-d"

# Rate limiting: segundos entre requests
RATE_LIMIT_SECONDS = 200

# Reintentos en caso de error
# Basado en análisis de logs: si 2 intentos fallan, el 3ro también fallará
MAX_RETRIES = 2
RETRY_DELAY_SECONDS = 30

# Límite máximo de backoff para 429 (en segundos)
# Basado en análisis: esperas >180s no mejoran la recuperación
MAX_BACKOFF_SECONDS = 180

# Proxies rotativos (opcional)
# Formato: ["http://ip:port", "http://user:pass@ip:port", ...]
# Dejar vacío para no usar proxies
PROXIES = os.getenv("PROXIES", "").split(",") if os.getenv("PROXIES") else []

# =============================================================================
# Configuración de Turso (SQLite cloud)
# =============================================================================

TURSO_DATABASE_URL = os.getenv("TURSO_DATABASE_URL", "")
TURSO_AUTH_TOKEN = os.getenv("TURSO_AUTH_TOKEN", "")

# Retención de datos en Turso. El plan free tiene cuotas ajustadas de
# almacenamiento y lecturas mensuales (en jul-2026 se agotaron y Turso
# bloqueó hasta los reads). 180 días cubren el análisis semanal/mensual;
# Google Sheets conserva el histórico completo.
TRENDS_RETENTION_DAYS = 180

# Insertar filas del RSS de Trending Now en Turso. Desactivado: no alimentan
# ninguna señal (novelty/velocity/digest las excluyen) y Sheets ya las
# archiva — en Turso solo consumen almacenamiento y cuota de escritura.
STORE_RSS_IN_TURSO = False

# Distribución de requests
# Divide los países en grupos para ejecutar en diferentes horarios
# 20 regiones / 5 grupos = 4 regiones por grupo
# Con SCAN_PLAN: 8-13 requests por grupo × 200s = 27-43 min (timeout 90 min)
COUNTRY_GROUPS = {
    "group_1": ["WW", "IN", "US", "BR"],  # 00:00, 12:00 UTC — Global + Americas
    "group_2": ["ID", "MX", "PH", "GB"],  # 02:25, 14:25 UTC — SE Asia + Americas + Europe
    "group_3": ["AU", "VN", "DE", "RU"],  # 04:50, 16:50 UTC — Asia-Pacific + Europe
    "group_4": ["TH", "FR", "IT", "CO"],  # 07:15, 19:15 UTC — Asia + Europe + LATAM
    "group_5": ["JP", "TR", "RO", "NG"]   # 09:40, 21:40 UTC — Asia + Europe + Africa
}

# =============================================================================
# Configuración de Google Sheets
# =============================================================================

# ID del Google Sheet (extraer de la URL del sheet)
# Ejemplo: https://docs.google.com/spreadsheets/d/SHEET_ID/edit
GOOGLE_SHEET_ID = os.getenv("GOOGLE_SHEET_ID", "")

# Ruta al archivo de credenciales de servicio
GOOGLE_CREDENTIALS_PATH = os.getenv("GOOGLE_CREDENTIALS_PATH", "credentials.json")

# Nombres de las pestañas
SHEET_NAMES = {
    "topics_top": "Related_Topics_Top",
    "topics_rising": "Related_Topics_Rising",
    "queries_top": "Related_Queries_Top",
    "queries_rising": "Related_Queries_Rising",
    "interest_over_time": "Interest_Over_Time",
    "trending_rss": "Trending_RSS"
}

# =============================================================================
# Configuración del feed RSS "Trending Now"
# =============================================================================

# Señal complementaria gratuita: feed RSS oficial de Google Trends por país.
# Se consulta una vez por región al final de su ciclo de scraping (ver rss_trends.py).
ENABLE_RSS_TRENDS = True

# =============================================================================
# Configuración de Logging
# =============================================================================

LOG_DIR = "logs"

# El repo es PÚBLICO, y con él los logs y artifacts de GitHub Actions: allí no
# se imprimen nombres de apps ni el informe (van a la pestaña Inf_ de Sheets).
# En local sí se muestran.
LOG_REPORT_CONTENT = os.getenv("GITHUB_ACTIONS") != "true"
LOG_FORMAT = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
LOG_LEVEL = "INFO"

# =============================================================================
# Configuración actual
# =============================================================================

# Términos reducidos para caber en el timeout de GitHub Actions
# 3 términos × 4 regiones/grupo × 200s = ~40 min por grupo (timeout 90 min)
TERMS_REDUCED = [
    "apk",
    "download apk",
    "app download"
]

# Qué se busca en cada país y con qué ventana.
#   TIMEFRAME (4h):      en los dos runs del día.
#   TIMEFRAME_DAY (24h): una vez al día. Si el run de la mañana falla o no trae
#                        nada, lo recupera el de la tarde (main.terms_due).
# Solo términos que dan resultado en ese país: "download apk" y "app download"
# traían menos de una fila al día en MX, CO, TR y VN (ago-nov 2026). Probados y
# descartados en dic-2026: "télécharger application", "scaricare app", "โหลดแอพ" y
# "アプリ ダウンロード" traen dudas ("cómo descargar una app"), no nombres de apps.
_SHORT = [(term, TIMEFRAME) for term in TERMS_REDUCED]


def _day(*terms):
    return [(term, TIMEFRAME_DAY) for term in terms]


SCAN_PLAN = {
    "WW": _SHORT,
    "IN": _SHORT,
    "US": _SHORT,
    "PH": _SHORT,
    "NG": _SHORT,
    "BR": _SHORT + _day("baixar apk"),
    "ID": _SHORT + _day("unduh apk"),
    "MX": [("apk", TIMEFRAME)] + _day("descargar apk"),
    "CO": [("apk", TIMEFRAME)] + _day("descargar apk"),
    "TR": [("apk", TIMEFRAME), ("apk indir", TIMEFRAME)],
    "VN": [("apk", TIMEFRAME)] + _day("tải apk"),
    "RU": _day("apk", "скачать apk"),
    "GB": _day("apk", "app download"),
    "AU": _day("apk", "app download"),
    "DE": _day("apk", "app download"),
    "FR": _day("apk"),
    "IT": _day("apk"),
    "TH": _day("apk"),
    "JP": _day("apk"),
    "RO": _day("apk"),
}

CURRENT_TERMS = TERMS_REDUCED
CURRENT_REGIONS = REGIONS_FULL
