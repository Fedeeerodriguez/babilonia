"""Tommy cancela o reagenda una cita de Calendly a pedido de un participante por WhatsApp.

Quien escribe puede ser el INVITADO (cliente / prospecto), el ASESOR o el CENTINELA (en Notion,
"Cerrador"). La conversación va en pasos y nada se cambia sin confirmación:

  consultar  → las próximas citas Activas de quien escribe (filtra por con quién / qué día).
  horarios   → horarios libres del mismo tipo de evento, próximos 7 días (para reagendar).
  cancelar   → (confirmado) cancela en Calendly.
  reagendar  → (confirmado) agenda el nuevo horario y DESPUÉS cancela la cita vieja.

Al cambiar: registra en la fila de "Eventos Calendly" (Notion) y avisa por WhatsApp a los
DEMÁS participantes (nunca al que lo pidió). Calendly además manda su propio correo.

Variables de entorno:
  CITAS_GESTION_ACTIVO=0          apagado (default): solo consultar responde
  CITAS_GESTION_DRY_RUN=1         simula (default): no toca Calendly, Notion ni WATI
  CITAS_AVISO_CLIENTE_ACTIVO=0    aviso al cliente apagado hasta que WATI apruebe la plantilla
  WATI_PLANTILLA_CITA_CLIENTE=aviso_cita_cliente
  CALENDLY_TOKEN / CALENDLY_ORG_URI (ver calendly_api.py)
"""
from __future__ import annotations

import logging
import os
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from app import models
from app.services.tomi import avisos_citas as avc
from app.services.tomi import calendly_api as cal
from app.services.tomi import notion_client as nc
from app.services.tomi import wati

log = logging.getLogger("tomi.gestion_citas")

MX = timezone(timedelta(hours=-6))          # México centro, sin horario de verano desde 2022
ROL_NOTION = {"invitado": "Cliente", "asesor": "Asesor", "centinela": "Centinela"}
VARIABLES_PLANTILLA_CLIENTE = ("name", "accion", "fecha_cita", "detalle", "asesor")
MAX_HORARIOS = 6


def activo() -> bool:
    return avc._flag("CITAS_GESTION_ACTIVO", "0")


def dry_run() -> bool:
    return avc._flag("CITAS_GESTION_DRY_RUN", "1")


def aviso_cliente_activo() -> bool:
    return avc._flag("CITAS_AVISO_CLIENTE_ACTIVO", "0")


def _plantilla_cliente() -> str:
    return os.getenv("WATI_PLANTILLA_CITA_CLIENTE", "aviso_cita_cliente")


# ------------------------------------------------------------------ quién es quién en la cita
def _sufijo(tel: Any) -> str:
    d = re.sub(r"\D", "", avc._uno(tel))
    return d[-10:] if len(d) >= 10 else ""


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", s).strip()


def rol_en_cita(ev: Dict[str, Any], wa_id: str, correo: str = "") -> Optional[str]:
    """Qué es quien escribe en esta cita: invitado, asesor o centinela (None = no participa)."""
    yo = _sufijo(wa_id)
    if yo:
        for rol, campo in (("invitado", "Teléfono"), ("asesor", "Teléfono Asesor"), ("centinela", "Teléfono Cerrador")):
            if _sufijo(ev.get(campo)) == yo:
                return rol
    correo = (correo or "").strip().lower()
    if correo and avc._uno(ev.get("Correo invitado")).lower() == correo:
        return "invitado"
    return None


def _nombres(ev: Dict[str, Any]) -> Dict[str, str]:
    return {"invitado": avc._uno(ev.get("Nombre del invitado")),
            "asesor": avc._uno(ev.get("Nombre de Asesor")),
            "centinela": avc._uno(ev.get("Nombre de Cerrador")) or avc._uno(ev.get("Cerrador"))}


def _con_quien(ev: Dict[str, Any], rol: str) -> str:
    n = _nombres(ev)
    if rol == "invitado":
        return " y ".join(x for x in (n["asesor"], n["centinela"]) if x) or "tu asesor"
    return n["invitado"] or "el invitado"


