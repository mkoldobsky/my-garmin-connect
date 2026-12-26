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

## 4. Servidor remoto en Vercel (para usarlo desde el celular / Claude Duet)

`remote.py` expone las mismas herramientas por HTTP en `/mcp`, protegido con OAuth de un solo usuario.
Los tokens de Garmin se guardan en un Vercel Blob privado y se renuevan solos.

```bash
vercel deploy --prod                                   # crea el proyecto y despliega
vercel blob create-store garmin-mcp --access private --yes --environment production
vercel env add GARMIN_TZ production                    # ej. America/Argentina/Buenos_Aires
./setup_vercel.sh                                      # secreto OAuth, contraseña de dueño, tokens y redeploy
```

Después, en Claude: **Configuración → Conectores → Agregar conector personalizado** con la URL
`https://<tu-proyecto>.vercel.app/mcp`. Claude abre una página donde escribís la contraseña de dueño
(no la de Garmin).

Mantenimiento:

| Situación | Comando |
|---|---|
| Garmin pide login de nuevo | `uv run --script login.py && ./setup_vercel.sh tokens` |
| Cambiar la contraseña de dueño | `./setup_vercel.sh password` |
| Desconectar todos los clientes | `./setup_vercel.sh revoke` |

### Un servidor para otra persona

Cada persona tiene su propio proyecto de Vercel, con Blob, contraseña de dueño y tokens separados.
Con el proyecto creado y su vínculo en `.vercel/<proyecto>.json`:

```bash
./setup_vercel.sh all <proyecto>
```

Pide el login de Garmin de esa persona (tokens en `~/.garminconnect-<proyecto>`) y su contraseña de dueño.
Para renovar el login: `rm -r ~/.garminconnect-<proyecto> && ./setup_vercel.sh tokens <proyecto>`.

Probar el flujo completo: `uv run python tests/oauth_flow.py https://<tu-proyecto>.vercel.app`

Seguridad: solo se aceptan redirecciones OAuth a claude.ai / claude.com (y localhost); los tokens de
acceso duran 1 h y los de refresco 30 días; la contraseña incorrecta demora 2 s cada intento.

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
