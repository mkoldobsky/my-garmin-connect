# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "garminconnect>=0.3.22,<0.4",
#     "mcp>=2.3,<3",
# ]
# ///
"""Herramientas MCP para Garmin Connect.

Uso local (stdio): lee los tokens guardados por login.py (por defecto en ~/.garminconnect).
Uso remoto: remote.py reutiliza estas herramientas y cambia de dónde salen los tokens
(ver `set_token_backend`). Nunca recibe ni guarda tu contraseña de Garmin.
"""

from __future__ import annotations

import functools
import json
import os
import threading
import time
from datetime import date, datetime, timedelta
from typing import Any, Callable
from zoneinfo import ZoneInfo

from garminconnect import Garmin
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

TOKENSTORE = os.path.expanduser(os.getenv("GARMINTOKENS", "~/.garminconnect"))
MAX_SERIES = int(os.getenv("GARMIN_MAX_SERIES", "48"))  # puntos máx. por serie temporal
CLIENT_MAX_AGE = 30 * 60  # segundos antes de recargar tokens y re-validar la sesión

mcp = MCPServer("garmin")
TOOLS: list[Callable[..., Any]] = []  # para registrarlas también en el servidor remoto

_client: Garmin | None = None
_client_loaded_at = 0.0
_client_lock = threading.Lock()
_last_saved_tokens: str | None = None

# Backend de tokens: por defecto, archivo local. remote.py lo reemplaza por Vercel Blob.
_load_tokens: Callable[[], str | None] | None = None
_save_tokens: Callable[[str], None] | None = None


def set_token_backend(load: Callable[[], str | None], save: Callable[[str], None]) -> None:
    global _load_tokens, _save_tokens
    _load_tokens, _save_tokens = load, save


def _today() -> date:
    tz = os.getenv("GARMIN_TZ")
    return datetime.now(ZoneInfo(tz)).date() if tz else date.today()


def _persist_if_changed() -> None:
    """Si Garmin renovó los tokens durante la llamada, guardarlos (solo backend remoto)."""
    global _last_saved_tokens
    if _client is None:
        return
    current = _client.client.dumps()
    if current == _last_saved_tokens:
        return
    if _save_tokens is not None:
        _save_tokens(current)
    elif _last_saved_tokens is not None:  # modo local: actualizar el archivo
        _client.client.dump(TOKENSTORE)
    _last_saved_tokens = current


