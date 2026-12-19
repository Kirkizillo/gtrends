# Google Trends Monitor

Sistema automatizado para extraer datos de Google Trends y exportarlos a Google Sheets, ejecutado vía GitHub Actions.

**Estado:** reactivado el 2026-12-16 tras un parón desde el 14 de noviembre (ver CLAUDE.md). El bloque siguiente se actualiza a diario; si su fecha es antigua, algo va mal.

<!-- DASHBOARD:START -->
## Estado

**✅ Operativo** — última ejecución: 2026-12-19 13:02 UTC

📬 Los informes detallados se envían al equipo por Slack (canal privado).
<!-- DASHBOARD:END -->

## Características

- Extrae Related Queries (Top + Rising) de Google Trends
- 20 regiones en 5 grupos, cada una con sus términos y su ventana
- Ejecución automática 10 veces al día vía GitHub Actions
- Rate limiting agresivo (200s entre requests) con backoff exponencial
- Exportación incremental a Google Sheets (por combinación término/país)
- Generación de informes para equipo de contenidos
- Detección y clasificación de apps/términos relevantes
- Auto-creación de issues en GitHub al fallar, auto-cierre al recuperar
- Métricas JSON estructuradas por ejecución
- Logging detallado con backup local JSON

## Estructura del Proyecto

```
trends_monitor/
├── main.py                    # Script principal (orquestación, validación, métricas)
├── config.py                  # Configuración central (términos, regiones, grupos, rate limits)
├── trends_scraper.py          # Scraper de Google Trends (retry, backoff, dedup, ErrorType)
├── google_sheets_exporter.py  # Exportador incremental a Sheets
├── report_generator.py        # Generador de informes para contenidos
├── backup.py                  # Backup JSON local antes de exportar
├── rate_limiter.py            # Control de rate limiting
├── requirements.txt           # Dependencias
├── .env.example               # Ejemplo de variables de entorno
├── .github/workflows/         # GitHub Actions (ejecución automática 6x/día)
├── test_mock_scraper.py       # Tests con mock (sin API real)
├── test_user_agents.py        # Tests de rotación user-agent
└── logs/                      # Logs, métricas JSON e informes por ejecución
```

## Instalación

### 1. Clonar/Descargar el proyecto

```bash
cd trends_monitor
```

### 2. Crear entorno virtual (recomendado)

```bash
python -m venv venv

# Windows
venv\Scripts\activate

# Linux/Mac
source venv/bin/activate
```

### 3. Instalar dependencias

```bash
pip install -r requirements.txt
```

### 4. Configurar credenciales de Google Sheets API

**IMPORTANTE: Sigue estos pasos cuidadosamente**

#### Paso 4.1: Crear proyecto en Google Cloud Console