def _resumen(ev: Dict[str, Any], rol: str) -> Dict[str, Any]:
    return {"evento_id": ev["_id"], "fecha": avc.fecha_legible(avc._fecha(ev)),
            "tipo": avc._uno(ev.get("Evento ")) or avc._uno(ev.get("Tipo de Evento")) or "reunión",
            "con_quien": _con_quien(ev, rol), "tu_rol": rol}


def _coincide_nombre(ev: Dict[str, Any], rol: str, con_quien: str) -> bool:
    otros = [v for k, v in _nombres(ev).items() if k != rol and v]
    texto = _norm(" ".join(otros))
    palabras = [p for p in _norm(con_quien).split() if len(p) >= 3]
    return all(p in texto for p in palabras) if palabras else True


def _coincide_fecha(ev: Dict[str, Any], fecha: str) -> bool:
    f = avc._fecha(ev)
    return bool(f) and f.date().isoformat() == fecha.strip()[:10]


def _mis_citas(wa_id: str, correo: str = "") -> List[Tuple[Dict[str, Any], str]]:
    out = []
    for ev in avc.citas_activas():
        rol = rol_en_cita(ev, wa_id, correo)
        if rol and avc._fecha(ev) and avc._fecha(ev) > datetime.now(timezone.utc):
            out.append((ev, rol))
    return out


def consultar(wa_id: str, correo: str = "", con_quien: str = "", fecha: str = "") -> Dict[str, Any]:
    citas = _mis_citas(wa_id, correo)
    if con_quien:
        citas = [(e, r) for e, r in citas if _coincide_nombre(e, r, con_quien)] or citas
    if fecha:
        citas = [(e, r) for e, r in citas if _coincide_fecha(e, fecha)] or citas
    if not citas:
        return {"encontrado": False, "citas": [],
                "detalle": "No encontré citas próximas tuyas con este WhatsApp"
                           + (" ni con ese correo." if correo else ". Pídele el correo con el que se agendó la cita.")}
    return {"encontrado": True, "citas": [_resumen(e, r) for e, r in citas[:5]],
            "siguiente": ("Si hay más de una, pregunta cuál. Para reagendar pide horarios (accion=horarios). "
                          "Antes de cancelar o reagendar, repite qué vas a hacer y espera el sí.")}


def _cita(wa_id: str, evento_id: str, correo: str = "") -> Tuple[Optional[Dict[str, Any]], Optional[str], str]:
    for ev in avc.citas_activas():
        if ev.get("_id") == evento_id:
            rol = rol_en_cita(ev, wa_id, correo)
            if not rol:
                return None, None, "Esa cita no es tuya: solo el invitado, el asesor o el centinela pueden cambiarla."
            f = avc._fecha(ev)
            if not f or f <= datetime.now(timezone.utc):
                return None, None, "Esa cita ya pasó: no se puede cambiar."
            return ev, rol, ""
    return None, None, "No encontré esa cita activa (¿ya se canceló o se movió?). Vuelve a consultar."


# ------------------------------------------------------------------ horarios para reagendar
def _legible_mx(dt: datetime) -> str:
    return avc.fecha_legible(dt.astimezone(MX))


def _repartir(horarios: List[datetime], n: int = MAX_HORARIOS) -> List[datetime]:
    """Hasta n opciones repartidas: primero uno por día y franja (mañana/tarde), en orden."""
    elegidos, vistos = [], set()
    for h in sorted(horarios):
        franja = (h.astimezone(MX).date(), h.astimezone(MX).hour < 14)
        if franja not in vistos:
            vistos.add(franja)
            elegidos.append(h)
        if len(elegidos) >= n:
            break
    for h in sorted(horarios):                 # si faltan, completar con los que quedan
        if len(elegidos) >= n:
            break
        if h not in elegidos:
            elegidos.append(h)
    return sorted(elegidos)


def _evento_calendly(ev: Dict[str, Any]) -> Dict[str, Any]:
    return cal.buscar_evento(avc._uno(ev.get("Correo invitado")), avc._fecha(ev))