def tool(fn):
    """Registra la herramienta y convierte cualquier error en un mensaje legible para Claude."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ToolError:
            raise
        except Exception as e:
            raise ToolError(f"{type(e).__name__}: {e}") from e
        finally:
            try:
                _persist_if_changed()
            except Exception:
                pass
    TOOLS.append(wrapper)
    return mcp.tool()(wrapper)


def client() -> Garmin:
    global _client, _client_loaded_at, _last_saved_tokens
    with _client_lock:
        if _client is not None and time.time() - _client_loaded_at < CLIENT_MAX_AGE:
            return _client
        if _load_tokens is not None:
            tokens = _load_tokens()
            if not tokens:
                raise ToolError("No hay tokens de Garmin guardados en el servidor. "
                                "Corré setup_vercel.sh desde tu Mac para subirlos.")
            g = Garmin()
            g.login(tokens)  # acepta el JSON de tokens directamente; renueva si están por vencer
            _last_saved_tokens = tokens
        else:
            if not os.path.exists(TOKENSTORE):
                raise ToolError(
                    f"No hay tokens en {TOKENSTORE}. Corré primero: uv run --script login.py"
                )
            g = Garmin()
            g.login(TOKENSTORE)
            _last_saved_tokens = g.client.dumps()
        _client, _client_loaded_at = g, time.time()
        return g


def _day(d: str | None) -> str:
    return d or _today().isoformat()


def _shrink(obj: Any) -> Any:
    """Recorta series temporales largas para no gastar contexto."""
    if isinstance(obj, list):
        if len(obj) > MAX_SERIES and all(isinstance(x, (list, int, float)) for x in obj[:5]):
            step = len(obj) / MAX_SERIES
            return [obj[int(i * step)] for i in range(MAX_SERIES)]
        return [_shrink(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _shrink(v) for k, v in obj.items() if v is not None}
    return obj


def _out(obj: Any) -> str:
    return json.dumps(_shrink(obj), ensure_ascii=False, default=str)


ACTIVITY_FIELDS = [
    "activityId", "activityName", "startTimeLocal", "activityType", "distance",
    "duration", "movingDuration", "elevationGain", "averageSpeed", "averageHR",
    "maxHR", "calories", "averageRunningCadenceInStepsPerMinute", "avgPower",
    "normPower", "aerobicTrainingEffect", "anaerobicTrainingEffect",
    "trainingEffectLabel", "activityTrainingLoad", "vO2MaxValue", "locationName",
]


def _summarize_activity(a: dict) -> dict:
    s = {k: a[k] for k in ACTIVITY_FIELDS if a.get(k) is not None}
    if isinstance(s.get("activityType"), dict):
        s["activityType"] = s["activityType"].get("typeKey")
    if s.get("distance"):
        s["distance_km"] = round(s.pop("distance") / 1000, 2)
    if s.get("duration"):
        s["duration_min"] = round(s.pop("duration") / 60, 1)
    if s.get("movingDuration"):
        s["moving_min"] = round(s.pop("movingDuration") / 60, 1)
    return s


# ---------- Salud diaria ----------

@tool
def get_daily_summary(day: str | None = None) -> str:
    """Resumen del día: pasos, calorías, FC en reposo, estrés, Body Battery, minutos de intensidad. day = YYYY-MM-DD (por defecto hoy)."""
    return _out(client().get_user_summary(_day(day)))


@tool
def get_sleep(day: str | None = None) -> str:
    """Sueño de la noche que termina en `day` (YYYY-MM-DD): duración, fases, score, HRV y respiración nocturna."""
    data = client().get_sleep_data(_day(day)) or {}
    # Las series minuto a minuto son enormes; se quedan solo los resúmenes.
    for k in ["sleepMovement", "sleepLevels", "sleepHeartRate", "sleepStress",
              "sleepBodyBattery", "hrvData", "wellnessEpochRespirationDataDTOList",
              "wellnessEpochSPO2DataDTOList", "wellnessEpochRespirationAveragesList",
              "sleepRestlessMoments"]:
        data.pop(k, None)
    return _out(data)


@tool
def get_hrv(day: str | None = None) -> str:
    """HRV (variabilidad de frecuencia cardíaca): promedio nocturno, línea base y estado."""
    data = client().get_hrv_data(_day(day)) or {}
    data.pop("hrvReadings", None)
    return _out(data)


@tool
def get_body_battery(start: str | None = None, end: str | None = None) -> str:
    """Body Battery entre start y end (YYYY-MM-DD). Por defecto los últimos 7 días."""
    end = end or _today().isoformat()
    start = start or (date.fromisoformat(end) - timedelta(days=6)).isoformat()
    data = client().get_body_battery(start, end) or []
    for d in data:
        d.pop("bodyBatteryValuesArray", None)
    return _out(data)


@tool
def get_stress(day: str | None = None) -> str:
    """Estrés del día: promedio, máximo y tiempo en cada nivel."""
    data = client().get_stress_data(_day(day)) or {}
    data.pop("stressValuesArray", None)
    data.pop("bodyBatteryValuesArray", None)
    return _out(data)


@tool
def get_heart_rate(day: str | None = None) -> str:
    """Frecuencia cardíaca del día: reposo, mínima, máxima y promedio de 7 días."""
    data = client().get_heart_rates(_day(day)) or {}
    data.pop("heartRateValues", None)
    return _out(data)


@tool
def get_training_readiness(day: str | None = None) -> str:
    """Training Readiness (disposición para entrenar) y sus factores."""
    return _out(client().get_training_readiness(_day(day)))


@tool
def get_training_status(day: str | None = None) -> str:
    """Estado de entrenamiento: carga aguda/crónica, VO2max, foco de carga."""
    return _out(client().get_training_status(_day(day)))


@tool
def get_body_composition(start: str | None = None, end: str | None = None) -> str:
    """Peso y composición corporal entre start y end (YYYY-MM-DD). Por defecto últimos 30 días."""
    end = end or _today().isoformat()
    start = start or (date.fromisoformat(end) - timedelta(days=29)).isoformat()
    return _out(client().get_body_composition(start, end))


@tool
def get_respiration_and_spo2(day: str | None = None) -> str:
    """Respiración y SpO2 (oxígeno en sangre) del día, resumidos."""
    g = client()
    resp = g.get_respiration_data(_day(day)) or {}
    spo2 = g.get_spo2_data(_day(day)) or {}
    for d, keys in ((resp, ["respirationValuesArray", "respirationAveragesValuesArray"]),
                    (spo2, ["spO2HourlyAverages", "spO2SingleValues", "continuousReadingDTOList"])):
        for k in keys:
            d.pop(k, None)
    return _out({"respiration": resp, "spo2": spo2})


# ---------- Actividades ----------

@tool
def list_activities(limit: int = 20, start: int = 0, activity_type: str | None = None) -> str:
    """Últimas actividades (resumidas). activity_type ej.: running, cycling, swimming, strength_training."""
    acts = client().get_activities(start, min(limit, 100), activity_type)
    if isinstance(acts, dict):
        acts = acts.get("activityList", [])
    return _out([_summarize_activity(a) for a in acts])


@tool
def get_activities_by_date(start: str, end: str | None = None, activity_type: str | None = None) -> str:
    """Actividades entre start y end (YYYY-MM-DD), resumidas."""
    acts = client().get_activities_by_date(start, end, activity_type) or []
    return _out([_summarize_activity(a) for a in acts])


@tool
def get_activity_details(activity_id: str) -> str:
    """Detalle de una actividad y sus vueltas/splits."""
    g = client()
    act = g.get_activity(activity_id)
    try:
        splits = g.get_activity_splits(activity_id)
    except Exception as e:  # algunas actividades no tienen splits
        splits = {"error": str(e)}
    return _out({"activity": act, "splits": splits})


# ---------- Entrenamientos planificados (p. ej. desde TrainingPeaks) ----------

SPORT_FAMILY = {
    "running": "running", "trail_running": "running", "treadmill_running": "running",
    "track_running": "running", "cycling": "cycling", "road_biking": "cycling",
    "indoor_cycling": "cycling", "virtual_ride": "cycling", "mountain_biking": "cycling",
    "gravel_cycling": "cycling", "swimming": "swimming", "lap_swimming": "swimming",
    "open_water_swimming": "swimming", "strength_training": "strength",
}


def _family(key: str | None) -> str:
    return SPORT_FAMILY.get(key or "", key or "?")


def _dur(sec: float) -> str:
    sec = int(sec)
    h, m, s = sec // 3600, sec % 3600 // 60, sec % 60
    if h:
        return f"{h}h{m:02d}"
    if not m:
        return f'{s}"'
    return f"{m}'{s:02d}\"" if s else f"{m}'"


def _pace(v: float | None, sport: str) -> str:
    """Garmin guarda ritmo/velocidad en m/s."""
    if not v:
        return "?"
    if sport == "running":
        sec = 1000 / v
        return f"{int(sec // 60)}:{int(round(sec % 60)):02d}/km"
    return f"{v * 3.6:.1f} km/h"


def _target(st: dict, sport: str) -> str:
    tt = (st.get("targetType") or {}).get("workoutTargetTypeKey")
    lo, hi = st.get("targetValueOne"), st.get("targetValueTwo")
    if st.get("zoneNumber"):
        return f"{tt} Z{st['zoneNumber']}"
    if not tt or tt == "no.target" or lo is None:
        return ""
    rng = lambda f: f(lo) if hi in (None, lo) else f"{f(hi)}–{f(lo)}" if tt.startswith(("pace", "speed")) and sport == "running" else f"{f(lo)}–{f(hi)}"
    if tt.startswith(("pace", "speed")):
        r = rng(lambda v: _pace(v, sport))
        return r.replace("/km–", "–", 1) if sport == "running" else r.replace(" km/h–", "–", 1)
    if tt.startswith("power"):
        return rng(lambda v: f"{v:g}") + " W"
    if tt.startswith("heart"):
        return rng(lambda v: f"{v:g}") + " ppm"
    if tt.startswith("cadence"):
        return rng(lambda v: f"{v:g}") + " rpm"
    return f"{tt} {lo}–{hi}"


def _step_line(st: dict, sport: str) -> str:
    kind = (st.get("stepType") or {}).get("stepTypeKey", "")
    cond = (st.get("endCondition") or {}).get("conditionTypeKey")
    val = st.get("endConditionValue")
    if cond == "time" and val:
        length = _dur(val)
    elif cond == "distance" and val:
        length = f"{val:g} m" if val < 1000 else f"{val / 1000:g} km"
    elif cond == "lap.button":
        length = "hasta apretar lap"
    else:
        length = f"{cond}={val}" if cond else ""
    parts = [kind, length, _target(st, sport)]
    if st.get("description"):
        parts.append(f"({st['description']})")
    return " ".join(p for p in parts if p)


def _compress(lines: list[str]) -> list[str]:
    """Junta bloques repetidos consecutivos: [a,b,a,b,a,b] -> ['3x: a | b']."""
    out, i = [], 0
    while i < len(lines):
        best = (1, 1)  # (largo del bloque, repeticiones)
        for k in range(1, 7):
            block = lines[i:i + k]
            if len(block) < k:
                break
            n = 1
            while lines[i + n * k:i + (n + 1) * k] == block:
                n += 1
            if n > 1 and n * k > best[0] * best[1]:
                best = (k, n)
        k, n = best
        out.append(f"{n}x: " + " | ".join(lines[i:i + k]) if n > 1 else lines[i])
        i += k * n
    return out


def _steps(steps: list[dict], sport: str, ind: str = "") -> list[str]:
    flat: list[str] = []
    for st in sorted(steps, key=lambda s: s.get("stepOrder", 0)):
        if st.get("type") == "RepeatGroupDTO":
            inner = _steps(st.get("workoutSteps", []), sport)
            flat.append(f"{st.get('numberOfIterations')}x: " + " | ".join(inner))
        else:
            flat.append(_step_line(st, sport))
    return _compress(flat)


@tool
def get_planned_workouts(start: str | None = None, end: str | None = None,
                         include_steps: bool = True) -> str:
    """Entrenamientos planificados en el calendario de Garmin (los que manda TrainingPeaks u otra app
    de tu entrenador/a), con su estructura y objetivos, y las actividades registradas ese mismo día y
    deporte para comparar plan vs. realizado. Fechas YYYY-MM-DD; por defecto desde hoy hasta 7 días."""
    g = client()
    start = start or _today().isoformat()
    end = end or (date.fromisoformat(start) + timedelta(days=6)).isoformat()
    scheduled = g.get_scheduled_workouts_by_period(start, end) or []

    acts = g.get_activities_by_date(start, end) or []
    by_day: dict[str, list[dict]] = {}
    for a in acts:
        s = _summarize_activity(a)
        by_day.setdefault(str(s.get("startTimeLocal", ""))[:10], []).append(s)

    out = []
    for item in sorted(scheduled, key=lambda x: x.get("calendarDate", "")):
        wk = item.get("workout") or {}
        wid = wk.get("workoutId")
        detail = wk
        if include_steps and wid:
            try:
                detail = g.get_workout_by_id(wid)
            except Exception:
                pass
        sport = (detail.get("sportType") or {}).get("sportTypeKey")
        day = item.get("calendarDate")
        entry: dict[str, Any] = {
            "date": day,
            "sport": sport,
            "name": item.get("newName") if item.get("nameChanged") else detail.get("workoutName"),
            "workoutId": wid,
        }
        if detail.get("estimatedDurationInSecs"):
            entry["estimated_duration"] = _dur(detail["estimatedDurationInSecs"])
        if detail.get("estimatedDistanceInMeters"):
            entry["estimated_km"] = round(detail["estimatedDistanceInMeters"] / 1000, 2)
        if detail.get("description"):
            entry["description"] = detail["description"]
        if include_steps:
            steps: list[str] = []
            for seg in detail.get("workoutSegments") or []:
                steps += _steps(seg.get("workoutSteps") or [], _family(sport))
            entry["steps"] = steps
        if item.get("associatedActivityId"):
            entry["linked_activity_id"] = item["associatedActivityId"]
        same_day = by_day.get(day, [])
        entry["done_same_sport"] = [a for a in same_day if _family(a.get("activityType")) == _family(sport)]
        entry["other_activities_that_day"] = [
            f"{a.get('activityType')} {a.get('duration_min')} min" for a in same_day
            if _family(a.get("activityType")) != _family(sport)]
        out.append(entry)

    planned_days = {e["date"] for e in out}
    unplanned = [a for d, lst in sorted(by_day.items()) if d not in planned_days for a in lst]
    return _out({"planned": out, "activities_on_unplanned_days": unplanned,
                 "note": "Ritmos convertidos de m/s a min/km. Objetivos de FC bajos (<100) suelen ser % de FC máx o umbral."})


# ---------- Rendimiento ----------

@tool
def get_performance(day: str | None = None) -> str:
    """VO2max, predicciones de carrera (5K/10K/21K/42K) y récords personales."""
    g = client()
    out: dict[str, Any] = {}
    for name, fn in (("max_metrics", lambda: g.get_max_metrics(_day(day))),
                     ("race_predictions", g.get_race_predictions),
                     ("personal_records", g.get_personal_record)):
        try:
            out[name] = fn()
        except Exception as e:
            out[name] = {"error": str(e)}
    return _out(out)


if __name__ == "__main__":
    mcp.run()
