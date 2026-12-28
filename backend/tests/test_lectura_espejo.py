"""QA OFFLINE — lectura desde el espejo de Notion y caché en Redis.

Sin red: el espejo se simula y Redis es fakeredis.
Correr:  pytest -v tests/test_lectura_espejo.py
"""
from __future__ import annotations

import re
import time
from datetime import datetime, timedelta, timezone

import pytest

from app.services.tomi import lectura_espejo as le
from app.services.tomi import notion_client as nc
from app.services.tomi.cache import TTLCache, _RedisL2

CASOS = [
    {"property": "Nombre Cliente", "rich_text": {"contains": "Ana"}},
    {"property": "Estado", "select": {"equals": "Activo"}},
    {"property": "Póliza", "title": {"contains": "PLU3-4_08%"}},
    {"property": "Teléfono", "phone_number": {"contains": "5520585723"}},
    {"property": "Teléfono", "rich_text": {"contains": "5520585723"}},
    {"property": "Correo", "email": {"equals": "a@b.com"}},
    {"property": "Clientes General", "relation": {"is_empty": True}},
    {"property": "Clientes General", "relation": {"contains": "0123456789abcdef0123456789abcdef"}},
    {"property": "Etiquetas", "multi_select": {"contains": "VIP"}},
    {"property": "Monto", "number": {"greater_than_or_equal_to": 100}},
    {"property": "Activo", "checkbox": {"equals": True}},
    {"property": "Fecha de Evento", "date": {"on_or_after": "2026-12-01T00:00:00+00:00"}},
    {"property": "Fecha de Evento", "date": {"equals": "2026-12-01"}},
    {"timestamp": "last_edited_time", "last_edited_time": {"on_or_after": "2026-12-01T00:00:00+00:00"}},
    {"and": [{"property": "A", "rich_text": {"contains": "x"}},
             {"or": [{"property": "B", "select": {"equals": "1"}}, {"property": "C", "select": {"equals": "2"}}]}]},
    {"property": "Descripción", "rich_text": {"is_not_empty": True}},
    None,
]


@pytest.mark.parametrize("filt", CASOS)
def test_cada_filtro_traduce_con_tantos_parametros_como_marcadores(filt):
    sql, args = le.traducir(filt)
    assert sql.count("%s") == len(args), sql
    assert ";" not in sql  # nada de lo buscado entra al SQL: va todo como parámetro


def test_lo_buscado_nunca_se_pega_en_el_sql():
    sql, args = le.traducir({"property": "Nombre", "rich_text": {"contains": "x'; drop table paginas;--"}})
    assert "drop" not in sql and any("drop table" in str(a) for a in args)


def test_contiene_escapa_los_comodines():
    _, args = le.traducir({"property": "Póliza", "title": {"contains": "PLU3-4_08%"}})
    assert args[-1] == "%plu3-4\\_08\\%%"


def test_telefono_se_busca_por_digitos():
    sql, args = le.traducir({"property": "Teléfono", "phone_number": {"contains": "5520585723"}})
    assert "regexp_replace" in sql and args[-1] == "%5520585723%"


def test_relacion_acepta_el_id_con_y_sin_guiones():
    _, args = le.traducir({"property": "R", "relation": {"contains": "0123456789abcdef0123456789abcdef"}})
    assert '"01234567-89ab-cdef-0123-456789abcdef"' in " ".join(map(str, args))


@pytest.mark.parametrize("filt", [
    {"property": "Total", "formula": {"number": {"greater_than": 1}}},
    {"property": "Rollup", "rollup": {"any": {"contains": "x"}}},
    {"property": "Personas", "people": {"contains": "u"}},
    {"property": "Fecha", "date": {"past_week": {}}},
])
def test_lo_que_no_sabe_traducir_se_avisa(filt):
    with pytest.raises(le.NoSoportado):
        le.traducir(filt)