def horarios(wa_id: str, evento_id: str, correo: str = "", desde: str = "") -> Dict[str, Any]:
    ev, rol, error = _cita(wa_id, evento_id, correo)
    if not ev:
        return {"ok": False, "detalle": error}
    c = _evento_calendly(ev)
    if not c["ok"]:
        return {"ok": False, "detalle": c["detalle"]}
    inicio = datetime.now(timezone.utc)
    if desde:
        try:
            inicio = max(inicio, datetime.fromisoformat(desde[:10]).replace(tzinfo=MX))
        except ValueError:
            pass
    libres = cal.horarios_libres(c["evento"]["event_type"], inicio, inicio + timedelta(days=7))
    if not libres["ok"]:
        return {"ok": False, "detalle": libres["detalle"]}
    hs = _repartir(libres["horarios"])
    if not hs:
        return {"ok": True, "horarios": [], "detalle": "No hay horarios libres en los próximos 7 días; prueba otra semana (desde=AAAA-MM-DD)."}
    return {"ok": True, "cita": _resumen(ev, rol),
            "horarios": [{"inicio": h.astimezone(timezone.utc).isoformat(), "legible": _legible_mx(h) + " (hora centro de México)"} for h in hs],
            "siguiente": "Ofrécelos tal cual; cuando elija, confirma y llama accion=reagendar con su `inicio`."}


# ------------------------------------------------------------------ Notion
def _registrar_notion(ev_id: str, estado: str, rol: str, motivo: str,
                      nueva: Optional[datetime]) -> Dict[str, Any]:
    ahora = datetime.now(timezone.utc).isoformat()
    props: Dict[str, Any] = {
        "Estado": {"select": {"name": estado}},
        "Cambio pedido por": {"select": {"name": ROL_NOTION.get(rol, rol)}},
        "Motivo del cambio": {"rich_text": [{"text": {"content": (motivo or "sin motivo")[:1900]}}]},
        "Fecha del cambio": {"date": {"start": ahora}},
        "Gestionado por Tommy": {"checkbox": True},
    }
    if nueva:
        props["Nueva fecha"] = {"date": {"start": nueva.astimezone(MX).isoformat()}}
    try:
        nc._retry_429(nc._client().pages.update, page_id=ev_id, properties=props)
        return {"ok": True}
    except Exception as e:  # noqa: BLE001 — p. ej. faltan las columnas nuevas en la base
        log.warning("gestion_citas: Notion completo falló (%s); pruebo solo Estado", e)
        try:
            nc._retry_429(nc._client().pages.update, page_id=ev_id, properties={"Estado": props["Estado"]})
            return {"ok": True, "parcial": True, "detalle": f"solo se actualizó Estado: {str(e)[:200]}"}
        except Exception as e2:  # noqa: BLE001
            return {"ok": False, "detalle": str(e2)[:300]}


# ------------------------------------------------------------------ avisos por WhatsApp
def _destinatarios(ev: Dict[str, Any], rol_pide: str, wa_id: str) -> List[Dict[str, str]]:
    """Los otros participantes. El invitado entra como 'cliente' cuando el cambio no lo pidió él."""
    yo = _sufijo(wa_id)
    out = [d for d in avc.destinatarios(ev) if d["rol"] != rol_pide and _sufijo(d.get("numero")) != yo]
    if rol_pide != "invitado":
        out.append({"rol": "cliente", "nombre": avc._uno(ev.get("Nombre del invitado")),
                    "numero": wati.numero_whatsapp(avc._uno(ev.get("Teléfono"))) or ""})
    return out


def parametros_cliente(dest: Dict[str, str], ev: Dict[str, Any], accion: str, detalle: str, quien: str
                       ) -> Dict[str, str]:
    p = {"name": (dest.get("nombre") or "").split(" ")[0] or "hola", "accion": accion,
         "fecha_cita": avc.fecha_legible(avc._fecha(ev)), "detalle": detalle, "asesor": quien or "tu asesor"}
    return {k: p[k] for k in VARIABLES_PLANTILLA_CLIENTE}