1. Ve a [Google Cloud Console](https://console.cloud.google.com/)
2. Crea un nuevo proyecto o selecciona uno existente
3. Anota el nombre del proyecto

#### Paso 4.2: Habilitar APIs

1. Ve a **APIs & Services > Library**
2. Busca y habilita:
   - **Google Sheets API**
   - **Google Drive API**

#### Paso 4.3: Crear Service Account

1. Ve a **APIs & Services > Credentials**
2. Click en **Create Credentials > Service Account**
3. Completa:
   - Nombre: `trends-monitor` (o el que prefieras)
   - ID: se genera automáticamente
4. Click **Create and Continue**
5. En "Grant this service account access":
   - Rol: **Editor** (o "Basic > Editor")
6. Click **Continue > Done**

#### Paso 4.4: Crear clave JSON

1. En la lista de Service Accounts, click en el que creaste
2. Ve a la pestaña **Keys**
3. Click **Add Key > Create new key**
4. Selecciona **JSON**
5. Click **Create**
6. Se descargará un archivo JSON
7. **Renómbralo a `credentials.json`** y muévelo a la carpeta `trends_monitor/`

#### Paso 4.5: Crear Google Sheet y compartir

1. Ve a [Google Sheets](https://sheets.google.com)
2. Crea un nuevo spreadsheet
3. Dale un nombre (ej: "Google Trends Data")
4. **IMPORTANTE**: Comparte el sheet con el Service Account:
   - Click en **Share** (Compartir)
   - En el archivo `credentials.json`, busca el campo `client_email`
   - Copia ese email (algo como `trends-monitor@proyecto.iam.gserviceaccount.com`)
   - Pega el email en el campo de compartir
   - Dale permisos de **Editor**
   - Click **Send**

#### Paso 4.6: Obtener el ID del Sheet

El ID está en la URL del sheet:
```
https://docs.google.com/spreadsheets/d/ESTE_ES_EL_ID/edit
```

### 5. Configurar variables de entorno

```bash
# Copiar archivo de ejemplo
cp .env.example .env

# Editar .env con tu configuración
```

Contenido de `.env`:
```
GOOGLE_SHEET_ID=tu_sheet_id_aqui
GOOGLE_CREDENTIALS_PATH=credentials.json
```

## Uso

### Verificar configuración (recomendado primero)

```bash
# Probar scraper sin exportar
python main.py --test-scraper
```

### Configurar pestañas en Google Sheets

```bash
python main.py --setup
```

### Ejecutar MVP (solo queries)

```bash
python main.py
```

### Ejecutar completo (queries + topics)

```bash
python main.py --full
```

## Workflow de Desarrollo

**⚠️ IMPORTANTE: Siempre hacer push a GitHub después de probar localmente**

Cuando hagas cambios al código del scraper:

1. **Hacer cambios localmente** en la carpeta `trends_monitor/`

2. **Probar con mock scraper** para verificar la lógica sin usar la API de Google:
   ```bash
   python test_mock_scraper.py   # Verifica lógica de extracción
   python test_user_agents.py    # Verifica rotación de user-agents
   ```

3. **SIEMPRE hacer commit y push** después de que los tests mock pasen:
   ```bash
   git add .
   git commit -m "Descripción de los cambios"
   git push origin main
   ```

4. GitHub Actions ejecutará automáticamente con el nuevo código

**Por qué es importante:**
- GitHub Actions ejecuta el scraping real según el horario configurado
- Los cambios locales NO se usan en GitHub Actions hasta que hagas push
- Los tests mock prueban la lógica sin gastar cuota de la API
- Mantener local y GitHub sincronizados evita confusiones y errores

## Configuración Actual

El sistema está en producción con la siguiente configuración:

- **Qué se busca:** un plan por país (`SCAN_PLAN` en `config.py`): solo los términos que allí dan resultado, en su idioma
- **Ventanas:** 4 horas (`now 4-H`, dos veces al día) donde hay mucho volumen; 24 horas (`now 1-d`, una vez al día) en el resto. Si el run de la mañana falla o no trae nada, lo recupera el de la tarde
- **Aviso de países sin datos:** el digest señala los que no trajeron nada o menos de la cuarta parte de lo normal
- **Regiones:** 20 países en 5 grupos (ver abajo)
- **Datos:** Related Queries (Top + Rising) — Topics e Interest Over Time desactivados
- **Ejecución:** GitHub Actions, 10 veces al día (2 por grupo)
- **Rate limit:** 200s entre requests, max 2 reintentos, backoff capped a 180s

### Grupos de países y horarios (UTC)

| Grupo | Países | Horarios |
|-------|--------|----------|
| group_1 | WW, IN, US, BR | 00:00, 12:00 |
| group_2 | ID, MX, PH, GB | 02:25, 14:25 |
| group_3 | AU, VN, DE, RU | 04:50, 16:50 |
| group_4 | TH, FR, IT, CO | 07:15, 19:15 |
| group_5 | JP, TR, RO, NG | 09:40, 21:40 |

### Para ampliar términos o reactivar Topics

Edita `config.py`:
```python
# Más términos:
CURRENT_TERMS = TERMS_FULL  # 7 términos (en vez de TERMS_REDUCED con 3)

# Ejecutar con Topics:
python main.py --full --group group_1
```

## Automatización

### Windows (Task Scheduler)

Ejecutar como administrador:
```batch
scheduler_setup_windows.bat
```

O manualmente:
1. Abrir Task Scheduler
2. Crear tarea básica
3. Trigger: Daily, repetir cada 4 horas
4. Acción: Iniciar programa
   - Programa: `python`
   - Argumentos: `main.py`
   - Iniciar en: `C:\ruta\a\trends_monitor`

### Linux/Mac (cron)

```bash
bash scheduler_setup.sh
```

O manualmente:
```bash
crontab -e

# Agregar línea (cada 4 horas):
0 */4 * * * cd /ruta/a/trends_monitor && python main.py >> logs/cron.log 2>&1
```

### GitHub Actions (Recomendado)

El repositorio incluye un workflow de GitHub Actions que ejecuta automáticamente cada 4 horas.

**Configuración:**

1. Sube el repositorio a GitHub

2. Ve a **Settings > Secrets and variables > Actions**

3. Agrega estos secretos:
   - `GOOGLE_CREDENTIALS`: Contenido completo del archivo `credentials.json`
   - `GOOGLE_SHEET_ID`: El ID de tu Google Sheet

4. El workflow se ejecutará automáticamente cada 4 horas

5. También puedes ejecutar manualmente desde **Actions > Google Trends Monitor > Run workflow**

**Ventajas de GitHub Actions:**
- Gratis para repositorios públicos
- No requiere servidor propio
- Los secretos se almacenan de forma segura
- Logs disponibles en la pestaña Actions

## Estructura de Google Sheets

El sistema crea las siguientes pestañas:

| Pestaña | Contenido | Estado |
|---------|-----------|--------|
| Related_Queries_Top | Top queries relacionados | Activo |
| Related_Queries_Rising | Queries en crecimiento | Activo |
| Related_Topics_Top | Top topics relacionados | Desactivado (bug PyTrends) |
| Related_Topics_Rising | Topics en crecimiento | Desactivado (bug PyTrends) |
| Report_YYYYMMDD | Informes de contenidos por ejecución | Activo |

Columnas en cada pestaña de datos:
- `timestamp`: Fecha/hora de extracción (UTC)
- `term`: Término buscado
- `country_code`: Código de país (ej: IN)
- `country_name`: Nombre del país
- `title`: Query o Topic encontrado
- `value`: Valor/score
- `link`: Link a Google Trends

Las pestañas de informe contienen secciones con apps detectadas, watchlist y métricas.

### Oportunidades e Identidades

Se rehacen cada mañana con el digest. El equipo puede escribir en las columnas indicadas; se leen antes de reescribir.

**`Oportunidades`**: qué hacer con cada app que buscan los usuarios, de más a menos prioridad.

| Acción | Cuándo |
|---|---|
| AÑADIR | Está gratis en Google Play y no hay rastro de ficha en Uptodown (un cambio de nombre puede ocultarla) |
| ACTUALIZAR | Google Play va 21 días o más por delante de la ficha, o piden una versión más nueva |
| POTENCIAR | Tiene ficha al día y la demanda crece, es nueva en las búsquedas o la buscan con «uptodown» |
| DESACTIVADA | Se busca, pero su ficha redirige a otro sitio (DMCA u otro motivo) o no tiene descarga |
| VIGILAR | Tendencia sólida sin identificar |

En **Decisión** se puede escribir lo que se quiera; si contiene «descartar», la app no vuelve a salir.

**`Identidades`**: qué app es cada nombre («minecraft», «whatsapp»), con su package y sus enlaces. Para corregir una,
cambia los enlaces y pon **Fijar** = `sí`: el monitor ya no la vuelve a identificar. También se pueden añadir filas a
mano con Nombre, enlaces y Fijar.

**`Países`**: las 25 apps más buscadas en cada país en los últimos 7 días con datos, también las de siempre, y cuántos
puestos suben o bajan frente a las tres semanas anteriores.

**`Historial`**: lo que se recomendó cada día y por qué. No se borra: sirve para comprobar si se acertó (también en la
tabla `opportunity_history` de Turso, con todas las señales).

Las apps de pago y las de apuestas no se proponen.

### Segunda revisión

El monitor solo compara con fichas, y hay nombres que eso no resuelve: «free fire proxy server pro» no es Free Fire sino
una herramienta de terceros. `review.py` saca la lista de nombres dudosos y guarda lo que concluya quien los busque en la
web (una persona o un agente). Sale en la columna **Revisión**.

```bash
python review.py pending --limit 40 --out cola.json   # nombres por revisar, los más buscados primero
python review.py apply veredictos.json                # el formato está al principio de review.py
```

Lo que el equipo fije a mano en `Identidades` manda sobre la revisión. Un package propuesto se comprueba antes de guardarlo.

### Memoria de términos

Todo lo que se averigua de un término se queda guardado para siempre: qué es, sus fichas, la revisión con sus fuentes,
los cambios de estado y un resumen mensual de cuándo, dónde y cómo se ha buscado. Si vuelve a aparecer se reconoce solo:
los informes de cada escaneo (`Inf_…`) llevan las columnas «Qué es» y «Ficha», y `Oportunidades` avisa con «vuelve: no
aparecía desde…» en lugar de darlo por nuevo. Para consultar uno:

```bash
python term_history.py show "nombre"   # todo lo que sabemos de un término
python term_history.py rebuild         # rehacer los resúmenes mensuales desde Sheets
```

## Troubleshooting

### Error: "credentials.json not found"
- Verifica que descargaste el archivo JSON de Google Cloud
- Verifica que lo renombraste a `credentials.json`
- Verifica que está en la carpeta `trends_monitor/`

### Error: "Spreadsheet not found"
- Verifica que copiaste correctamente el ID del sheet
- Verifica que compartiste el sheet con el email del Service Account

### Error: "Permission denied" en Google Sheets
- Asegúrate de compartir el sheet con el Service Account como **Editor**
- El email está en `credentials.json` campo `client_email`

### Error: "Too many requests" de Google Trends
- El sistema tiene rate limiting de 200 segundos y backoff exponencial
- Si persiste, aumenta `RATE_LIMIT_SECONDS` en `config.py`

### No se extraen datos
- Google Trends puede no tener datos para ciertos términos/regiones
- Prueba con términos más populares
- Verifica que el timeframe es válido

## Logs

Los logs se guardan en `logs/` con formato:
```
trends_YYYYMMDD_HHMMSS.log
```

Para ver logs recientes:
```bash
# Windows
type logs\trends_*.log | more

# Linux/Mac
tail -f logs/trends_*.log
```

## Configuración Avanzada

Edita `config.py` para ajustar:

```python
# Rate limiting (segundos entre requests)
RATE_LIMIT_SECONDS = 200

# Reintentos en caso de error
MAX_RETRIES = 2
RETRY_DELAY_SECONDS = 30
MAX_BACKOFF_SECONDS = 180

# Timeframe de datos
TIMEFRAME = "now 4-H"      # dos veces al día
TIMEFRAME_DAY = "now 1-d"  # una vez al día (ver SCAN_PLAN)
```

## Licencia

MIT License
