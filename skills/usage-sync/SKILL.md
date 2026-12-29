---
name: usage-sync
description: >-
  Sincroniza métricas agregadas diarias de uso de tokens (Antigravity y opcionalmente
  Hermes / Mistral Vibe) hacia Dukko/ai-usage-tracker (/api/ingest) en modo solo lectura.
  Úsala cuando el usuario pida revisar, simular (dry-run) o enviar su consumo diario de tokens.
---

# AI Usage Sync

Esta skill ejecuta el script multiplataforma `scripts/sync_usage.py` del plugin para agregar contadores numéricos diarios (`input`, `output`, `cache_read`, `cache_write`, `requests`, `cost_usd`) por `(day, model)` y enviarlos a `POST /api/ingest`.

## Reglas de seguridad
- Nunca leas, imprimas ni muestres en el chat el contenido de `TRACKER_PUSH_TOKEN` ni del archivo `~/.config/ai-usage-tracker/token`.
- Nunca incluyas contenido de prompts ni respuestas; el script ya opera estrictamente en solo lectura sobre métricas agregadas.

## Comandos habituales
Desde la raíz del plugin (`~/.gemini/config/plugins/ai-usage-sync` en macOS/Linux o `%USERPROFILE%\.gemini\config\plugins\ai-usage-sync` en Windows 11):

1. Simulación sin red ni token (`--dry-run`):
   - Windows 11: `python scripts\sync_usage.py --dry-run`
   - macOS / Linux: `python3 scripts/sync_usage.py --dry-run`
2. Sincronización manual inmediata:
   - Windows 11: `python scripts\sync_usage.py`
   - macOS / Linux: `python3 scripts/sync_usage.py`
3. Incluir fuentes opcionales (`~/.hermes`, `~/.vibe`, `~/.mistral/vibe`):
   - Añade `--include-optional`.
4. Cambiar ventana de días (por defecto 30; `0` = todo el historial):
   - Añade `--days 7` o `--days 0`.