# --------------------------------------------------------------------------- consultar
def _base(estado="ok", atraso_seg=60):
    return {"slug": "emisiones", "db_id": "abc-123", "estado": estado, "filas": 10,
            "ultimo_sync": datetime.now(timezone.utc) - timedelta(seconds=atraso_seg)}


@pytest.fixture(autouse=True)
def _limpio(monkeypatch):
    le._base_cache.update({"t": 0.0, "por_db": {}})
    le._caido_hasta = 0.0
    monkeypatch.setenv("ESPEJO_DATABASE_URL", "postgresql://x:y@localhost/z")
    monkeypatch.setenv("LECTURA_ESPEJO", "espejo")
    for k in le._stats:
        le._stats[k] = 0
    yield


def _falso(monkeypatch, base, filas):
    llamadas = []

    def ejecutar(sql, args=None, timeout_ms=8000):
        llamadas.append((sql, args))
        if "from notion_espejo.bases" in sql:
            return [base] if base else []
        return filas

    monkeypatch.setattr(le, "_ejecutar", ejecutar)
    return llamadas


def _pagina(pid="11111111-1111-1111-1111-111111111111", **props):
    return {"page_id": pid, "titulo": "T", "url": "https://n/x", "props": props, "last_edited_time": None}


def test_devuelve_las_filas_con_el_mismo_formato_que_notion(monkeypatch):
    _falso(monkeypatch, _base(), [_pagina(**{"Nombre Cliente": "Ana"})])
    r = le.consultar("abc123", {"property": "Nombre Cliente", "rich_text": {"contains": "Ana"}}, 25)
    assert r == [{"_id": "11111111-1111-1111-1111-111111111111", "_url": "https://n/x", "_title": "T",
                  "Nombre Cliente": "Ana"}]


def test_base_vieja_o_sin_sincronizar_cae_a_notion(monkeypatch):
    _falso(monkeypatch, _base(atraso_seg=3600), [_pagina()])
    assert le.consultar("abc123", None) is None
    le._base_cache.update({"t": 0.0, "por_db": {}})
    _falso(monkeypatch, _base(estado="pendiente"), [_pagina()])
    assert le.consultar("abc123", None) is None
    le._base_cache.update({"t": 0.0, "por_db": {}})
    _falso(monkeypatch, None, [_pagina()])  # la base no está en el espejo (p. ej. puntos_convencion)
    assert le.consultar("abc123", None) is None


def test_si_el_espejo_falla_no_rompe_y_no_insiste(monkeypatch):
    def roto(*a, **k):
        raise RuntimeError("sin conexión")
    monkeypatch.setattr(le, "_ejecutar", roto)
    assert le.consultar("abc123", None) is None
    assert le.stats()["errores"] == 1
    assert le.consultar("abc123", None) is None  # durante 20 s ni lo intenta
    assert le.stats()["errores"] == 1


def test_filtro_que_no_sabe_traducir_cae_a_notion(monkeypatch):
    _falso(monkeypatch, _base(), [_pagina()])
    assert le.consultar("abc123", {"property": "X", "formula": {"string": {"contains": "a"}}}) is None
    assert le.stats()["no_soportadas"] == 1


def test_el_sql_lleva_base_filtro_orden_y_limite_en_orden(monkeypatch):
    llamadas = _falso(monkeypatch, _base(), [])
    le.consultar("abc123", {"property": "Estado", "select": {"equals": "Activo"}}, 7,
                 sorts=[{"property": "Fecha", "direction": "descending"}])
    sql, args = llamadas[-1]
    assert sql.count("%s") == len(args)
    assert args[0] == "emisiones" and args[-1] == 7 and "Activo" in args


def test_paginas_por_ids_trae_solo_las_que_estan_al_dia(monkeypatch):
    ahora = datetime.now(timezone.utc)
    monkeypatch.setattr(le, "_ejecutar", lambda *a, **k: [
        {**_pagina("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"), "estado": "ok", "ultimo_sync": ahora},
        {**_pagina("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"), "estado": "ok", "ultimo_sync": ahora - timedelta(hours=5)},
    ])
    r = le.paginas_por_ids(["aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"])
    assert list(r) == ["aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"]


