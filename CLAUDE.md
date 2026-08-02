# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

**НОПик** (NOPik) — a 1C:Enterprise 8.3 **configuration extension** (AddOn) that integrates an AI-powered RAG (Retrieval-Augmented Generation) service into the global search bar of any 1C application (primarily УТ 11). All object names are prefixed `НОП_`. Platform compatibility: 8.3.16+. Current version: 1.0.6.1.

## Development workflow

This is a 1C platform extension. There is no traditional build, lint, or test pipeline. Development happens through:

- **1C:Enterprise Designer** (`1cv8.exe`) — open the extension directly in a test infobase
- **1C EDT (Enterprise Development Tools)** — Eclipse-based IDE; the repository layout (`.xml` metadata + `.bsl` modules) is the EDT/Конфигуратор XML dump format

To apply changes: load the extension into a test infobase via the Designer's extension manager, or configure EDT to sync to a connected infobase.

## Architecture

### Request flow

```
Global search bar
  → ManagedApplicationModule.bsl  (НОП_ПриГлобальномПоиске — hook after platform event)
  → НОП_ГлобальныйПоискКлиент    (detects special prefix, clears search plan, opens form)
  → НОП_ФормаПоиска               (chat UI, dispatches to server)
  → НОП_ОтправитьЗаданиеНопиСервер  (HTTP POST /api/ask → nopikreport.com)
```

### Special search prefixes (single source of truth: `НОП_ГлобальныйПоискКлиентСервер`)

| Prefix | Behaviour |
|---|---|
| `нопик,` | AI query to RAG service |
| `..` or `//` | 1C built-in fulltext search on the configuration |
| `???` | Local help page (no HTTP) |
| `/health`, `статус сервиса`, `health`, `сервис`, `проверить сервис` | Service availability check |
| `rpa,`, `чат,`, `chat,` | Special API endpoint |

Any of these prefixes causes the global search dispatcher to clear the standard search plan and open `НОП_ФормаПоиска` instead.

### Module responsibilities

| Module | Context | Role |
|---|---|---|
| `НОП_ГлобальныйПоискКлиент` | Client | Platform event handler; opens form |
| `НОП_ГлобальныйПоискКлиентСервер` | Client+Server | Prefix recognition, error display (`ОбработатьОшибку`) |
| `НОП_ГлобальныйПоискВызовСервера` | Server call | Thin proxy to server module; token generation, Base64, logging |
| `НОП_ГлобальныйПоискСервер` | Server only | Writes to the event log (`ЗаписьЖурналаРегистрации`) |
| `НОП_ОтправитьЗаданиеНопиСервер` | Server | All HTTP, cache reads/writes, history, response parsing, admin API |

### HTTP communication (`НОП_ОтправитьЗаданиеНопиСервер`)

- Sends `POST /api/ask` with JSON body `{question, product:"utmp", session_id, request_id, history?, image?}`
- Adds `X-NOP-License` header when `НОП_ТокенПодписки` constant is set
- On network failure to `nopikreport.com`, retries once against the canonical Cloud Run endpoint (stripping `history` to reduce size); fallback is suppressed for custom user-configured endpoints
- Old XML API routes (`/message`, `/api/message`, `/api/ask-xml`) are auto-migrated to `/api/ask` on first use

### Response parsing

`РазобратьОтветRAG` handles two formats:
1. **Plain text** (legacy) — returned as-is; HTTPS image URLs extracted by scanning
2. **JSON** `{"answer":"...", "images":[{"url":"...", "caption":"..."}]}` — also accepts synonyms `text`/`response` and `image`/`image_url`/`uri`/`image_urls`

Images are normalized: relative `/images/…` paths are resolved to the canonical API base; only HTTPS URLs under 2048 chars are accepted; max 5 images per response.

### Cache (`РегистрСведений.НОП_КешОтветов`)

Key: MD5 hex of normalized question (trimmed, lowercased, whitespace-collapsed). Resources: `ТекстВопроса`, `ТекстОтвета`, `ДатаЗаписи`. TTL from `НОП_TTLКешаЧасы` constant (default 24 h; 0 = disabled). RAG answers with images are stored in a JSON envelope tagged `НОПиКешRAG:v1` to distinguish them from plain-text legacy entries in the same field.

### Dialog history (`РегистрСведений.НОП_ИсторияВзаимодействияНопик`)

Dimension `Поле_0` = local datetime (primary key). Stores question (`Поле_2`), AI answer (`Поле_5`), HTTP status (`КодОтвета`), `Статус` ("Успешно" for hits), and a JSON array of image URLs (`Изображения`). Up to 5 most recent successful pairs are sent as `history` in each request (capped at 7 500 chars total).

### Constants

| Constant | Purpose |
|---|---|
| `НОП_АдресСервисаНОПи` | Service base URL (default: `https://nopikreport.com/api/ask`) |
| `НОП_TTLКешаЧасы` | Cache TTL in hours; 0 disables reads |
| `НОП_ТокенПодписки` | Subscription token sent as `X-NOP-License` |

### Search form (`НОП_ФормаПоиска`)

The form acts as a chat UI (`ФорматированныйДокумент`). Key behaviours:
- Image attachment via clipboard paste (`Ctrl+V`) or a dedicated button; 8 MB limit; sends as Base64
- Chat rendered with `ФорматированнаяСтрока`; supports four color themes (Классика / Монохром / Контраст / Софт) and font size 8–14 pt, persisted per user via `ХранилищеСистемныхНастроек`
- Fulltext search results (`..`/`//` prefix) use 1C's built-in `ПолнотекстовыйПоиск` object with 10-item paging
- On form open, fetches recommended questions and engine ID from `/api/questions` and `/api/engines` asynchronously; checks for extension updates against the service
