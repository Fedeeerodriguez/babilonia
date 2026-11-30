# Gestión de citas: Tommy cancela y reagenda en Calendly

Cuando un **cliente/prospecto**, un **asesor** o un **centinela** le escribe a Tommy por WhatsApp que tiene que cancelar o cambiar una llamada, Tommy:

1. identifica la cita y a sus participantes (base Notion **Eventos Calendly**),
2. la **cancela** o la **reagenda** en Calendly (para reagendar ofrece horarios libres y agenda el que elija la persona),
3. **avisa por WhatsApp** a los demás participantes (nunca al que lo pidió); Calendly además manda su propio correo,
4. **registra el cambio** en la misma fila de Eventos Calendly.

Nada se cambia sin que la persona confirme. Solo un participante de la cita puede cambiarla.

Código: `backend/app/services/tomi/gestion_citas.py` (lógica) y `calendly_api.py` (API de Calendly). Endpoint: `POST /api/tomi/cita/gestionar`. Auditoría: tabla `tomi_cambios_citas`. Avisos: misma tabla `tomi_avisos_citas` que el vigilante de [AVISOS_CITAS.md](AVISOS_CITAS.md), así el vigilante no vuelve a avisar lo que ya avisó Tommy.

## 1. Flujo de la conversación

| Paso | `accion` | Qué hace |
|---|---|---|
| 1 | `consultar` | Próximas citas Activas de quien escribe (por su WhatsApp; si no aparece, por `correo`). Se puede filtrar con `con_quien` (nombre del otro) y `fecha` (AAAA-MM-DD). |
| 2 (reagendar) | `horarios` | Hasta 6 horarios libres del mismo tipo de evento en los próximos 7 días, en hora centro de México. `desde` = AAAA-MM-DD para otra semana. |
| 3 | `cancelar` / `reagendar` | Solo con `confirmado=true`. Reagendar primero agenda el horario nuevo y **después** cancela la cita vieja (si no se puede agendar, la original sigue en pie). |

Quién recibe el aviso:

| Lo pide | Avisos |
|---|---|
| Cliente / prospecto | asesor y centinela (plantilla `aviso_cita_prospecto`, ya aprobada) |
| Asesor | centinela (`aviso_cita_prospecto`) y cliente (`aviso_cita_cliente`) |
| Centinela | asesor (`aviso_cita_prospecto`) y cliente (`aviso_cita_cliente`) |

## 2. Calendly (token)

Una cuenta **administradora** de la organización entra a Calendly → *Integraciones y aplicaciones* → *API y webhooks* → **Generar token personal**. Se carga en EasyPanel (servicio backend):

| Variable | Valor |
|---|---|
| `CALENDLY_TOKEN` | el token personal (secreto, solo en EasyPanel) |
| `CALENDLY_ORG_URI` | opcional; si falta se lee de `/users/me` |

Usa: `GET /scheduled_events`, `GET …/invitees`, `GET /event_type_available_times`, `POST /invitees` (agendar, planes pagos) y `POST …/cancellation`.

## 3. Columnas nuevas en Notion (Eventos Calendly)

| Columna | Tipo |
|---|---|
| `Cambio pedido por` | Select: Cliente, Asesor, Centinela |
| `Motivo del cambio` | Texto |
| `Fecha del cambio` | Fecha |
| `Nueva fecha` | Fecha |
| `Gestionado por Tommy` | Casilla |

Tommy además pone `Estado` = Cancelada / Reagendada. Si faltan las columnas, actualiza solo `Estado` y lo informa.

## 4. Plantilla de WATI para el cliente (crear y esperar aprobación)

WATI → Broadcast → Template Messages → New Template Message:

- **Nombre:** `aviso_cita_cliente` · **Categoría:** Utility · **Idioma:** Spanish (MEX) · sin botones
- **Cuerpo:**

```
Hola {{name}} 👋 Te aviso que tu cita del {{fecha_cita}} {{accion}} a pedido de {{asesor}}.

{{detalle}}

Si tienes alguna duda, respóndeme por aquí.
```

Ejemplo: *Hola Laura 👋 Te aviso que tu cita del jue 03/12 10:00 h **se reagendó** a pedido de **Gibran Oziel Moo**. Nueva fecha: vie 04/12 11:00 h. Motivo: se le cruzó otra junta.*

