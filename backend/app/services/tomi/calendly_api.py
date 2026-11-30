"""Cliente mínimo de la API de Calendly (v2) para que Tommy cancele y reagende citas.

Variables de entorno:
  CALENDLY_TOKEN     token personal de una cuenta ADMIN de la organización (Calendly →
                     Integraciones → API y webhooks). Con o sin el prefijo "Bearer ".
  CALENDLY_ORG_URI   URI de la organización (opcional: si falta se toma de /users/me).

Ninguna función levanta: todas devuelven {ok, ...} con `detalle` si algo falla, igual que
`wati.enviar_plantilla`. Sin token, todo devuelve ok=False sin llamar a nada.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import httpx

log = logging.getLogger("tomi.calendly")

BASE = "https://api.calendly.com"
ZONA_MX = "America/Mexico_City"
_org_cache: Dict[str, str] = {}


def configurado() -> bool:
    return bool(os.getenv("CALENDLY_TOKEN", "").strip())


def _headers() -> Dict[str, str]:
    t = os.getenv("CALENDLY_TOKEN", "").strip()
    return {"Authorization": t if t.lower().startswith("bearer ") else f"Bearer {t}",
            "Content-Type": "application/json"}


def _llamar(metodo: str, url: str, **kw) -> Dict[str, Any]:
    if not configurado():
        return {"ok": False, "status": None, "detalle": "CALENDLY_TOKEN no configurado"}
    if not url.startswith("http"):
        url = BASE + url
    try:
        r = httpx.request(metodo, url, headers=_headers(), timeout=20, **kw)
        try:
            data = r.json() if r.content else {}
        except ValueError:
            data = {"raw": r.text[:300]}
        ok = r.status_code < 300
        if not ok:
            log.warning("Calendly %s %s → %s: %s", metodo, url, r.status_code, data)
        return {"ok": ok, "status": r.status_code, "data": data,
                "detalle": None if ok else (data.get("message") or data.get("title") or str(data))[:300]}
    except Exception as e:  # noqa: BLE001
        log.error("Calendly %s %s error: %s", metodo, url, e)
        return {"ok": False, "status": None, "data": {}, "detalle": str(e)[:300]}


def organizacion() -> Optional[str]:
    org = os.getenv("CALENDLY_ORG_URI", "").strip() or _org_cache.get("org")
    if org:
        return org
    r = _llamar("GET", "/users/me")
    org = ((r.get("data") or {}).get("resource") or {}).get("current_organization") if r["ok"] else None
    if org:
        _org_cache["org"] = org
    return org


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000000Z")


def _parse(s: str) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def buscar_evento(correo: str, inicio: datetime, tolerancia_min: int = 5) -> Dict[str, Any]:
    """El evento activo de Calendly de ese invitado que empieza a esa hora (la de la fila de Notion)."""
    org = organizacion()
    if not org:
        return {"ok": False, "detalle": "no pude leer la organización de Calendly"}
    if not correo or not inicio:
        return {"ok": False, "detalle": "la cita no tiene correo del invitado o fecha"}
    r = _llamar("GET", "/scheduled_events", params={
        "organization": org, "invitee_email": correo.strip().lower(), "status": "active",
        "min_start_time": _iso(inicio - timedelta(minutes=tolerancia_min)),
        "max_start_time": _iso(inicio + timedelta(minutes=tolerancia_min)),
        "count": 10})
    if not r["ok"]:
        return {"ok": False, "detalle": r["detalle"]}
    eventos = (r.get("data") or {}).get("collection") or []
    if not eventos:
        return {"ok": False, "detalle": "no encontré la cita en Calendly (¿ya la cancelaron o movieron?)"}
    return {"ok": True, "evento": eventos[0]}


def invitado(evento_uri: str, correo: str = "") -> Dict[str, Any]:
    r = _llamar("GET", f"{evento_uri}/invitees", params={"count": 10, "status": "active"})
    if not r["ok"]:
        return {"ok": False, "detalle": r["detalle"]}
    inv = (r.get("data") or {}).get("collection") or []
    correo = (correo or "").strip().lower()
    elegido = next((i for i in inv if (i.get("email") or "").lower() == correo), inv[0] if inv else None)
    return {"ok": bool(elegido), "invitado": elegido, "detalle": None if elegido else "la cita no tiene invitado"}


def horarios_libres(event_type: str, desde: datetime, hasta: datetime) -> Dict[str, Any]:
    """Horarios disponibles del tipo de evento (Calendly acepta hasta 7 días por consulta)."""
    desde = max(desde, datetime.now(timezone.utc) + timedelta(minutes=5))
    hasta = min(hasta, desde + timedelta(days=7) - timedelta(minutes=1))
    r = _llamar("GET", "/event_type_available_times",
                params={"event_type": event_type, "start_time": _iso(desde), "end_time": _iso(hasta)})
    if not r["ok"]:
        return {"ok": False, "detalle": r["detalle"], "horarios": []}
    hs = [h for h in (r.get("data") or {}).get("collection") or [] if h.get("status") == "available"]
    return {"ok": True, "horarios": [_parse(h["start_time"]) for h in hs if _parse(h.get("start_time"))]}


_LUGAR = {"zoom": "zoom_conference", "google_conference": "google_conference",
          "microsoft_teams_conference": "microsoft_teams_conference", "gotomeeting": "gotomeeting_conference"}


def crear_invitado(event_type: str, inicio: datetime, nombre: str, correo: str,
                   lugar: Optional[Dict[str, Any]] = None, zona: str = ZONA_MX) -> Dict[str, Any]:
    """Agenda una cita nueva para ese invitado (API de agendado de Calendly, planes pagos)."""
    body: Dict[str, Any] = {"event_type": event_type, "start_time": _iso(inicio),
                            "invitee": {"name": nombre or correo, "email": correo, "timezone": zona}}
    kind = _LUGAR.get((lugar or {}).get("type", ""), None)
    if kind:
        body["location"] = {"kind": kind}
    r = _llamar("POST", "/invitees", json=body)
    if not r["ok"]:
        return {"ok": False, "detalle": r["detalle"]}
    res = (r.get("data") or {}).get("resource") or {}
    return {"ok": True, "invitado": res, "evento_uri": res.get("event")}


def cancelar(evento_uri: str, motivo: str) -> Dict[str, Any]:
    r = _llamar("POST", f"{evento_uri}/cancellation", json={"reason": (motivo or "Cancelada por Tommy")[:500]})
    return {"ok": r["ok"], "detalle": r["detalle"]}