def _avisar(db: Session, ev: Dict[str, Any], rol_pide: str, wa_id: str, estado: str,
            detalle: str, simular: bool) -> List[Dict[str, str]]:
    quien = _nombres(ev).get(rol_pide) or ROL_NOTION.get(rol_pide, "")
    verbo = "canceló" if estado == "Cancelada" else "reagendó"
    hechos = []
    for d in _destinatarios(ev, rol_pide, wa_id):
        if d["rol"] == "cliente":
            params = parametros_cliente(d, ev, f"se {'canceló' if estado == 'Cancelada' else 'reagendó'}", detalle, quien)
        else:
            accion = verbo if rol_pide == "invitado" else f"tiene {estado.lower()} (lo pidió {quien})"
            params = avc.parametros(d, ev, accion, detalle)
        if simular:
            hechos.append({"rol": d["rol"], "nombre": d.get("nombre", ""), "estado": "simulado"})
            continue
        fila = avc._reservar(db, ev["_id"], estado, d, ev)
        if fila is None:
            hechos.append({"rol": d["rol"], "nombre": d.get("nombre", ""), "estado": "ya_avisado"})
            continue
        if d["rol"] == "cliente":
            fila.mensaje = " | ".join(f"{k}={v}" for k, v in params.items())
            fila.intentos = (fila.intentos or 0) + 1
            if not fila.numero:
                fila.estado, fila.resultado = "sin_numero", "el invitado no tiene teléfono en Notion"
            elif not aviso_cliente_activo():
                fila.estado, fila.resultado = "pendiente_plantilla", "plantilla aviso_cita_cliente sin aprobar/activar"
            else:
                r = wati.enviar_plantilla(fila.numero, _plantilla_cliente(), params, broadcast="gestion_citas")
                fila.estado, fila.resultado = ("enviado" if r["ok"] else "error"), str(r.get("detalle"))[:1000]
            db.commit()
            est = fila.estado
        else:
            est = avc._enviar(db, fila, params, False)
        hechos.append({"rol": d["rol"], "nombre": d.get("nombre", ""), "estado": est})
    # La automatización Calendly→Notion también va a marcar la cita (Cancelada, aunque se haya
    # reagendado): se reservan esas claves para que el vigilante no vuelva a avisar.
    if not simular:
        for otro in ("Cancelada", "Reagendada"):
            if otro == estado:
                continue
            for d in _destinatarios(ev, rol_pide, wa_id):
                fila = avc._reservar(db, ev["_id"], otro, d, ev)
                if fila is not None:
                    fila.estado, fila.resultado = "cubierto", f"ya avisado como {estado} por Tommy"
                    db.commit()
    return hechos


# ------------------------------------------------------------------ cancelar / reagendar
def _ya_cambiada(db: Session, evento_id: str) -> bool:
    return db.query(models.CambioCita).filter(models.CambioCita.evento_id == evento_id,
                                              models.CambioCita.estado.in_(("en_curso", "hecho"))).first() is not None


