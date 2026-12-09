"""Historial comprimido de WhatsApp (WATI).

El 09/12/2026 se resumió y borró de `messages` todo lo anterior al 09/11/2026 para liberar espacio en Supabase
(copia completa local). Quedan tres tablas:
- `historial_clientes`: un resumen por wa_id (conteos, plantillas, asesores y sus últimos 10 mensajes).
- `mensajes_diarios`: conteo por día, dirección y asesor, para que las métricas sigan mostrando esos meses.
- `respuesta_diaria`: suma de segundos y cantidad de respuestas por día, para el tiempo medio de respuesta.

`messages` solo tiene lo posterior al corte y estas tablas solo lo anterior: las métricas suman las dos partes.
Si las tablas no existen (SQLite de desarrollo) todo devuelve vacío y el panel sigue como antes.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import text
from sqlalchemy.orm import Session


def _q(db: Session, sql: str, params: dict) -> list:
    try:
        with db.begin_nested():
            return db.execute(text(sql), params).mappings().all()
    except Exception:  # noqa: BLE001 — tabla ausente (dev) o similar: sin historial
        return []


def de_cliente(db: Session, wa_id: str) -> Optional[dict]:
    rows = _q(db, "SELECT * FROM historial_clientes WHERE wa_id = :w", {"w": wa_id})
    return dict(rows[0]) if rows else None


def buscar(db: Session, q: str, limit: int) -> list[dict]:
    like = f"%{q}%"
    return [dict(r) for r in _q(db, """
        SELECT * FROM historial_clientes WHERE wa_id ILIKE :l OR nombre ILIKE :l
        ORDER BY ultimo_contacto DESC LIMIT :n""", {"l": like, "n": limit})]


def conteos(db: Session, desde: datetime, hasta: datetime, asesor: Optional[str] = None) -> dict[str, int]:
    """{direction: cantidad} del período comprimido dentro del rango."""
    sql = """SELECT direction, SUM(cantidad) AS n FROM mensajes_diarios
             WHERE dia >= :f AND dia <= :t""" + (" AND operator_name = :a" if asesor else "") + " GROUP BY direction"
    return {r["direction"]: int(r["n"] or 0)
            for r in _q(db, sql, {"f": desde.date(), "t": hasta.date(), "a": asesor})}


def respuestas(db: Session, desde: datetime, hasta: datetime) -> tuple[float, int]:
    rows = _q(db, """SELECT COALESCE(SUM(segundos_total),0) AS s, COALESCE(SUM(respuestas),0) AS n
                     FROM respuesta_diaria WHERE dia >= :f AND dia <= :t""",
              {"f": desde.date(), "t": hasta.date()})
    return (float(rows[0]["s"]), int(rows[0]["n"])) if rows else (0.0, 0)


def serie(db: Session, desde: datetime, hasta: datetime, bucket: str) -> list[dict]:
    """Serie del período comprimido. Con bucket=hour cae al día (no hay detalle por hora)."""
    b = "day" if bucket == "hour" else bucket
    return [dict(r) for r in _q(db, """
        SELECT date_trunc(:b, dia::timestamp) AT TIME ZONE 'UTC' AS b,
               SUM(CASE WHEN direction = 'cliente' THEN cantidad ELSE 0 END) AS received,
               SUM(CASE WHEN direction = 'asesor' THEN cantidad ELSE 0 END) AS advisor_replies,
               SUM(CASE WHEN direction IN ('bot','template') THEN cantidad ELSE 0 END) AS bot_replies
        FROM mensajes_diarios WHERE dia >= :f AND dia <= :t GROUP BY 1 ORDER BY 1""",
        {"b": b, "f": desde.date(), "t": hasta.date()})]


def por_asesor(db: Session, desde: datetime, hasta: datetime) -> dict[str, int]:
    return {r["operator_name"]: int(r["n"]) for r in _q(db, """
        SELECT operator_name, SUM(cantidad) AS n FROM mensajes_diarios
        WHERE direction = 'asesor' AND operator_name <> '' AND dia >= :f AND dia <= :t
        GROUP BY operator_name""", {"f": desde.date(), "t": hasta.date()})}