# --------------------------------------------------------------------------- sombra
def test_comparar_igual_distinto_y_truncado():
    a = [{"_id": "1", "N": "x"}, {"_id": "2", "N": "y"}]
    assert le.comparar(a, [dict(f) for f in a], 25)["igual"]
    r = le.comparar(a, [{"_id": "1", "N": "x"}, {"_id": "2", "N": "OTRO"}], 25)
    assert not r["igual"] and r["props_distintas"] == {"N": 1}
    r = le.comparar(a, [{"_id": "1", "N": "x"}], 25)
    assert not r["igual"] and r["solo_notion"] == ["2"]
    # con tope: Notion devolvió 2 de un tope de 2; el espejo tiene más y eso no es una diferencia
    assert le.comparar(a, a + [{"_id": "3", "N": "z"}], 2)["igual"]


def test_el_registro_de_diferencias_no_lleva_lo_que_se_busco():
    f = le.filt_sin_valores({"and": [{"property": "Correo", "email": {"equals": "ana@mail.com"}}]})
    assert "ana@mail.com" not in str(f) and "Correo" in str(f)


# --------------------------------------------------------------------------- notion_client usa el espejo
@pytest.fixture
def sin_notion(monkeypatch):
    nc.notion_cache.clear()
    monkeypatch.setattr(nc, "DB_EMISIONES", "db-emisiones")

    def prohibido(*a, **k):
        raise AssertionError("no debería pedirle nada a Notion")
    monkeypatch.setattr(nc, "_client", prohibido)


def test_query_en_modo_espejo_no_toca_notion(monkeypatch, sin_notion):
    monkeypatch.setattr(le, "consultar", lambda db, f, lim, **k: [{"_id": "1", "N": "x"}])
    assert nc._query("db-emisiones", {"property": "N", "rich_text": {"contains": "x"}}) == [{"_id": "1", "N": "x"}]


def test_query_cachea_poco_lo_del_espejo(monkeypatch, sin_notion):
    n = []
    monkeypatch.setattr(le, "consultar", lambda *a, **k: n.append(1) or [{"_id": "1"}])
    nc._query("db-emisiones", None)
    nc._query("db-emisiones", None)
    assert len(n) == 1


def test_query_cae_a_notion_si_el_espejo_no_puede(monkeypatch):
    nc.notion_cache.clear()
    monkeypatch.setattr(le, "consultar", lambda *a, **k: None)

    class FakeDB:
        def query(self, **kw):
            return {"results": [{"id": "n1", "properties": {}}]}

    class FakeClient:
        databases = FakeDB()
    monkeypatch.setattr(nc, "_client", lambda: FakeClient())
    r = nc._query("db-x", None)
    assert [f["_id"] for f in r] == ["n1"]


def test_en_modo_notion_no_se_consulta_el_espejo(monkeypatch):
    monkeypatch.setenv("LECTURA_ESPEJO", "notion")
    nc.notion_cache.clear()
    monkeypatch.setattr(le, "consultar", lambda *a, **k: pytest.fail("no debe usarse"))

    class FakeClient:
        class databases:
            @staticmethod
            def query(**kw):
                return {"results": []}
    monkeypatch.setattr(nc, "_client", lambda: FakeClient())
    assert nc._query("db-x", None) == []


def test_en_modo_sombra_responde_notion_y_compara(monkeypatch):
    monkeypatch.setenv("LECTURA_ESPEJO", "sombra")
    nc.notion_cache.clear()
    visto = []
    monkeypatch.setattr(le, "sombra", lambda *a, **k: visto.append(a))
    monkeypatch.setattr(le, "consultar", lambda *a, **k: pytest.fail("en sombra no se responde con el espejo"))

    class FakeClient:
        class databases:
            @staticmethod
            def query(**kw):
                return {"results": [{"id": "n1", "properties": {}}]}
    monkeypatch.setattr(nc, "_client", lambda: FakeClient())
    assert nc._query("db-x", None)[0]["_id"] == "n1"
    assert visto and visto[0][0] == "query"


