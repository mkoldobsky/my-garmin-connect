# garmin-mcp

Servidor MCP local que le da a Claude acceso de solo lectura a tus datos de Garmin Connect.
Usa la librería no oficial [`garminconnect`](https://github.com/cyberjunky/python-garminconnect).

## 1. Login (una sola vez)

```bash
uv run --script login.py
```

Pide email, contraseña y código MFA si lo tenés activado. La contraseña no se guarda:
solo quedan tokens en `~/.garminconnect` (permisos 600). Si algún día deja de andar, repetí este paso.

## 2. Registrar en Claude Code

Desde esta carpeta:

```bash
claude mcp add garmin --scope user -- uv run --script "$PWD/server.py"
```

## 3. Registrar en Claude Desktop (opcional)

En `~/Library/Application Support/Claude/claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "garmin": {
      "command": "/opt/homebrew/bin/uv",
      "args": ["run", "--script", "/RUTA/A/garmin-mcp/server.py"]
    }
  }
}
```

## Herramientas

| Herramienta | Qué trae |
|---|---|
| `get_daily_summary` | Pasos, calorías, FC reposo, estrés, Body Battery |
| `get_sleep` | Duración, fases, score de sueño |
| `get_hrv` | HRV nocturna, línea base, estado |
| `get_body_battery` | Body Battery por día (rango) |
| `get_stress` | Estrés del día |
| `get_heart_rate` | FC reposo / mín / máx |
| `get_training_readiness` | Disposición para entrenar |
| `get_training_status` | Carga aguda/crónica, VO2max |
| `get_body_composition` | Peso y composición (rango) |
| `get_respiration_and_spo2` | Respiración y SpO2 |
| `list_activities` / `get_activities_by_date` | Actividades resumidas |
| `get_activity_details` | Detalle y splits de una actividad |
| `get_performance` | VO2max, predicciones de carrera, récords |
| `get_planned_workouts` | Entrenamientos planificados (los que manda TrainingPeaks u otra app al calendario de Garmin) con pasos y objetivos, comparados con lo que registraste ese día |

Las fechas son `YYYY-MM-DD`; por defecto, hoy. Las series minuto a minuto se recortan
(`GARMIN_MAX_SERIES`, 48 puntos por defecto) para no llenar el contexto.
