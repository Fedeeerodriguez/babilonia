"""QA OFFLINE — Tommy cancela / reagenda citas de Calendly a pedido de un participante.

Sin red: Notion, Calendly y WATI se simulan; la base es SQLite en memoria.
Correr:  pytest -v tests/test_gestion_citas.py
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import models
from app.services.tomi import avisos_citas as avc
from app.services.tomi import calendly_api as cal
from app.services.tomi import gestion_citas as gc
from app.services.tomi import notion_client as nc
from app.services.tomi import wati

INVITADO = "5219991112222"
ASESOR = "529991234567"
CENTINELA = "529992223333"
EXTRANO = "529990000000"


def _iso(dias: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(days=dias)).isoformat()


def _evento(eid="ev1", dias=2, invitado="Laura Prospecto", tel_inv="+52 1 999 111 2222"):
    return {
        "_id": eid, "Estado": "Activo", "Fecha de Evento": {"start": _iso(dias)},
        "Nombre del invitado": invitado, "Teléfono": tel_inv, "Correo invitado": "laura@mail.com",
        "Nombre de Asesor": "Gibran Oziel Moo", "Teléfono Asesor": "9991234567",
        "Nombre de Cerrador": "Kevin Serrato", "Teléfono Cerrador": "+52 999 222 3333",
        "Evento ": "Acompañamiento",
    }


class FakeCalendly:
    def __init__(self, falla_crear=False, falla_cancelar=False):
        self.llamadas = []
        self.falla_crear, self.falla_cancelar = falla_crear, falla_cancelar

    def buscar_evento(self, correo, inicio, tolerancia_min=5):
        self.llamadas.append(("buscar", correo))
        return {"ok": True, "evento": {"uri": "https://api.calendly.com/scheduled_events/EV1",
                                       "event_type": "https://api.calendly.com/event_types/T1",
                                       "location": {"type": "zoom"}}}

    def invitado(self, uri, correo=""):
        return {"ok": True, "invitado": {"name": "Laura Prospecto", "email": "laura@mail.com",
                                         "timezone": "America/Mexico_City"}}

    def horarios_libres(self, event_type, desde, hasta):
        base = (datetime.now(timezone.utc) + timedelta(days=1)).replace(hour=15, minute=0, second=0, microsecond=0)
        return {"ok": True, "horarios": [base + timedelta(hours=h) for h in (0, 1, 2, 5, 24, 25, 29, 48, 72)]}

    def crear_invitado(self, event_type, inicio, nombre, correo, lugar=None, zona=""):
        self.llamadas.append(("crear", inicio, correo))
        return {"ok": False, "detalle": "sin lugar"} if self.falla_crear else {"ok": True, "evento_uri": "EV2"}

    def cancelar(self, uri, motivo):
        self.llamadas.append(("cancelar", uri, motivo))
        return {"ok": False, "detalle": "403"} if self.falla_cancelar else {"ok": True, "detalle": None}


@pytest.fixture()
def db():
    eng = create_engine("sqlite://")
    models.AvisoCita.__table__.create(eng)
    models.CambioCita.__table__.create(eng)
    s = sessionmaker(bind=eng)()
    yield s
    s.close()


@pytest.fixture()
def entorno(monkeypatch):
    """Citas, Calendly, Notion y WATI simulados; gestión encendida y SIN modo prueba."""
    estado = {"citas": [_evento()], "notion": [], "wati": [], "cal": FakeCalendly()}
    monkeypatch.setattr(avc, "citas_activas", lambda: estado["citas"])
    for f in ("buscar_evento", "invitado", "horarios_libres", "crear_invitado", "cancelar"):
        monkeypatch.setattr(cal, f, lambda *a, _f=f, **k: getattr(estado["cal"], _f)(*a, **k))

    class Paginas:
        def update(self, page_id, properties):
            estado["notion"].append((page_id, properties))

    class Cliente:
        pages = Paginas()

    monkeypatch.setattr(nc, "_client", lambda: Cliente())
    monkeypatch.setattr(nc, "_retry_429", lambda fn, **kw: fn(**kw))

    def fake_wati(numero, plantilla, params, broadcast="x"):
        estado["wati"].append({"numero": numero, "plantilla": plantilla, "params": params})
        return {"ok": True, "status": 200, "detalle": {"result": True}}

    monkeypatch.setattr(wati, "enviar_plantilla", fake_wati)
    monkeypatch.setenv("CITAS_GESTION_ACTIVO", "1")
    monkeypatch.setenv("CITAS_GESTION_DRY_RUN", "0")
    monkeypatch.setenv("CITAS_AVISO_CLIENTE_ACTIVO", "1")
    return estado


# ---------------------------------------------------------------- quién es quién
def test_rol_por_telefono_y_por_correo():
    ev = _evento()
    assert gc.rol_en_cita(ev, INVITADO) == "invitado"
    assert gc.rol_en_cita(ev, ASESOR) == "asesor"
    assert gc.rol_en_cita(ev, CENTINELA) == "centinela"
    assert gc.rol_en_cita(ev, EXTRANO) is None
    assert gc.rol_en_cita(ev, EXTRANO, "LAURA@mail.com") == "invitado"


def test_consultar_invitado_y_asesor(entorno):
    r = gc.consultar(INVITADO)
    assert r["encontrado"] and r["citas"][0]["tu_rol"] == "invitado"
    assert "Gibran" in r["citas"][0]["con_quien"]
    r = gc.consultar(ASESOR)
    assert r["citas"][0]["tu_rol"] == "asesor" and r["citas"][0]["con_quien"] == "Laura Prospecto"


def test_consultar_asesor_con_varias_citas_filtra_por_nombre_y_dia(entorno):
    entorno["citas"] = [_evento("ev1", 2, "Laura Prospecto"), _evento("ev2", 3, "Mónica Aké", "9998887777")]
    assert len(gc.consultar(ASESOR)["citas"]) == 2
    assert [c["evento_id"] for c in gc.consultar(ASESOR, con_quien="monica ake")["citas"]] == ["ev2"]
    dia = gc.avc._fecha(entorno["citas"][0]).date().isoformat()
    assert [c["evento_id"] for c in gc.consultar(ASESOR, fecha=dia)["citas"]] == ["ev1"]


def test_consultar_sin_citas_pide_correo(entorno):
    r = gc.consultar(EXTRANO)
    assert not r["encontrado"] and "correo" in r["detalle"]


# ---------------------------------------------------------------- horarios
def test_horarios_repartidos_y_en_hora_de_mexico(entorno):
    r = gc.horarios(INVITADO, "ev1")
    assert r["ok"] and 1 <= len(r["horarios"]) <= gc.MAX_HORARIOS
    assert all("hora centro de México" in h["legible"] for h in r["horarios"])
    dias = {h["inicio"][:10] for h in r["horarios"]}
    assert len(dias) >= 3            # no los 6 primeros del mismo día


def test_horarios_de_una_cita_ajena_se_rechaza(entorno):
    r = gc.horarios(EXTRANO, "ev1")
    assert not r["ok"] and "no es tuya" in r["detalle"]


# ---------------------------------------------------------------- reglas de seguridad
def test_sin_confirmacion_no_hace_nada(entorno, db):
    r = gc.cambiar(db, INVITADO, "cancelar", "ev1", "me enfermé", confirmado=False)
    assert not r["ok"] and not entorno["cal"].llamadas and not entorno["notion"] and not entorno["wati"]


def test_apagado_no_hace_nada(entorno, db, monkeypatch):
    monkeypatch.setenv("CITAS_GESTION_ACTIVO", "0")
    r = gc.cambiar(db, INVITADO, "cancelar", "ev1", "x", confirmado=True)
    assert not r["ok"] and not entorno["cal"].llamadas


def test_no_participante_no_puede_cancelar(entorno, db):
    r = gc.cambiar(db, EXTRANO, "cancelar", "ev1", "x", confirmado=True)
    assert not r["ok"] and not entorno["cal"].llamadas


def test_modo_prueba_no_escribe_nada(entorno, db, monkeypatch):
    monkeypatch.setenv("CITAS_GESTION_DRY_RUN", "1")
    r = gc.cambiar(db, INVITADO, "cancelar", "ev1", "x", confirmado=True)
    assert r["ok"] and r["simulado"]
    assert not entorno["cal"].llamadas and not entorno["notion"] and not entorno["wati"]
    assert db.query(models.AvisoCita).count() == 0
    assert {a["rol"] for a in r["avisados"]} == {"asesor", "centinela"}


# ---------------------------------------------------------------- cancelar
def test_invitado_cancela_avisa_a_asesor_y_centinela(entorno, db):
    r = gc.cambiar(db, INVITADO, "cancelar", "ev1", "me surgió un viaje", confirmado=True)
    assert r["ok"]
    assert [x[0] for x in entorno["cal"].llamadas] == ["buscar", "cancelar"]
    pid, props = entorno["notion"][0]
    assert pid == "ev1" and props["Estado"]["select"]["name"] == "Cancelada"
    assert props["Cambio pedido por"]["select"]["name"] == "Cliente" and props["Gestionado por Tommy"]["checkbox"]
    assert sorted(w["numero"] for w in entorno["wati"]) == sorted([ASESOR, CENTINELA])
    assert all(w["params"]["accion"] == "canceló" for w in entorno["wati"])
    # una sola vez: el mismo pedido otra vez no vuelve a tocar Calendly
    assert not gc.cambiar(db, INVITADO, "cancelar", "ev1", "x", confirmado=True)["ok"]


def test_asesor_cancela_avisa_a_centinela_y_cliente_pero_no_a_si_mismo(entorno, db):
    r = gc.cambiar(db, ASESOR, "cancelar", "ev1", "se me cruzó otra junta", confirmado=True)
    assert r["ok"]
    numeros = {w["numero"]: w for w in entorno["wati"]}
    assert set(numeros) == {CENTINELA, INVITADO}
    assert numeros[INVITADO]["plantilla"] == "aviso_cita_cliente"
    assert numeros[INVITADO]["params"]["asesor"] == "Gibran Oziel Moo"
    assert "Gibran" in numeros[CENTINELA]["params"]["accion"]
    assert entorno["notion"][0][1]["Cambio pedido por"]["select"]["name"] == "Asesor"


def test_aviso_al_cliente_queda_pendiente_sin_plantilla_aprobada(entorno, db, monkeypatch):
    monkeypatch.setenv("CITAS_AVISO_CLIENTE_ACTIVO", "0")
    r = gc.cambiar(db, ASESOR, "cancelar", "ev1", "x", confirmado=True)
    assert {a["rol"]: a["estado"] for a in r["avisados"]}["cliente"] == "pendiente_plantilla"
    assert INVITADO not in {w["numero"] for w in entorno["wati"]}


def test_si_calendly_falla_no_toca_notion_ni_avisa(entorno, db):
    entorno["cal"] = FakeCalendly(falla_cancelar=True)
    r = gc.cambiar(db, INVITADO, "cancelar", "ev1", "x", confirmado=True)
    assert not r["ok"] and not entorno["notion"] and not entorno["wati"]
    assert db.query(models.CambioCita).one().estado == "error"


def test_el_vigilante_no_vuelve_a_avisar(entorno, db, monkeypatch):
    gc.cambiar(db, INVITADO, "cancelar", "ev1", "x", confirmado=True)
    antes = len(entorno["wati"])
    cancelada = dict(entorno["citas"][0], Estado="Cancelada")
    monkeypatch.setattr(avc, "eventos_cambiados", lambda v: [cancelada])
    monkeypatch.setattr(avc, "nueva_cita", lambda c, e: None)
    avc.escanear(db, simular=False)
    assert len(entorno["wati"]) == antes


# ---------------------------------------------------------------- reagendar
def test_reagendar_crea_la_nueva_antes_de_cancelar_la_vieja(entorno, db, monkeypatch):
    inicio = gc.horarios(INVITADO, "ev1")["horarios"][0]["inicio"]
    r = gc.cambiar(db, INVITADO, "reagendar", "ev1", "trabajo", inicio=inicio, confirmado=True)
    assert r["ok"] and r["nueva_fecha"]
    assert [x[0] for x in entorno["cal"].llamadas] == ["buscar", "buscar", "crear", "cancelar"]
    props = entorno["notion"][0][1]
    assert props["Estado"]["select"]["name"] == "Reagendada" and "Nueva fecha" in props
    assert all("Nueva fecha" in w["params"]["detalle"] for w in entorno["wati"])
    # cuando la automatización marque la cita vieja como Cancelada, el vigilante no avisa de nuevo
    antes = len(entorno["wati"])
    monkeypatch.setattr(avc, "eventos_cambiados", lambda v: [dict(entorno["citas"][0], Estado="Cancelada")])
    avc.escanear(db, simular=False)
    assert len(entorno["wati"]) == antes


def test_si_no_se_puede_agendar_la_vieja_sigue_en_pie(entorno, db):
    entorno["cal"] = FakeCalendly(falla_crear=True)
    r = gc.cambiar(db, INVITADO, "reagendar", "ev1", "x", inicio=_iso(3), confirmado=True)
    assert not r["ok"] and "sigue en pie" in r["detalle"]
    assert "cancelar" not in [x[0] for x in entorno["cal"].llamadas]
    assert not entorno["notion"] and not entorno["wati"]


def test_reagendar_sin_horario_o_pasado(entorno, db):
    assert not gc.cambiar(db, INVITADO, "reagendar", "ev1", "x", inicio="", confirmado=True)["ok"]
    assert not gc.cambiar(db, INVITADO, "reagendar", "ev1", "x", inicio=_iso(-1), confirmado=True)["ok"]


def test_notion_sin_columnas_nuevas_actualiza_solo_estado(entorno, db, monkeypatch):
    llamadas = []

    class Paginas:
        def update(self, page_id, properties):
            llamadas.append(properties)
            if len(properties) > 1:
                raise RuntimeError("Cambio pedido por is not a property that exists")

    class Cliente:
        pages = Paginas()

    monkeypatch.setattr(nc, "_client", lambda: Cliente())
    r = gc.cambiar(db, INVITADO, "cancelar", "ev1", "x", confirmado=True)
    assert r["ok"] and r["notion"]["parcial"] and list(llamadas[-1]) == ["Estado"]


def test_contrato_plantilla_cliente_documentada():
    import pathlib
    doc = (pathlib.Path(__file__).resolve().parents[2] / "docs" / "GESTION_CITAS.md").read_text(encoding="utf-8")
    for v in gc.VARIABLES_PLANTILLA_CLIENTE:
        assert "{{" + v + "}}" in doc


# ---------------------------------------------------------------- endpoint
def test_endpoint_consultar_y_falta_evento(entorno, monkeypatch):
    from app.main import app
    from app.database import get_db

    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    models.AvisoCita.__table__.create(eng)
    models.CambioCita.__table__.create(eng)
    app.dependency_overrides[get_db] = lambda: sessionmaker(bind=eng)()
    import app.routers.tomi as rt
    monkeypatch.setattr(rt, "INTERNAL_KEY", "")
    try:
        c = TestClient(app)
        r = c.post("/api/tomi/cita/gestionar", json={"wa_id": int(INVITADO), "accion": "consultar"})
        assert r.status_code == 200 and r.json()["encontrado"]
        r = c.post("/api/tomi/cita/gestionar", json={"wa_id": INVITADO, "accion": "cancelar", "confirmado": "si"})
        assert r.status_code == 200 and "evento_id" in r.json()["detalle"]
    finally:
        app.dependency_overrides.clear()
