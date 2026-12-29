# AI Usage Sync (Plugin para Google Antigravity)

Plugin oficial para **Google Antigravity** (App, CLI e IDE) que lee en modo **solo lectura** el consumo diario de tokens de Antigravity (y opcionalmente **Hermes** / **Mistral Vibe**) y envía únicamente métricas numéricas agregadas al endpoint `POST /api/ingest` de [`Dukko/ai-usage-tracker`](https://github.com/Dukko/ai-usage-tracker) `v0.1.1` (por defecto `https://tokens-m1n.exe.xyz`).

Multiplataforma con soporte prioritario para **Windows 11**, además de macOS y Linux. **Sin dependencias externas**: usa solo la librería estándar de Python 3 (`sqlite3`, `json`, `urllib.request`) y un lanzador mínimo de Node.js para hooks y sidecar.

## Formato oficial implementado

Sigue la especificación oficial de [plugins de Google Antigravity](https://antigravity.google/docs/build-plugins/) (`https://antigravity.google/schemas/v1/plugin.json`):

```text
ai-usage-sync/
├── plugin.json                         # Manifiesto oficial (esquema v1)
├── hooks.json                          # Hook nativo Stop (sincronización con throttling)
├── skills/
│   └── usage-sync/
│       └── SKILL.md                    # Skill invocable con /usage-sync
├── sidecars/
│   └── usage-sync-daemon/
│       └── sidecar.json                # Sidecar de segundo plano (Antigravity App, global)
├── scripts/
│   ├── sync_usage.py                   # CLI en Python stdlib (solo lectura)
│   ├── hook_launcher.js                # Lanzador multiplataforma para Windows/macOS/Linux
│   └── install-windows-task.ps1        # Helper opcional para Task Scheduler (Windows 11)
├── tests/
│   └── test_sync_usage.py              # Pruebas unitarias (unittest stdlib)
├── .gitignore
├── LICENSE                             # MIT
└── README.md
```

## Privacidad y seguridad

- **Solo lectura**: abre las bases de datos SQLite (`*.db`) con URI `mode=ro` para no bloquear ni modificar sesiones activas de Antigravity.
- **Sin prompts ni respuestas**: extrae únicamente fecha (`YYYY-MM-DD`), nombre de modelo y contadores numéricos (`input`, `output`, `cache_read`, `cache_write`, `requests`, `cost_usd`). Nunca envía ni registra texto de conversación.
- **Sin secretos en el repo**: el push token se lee en tiempo de ejecución desde `TRACKER_PUSH_TOKEN` o desde `~/.config/ai-usage-tracker/token` (en Windows también `%APPDATA%\ai-usage-tracker\token`).

## 1. Crear el push token en `tokens-m1n`

1. Abre `https://tokens-m1n.exe.xyz` e inicia sesión.
2. Crea una cuenta **Local tool (push) → OpenCode** **separada por cada máquina** (importante porque `SaveResult` sobrescribe por `(account_id, day, model)`).
3. Copia el token con formato `<id>.<secret>`.

## 2. Instalación en Windows 11 (y macOS/Linux)

### Opción A: Vía CLI oficial (`agy`)

```powershell
# Desde la carpeta clonada del repositorio
agy plugin validate --strict .
agy plugin install .
agy plugin list
```

### Opción B: Instalación manual global

Clona o copia el contenido del repositorio en la ruta global de plugins de Antigravity:

- **Windows 11 (PowerShell)**:
  ```powershell
  git clone https://github.com/M1n-74316D65/antigravity-ai-usage-sync.git "$env:USERPROFILE\.gemini\config\plugins\ai-usage-sync"
  ```
- **macOS / Linux**:
  ```bash
  git clone https://github.com/M1n-74316D65/antigravity-ai-usage-sync.git ~/.gemini/config/plugins/ai-usage-sync
  ```

> **Nota sobre sidecars**: el componente `sidecars/usage-sync-daemon/sidecar.json` solo se ejecuta en **Antigravity App** para plugins instalados a nivel global (`~/.gemini/config/plugins/`). Además, como el sidecar declara `args`, Antigravity instala el plugin **deshabilitado por defecto** hasta que lo habilites en la sección **Customizations / Plugins**. En CLI o plugins de workspace (`.agents/plugins/`), siguen funcionando la skill `/usage-sync`, el hook `Stop` y el CLI directo.

## 3. Configurar URL, etiqueta y token

Guarda el token fuera del repositorio (recomendado):

- **Windows 11 (PowerShell)**:
  ```powershell
  New-Item -ItemType Directory -Force -Path "$env:USERPROFILE\.config\ai-usage-tracker" | Out-Null
  Set-Content -Path "$env:USERPROFILE\.config\ai-usage-tracker\token" -Value "<id>.<secret>" -NoNewline
  ```
  O como variable de entorno de usuario:
  ```powershell
  setx TRACKER_PUSH_TOKEN "<id>.<secret>"
  ```
- **macOS / Linux**:
  ```bash
  mkdir -p ~/.config/ai-usage-tracker
  printf '%s' '<id>.<secret>' > ~/.config/ai-usage-tracker/token
  chmod 600 ~/.config/ai-usage-tracker/token
  ```

Opcionalmente crea `~/.config/ai-usage-tracker/config.json` (en Windows 11 también se admite `%APPDATA%\ai-usage-tracker\config.json` como respaldo, al igual que con `token`) para personalizar opciones sin pasar flags:

```json
{
  "url": "https://tokens-m1n.exe.xyz",
  "source": "antigravity-win11",
  "days": 30,
  "interval_minutes": 60,
  "include_optional": false
}
```

## 4. Probar con `--dry-run`

Antes de enviar datos, verifica qué filas se generan (no requiere token ni realiza peticiones de red):

```powershell
# Windows 11
python "$env:USERPROFILE\.gemini\config\plugins\ai-usage-sync\scripts\sync_usage.py" --dry-run

# Incluir también ~/.hermes, ~/.vibe y ~/.mistral/vibe
python "$env:USERPROFILE\.gemini\config\plugins\ai-usage-sync\scripts\sync_usage.py" --dry-run --include-optional
```

En macOS/Linux sustituye `python` por `python3` y la ruta por `~/.gemini/config/plugins/ai-usage-sync/scripts/sync_usage.py`.

Cuando el resultado te parezca correcto, ejecuta sin `--dry-run` para hacer el primer envío. Deberías ver `{"ok": true, "rows": <n>}`.

También puedes invocarlo desde el chat de Antigravity con `/usage-sync`.

## 5. Programación opcional en Windows 11 (Task Scheduler)

Si quieres sincronizar aunque no abras Antigravity App (o si usas principalmente CLI/IDE), puedes registrar una tarea periódica con el script incluido:

```powershell
powershell -ExecutionPolicy Bypass -File "$env:USERPROFILE\.gemini\config\plugins\ai-usage-sync\scripts\install-windows-task.ps1" -IntervalMinutes 60
```

Añade `-IncludeOptional` si también quieres escanear `~/.hermes`, `~/.vibe` y `~/.mistral/vibe`.

Para eliminarla más adelante:

```powershell
Unregister-ScheduledTask -TaskName "AntigravityAIUsageSync" -Confirm:$false
```

## Fuentes locales analizadas

- Antigravity (siempre activas, en solo lectura):
  - `~/.gemini/antigravity/brain/*/.system_generated/logs/transcript.jsonl` (**fuente principal**: entradas `PLANNER_RESPONSE`; también variantes `antigravity-cli`, `antigravity-ide`)
  - `~/.gemini/antigravity/conversations/*.db` (se escanea en solo lectura si está presente; variantes `antigravity-cli`, `antigravity-ide`)
- Opcionales (`--include-optional` o `"include_optional": true`):
  - `~/.hermes`
  - `~/.vibe`
  - `~/.mistral/vibe`

## Pruebas unitarias

```bash
python3 -m unittest discover -s tests -v
```

## Licencia

MIT © 2026 David Mato Gagino