Mientras no esté aprobada, el aviso al cliente queda `pendiente_plantilla` (no se envía). Al aprobarla: `CITAS_AVISO_CLIENTE_ACTIVO=1`.

## 5. Variables de entorno

| Variable | Default | Para qué |
|---|---|---|
| `CITAS_GESTION_ACTIVO` | `0` | `1` = Tommy puede cancelar/reagendar (con `0` solo consulta) |
| `CITAS_GESTION_DRY_RUN` | `1` | `1` = simula (no toca Calendly, Notion ni WATI). `0` = de verdad |
| `CITAS_AVISO_CLIENTE_ACTIVO` | `0` | aviso al cliente (requiere plantilla aprobada) |
| `WATI_PLANTILLA_CITA_CLIENTE` | `aviso_cita_cliente` | nombre de la plantilla |
| `CALENDLY_TOKEN`, `CALENDLY_ORG_URI` | — | ver §2 |

## 6. Nodo de n8n: `gestionar_cita_python`

Reemplaza a `aviso_cita_python` en el agente (el endpoint viejo sigue funcionando).

- **Tipo:** HTTP Request Tool · **Método:** POST · **URL:** `https://<backend>/api/tomi/cita/gestionar` · **Timeout:** 60000
- **Header:** `X-Tomi-Key` desde una **credencial** de n8n (no escrito en el nodo)
- **Descripción:** `Cancela o reagenda la llamada/reunión/cita de Calendly de quien escribe (cliente, asesor o centinela). Pasos: consultar → (reagendar) horarios → confirmar con la persona → cancelar o reagendar con confirmado=true.`
- **Body (JSON):**
  - `wa_id`: `{{ String($('Edit Fields1').first().json.message.chat.id) }}`
  - `accion`: `{{ $fromAI('accion', 'consultar | horarios | cancelar | reagendar', 'string') }}`
  - `evento_id`: `{{ $fromAI('evento_id', 'id de la cita que devolvió consultar; vacío al consultar', 'string') }}`
  - `correo`, `con_quien`, `fecha`, `desde`: `$fromAI(...)` opcionales (texto)
  - `inicio`: `{{ $fromAI('inicio', 'el campo inicio EXACTO del horario que eligió la persona', 'string') }}`
  - `motivo`: `{{ $fromAI('motivo', 'por qué cancela o cambia, en sus palabras', 'string') }}`
  - `confirmado`: `{{ $fromAI('confirmado', 'true SOLO si la persona ya dijo que sí al cambio exacto', 'boolean') }}`

### Regla para el prompt del agente (reemplaza "CITA / LLAMADA")

```
CITA / LLAMADA / REUNIÓN — cancelar o cambiar (cliente, asesor o centinela):
1. Llama gestionar_cita_python con accion=consultar (agrega con_quien o fecha si los dijo).
   Si encontrado=false, pide el correo con el que se agendó y vuelve a consultar.
2. Si hay más de una cita, pregunta cuál (fecha y con quién).
3. Para cambiar de horario: accion=horarios y ofrece las opciones tal cual (legible).
4. ANTES de ejecutar, repite exactamente qué vas a hacer ("Cancelo tu llamada del jue 03/12 10:00 h con Gibran, ¿confirmas?") y espera un sí.
5. Con el sí: accion=cancelar o accion=reagendar (inicio = el del horario elegido), confirmado=true y motivo.
6. Cuenta lo que pasó: nueva fecha o cancelación, y a quién se avisó. Si ok=false, explica el detalle y ofrece el link para reagendar o que su asesor lo contacte.
Sin ticket y sin escalar a Ceci/Jime.
```

## 7. Prueba controlada

1. Reservar una cita de prueba en Calendly con un WhatsApp y correo propios.
2. Con `CITAS_GESTION_ACTIVO=1` y `CITAS_GESTION_DRY_RUN=1`: `consultar`, `horarios`, `reagendar` → ver lo que haría.
3. `CITAS_GESTION_DRY_RUN=0` solo para la prueba: reagendar y después cancelar. Revisar Calendly, la fila de Notion y los WhatsApp.
4. Por WhatsApp: "tengo que cambiar mi llamada del jueves" y seguir la conversación.
