"""Modelos SQLAlchemy. Tipos dialect-agnósticos: corren en SQLite (dev) y Postgres (prod/Supabase)."""
from datetime import datetime
from enum import Enum
import uuid
from sqlalchemy import (
    Column, Integer, String, Boolean, DateTime, Text, BigInteger,
    Enum as SQLEnum, ForeignKey, JSON, Uuid, UniqueConstraint,
)
from app.database import Base

# BigInteger autoincrement no funciona en SQLite — degradamos a Integer en ese dialecto.
PK = BigInteger().with_variant(Integer(), "sqlite")


class UserRole(str, Enum):
    super_admin = "super_admin"   # ve todo + gestiona usuarios (incluye crear admins)
    admin = "admin"               # ve todo + evalúa el sandbox
    asesor = "asesor"


class User(Base):
    __tablename__ = "users"
    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    email = Column(String, unique=True, nullable=False, index=True)
    password_hash = Column(String, nullable=False)
    full_name = Column(String)
    role = Column(SQLEnum(UserRole, name="user_role"), nullable=False, default=UserRole.asesor)
    operator_name = Column(String, index=True)
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime(timezone=True), default=datetime.utcnow)


class MessageDirection(str, Enum):
    cliente = "cliente"
    asesor = "asesor"
    bot = "bot"
    template = "template"


class Message(Base):
    """Espejo de la tabla `messages` que escribe n8n. La API solo lee."""
    __tablename__ = "messages"
    id = Column(PK, primary_key=True, autoincrement=True)
    wa_id = Column(String, nullable=False, index=True)
    sender_name = Column(String)
    operator_name = Column(String, index=True)
    operator_email = Column(String)
    direction = Column(SQLEnum(MessageDirection, name="message_direction"), nullable=False, index=True)
    message_type = Column(String)
    template_name = Column(String)
    content = Column(Text, nullable=False)
    event_type = Column(String)
    wati_message_id = Column(String)
    created_at = Column(DateTime(timezone=True), default=datetime.utcnow, index=True)
    raw = Column(JSON)


class DocumentMeta(Base):
    __tablename__ = "documents_meta"
    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    file_name = Column(String, nullable=False)
    source = Column(String, nullable=False, index=True)
    uploaded_by = Column(String)
    uploaded_at = Column(DateTime(timezone=True), default=datetime.utcnow)
    size_bytes = Column(BigInteger)
    chunks = Column(Integer)
    status = Column(String, default="ready")
    storage_path = Column(String)


class AgentChatMessage(Base):
    __tablename__ = "agent_chats"
    id = Column(PK, primary_key=True, autoincrement=True)
    user_id = Column(Uuid, ForeignKey("users.id"))
    role = Column(String, nullable=False)
    content = Column(Text)
    tool_calls = Column(JSON)
    created_at = Column(DateTime(timezone=True), default=datetime.utcnow, index=True)


class FeedbackStatus(str, Enum):
    pending = "pending"      # registrada, esperando revisión del admin
    reviewed = "reviewed"    # el admin la calificó / corrigió
    promoted = "promoted"    # la corrección se cargó al vector store (conocimiento)


class SandboxFeedback(Base):
    """Interacciones del sandbox de Tomi + correcciones de los admins.

    Cierra el loop de mejora: cada respuesta de Tomi se registra, un admin la
    califica/corrige, y las correcciones aprobadas se promueven al vector store
    para que Tomi aprenda. También sirve como dataset Q/A exportable.
    """
    __tablename__ = "sandbox_feedback"
    id = Column(PK, primary_key=True, autoincrement=True)
    pregunta = Column(Text, nullable=False)
    respuesta_tomi = Column(Text)
    respuesta_corregida = Column(Text)
    rating = Column(String, index=True)            # good | mejorable | bad | None
    status = Column(String, default=FeedbackStatus.pending.value, index=True)
    canal = Column(String, index=True)             # sandbox | whatsapp | mail | discord
    source = Column(String, index=True)            # plu3 | patrimonial | educacion | plu | plu4
    publico = Column(String, index=True)           # cliente | asesor | prospecto | estudiante | otro
    tags = Column(JSON)                            # ["tono", "dato_incorrecto", ...]
    user_email = Column(String)                    # quién le escribió a Tomi
    reviewed_by = Column(String)                   # admin que revisó
    promoted_doc_source = Column(String)           # source con que se cargó al vector store
    created_at = Column(DateTime(timezone=True), default=datetime.utcnow, index=True)
    reviewed_at = Column(DateTime(timezone=True))


