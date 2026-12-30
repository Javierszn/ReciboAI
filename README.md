# ReciboAI

[![CI](https://github.com/Javierszn/ReciboAI/actions/workflows/ci.yml/badge.svg)](https://github.com/Javierszn/ReciboAI/actions/workflows/ci.yml)

ReciboAI registra tickets, capturas SPEI, PDF y facturas XML CFDI 4.0 desde un panel web o un bot de Telegram. El panel reúne los importes confirmados por categoría, permite comparar los datos extraídos con el original lado a lado y exporta los comprobantes confirmados a Excel, CSV o un webhook.

### Panel y revisión lado a lado

![Panel principal de ReciboAI con resumen en MXN, desglose por categoría y tabla de comprobantes](docs/screenshots/panel.jpg)

| Revisión de PDF multipágina | Inspección de factura CFDI 4.0 |
| --- | --- |
| ![Vista dividida comparando PDF original de CFE y campos editables](docs/screenshots/revision-pdf.jpg) | ![Detalle fiscal de XML CFDI 4.0 con UUID, RFC emisor y total](docs/screenshots/revision-cfdi.jpg) |

```mermaid
flowchart LR
    W[Panel web y API FastAPI] --> A[Casos de uso de comprobantes]
    T[Bot de Telegram] --> A
    A --> V[Validación y deduplicación]
    V --> G[CFDI XML, Gemini, texto PDF local o Modo Demo]
    V --> F[Originales privados]
    A --> D[(SQLite)]
    A --> X[Excel y CSV]
    D --> Q[Cola persistente de confirmaciones]
    Q --> H[Webhook opcional]
```

## Arranque local

Requiere Python 3.12. Ejecuta estos comandos en PowerShell desde el directorio del proyecto.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e '.[dev]'
Copy-Item .env.example .env
.\.venv\Scripts\python.exe -m reciboai
```

En macOS o Linux, usa `python3.12 -m venv .venv`, `.venv/bin/python` y `cp .env.example .env`.

Abre el [panel de ReciboAI](http://127.0.0.1:8000), carga un JPG, PNG, PDF o XML CFDI de hasta 8 MiB y revisa los datos junto al original. En móvil, **Tomar foto** abre la cámara cuando el navegador ofrece captura. Confirma el registro y descarga Excel o CSV. La aplicación crea `AppData/reciboai.db` y `AppData/files/` al iniciar. La configuración inicial permite leer CFDI y PDF digitales sin credenciales y probar el flujo con fotos en **Modo Demo**.

## Extracción y revisión

| Modo por comprobante | Qué procesa |
| --- | --- |
| **CFDI XML** | Lee el emisor, RFC, fecha, total decimal, moneda y UUID del XML original. La confianza de `1.0` indica que los campos se leyeron directamente del XML. Se valida la estructura básica CFDI 4.0, con bloqueo de DTD y entidades externas. Consulta al SAT para verificar la vigencia del folio. [Formato de factura del SAT](https://wwwmat.sat.gob.mx/consultas/35025/formato-de-factura-electronica-%28anexo-20%29) |
| **Gemini** | Lee JPG, PNG y PDF cuando existe `GEMINI_API_KEY`. Si el modelo o el formato admitido localmente se rechazan en Gemini, ReciboAI intenta el extractor local y explica la alternativa en el borrador. |
| **Extractor local** | Usa `pypdf` en las primeras cinco páginas de los PDF con texto. Reconoce importes, fechas, RFC, folios y referencias a comercios, bancos y servicios como CFE, Telmex, OXXO, BBVA y Banorte. |
| **Modo Demo** | Genera un borrador con datos de ejemplo marcados para fotos sin Gemini y para PDF sin datos utilizables. Sustituye los valores con los del original antes de confirmar. |

La revisión resalta los campos que faltan o requieren comprobación. Muestra las imágenes originales, las páginas de PDF rasterizadas en un marco aislado y los nodos fiscales del XML como texto. La vista fiscal conserva la hora de emisión y los valores originales aunque se edite el registro. El encabezado indica qué extractores están disponibles, si Telegram está en polling y si el proceso de entrega de webhook está activo. **Cómo conectar** incluye los pasos de Telegram y Sheets.

## Credenciales en dos minutos

1. **Telegram.** Abre [@BotFather](https://t.me/BotFather), envía `/newbot` y elige un nombre y un usuario terminado en `bot`. Copia el token en `TELEGRAM_BOT_TOKEN`. Escribe IDs de chat separados por comas en `TELEGRAM_ALLOWED_CHAT_IDS` para limitar el acceso. Puedes consultar el ID de un grupo desde el enlace de un mensaje de un supergrupo privado (`t.me/c/1234567890/...` corresponde a `-1001234567890`) o desde el campo `message.chat.id` de Bot API `getUpdates` mientras el servicio esté detenido. Reinicia el servicio y envía `/start` al bot. [Guía oficial de BotFather](https://core.telegram.org/bots/tutorial#obtain-your-bot-token)
2. **Gemini.** Entra a [Google AI Studio](https://aistudio.google.com/apikey), abre **API keys** y copia la clave de tu proyecto. Si aún no tienes una, elige **Create API key**. Pega la clave en `GEMINI_API_KEY` y reinicia ReciboAI. El modelo inicial es `gemini-3.5-flash-lite`, con soporte para imágenes, PDF y salidas estructuradas. La cuota gratuita depende del proyecto y la región. [Claves de Gemini](https://aistudio.google.com/docs/api-key), [modelo y precios](https://aistudio.google.com/docs/models/gemini-3.5-flash-lite#pricing)

Google indica que el contenido enviado al nivel gratuito puede utilizarse para mejorar sus productos. Usa documentos sintéticos o previamente anonimizados en ese nivel, en especial para pruebas con SPEI. Cada llamada de extracción en modo Gemini envía el archivo completo al proveedor. [Términos de Gemini para servicios gratuitos](https://aistudio.google.com/docs/terms#unpaid-services)

Telegram expone `/resumen` para los totales confirmados del mes por categoría y moneda, y `/excel` para el archivo actualizado. Al recibir un comprobante, el bot muestra el resultado con opciones para confirmar, cambiar de categoría o descartar. Los campos incompletos pueden corregirse desde el panel. El mes se determina con `TIMEZONE` y la fecha del documento.

## API y estados

Swagger está en [`/docs`](http://127.0.0.1:8000/docs) y el estado de SQLite está en [`/health`](http://127.0.0.1:8000/health).

| Método y ruta | Uso |
| --- | --- |
| `POST /api/receipts/extract` | Multipart con un campo `file` JPG, PNG, PDF o XML CFDI. Guarda el original y devuelve los datos extraídos con `201`. |
| `GET /api/receipts` | Lista paginada con `limit`, `offset`, `status`, `q`, `from`, `to` y `category`. |
| `GET /api/receipts/summary` | Total confirmado en MXN, confirmados, pendientes, duplicados bloqueados y desglose por categoría. Acepta los filtros de la lista. |
| `GET /api/receipts/{id}` | Obtiene los datos de un comprobante. |
| `PATCH /api/receipts/{id}` | Edita campos, confirma con `{"status":"Confirmed"}` o descarta con `{"status":"Discarded"}`. |
| `GET /api/receipts/{id}/file` | Descarga el original. |
| `GET /api/receipts/{id}/preview` | Describe la vista previa, sus páginas o los campos fiscales originales. |
| `GET /api/receipts/{id}/preview/image` | Muestra el JPG o PNG almacenado. |
| `GET /api/receipts/{id}/preview/pdf?page=1` | Devuelve HTML aislado con una imagen rasterizada de la página. Acepta `zoom=true`. |
| `GET /api/receipts/export?format=xlsx` | Descarga el Excel de confirmados según `q`, `from`, `to` y `category`. Usa `format=csv` para CSV UTF-8 con BOM. |
| `GET /api/integrations` | Indica el modo de extracción y el estado del bot y el webhook. |

```powershell
curl.exe -F "file=@ticket.jpg" http://127.0.0.1:8000/api/receipts/extract
curl.exe -F "file=@factura.xml" http://127.0.0.1:8000/api/receipts/extract
curl.exe "http://127.0.0.1:8000/api/receipts/summary?from=2026-05-01&to=2026-05-31&category=Servicios"
curl.exe -o reciboai.xlsx "http://127.0.0.1:8000/api/receipts/export?format=xlsx&category=Servicios"
```

- Una confianza inferior a `MIN_CONFIDENCE` (0.75 por defecto), un tipo indeterminado o campos obligatorios ausentes producen `NeedsReview`. El resto comienza en `PendingConfirmation`. Para confirmar se requieren fecha, importe y moneda. Las transferencias SPEI requieren también una referencia o clave de rastreo.
- Los comprobantes confirmados y descartados quedan cerrados. Reenviar la misma transición devuelve el comprobante sin generar otro evento. Los descartados conservan el original y sus claves de deduplicación.
- La base impone unicidad por SHA-256 para todos los archivos y por folio para SPEI. La comparación de folios ignora mayúsculas, espacios y guiones, y conserva ceros iniciales. Un duplicado devuelve `409` con `existing_receipt_id` y `duplicate_by`. Los errores usan `application/problem+json`.
- `q` busca en comercio, RFC y folio sin distinguir mayúsculas ni acentos. `from` y `to` son fechas inclusivas del comprobante en formato `YYYY-MM-DD`. Las tarjetas siguen los filtros de la lista, incluido el estado. El contador de duplicados registra las cargas bloqueadas y las asocia al comprobante existente para poder filtrarlas.
- El total y las barras del panel suman confirmados en MXN. El contador de confirmados incluye todas las monedas. El Excel contiene **Resumen**, con fórmulas y una columna por moneda, y **Detalle**, con importes numéricos. La API, el CSV y el webhook conservan el valor decimal. Los cálculos de la hoja se rigen por la precisión numérica de Excel.

## Webhook y Google Sheets

Configura `WEBHOOK_URL` para enviar `POST` JSON a Google Sheets, RentaFlow o un receptor propio. Cada evento contiene `event` con valor `receipt.confirmed`, `event_id`, el objeto `receipt` y `secret` si configuraste `WEBHOOK_SECRET`. El encabezado `Idempotency-Key` contiene el mismo `event_id`. Si un envío falla, ReciboAI reintenta con espera creciente a partir de la cola persistente en SQLite. El destinatario debe deduplicar por `event_id`, ya que un mensaje puede entregarse más de una vez.

### Conectar Google Sheets

1. Crea una hoja de cálculo. Desde **Extensiones → Apps Script**, copia [el script de ejemplo](examples/google-sheets.gs).
2. En **Configuración del proyecto → Propiedades del script**, asigna `RECIBOAI_SPREADSHEET_ID` al ID en la URL de la hoja y `RECIBOAI_WEBHOOK_SECRET` a un secreto aleatorio. Configura ese mismo valor en `WEBHOOK_SECRET` en ReciboAI.
3. En **Implementar → Nueva implementación → Aplicación web**, selecciona que se ejecute con tu cuenta y que el servicio pueda acceder sin sesión de Google. Guarda la URL `/exec` en `WEBHOOK_URL` y reinicia ReciboAI. El script verifica el secreto, deduplica eventos y crea la pestaña **ReciboAI** al recibir el primer comprobante. [Aplicaciones web de Apps Script](https://developers.google.com/apps-script/guides/web)

## Docker y operación

```sh
docker compose up --build -d
docker compose logs -f reciboai
```

Compose funciona con o sin `.env`, publica en `127.0.0.1:8000` y persiste originales, metadatos y cola en el volumen `reciboai_data`. Ejecuta una instancia por token de Telegram y volumen SQLite. Para servir el registro en una red, configura `WEB_PASSWORD` y un proxy HTTPS. `WEB_USERNAME` vale `reciboai` por defecto. La lista blanca de Telegram controla el acceso al registro compartido. Si queda vacía, cualquier chat que alcance el bot puede usarlo y consultar sus exportaciones.

`reciboai` emite registros JSON por consola con identificadores de solicitud, estado y duración. Para respaldar el registro completo, detén la instancia y copia el volumen o el directorio `AppData`, incluidos SQLite y los archivos originales. El endpoint de salud verifica el acceso a SQLite.

## Desarrollo

La lógica de estados y deduplicación vive en `domain/`. `application/` coordina los casos de uso a través de puertos tipados. `infrastructure/` adapta SQLite, Gemini, almacenamiento, Telegram y exportaciones. `api/` ofrece HTTP y sirve el panel sin un proceso frontend adicional.

```powershell
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe -m ruff format --check .
.\.venv\Scripts\python.exe -m mypy
```

Las pruebas usan directorios temporales y simulan los servicios externos. Incluyen XML fiscales, PDF digitales sintéticos, vistas previas, filtros de búsqueda y fecha, KPIs, exportaciones y deduplicación.