def cambiar(db: Session, wa_id: str, accion: str, evento_id: str, motivo: str = "",
            inicio: str = "", confirmado: bool = False, correo: str = "",
            simular: Optional[bool] = None) -> Dict[str, Any]:
    simular = dry_run() if simular is None else simular
    if accion not in ("cancelar", "reagendar"):
        return {"ok": False, "detalle": "accion inválida"}
    if not activo():
        return {"ok": False, "detalle": "Todavía no puedo cambiar citas yo solo. Avísale a tu asesor o usa el link para reagendar."}
    if not confirmado:
        return {"ok": False, "detalle": "Falta la confirmación: repite qué vas a hacer y pide el sí antes de llamar con confirmado=true."}
    ev, rol, error = _cita(wa_id, evento_id, correo)
    if not ev:
        return {"ok": False, "detalle": error}
    nueva = None
    if accion == "reagendar":
        try:
            nueva = datetime.fromisoformat(inicio.replace("Z", "+00:00"))
            if nueva.tzinfo is None:
                nueva = nueva.replace(tzinfo=MX)
        except (AttributeError, ValueError):
            return {"ok": False, "detalle": "Falta el horario nuevo (inicio, en ISO, de la lista de horarios)."}
        if nueva <= datetime.now(timezone.utc):
            return {"ok": False, "detalle": "Ese horario ya pasó; pide horarios de nuevo."}
    if _ya_cambiada(db, evento_id):
        return {"ok": False, "detalle": "Esa cita ya se cambió hace un momento. Vuelve a consultar."}

    estado = "Cancelada" if accion == "cancelar" else "Reagendada"
    motivo = " ".join((motivo or "").split())[:300] or "sin motivo"
    reg = models.CambioCita(wa_id=wa_id, rol=rol, evento_id=evento_id, accion=accion, motivo=motivo,
                            fecha_cita=avc.fecha_legible(avc._fecha(ev)),
                            inicio_nuevo=nueva.isoformat() if nueva else None,
                            estado="simulado" if simular else "en_curso")
    db.add(reg)
    db.commit()
    quien = _nombres(ev).get(rol) or ROL_NOTION[rol]
    detalle_aviso = (f"Nueva fecha: {_legible_mx(nueva)}. " if nueva else "") + f"Motivo: {motivo}"

    if simular:
        hechos = _avisar(db, ev, rol, wa_id, estado, detalle_aviso, True)
        reg.detalle = f"DRY_RUN: {accion} {evento_id} → {estado}; avisaría a {hechos}"
        db.commit()
        return {"ok": True, "simulado": True, "accion": accion, "cita": _resumen(ev, rol),
                "nueva_fecha": _legible_mx(nueva) if nueva else None, "avisados": hechos,
                "detalle": "Modo prueba: no se cambió nada en Calendly ni en Notion y no se avisó a nadie."}

    def _falla(msg: str) -> Dict[str, Any]:
        reg.estado, reg.detalle = "error", msg[:1000]
        db.commit()
        return {"ok": False, "detalle": msg}

    c = _evento_calendly(ev)
    if not c["ok"]:
        return _falla(f"No pude encontrar la cita en Calendly: {c['detalle']}")
    uri = c["evento"]["uri"]
    if accion == "reagendar":
        inv = cal.invitado(uri, avc._uno(ev.get("Correo invitado")))
        if not inv["ok"]:
            return _falla(f"No pude leer el invitado en Calendly: {inv['detalle']}")
        nuevo = cal.crear_invitado(c["evento"]["event_type"], nueva, inv["invitado"].get("name") or _nombres(ev)["invitado"],
                                   inv["invitado"].get("email"), lugar=c["evento"].get("location"),
                                   zona=inv["invitado"].get("timezone") or cal.ZONA_MX)
        if not nuevo["ok"]:   # sin cita nueva NO se cancela la vieja
            return _falla(f"No pude agendar el nuevo horario (la cita original sigue en pie): {nuevo['detalle']}")
        r = cal.cancelar(uri, f"Reagendada por Tommy a pedido de {quien}: {motivo}")
        if not r["ok"]:
            return _falla(f"Agendé el nuevo horario pero NO pude cancelar la cita vieja; hay que cancelarla a mano: {r['detalle']}")
    else:
        r = cal.cancelar(uri, f"Cancelada por Tommy a pedido de {quien}: {motivo}")
        if not r["ok"]:
            return _falla(f"No pude cancelar en Calendly: {r['detalle']}")

    notion = _registrar_notion(evento_id, estado, rol, motivo, nueva)
    hechos = _avisar(db, ev, rol, wa_id, estado, detalle_aviso, False)
    reg.estado = "hecho"
    reg.detalle = f"calendly ok · notion {notion} · avisos {hechos}"[:2000]
    db.commit()
    return {"ok": True, "accion": accion, "cita": _resumen(ev, rol),
            "nueva_fecha": _legible_mx(nueva) if nueva else None, "avisados": hechos,
            "notion": notion, "detalle": "Hecho. Calendly además le manda el correo de confirmación a los participantes."}