class TomiSetting(Base):
    """Ajustes globales de Tomi en formato key/value.

    Hoy guarda el interruptor de la automatización (`automation_enabled`): la
    plataforma lo prende/apaga y el clasificador lo lee para pausar a Tomi.
    Vive en la DB para sobrevivir reinicios y compartirse entre workers.
    """
    __tablename__ = "tomi_settings"
    key = Column(String, primary_key=True)
    value = Column(String)
    updated_at = Column(DateTime(timezone=True), default=datetime.utcnow, onupdate=datetime.utcnow)
    updated_by = Column(String)


class FailedDispatch(Base):
    """Dead-letter: disparos del trigger 23h que fallaron definitivamente.

    Cuando n8n no logra entregarle a Tomi una conversación pendiente (webhook
    caído, etc.), lo registra acá para que no se pierda en silencio y un humano
    pueda hacer el seguimiento.
    """
    __tablename__ = "tomi_failed_dispatches"
    id = Column(PK, primary_key=True, autoincrement=True)
    wa_id = Column(String, nullable=False, index=True)
    sender_name = Column(String)
    last_user_message = Column(Text)
    reason = Column(Text)                              # mensaje de error / motivo
    attempts = Column(Integer, default=1)
    resolved = Column(Boolean, default=False, index=True)
    created_at = Column(DateTime(timezone=True), default=datetime.utcnow, index=True)
    last_attempt_at = Column(DateTime(timezone=True), default=datetime.utcnow)


class TomiError(Base):
    """Registro de FALLOS de Tommy (backend + n8n) para el sistema de alertas.

    Cada fila es una FIRMA de error única (capa+origen+tipo); si el mismo error se
    repite, se incrementa `count` y se actualiza `last_seen` en vez de duplicar
    (dedupe). El notificador avisa por Telegram con rate-limit por firma.
    """
    __tablename__ = "tomi_errores"
    id = Column(PK, primary_key=True, autoincrement=True)
    signature = Column(String, nullable=False, index=True)  # hash capa+origen+tipo
    capa = Column(String, index=True)                  # "backend" | "n8n"
    origen = Column(String)                            # endpoint o nombre de nodo
    error_type = Column(String)                        # tipo/clase de error
    severidad = Column(String, default="ERROR", index=True)  # WARN | ERROR | CRITICAL
    mensaje = Column(Text)                             # mensaje de error
    http_status = Column(Integer)
    wa_id = Column(String, index=True)
    user_message = Column(Text)                        # mensaje del usuario que lo gatilló
    detalle = Column(JSON)                             # payload extra (tool, args, stack…)
    count = Column(Integer, default=1)                 # cuántas veces ocurrió esta firma
    resolved = Column(Boolean, default=False, index=True)
    created_at = Column(DateTime(timezone=True), default=datetime.utcnow, index=True)
    last_seen = Column(DateTime(timezone=True), default=datetime.utcnow, index=True)
    last_notified_at = Column(DateTime(timezone=True))  # para rate-limit de avisos


class DirectrizEstado(str, Enum):
    propuesta = "propuesta"        # esperando aprobación (baja confianza)
    activa = "activa"              # aplicada a TODOS (se inyecta en el prompt del agente)
    rechazada = "rechazada"        # descartada por un admin
    desactivada = "desactivada"    # estuvo activa y se revirtió (rollback)


class DirectrizAprendida(Base):
    """Directriz de comportamiento que Tommy APRENDE del feedback de los asesores.

    Bucle de auto-mejora: cuando un ASESOR corrige a Tommy en el chat, un analizador LLM
    decide si el feedback es técnico y GENERALIZABLE; si lo es, destila una directriz corta
    e imperativa (ej. "Al listar clientes, incluir siempre el nº de póliza"). Las de alta
    confianza se activan solas (y avisan por Telegram); las de baja confianza quedan como
    'propuesta' para aprobación. Las activas se inyectan en el systemMessage del agente n8n
    vía GET /api/tomi/directrices → afectan a TODAS las conversaciones. Auditable y reversible.
    """
    __tablename__ = "tomi_directrices"
    id = Column(PK, primary_key=True, autoincrement=True)
    texto = Column(Text, nullable=False)               # la directriz, corta e imperativa
    categoria = Column(String, index=True)             # tono | formato | dato | proceso | privacidad | alcance
    ambito = Column(String, default="todos", index=True)  # todos | asesores | clientes
    estado = Column(String, default=DirectrizEstado.propuesta.value, index=True)
    confianza = Column(Integer, default=0)             # 0-100 (del analizador LLM)
    dedupe_hash = Column(String, index=True)           # hash normalizado para evitar duplicados
    veces_reforzada = Column(Integer, default=1)       # cuántos feedbacks distintos la sostienen
    # trazabilidad del origen
    feedback_texto = Column(Text)                      # el mensaje del asesor que la originó
    respuesta_previa = Column(Text)                    # la respuesta de Tommy que se corrigió
    origen_email = Column(String, index=True)          # asesor que la disparó
    motivo = Column(Text)                              # por qué el LLM la consideró aplicable
    # gestión
    revisada_por = Column(String)                      # admin que aprobó/rechazó
    created_at = Column(DateTime(timezone=True), default=datetime.utcnow, index=True)
    activada_at = Column(DateTime(timezone=True))
    updated_at = Column(DateTime(timezone=True), default=datetime.utcnow, onupdate=datetime.utcnow)


