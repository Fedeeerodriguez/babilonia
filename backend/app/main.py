import logging
import os
from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from app.database import Base, engine
from app.routers import auth, users, dashboard, metrics, conversations, documents, agent, tomi, analytics, feedback, health, higiene, tomi_control, avisos_tomi, espejo

load_dotenv(override=True)
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
log = logging.getLogger("tomi.main")

# Solo crea las tablas que maneja la API (users, agent_chats, documents_meta).
# `messages` y `documents` viven en Supabase ya creadas por SQL.
Base.metadata.create_all(bind=engine)

# Auto-seed de datos demo: setear DEMO_SEED=1 en el entorno demo (NUNCA en producción real).
if os.getenv("DEMO_SEED", "0") == "1":
    try:
        from app.seed_demo import run as _seed_demo
        _seed_demo()
        log.info("DEMO_SEED=1 → datos demo verificados/cargados.")
    except Exception as e:  # nunca tirar la app por el seed
        log.warning("Fallo el seed demo (se ignora): %s", e)

app = FastAPI(title="Tomi · Babilonia — Métricas WATI / Allianz", version="0.3.0")

origins = os.getenv("CORS_ORIGINS", "http://localhost:5173").split(",")
app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Rate limiting en los endpoints pesados de Tomi (LLM / pgvector / Notion).
from app.services.tomi.ratelimit import RateLimitMiddleware
app.add_middleware(RateLimitMiddleware)

for r in [auth, users, dashboard, metrics, conversations, documents, agent, tomi, analytics, feedback, health, higiene, tomi_control, avisos_tomi, espejo]:
    app.include_router(r.router)


@app.on_event("startup")
def _precalentar_espejo() -> None:
    """Abre las conexiones del espejo en segundo plano para que la primera consulta no pague el arranque."""
    import threading
    try:
        from app.services.tomi import lectura_espejo
        threading.Thread(target=lectura_espejo.precalentar, daemon=True, name="espejo-precalentar").start()
    except Exception as e:  # nunca tirar la app
        log.warning("No se pudo lanzar el precalentamiento del espejo: %s", e)


@app.on_event("startup")
def _arrancar_vigilantes() -> None:
    """Vigilante de citas canceladas/reagendadas (solo si AVISOS_CITAS_ACTIVO=1)."""
    try:
        from app.services.tomi import avisos_citas
        avisos_citas.iniciar_vigilante()
    except Exception as e:  # nunca tirar la app por el vigilante
        log.warning("No se pudo iniciar el vigilante de avisos de citas: %s", e)


@app.exception_handler(Exception)
async def _unhandled_exception_handler(request: Request, exc: Exception):
    """Ninguna excepción no manejada sale sin loguearse. Los endpoints de Tomi
    además degradan a 200 vía su route class; este handler cubre el resto."""
    log.exception("Excepción no manejada en %s: %s", request.url.path, exc)
    return JSONResponse(
        status_code=500,
        content={"detail": "error interno", "path": str(request.url.path)},
    )