def test_las_relaciones_se_resuelven_en_una_consulta_y_sin_notion(monkeypatch):
    nc.notion_cache.clear()
    ids = ["aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa", "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"]
    llamadas = []

    def por_ids(lista):
        llamadas.append(list(lista))
        return {i: {"_id": i, "_title": f"Nombre {i[0]}", "_url": "u"} for i in lista}
    monkeypatch.setattr(le, "paginas_por_ids", por_ids)
    monkeypatch.setattr(nc, "_client", lambda: pytest.fail("no debería pedirle nada a Notion"))
    rows = [{"Cliente": ids}]
    nc.resolver_relaciones(rows, ["Cliente"])
    assert len(llamadas) == 1
    assert [r["name"] for r in rows[0]["Cliente"]] == ["Nombre a", "Nombre b"]


# --------------------------------------------------------------------------- Redis
def _redis():
    import fakeredis
    return fakeredis.FakeRedis(decode_responses=True)


def _con_redis(servidor):
    l2 = _RedisL2("redis://x")
    l2._r = servidor
    return TTLCache(ttl_seconds=60, l2=l2)


def test_dos_workers_comparten_la_cache_por_redis():
    servidor = _redis()
    w1, w2 = _con_redis(servidor), _con_redis(servidor)
    w1.set("k", [{"_id": "1", "N": "ñandú"}])
    assert w2.get("k") == [{"_id": "1", "N": "ñandú"}]  # w2 nunca lo había visto
    assert w2.stats()["redis"]["hits"] == 1


def test_clear_borra_tambien_en_redis():
    servidor = _redis()
    w1, w2 = _con_redis(servidor), _con_redis(servidor)
    w1.set("k", {"a": 1})
    w1.clear()
    w2._store.clear()
    assert w2.get("k") is None


def test_el_ttl_llega_a_redis():
    servidor = _redis()
    c = _con_redis(servidor)
    c.set("k", {"a": 1}, ttl=30)
    assert 0 < servidor.ttl("tomi:cache:k") <= 30


def test_si_redis_se_cae_la_cache_sigue_en_memoria():
    class Roto:
        def get(self, *a, **k):
            raise ConnectionError("caído")
        set = scan_iter = get

    c = _con_redis(Roto())
    c.set("k", {"a": 1})  # no levanta
    assert c.get("k") == {"a": 1}  # sigue en memoria
    assert c.l2.errores >= 1
    assert c.get("otra") is None


def test_sin_redis_url_no_hay_segundo_nivel(monkeypatch):
    from app.services.tomi import cache as cmod
    monkeypatch.delenv("REDIS_URL", raising=False)
    assert cmod._crear_l2() is None
    c = TTLCache(ttl_seconds=60)
    c.set("k", 1)
    assert c.get("k") == 1 and c.stats()["redis"] is None


def test_ttl_corto_en_memoria_vence():
    c = TTLCache(ttl_seconds=60)
    c.set("k", 1, ttl=0)
    time.sleep(0.01)
    assert c.get("k") is None


def test_contains_ignora_acentos_y_mayusculas():
    """Notion busca "garcia" y encuentra "García": el espejo tiene que hacer lo mismo."""
    sql, params = le.traducir({"property": "Nombre Cliente", "rich_text": {"contains": "García"}})
    assert "translate(lower(" in sql
    assert "garcia" in params[-1] and "í" not in params[-1] and "G" not in params[-1]
    sql2, params2 = le.traducir({"property": "Nombre Cliente", "rich_text": {"starts_with": "ÁNGEL"}})
    assert params2[-1] == "angel%"