class AvisoCita(Base):
    """Avisos al asesor / centinela cuando un prospecto cancela o reagenda su cita.

    Cada aviso se RESERVA (insert con clave única) antes de enviarse: con varios
    workers vigilando a la vez, solo uno lo envía. `motivo` = estado del evento en
    Notion (Cancelada / Reagendada) o "whatsapp:AAAA-MM-DD" cuando el prospecto lo
    pidió escribiéndole a Tommy.
    """
    __tablename__ = "tomi_avisos_citas"
    __table_args__ = (UniqueConstraint("evento_id", "motivo", "rol", name="uq_aviso_cita"),)
    id = Column(PK, primary_key=True, autoincrement=True)
    evento_id = Column(String, nullable=False, index=True)   # page id de "Eventos Calendly"
    motivo = Column(String, nullable=False)
    rol = Column(String, nullable=False)                     # asesor | centinela
    destinatario = Column(String)                            # nombre
    numero = Column(String)                                  # WhatsApp normalizado
    prospecto = Column(String)
    fecha_cita = Column(String)
    mensaje = Column(Text)                                   # parámetros enviados (legible)
    estado = Column(String, default="reservado", index=True)  # reservado|enviado|simulado|error|sin_numero
    intentos = Column(Integer, default=0)
    resultado = Column(Text)
    created_at = Column(DateTime(timezone=True), default=datetime.utcnow, index=True)
    updated_at = Column(DateTime(timezone=True), default=datetime.utcnow, onupdate=datetime.utcnow)


class CambioCita(Base):
    """Auditoría de las citas que Tommy canceló o reagendó en Calendly a pedido de un participante
    por WhatsApp. Una cita se cambia una sola vez: si ya hay un cambio 'hecho', no se repite."""
    __tablename__ = "tomi_cambios_citas"
    id = Column(PK, primary_key=True, autoincrement=True)
    wa_id = Column(String, index=True)                       # quien lo pidió
    rol = Column(String)                                     # invitado | asesor | centinela
    evento_id = Column(String, nullable=False, index=True)   # page id de "Eventos Calendly"
    accion = Column(String, nullable=False)                  # cancelar | reagendar
    motivo = Column(Text)
    fecha_cita = Column(String)                              # la cita original (legible)
    inicio_nuevo = Column(String)                            # ISO del nuevo horario (reagendar)
    estado = Column(String, default="en_curso", index=True)  # en_curso|hecho|simulado|error
    detalle = Column(Text)                                   # respuesta de Calendly / Notion / avisos
    created_at = Column(DateTime(timezone=True), default=datetime.utcnow, index=True)
    updated_at = Column(DateTime(timezone=True), default=datetime.utcnow, onupdate=datetime.utcnow)


class AvisoTomi(Base):
    """Aviso TEMPORAL que el equipo le carga a Tommy desde la plataforma (ej. "la Liga Babilonia
    está cerrada por mantenimiento hasta el lunes"). Los vigentes se agregan en cada mensaje a
    `nota_sistema` del clasificador → el agente de n8n los recibe sin tocar el flujo. Se prenden,
    apagan, editan o borran cuando haga falta; con `desde`/`hasta` se programan solos.
    """
    __tablename__ = "tomi_avisos"
    id = Column(PK, primary_key=True, autoincrement=True)
    titulo = Column(String, nullable=False)
    contenido = Column(Text, nullable=False)
    audiencia = Column(String, default="todos", index=True)  # todos | asesor | cliente | estudiante | prospecto
    activo = Column(Boolean, default=True, index=True)
    desde = Column(DateTime(timezone=True), nullable=True)    # vacío = desde ya
    hasta = Column(DateTime(timezone=True), nullable=True)    # vacío = hasta que lo apaguen
    creado_por = Column(String)
    actualizado_por = Column(String)
    created_at = Column(DateTime(timezone=True), default=datetime.utcnow)
    updated_at = Column(DateTime(timezone=True), default=datetime.utcnow, onupdate=datetime.utcnow)
