"""Lectura de las bases de Notion desde el espejo (Postgres, esquema `notion_espejo`).

Tommy contestaba consultando Notion directo: lento (rollups y fórmulas) y con tope de 3 pedidos por segundo.
El espejo (docs/ESPEJO_NOTION.md) ya tiene la misma información con el mismo formato aplanado que
`notion_client._flatten_props`, así que acá se traducen los filtros de Notion a SQL sobre `paginas.props`
y se devuelven las mismas filas. La lógica de Tommy no cambia.

Interruptor `LECTURA_ESPEJO`:
  notion  (default) todo como siempre, Notion directo.
  sombra  responde Notion y, en segundo plano, compara con el espejo; las diferencias (solo nombres de
          propiedades e ids, sin datos) van a `notion_espejo.diferencias` y a /api/tomi/espejo/lectura.
  espejo  responde el espejo. Si el espejo no puede (sin conexión, base vieja, filtro que no sabe traducir)
          devuelve None y quien llama usa Notion como respaldo.

Nunca levanta excepciones hacia Tommy: ante cualquier problema devuelve None.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

log = logging.getLogger("tomi.espejo.lectura")

MODOS = ("notion", "sombra", "espejo")
_TEXTO = {"rich_text", "title", "email", "phone_number", "url", "select", "status"}
_LISTA = {"multi_select", "relation"}
_UUID32 = re.compile(r"^[0-9a-fA-F]{32}$")
_SOLO_DIGITOS = re.compile(r"^\d+$")


class NoSoportado(Exception):
    """El filtro usa algo que no se sabe traducir: se cae a Notion."""


def modo() -> str:
    v = os.getenv("LECTURA_ESPEJO", "notion").strip().lower()
    return v if v in MODOS else "notion"


def _max_atraso() -> float:
    return float(os.getenv("ESPEJO_MAX_ATRASO_SEG", "900"))


# ---------------------------------------------------------------------------- filtros → SQL
def _like(texto: str, prefijo: bool = True, sufijo: bool = True) -> str:
    esc = texto.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return ("%" if prefijo else "") + esc + ("%" if sufijo else "")


_CON_ACENTO = "áàäâãéèëêíìïîóòöôõúùüûñç"
_SIN_ACENTO = "aaaaaeeeeiiiiooooouuuunc"


def _plegar(texto: str) -> str:
    """Minúsculas y sin acentos: así busca Notion ("garcia" encuentra "García")."""
    return texto.lower().translate(str.maketrans(_CON_ACENTO, _SIN_ACENTO))


def _plegar_sql(expr: str) -> str:
    return f"translate(lower({expr}), '{_CON_ACENTO}', '{_SIN_ACENTO}')"


def _uuid(v: str) -> str:
    v = str(v).strip()
    if _UUID32.match(v):
        return f"{v[:8]}-{v[8:12]}-{v[12:16]}-{v[16:20]}-{v[20:]}".lower()
    return v.lower()


def _vacio(valor: bool, expr_vacio: str) -> str:
    return expr_vacio if valor else f"not ({expr_vacio})"


def _cond_texto(tipo: str, prop: str, op: str, valor: Any) -> Tuple[str, list]:
    v = "coalesce(props->>%s, '')"
    if op in ("is_empty", "is_not_empty"):
        return (f"{v} = ''" if op == "is_empty" else f"{v} <> ''"), [prop]
    if valor is None:
        raise NoSoportado(f"{tipo}.{op} sin valor")
    valor = str(valor)
    if op == "equals":
        return f"{v} = %s", [prop, valor]
    if op == "does_not_equal":
        return f"{v} <> %s", [prop, valor]
    # Notion busca "contiene" sin distinguir mayúsculas.
    if op in ("contains", "does_not_contain"):
        if tipo == "phone_number" and _SOLO_DIGITOS.match(valor):
            # Un teléfono se busca por dígitos: no importa si está guardado con +52, espacios o guiones.
            cond = f"regexp_replace({v}, '\\D', '', 'g') like %s"
        else:
            cond = f"{_plegar_sql(v)} like %s"
        args = [prop, _like(_plegar(valor))]
        return (cond if op == "contains" else f"not ({cond})"), args
    if op == "starts_with":
        return f"{_plegar_sql(v)} like %s", [prop, _like(_plegar(valor), prefijo=False)]
    if op == "ends_with":
        return f"{_plegar_sql(v)} like %s", [prop, _like(_plegar(valor), sufijo=False)]
    raise NoSoportado(f"{tipo}.{op}")


def _cond_lista(prop: str, op: str, valor: Any) -> Tuple[str, list]:
    campo = "case when jsonb_typeof(props->%s) = 'array' then props->%s else '[]'::jsonb end"
    if op in ("is_empty", "is_not_empty"):
        c = f"jsonb_array_length({campo}) = 0"
        return (c if op == "is_empty" else f"not ({c})"), [prop, prop]
    if op in ("contains", "does_not_contain") and valor is not None:
        vs = [str(valor), _uuid(valor)]
        c = f"({campo}) @> %s::jsonb"
        args = [prop, prop, json.dumps([vs[0]])]
        c2 = f"({campo}) @> %s::jsonb"
        cond = f"({c} or {c2})"
        args += [prop, prop, json.dumps([vs[1]])]
        return (cond if op == "contains" else f"not {cond}"), args
    raise NoSoportado(f"lista.{op}")


def _cond_numero(prop: str, op: str, valor: Any) -> Tuple[str, list]:
    n = "case when jsonb_typeof(props->%s) = 'number' then (props->>%s)::numeric end"
    if op in ("is_empty", "is_not_empty"):
        return (f"({n}) is null" if op == "is_empty" else f"({n}) is not null"), [prop, prop]
    ops = {"equals": "=", "does_not_equal": "<>", "greater_than": ">", "greater_than_or_equal_to": ">=",
           "less_than": "<", "less_than_or_equal_to": "<="}
    if op not in ops or valor is None:
        raise NoSoportado(f"number.{op}")
    return f"({n}) {ops[op]} %s", [prop, prop, float(valor)]


def _cond_checkbox(prop: str, op: str, valor: Any) -> Tuple[str, list]:
    if op not in ("equals", "does_not_equal") or not isinstance(valor, bool):
        raise NoSoportado(f"checkbox.{op}")
    igual = "coalesce(props->%s, 'false'::jsonb) = %s::jsonb"
    cond = igual if op == "equals" else f"not ({igual})"
    return cond, [prop, json.dumps(valor)]


_FECHA_OPS = {"before": "<", "after": ">", "on_or_before": "<=", "on_or_after": ">="}


def _cond_fecha(expr_ts: str, expr_txt: str, args_base: list, op: str, valor: Any) -> Tuple[str, list]:
    if op in ("is_empty", "is_not_empty"):
        c = f"coalesce({expr_txt}, '') = ''"
        return (c if op == "is_empty" else f"not ({c})"), list(args_base)
    if valor is None:
        raise NoSoportado(f"fecha.{op}")
    valor = str(valor)
    if op == "equals":
        return f"left(coalesce({expr_txt}, ''), %s) = %s", list(args_base) + [len(valor), valor]
    if op in _FECHA_OPS:
        # La cadena se compara como fecha solo si empieza con una fecha ISO; si no, no coincide.
        return (f"({expr_ts}) {_FECHA_OPS[op]} %s::timestamptz", list(args_base) + list(args_base) + [valor])
    raise NoSoportado(f"fecha.{op}")


def _ts_prop() -> Tuple[str, str]:
    txt = "(props->%s->>'start')"
    ts = f"case when {txt} ~ '^\\d{{4}}-\\d{{2}}-\\d{{2}}' then {txt}::timestamptz end"
    return ts, txt


def traducir(filt: Optional[Dict[str, Any]]) -> Tuple[str, list]:
    """Filtro de Notion → (condición SQL sobre `paginas`, parámetros). Levanta NoSoportado si no sabe."""
    if not filt:
        return "true", []
    if "and" in filt or "or" in filt:
        clave = "and" if "and" in filt else "or"
        partes = [traducir(f) for f in (filt[clave] or [])]
        if not partes:
            return "true", []
        sql = f" {clave} ".join(f"({p[0]})" for p in partes)
        return sql, [a for p in partes for a in p[1]]
    if "timestamp" in filt:
        ts = filt["timestamp"]
        if ts not in ("last_edited_time", "created_time"):
            raise NoSoportado(f"timestamp {ts}")
        (op, valor), = (filt.get(ts) or {}).items()
        col = f"({ts})"
        return _cond_fecha(col, f"({ts}::text)", [], op, valor)
    prop = filt.get("property")
    if not prop:
        raise NoSoportado("filtro sin property")
    tipos = [k for k in filt if k != "property"]
    if len(tipos) != 1:
        raise NoSoportado("filtro ambiguo")
    tipo = tipos[0]
    cond = filt[tipo] or {}
    if len(cond) != 1:
        raise NoSoportado("condición ambigua")
    (op, valor), = cond.items()
    if tipo in _TEXTO:
        return _cond_texto(tipo, prop, op, valor)
    if tipo in _LISTA:
        return _cond_lista(prop, op, valor)
    if tipo == "number":
        return _cond_numero(prop, op, valor)
    if tipo == "checkbox":
        return _cond_checkbox(prop, op, valor)
    if tipo == "date":
        ts, txt = _ts_prop()
        return _cond_fecha(ts, txt, [prop], op, valor)
    raise NoSoportado(f"tipo {tipo}")  # formula, rollup, people… → Notion


def _orden(sorts: Optional[List[Dict[str, Any]]]) -> Tuple[str, list]:
    if not sorts:
        return "created_time desc nulls last, page_id", []
    partes, args = [], []
    for s in sorts:
        d = "desc" if str(s.get("direction", "ascending")).startswith("desc") else "asc"
        if s.get("timestamp") in ("last_edited_time", "created_time"):
            partes.append(f"{s['timestamp']} {d} nulls last")
        elif s.get("property"):
            partes.append(f"coalesce(props->%s->>'start', props->>%s) {d} nulls last")
            args += [s["property"], s["property"]]
        else:
            raise NoSoportado("orden")
    partes.append("page_id")
    return ", ".join(partes), args


# ---------------------------------------------------------------------------- conexión
_pool = None
_pool_lock = threading.Lock()
_base_cache: Dict[str, Any] = {"t": 0.0, "por_db": {}}
_caido_hasta = 0.0


def _url() -> str:
    u = os.getenv("ESPEJO_LECTURA_URL") or os.getenv("ESPEJO_DATABASE_URL", "")
    return u.replace("postgresql+psycopg2", "postgresql")


def _get_pool():
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                from psycopg2.pool import ThreadedConnectionPool
                url = _url()
                if not url:
                    raise RuntimeError("ESPEJO_DATABASE_URL no configurado")
                maximo = max(1, int(os.getenv("ESPEJO_POOL", "4")))
                # minconn: esas conexiones se abren al crear el pool (calentamiento), no en la primera consulta.
                minimo = max(1, min(maximo, int(os.getenv("ESPEJO_POOL_MIN", "2"))))
                _pool = ThreadedConnectionPool(minimo, maximo, url, connect_timeout=5)
    return _pool


def precalentar() -> None:
    """Abre las conexiones y carga la lista de bases antes de la primera consulta real.
    Sin esto, la primera consulta tras un reinicio tardaba 2-6 s (conexión TLS + bases)."""
    if modo() == "notion" or not _url():
        return
    try:
        t0 = time.time()
        _bases()
        log.info("espejo: lectura precalentada en %.0f ms", (time.time() - t0) * 1000)
    except Exception as e:  # noqa: BLE001 — nunca tirar el arranque
        log.warning("espejo: no se pudo precalentar la lectura: %s", e)


def _ejecutar(sql: str, args: Optional[list] = None, timeout_ms: int = 8000) -> List[dict]:
    """Una transacción de solo lectura con tope de tiempo (SET LOCAL: sirve con el pooler 6543).
    Si el pooler cerró una conexión inactiva, se reintenta una vez con una conexión nueva."""
    import psycopg2
    try:
        return _ejecutar_una_vez(sql, args, timeout_ms)
    except (psycopg2.OperationalError, psycopg2.InterfaceError) as e:
        if isinstance(e, psycopg2.errors.QueryCanceled):  # pasó el tope de tiempo: no duplicar la espera
            raise
        return _ejecutar_una_vez(sql, args, timeout_ms)


def _ejecutar_una_vez(sql: str, args: Optional[list], timeout_ms: int) -> List[dict]:
    from psycopg2.extras import RealDictCursor
    pool = _get_pool()
    conn = pool.getconn()
    ok = True
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            # Un solo envío: cada viaje al pooler cuesta una ida y vuelta de red (~100-200 ms desde el VPS),
            # y antes eran tres. psycopg2 devuelve el resultado del último statement (el SELECT).
            cur.execute("set transaction read only; "
                        f"set local statement_timeout = {int(timeout_ms)}; " + sql, args)
            filas = cur.fetchall()
        conn.commit()
        return filas
    except Exception:
        ok = False
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        raise
    finally:
        pool.putconn(conn, close=not ok)


def _norm_db(db_id: str) -> str:
    return (db_id or "").replace("-", "").lower()


def _bases() -> Dict[str, dict]:
    """{db_id sin guiones: {slug, estado, ultimo_sync, filas}} con caché de 30 s."""
    if time.time() - _base_cache["t"] < 30 and _base_cache["por_db"]:
        return _base_cache["por_db"]
    filas = _ejecutar("select slug, db_id, estado, ultimo_sync, filas from notion_espejo.bases")
    _base_cache["por_db"] = {_norm_db(f["db_id"]): f for f in filas}
    _base_cache["t"] = time.time()
    return _base_cache["por_db"]


def _base_usable(db_id: str) -> Optional[str]:
    """El slug si la base está en el espejo y al día; None si no."""
    b = _bases().get(_norm_db(db_id))
    if not b or b["estado"] == "pendiente" or not b["ultimo_sync"]:
        return None
    if (datetime.now(timezone.utc) - b["ultimo_sync"]).total_seconds() > _max_atraso():
        return None
    return b["slug"]


def _fila(r: dict, con_edit: bool = False) -> Dict[str, Any]:
    props = r["props"] if isinstance(r["props"], dict) else json.loads(r["props"])
    out = {"_id": str(r["page_id"]), "_url": r.get("url"), "_title": r.get("titulo"), **props}
    if con_edit:
        le = r.get("last_edited_time")
        out["_last_edited"] = le.isoformat().replace("+00:00", ".000Z") if le else None
    return out


# ---------------------------------------------------------------------------- consultas
_stats = {"espejo_ok": 0, "respaldo": 0, "comparadas": 0, "iguales": 0, "distintas": 0,
          "no_soportadas": 0, "errores": 0, "ms_espejo": 0.0, "ms_notion": 0.0,
          "ms_sombra_consulta": 0.0, "ms_sombra_comparar": 0.0, "filas_sombra": 0}
_stats_lock = threading.Lock()


def _sumar(**kw) -> None:
    with _stats_lock:
        for k, v in kw.items():
            _stats[k] += v


def stats() -> Dict[str, Any]:
    with _stats_lock:
        s = dict(_stats)
    n = max(s["comparadas"], 1)
    s["modo"] = modo()
    s["ms_espejo_prom"] = round(s["ms_espejo"] / max(s["espejo_ok"] + s["comparadas"], 1), 1)
    s["ms_notion_prom"] = round(s["ms_notion"] / n, 1)
    # La sombra pide hasta 500 filas para comparar; ese tiempo NO es el de una respuesta al usuario.
    s["ms_sombra_consulta_prom"] = round(s["ms_sombra_consulta"] / n, 1)
    s["ms_sombra_comparar_prom"] = round(s["ms_sombra_comparar"] / n, 1)
    s["filas_sombra_prom"] = round(s["filas_sombra"] / n, 1)
    return s


def consultar(db_id: str, filt: Optional[Dict[str, Any]] = None, limite: Optional[int] = 25,
              sorts: Optional[List[Dict[str, Any]]] = None, con_edit: bool = False,
              _comparando: bool = False) -> Optional[List[Dict[str, Any]]]:
    """Filas de la base que cumplen el filtro, con el formato de `_flatten_props`.
    None = el espejo no puede contestar esto (el que llama usa Notion)."""
    global _caido_hasta
    if not db_id or not _url() or time.time() < _caido_hasta:
        return None
    try:
        t0 = time.time()
        slug = _base_usable(db_id)
        if not slug:
            _sumar(respaldo=1)
            return None
        cond, args = traducir(filt)
        orden, args_orden = _orden(sorts)
        sql = ("select page_id, titulo, url, props, last_edited_time from notion_espejo.paginas "
               f"where base_slug = %s and not archivada and ({cond}) order by {orden}")
        # Los %s del SQL van en este orden: slug, filtro, orden.
        params = [slug] + args + args_orden
        if limite:
            sql += " limit %s"
            params.append(int(limite))
        filas = [_fila(r, con_edit) for r in _ejecutar(sql, params)]
        if not _comparando:
            _sumar(espejo_ok=1, ms_espejo=(time.time() - t0) * 1000)
        return filas
    except NoSoportado as e:
        log.info("espejo: filtro no soportado (%s); se usa Notion", e)
        _sumar(no_soportadas=1)
        return None
    except Exception as e:  # noqa: BLE001 - nunca rompe a Tommy
        log.warning("espejo: consulta falló (%s: %s); se usa Notion", type(e).__name__, str(e)[:120])
        _sumar(errores=1)
        _caido_hasta = time.time() + 20  # no insistir en cada pedido mientras está caído
        return None


def paginas_por_ids(ids: List[str]) -> Dict[str, Dict[str, Any]]:
    """{id: fila aplanada} de las páginas que están en el espejo (en una sola consulta). Las que no
    están (o si el espejo no responde) simplemente no aparecen."""
    global _caido_hasta
    ids = [_uuid(i) for i in (ids or []) if isinstance(i, str) and len(i) >= 32]
    if not ids or not _url() or time.time() < _caido_hasta:
        return {}
    try:
        filas = _ejecutar("select p.page_id, p.titulo, p.url, p.props, p.last_edited_time, b.estado, b.ultimo_sync "
                          "from notion_espejo.paginas p join notion_espejo.bases b on b.slug = p.base_slug "
                          "where p.page_id = any(%s::uuid[]) and not p.archivada", [ids])
        ahora = datetime.now(timezone.utc)
        return {str(r["page_id"]): _fila(r) for r in filas
                if r["estado"] != "pendiente" and r["ultimo_sync"]
                and (ahora - r["ultimo_sync"]).total_seconds() <= _max_atraso()}
    except Exception as e:  # noqa: BLE001
        log.warning("espejo: lectura de páginas falló (%s); se usa Notion", type(e).__name__)
        _sumar(errores=1)
        _caido_hasta = time.time() + 20
        return {}


# ---------------------------------------------------------------------------- modo sombra
_ult_dif: Dict[str, float] = {}


def _canon(v: Any) -> str:
    return json.dumps(v, sort_keys=True, default=str, ensure_ascii=False)


# Rollups de personas ("Asesor ", "Cerrador "): para muchos usuarios Notion devuelve solo el id sin nombre
# y a veces sí lo resuelve, así que dos lecturas seguidas pueden diferir. No dicen nada del espejo.
# Se pueden sumar más, separadas por "|", en ESPEJO_SOMBRA_IGNORAR (se respetan los espacios finales).
_IGNORAR_EN_SOMBRA = {"Asesor ", "Cerrador "} | {x for x in os.getenv("ESPEJO_SOMBRA_IGNORAR", "").split("|") if x}


def comparar(notion: List[Dict[str, Any]], espejo: List[Dict[str, Any]], limite: Optional[int]) -> dict:
    """Compara lo que devolvió Notion con lo del espejo. Sin valores: solo ids y nombres de propiedades."""
    n_ids = {f["_id"] for f in notion}
    e_ids = {f["_id"] for f in espejo}
    truncado = bool(limite) and len(notion) >= limite
    ids_ok = n_ids <= e_ids if truncado else n_ids == e_ids
    e_por_id = {f["_id"]: f for f in espejo}
    props_distintas: Dict[str, int] = {}
    for f in notion:
        g = e_por_id.get(f["_id"])
        if not g:
            continue
        # Solo las propiedades que Notion devolvió: con `filter_properties` Notion manda 1 o 2 y el espejo
        # siempre manda todas; comparar la unión marcaba las otras ~90 como diferentes (falso positivo).
        for k in f:
            if k.startswith("_") or k in _IGNORAR_EN_SOMBRA:
                continue
            if _canon(f.get(k)) != _canon(g.get(k)):
                props_distintas[k] = props_distintas.get(k, 0) + 1
    return {"igual": ids_ok and not props_distintas,
            "solo_notion": sorted(n_ids - e_ids)[:20], "solo_espejo": [] if truncado else sorted(e_ids - n_ids)[:20],
            "props_distintas": props_distintas}


def _registrar_dif(consulta: str, parametros: dict, resultado: dict) -> None:
    try:
        clave = consulta + _canon(parametros)
        if time.time() - _ult_dif.get(clave, 0) < 600:  # la misma diferencia, una vez cada 10 min
            return
        _ult_dif[clave] = time.time()
        from psycopg2.extras import Json
        pool = _get_pool()
        conn = pool.getconn()
        try:
            with conn.cursor() as cur:
                cur.execute("insert into notion_espejo.diferencias (consulta, parametros, notion, espejo) "
                            "values (%s,%s,%s,%s)",
                            (consulta, Json(parametros), Json({"solo_notion": resultado["solo_notion"]}),
                             Json({"solo_espejo": resultado["solo_espejo"],
                                   "props_distintas": resultado["props_distintas"]})))
            conn.commit()
        finally:
            pool.putconn(conn)
    except Exception as e:  # noqa: BLE001
        log.debug("espejo: no pude guardar la diferencia: %s", e)


def sombra(consulta: str, db_id: str, filt: Optional[Dict[str, Any]], limite: Optional[int],
           resultado_notion: List[Dict[str, Any]], ms_notion: float = 0.0,
           sorts: Optional[List[Dict[str, Any]]] = None) -> None:
    """Compara en segundo plano con el espejo. No demora ni rompe la respuesta de Notion."""
    def _trabajo():
        try:
            t0 = time.time()
            # Sin límite (con tope): Notion y el espejo no ordenan igual y el límite cortaría distinto.
            esp = consultar(db_id, filt, limite=max(int(limite or 0) * 4, 500), sorts=sorts, _comparando=True)
            if esp is None:
                return
            t1 = time.time()
            res = comparar(resultado_notion, esp, limite)
            _sumar(comparadas=1, iguales=int(res["igual"]), distintas=int(not res["igual"]),
                   ms_espejo=(time.time() - t0) * 1000, ms_notion=ms_notion,
                   ms_sombra_consulta=(t1 - t0) * 1000, ms_sombra_comparar=(time.time() - t1) * 1000,
                   filas_sombra=len(esp))
            if not res["igual"]:
                _registrar_dif(consulta, {"db": (_bases().get(_norm_db(db_id)) or {}).get("slug"),
                                          "filtro": filt_sin_valores(filt)}, res)
        except Exception as e:  # noqa: BLE001
            log.debug("espejo: comparación en sombra falló: %s", e)

    threading.Thread(target=_trabajo, daemon=True, name="espejo-sombra").start()


def filt_sin_valores(filt: Any) -> Any:
    """La forma del filtro sin lo que se buscó (puede ser un teléfono, un correo o un nombre)."""
    if isinstance(filt, dict):
        return {k: (v if k in ("property", "timestamp") else filt_sin_valores(v)) for k, v in filt.items()}
    if isinstance(filt, list):
        return [filt_sin_valores(x) for x in filt]
    return "…"