def test_ejecutar_reintenta_una_vez_si_el_pooler_corto_la_conexion(monkeypatch):
    import psycopg2
    llamadas = []

    def una_vez(sql, args, timeout_ms):
        llamadas.append(1)
        if len(llamadas) == 1:
            raise psycopg2.OperationalError("server closed the connection unexpectedly")
        return [{"ok": 1}]
    monkeypatch.setattr(le, "_ejecutar_una_vez", una_vez)
    assert le._ejecutar("select 1") == [{"ok": 1}] and len(llamadas) == 2


def test_ejecutar_no_reintenta_si_la_consulta_paso_el_tope_de_tiempo(monkeypatch):
    import psycopg2
    llamadas = []

    def una_vez(sql, args, timeout_ms):
        llamadas.append(1)
        raise psycopg2.errors.QueryCanceled("canceling statement due to statement timeout")
    monkeypatch.setattr(le, "_ejecutar_una_vez", una_vez)
    try:
        le._ejecutar("select 1")
        assert False, "tenia que fallar"
    except psycopg2.errors.QueryCanceled:
        pass
    assert len(llamadas) == 1


def test_ejecutar_manda_solo_lectura_tope_y_consulta_en_un_solo_execute(monkeypatch):
    """Cada execute es un viaje al pooler (~100-200 ms): los set y el SELECT van juntos."""
    ejecutados = []

    class Cur:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def execute(self, sql, args=None): ejecutados.append((sql, args))
        def fetchall(self): return [{"x": 1}]

    class Conn:
        commits = 0
        def cursor(self, **k): return Cur()
        def commit(self): Conn.commits += 1
        def rollback(self): pass

    class Pool:
        def getconn(self): return Conn()
        def putconn(self, c, close=False): pass
    monkeypatch.setattr(le, "_get_pool", lambda: Pool())
    assert le._ejecutar_una_vez("select 1 where a = %s", ["z"], 5000) == [{"x": 1}]
    assert len(ejecutados) == 1 and Conn.commits == 1
    sql, args = ejecutados[0]
    assert sql.startswith("set transaction read only; set local statement_timeout = 5000; select 1")
    assert args == ["z"]


def test_sombra_no_cuenta_los_rollups_de_personas_como_diferencia():
    notion = [{"_id": "a", "Asesor ": None, "Cerrador ": None, "Estado": "Vigente"}]
    espejo = [{"_id": "a", "Asesor ": "Ana", "Cerrador ": "Beto", "Estado": "Vigente"}]
    assert le.comparar(notion, espejo, 25)["igual"] is True
    espejo[0]["Estado"] = "Cancelada"
    assert le.comparar(notion, espejo, 25)["props_distintas"] == {"Estado": 1}


def test_sombra_con_filter_properties_compara_solo_lo_que_notion_devolvio():
    """estado_asesor pide 1 propiedad a Notion; el espejo devuelve las 92: no es una diferencia."""
    notion = [{"_id": "a", "Estado de Asesor": "Activo"}]
    espejo = [{"_id": "a", "Estado de Asesor": "Activo", "Apodo": "x", "Nivel": 3}]
    assert le.comparar(notion, espejo, 25)["igual"] is True
    espejo[0]["Estado de Asesor"] = "Inactivo"
    assert le.comparar(notion, espejo, 25)["props_distintas"] == {"Estado de Asesor": 1}


def test_precalentar_no_hace_nada_en_modo_notion_y_no_tira_el_arranque(monkeypatch):
    monkeypatch.setenv("LECTURA_ESPEJO", "notion")
    llamadas = []
    monkeypatch.setattr(le, "_bases", lambda: llamadas.append(1))
    le.precalentar()
    assert llamadas == []
    monkeypatch.setenv("LECTURA_ESPEJO", "sombra")
    monkeypatch.setenv("ESPEJO_DATABASE_URL", "postgresql://x")
    monkeypatch.setattr(le, "_bases", lambda: (_ for _ in ()).throw(RuntimeError("sin red")))
    le.precalentar()  # no lanza
