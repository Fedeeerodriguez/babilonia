import { useEffect, useMemo, useRef, useState } from 'react'
import { useLocation } from 'react-router-dom'
import {
  RefreshCw, CheckCircle2, AlertTriangle, Pencil, Clock, Mail,
  ThumbsUp, ThumbsDown, Meh, Target, Send, MessageSquare,
} from 'lucide-react'
import tapi, { ticketsAllianzConfigurada } from '../utils/ticketsAllianzApi'
import {
  AbrirTramite, AprobarCorreo, AsignarIdentificacion, EnvioFallido, GuiaAportacion, LineaTiempo, MarcarEnviado, ReexigirAllianz, ResumenEtapa,
  SolicitudTommy,
} from '../components/TicketEtapaAllianz'
import {
  FILTROS_INICIALES, OPCIONES_CALIF, OPCIONES_ORDEN,
  aplicarFiltros, cantidadesCalificacion, fechaLegible, hayFechas, hayFiltrosActivos,
} from '../utils/ticketsFiltros'

// NOTA: el gestor de tickets Allianz vive FUERA de Tomi (proyecto aparte). Esta sección solo
// consume su API externa (VITE_TICKETS_ALLIANZ_API). No se envía nada al cliente desde acá.
// Los botones Buena / Regular / Mala son feedback del equipo para evaluar al agente.

const estadoClass = (e) =>
  e === 'por_cerrar' ? 'bg-rose-100 text-rose-700'
  : e === 'escalado_ceci' ? 'bg-purple-100 text-purple-700'
  : e === 'esperando_cliente' ? 'bg-amber-100 text-amber-700'
  : 'bg-bone-200 text-muted'

const ETIQUETA = {
  enviar_a_allianz: 'Responder a Allianz', gestionar_tramite: 'Gestionar con Allianz',
  instruir_tramite: 'Instruir al cliente', avisar_cliente: 'Avisar al cliente',
  avisar_asesor: 'Avisar al asesor', escalar_ceci: 'Escalar a Ceci',
  recordatorio_sla: 'Recordatorio SLA', recordatorio: 'Recordatorio',
  consulta_general: 'Consulta a Ceci', reactivacion: 'Reactivar ticket',
  avisar_ceci: 'Avisar a Ceci', escalar_allianz: 'Escalar a Allianz (con copia a la ejecutiva)',
  visto_bueno_ceci: 'Pedir visto bueno a Ceci', abrir_tramite: 'Abrir trámite con Allianz',
}

// Buena / Regular / Mala — definición de cada botón
const CALIFS = [
  { key: 'buena',   label: 'Buena',   Icon: ThumbsUp,   on: 'bg-emerald-600 text-white border-emerald-600', off: 'text-emerald-700 border-emerald-200 hover:bg-emerald-50' },
  { key: 'regular', label: 'Regular', Icon: Meh,        on: 'bg-amber-500 text-white border-amber-500',      off: 'text-amber-700 border-amber-200 hover:bg-amber-50' },
  { key: 'mala',    label: 'Mala',    Icon: ThumbsDown, on: 'bg-rose-600 text-white border-rose-600',        off: 'text-rose-700 border-rose-200 hover:bg-rose-50' },
]

const chipCalif = (c) =>
  c === 'buena' ? 'bg-emerald-100 text-emerald-700'
  : c === 'regular' ? 'bg-amber-100 text-amber-700'
  : c === 'mala' ? 'bg-rose-100 text-rose-700'
  : 'bg-bone-200 text-muted'

// Interruptor de envío real por proceso (gestor ≥ PR #15). DRY_RUN es el freno general: con él prendido no
// sale nada aunque el interruptor esté en "Sale de verdad". Si la API no tiene el endpoint, no se muestra.
const PROCESOS_ENVIO = [['tickets', 'Tickets'], ['cobranza', 'Cobranzas']]

function EnvioReal({ estado, onCambio }) {
  const [busy, setBusy] = useState(null)
  const [error, setError] = useState(null)
  if (!estado) return null
  const cambiar = async (p, label, prender) => {
    if (prender && !window.confirm(
      `¿Prender el envío real de ${label}?

Los mensajes de ${label.toLowerCase()} van a salir de verdad a asesores, clientes y Allianz.`
    )) return
    setBusy(p); setError(null)
    try {
      const r = await tapi.put(`/api/tickets-allianz/envio/${p}`, { encendido: prender })
      onCambio(r.data)
    } catch (err) {
      setError(err.response?.data?.detail || 'No se pudo cambiar el envío')
    } finally { setBusy(null) }
  }
  return (
    <div className="card p-5 shadow-soft mb-6">
      <div className="flex flex-wrap items-baseline justify-between gap-2 mb-3">
        <div className="text-[11px] uppercase tracking-wider text-muted">Envío real</div>
        {estado.dry_run && (
          <div className="text-[12px] text-amber-700">
            Modo prueba general (DRY_RUN): no sale nada aunque un proceso esté prendido.
          </div>
        )}
      </div>
      <div className="grid sm:grid-cols-2 gap-3">
        {PROCESOS_ENVIO.map(([p, label]) => {
          const e = estado.procesos?.[p] || {}
          const cuando = e.cambiado_en ? new Date(e.cambiado_en).toLocaleString('es-MX', { dateStyle: 'short', timeStyle: 'short' }) : null
          return (
            <div key={p} className="flex items-center justify-between gap-3 rounded-lg border border-border px-4 py-3">
              <div>
                <div className="text-deep font-medium">{label}</div>
                <div className={`text-[12px] ${e.real ? 'text-emerald-700' : 'text-muted'}`}>
                  {e.real ? 'Sale de verdad' : e.encendido ? 'Prendido, frenado por el modo prueba' : 'Simulado: se arma pero no sale'}
                </div>
                {cuando && <div className="text-[11px] text-muted">Cambiado {cuando}{e.cambiado_por ? ` · ${String(e.cambiado_por).replace('panel:', '')}` : ''}</div>}
              </div>
              <button id={`envio-${p}`} role="switch" aria-checked={!!e.encendido} disabled={busy === p}
                onClick={() => cambiar(p, label, !e.encendido)}
                className={`relative w-11 h-6 rounded-full transition-colors shrink-0 focus:outline-none focus-visible:ring-2 focus-visible:ring-cobalt-500 ${e.encendido ? 'bg-emerald-600' : 'bg-bone-400'} ${busy === p ? 'opacity-50' : ''}`}>
                <span className={`absolute top-0.5 left-0.5 w-5 h-5 rounded-full bg-white shadow transition-transform ${e.encendido ? 'translate-x-5' : ''}`} />
                <span className="sr-only">{e.encendido ? `Apagar ${label}` : `Prender ${label}`}</span>
              </button>
            </div>
          )
        })}
      </div>
      {error && <div className="mt-2 text-[12px] text-rose-600">{error}</div>}
    </div>
  )
}

// Cobranza en modo resumen (gestor ≥ PR #16): los avisos no salen uno por uno; una vez por día hábil sale un
// WhatsApp por asesor y un correo a Ceci y Yans. Acá se ve lo acumulado y el texto del correo.
function ResumenCobranza() {
  const [r, setR] = useState(null)
  const [abierto, setAbierto] = useState(false)
  useEffect(() => { tapi.get('/api/tickets-allianz/cobranza/resumen').then(x => setR(x.data)).catch(() => {}) }, [])
  if (!r || r.modo !== 'resumen') return null
  const a = r.acumulado || {}
  const texto = r.vista_previa || r.ultimo?.cuerpo
  return (
    <div className="card p-5 shadow-soft mb-5">
      <div className="text-[11px] uppercase tracking-wider text-muted mb-1">Resumen diario · {r.hora_mx} h, lunes a viernes</div>
      {a.polizas ? (
        <p className="text-deep text-[14px]">
          Para el próximo resumen: <b>{a.polizas}</b> pólizas ({a.avisos} avisos) de <b>{a.asesores}</b> asesores.
          {a.sin_asesor ? <span className="text-amber-700"> {a.sin_asesor} sin asesor para avisar.</span> : null}
        </p>
      ) : (
        <p className="text-muted text-[14px]">
          No hay cargos rechazados acumulados.
          {r.ultimo?.en ? ` Último resumen: ${new Date(r.ultimo.en).toLocaleString('es-MX', { dateStyle: 'short', timeStyle: 'short' })}${r.ultimo.enviado ? ' (enviado)' : ' (vista previa, no se envió)'}.` : ''}
        </p>
      )}
      {texto && (
        <>
          <button id="ver-resumen-cobranza" onClick={() => setAbierto(v => !v)} className="mt-2 text-cobalt-700 text-[13px]">
            {abierto ? 'Ocultar' : 'Ver'} el correo para Ceci y Yans
          </button>
          {abierto && (
            <pre className="mt-2 max-h-80 overflow-auto whitespace-pre-wrap rounded-lg bg-bone-100 p-3 text-[12px] text-deep">{texto}</pre>
          )}
        </>
      )}
    </div>
  )
}

// Lleva la vista al ticket dejando lugar para la barra superior fija (si no, le tapa el título).
function irAlTicket(id) {
  const el = document.getElementById(`ticket-${id}`)
  if (!el) return
  let cont = el.parentElement
  while (cont && cont !== document.body) {
    const oy = getComputedStyle(cont).overflowY
    if ((oy === 'auto' || oy === 'scroll') && cont.scrollHeight > cont.clientHeight) break
    cont = cont.parentElement
  }
  const margen = 88
  if (cont && cont !== document.body) {
    cont.scrollTo({ top: cont.scrollTop + el.getBoundingClientRect().top - cont.getBoundingClientRect().top - margen, behavior: 'smooth' })
  } else {
    window.scrollTo({ top: window.scrollY + el.getBoundingClientRect().top - margen, behavior: 'smooth' })
  }
}

// Comentario de Ceci sobre lo que hizo Tommy en esta acción: qué mejorar o qué corregir. Se guarda junto con
// la calificación y lo leemos para ajustar al agente.
function ComentarioCeci({ a, busy, onGuardar }) {
  const [abierto, setAbierto] = useState(false)
  const [texto, setTexto] = useState(a.nota_revision || '')
  const id = `comentario-${a.id}`

  if (!abierto) {
    return a.nota_revision ? (
      <div className="mt-3 rounded-lg border border-cobalt-200 bg-cobalt-50/50 px-3 py-2 text-[12px] text-deep/90">
        <div className="flex items-center justify-between gap-2 mb-0.5">
          <span className="flex items-center gap-1.5 text-[11px] uppercase tracking-wider text-cobalt-700">
            <MessageSquare size={12} /> Tu comentario para mejorar
          </span>
          <button onClick={() => { setTexto(a.nota_revision || ''); setAbierto(true) }}
            className="text-[11px] text-cobalt-700 hover:underline">Editar</button>
        </div>
        <div className="whitespace-pre-wrap">{a.nota_revision}</div>
      </div>
    ) : (
      <button onClick={() => { setTexto(''); setAbierto(true) }}
        className="mt-3 inline-flex items-center gap-1.5 text-[12px] text-cobalt-700 hover:underline">
        <MessageSquare size={13} /> Agregar comentario de mejora
      </button>
    )
  }

  return (
    <div className="mt-3">
      <label htmlFor={id} className="text-[11px] uppercase tracking-wider text-muted flex items-center gap-1.5 mb-1.5">
        <MessageSquare size={12} /> ¿Qué debería mejorar o corregir Tommy?
      </label>
      <textarea id={id} value={texto} onChange={e => setTexto(e.target.value)} maxLength={2000}
        placeholder="Ej.: no debió avisarle al asesor; falta el número de póliza; el tono es muy formal…"
        className="w-full text-[13px] border border-border rounded-lg p-2 bg-white/80 min-h-[80px]" />
      <div className="flex gap-2 mt-2">
        <button disabled={busy || (!texto.trim() && !a.nota_revision)}
          onClick={async () => { if (await onGuardar(texto.trim())) setAbierto(false) }}
          className="btn-primary text-[12px] px-3 py-1.5 disabled:opacity-50">Guardar comentario</button>
        {a.nota_revision && (
          <button disabled={busy} onClick={async () => { if (await onGuardar('')) setAbierto(false) }}
            className="text-[12px] px-3 py-1.5 text-rose-600">Borrar</button>
        )}
        <button onClick={() => setAbierto(false)} className="text-[12px] px-3 py-1.5 text-muted">Cancelar</button>
      </div>
    </div>
  )
}

export default function TicketsAllianz() {
  const [data, setData] = useState(null)
  const [loading, setLoading] = useState(true)
  const [msg, setMsg] = useState(null)
  const [busy, setBusy] = useState(null)        // accion id en proceso
  const [edit, setEdit] = useState({})          // { [accionId]: textoBorrador }
  const [filtro, setFiltro] = useState('')      // '' = tickets · 'para_ceci' = lo que necesita a Ceci · 'cobranza' = cargos rechazados

  const load = (f = filtro) => {
    setLoading(true)
    tapi.get('/api/tickets-allianz', { params: f ? { filtro: f } : {} })
      .then(r => setData(r.data))
      .catch(() => setMsg({ ok: false, text: 'No se pudo cargar el gestor de tickets Allianz.' }))
      .finally(() => setLoading(false))
  }
  useEffect(() => { if (ticketsAllianzConfigurada) load(); else setLoading(false) }, [])
  const [envio, setEnvio] = useState(null)       // estado del interruptor por proceso (null = API sin endpoint)
  useEffect(() => {
    if (ticketsAllianzConfigurada) tapi.get('/api/tickets-allianz/envio').then(r => setEnvio(r.data)).catch(() => {})
  }, [])
  const enVivo = PROCESOS_ENVIO.filter(([p]) => envio?.procesos?.[p]?.real).map(([, l]) => l)
  const cambiarFiltro = (f) => { setFiltro(f); load(f) }

  // Filtros para revisar en orden: calificados / sin calificar, rango de fechas y orden. Se aplican en el
  // navegador sobre la lista que ya trajo el gestor, así que valen para Tickets, Para Ceci y Cobranzas.
  const [fil, setFil] = useState(FILTROS_INICIALES)
  const setF = (campo, valor) => setFil(s => ({ ...s, [campo]: valor }))
  const todos = data?.items || []
  const visibles = useMemo(() => aplicarFiltros(todos, fil), [data, fil])
  const cuentas = useMemo(() => cantidadesCalificacion(todos), [data])
  const conFechas = useMemo(() => hayFechas(todos), [data])

  // Link de un aviso (…/tickets-allianz?ticket=7): abre ese ticket y lo resalta. Si no está entre los
  // abiertos, lo busca en "Para Ceci" y después en "Cobranzas"; si tampoco, avisa (puede estar cerrado).
  const ticketDelLink = Number(new URLSearchParams(useLocation().search).get('ticket')) || null
  const [resaltado, setResaltado] = useState(null)
  const buscado = useRef(false)
  useEffect(() => {
    if (!ticketDelLink || !data || buscado.current) return
    if ((data.items || []).some(t => t.id === ticketDelLink)) {
      buscado.current = true
      setResaltado(ticketDelLink)
      setFil(FILTROS_INICIALES)        // que un filtro activo no esconda el ticket del link
      setTimeout(() => irAlTicket(ticketDelLink), 80)
    } else if (filtro === '') {
      cambiarFiltro('para_ceci')
    } else if (filtro === 'para_ceci') {
      cambiarFiltro('cobranza')        // los avisos de cobranza también traen el link al panel
    } else {
      buscado.current = true
      setMsg({ ok: false, text: 'El ticket del link ya no está en la lista: puede estar cerrado.' })
    }
  }, [data])

  const patchAccion = (accionId, cambios) =>
    setData(d => ({
      ...d,
      items: d.items.map(t => ({
        ...t,
        acciones: t.acciones.map(a => a.id === accionId ? { ...a, ...cambios } : a),
      })),
    }))

  const calificar = async (a, c) => {
    setBusy(a.id); setMsg(null)
    try {
      await tapi.post(`/api/tickets-allianz/accion/${a.id}/calificacion`, { calificacion: c, nota: a.nota_revision || null })
      patchAccion(a.id, { calificacion: c })
      setMsg({ ok: true, text: `Respuesta marcada como ${c} ✓` })
    } catch (err) {
      setMsg({ ok: false, text: err.response?.data?.detail || 'Error al guardar la calificación' })
    } finally { setBusy(null) }
  }

  // Comentario de Ceci sobre la acción (qué mejorar o corregir). Viaja con la calificación que ya tenga.
  const guardarNota = async (a, nota) => {
    setBusy(a.id); setMsg(null)
    try {
      await tapi.post(`/api/tickets-allianz/accion/${a.id}/calificacion`, { calificacion: a.calificacion, nota: nota || null })
      patchAccion(a.id, { nota_revision: nota || null })
      setMsg({ ok: true, text: nota ? 'Comentario guardado ✓' : 'Comentario borrado ✓' })
      return true
    } catch (err) {
      setMsg({ ok: false, text: err.response?.data?.detail || 'Error al guardar el comentario' })
      return false
    } finally { setBusy(null) }
  }

  const guardarBorrador = async (a) => {
    const texto = edit[a.id]
    setBusy(a.id); setMsg(null)
    try {
      await tapi.put(`/api/tickets-allianz/accion/${a.id}/borrador`, { borrador: texto })
      patchAccion(a.id, { borrador: texto, editado: true })
      setEdit(e => { const n = { ...e }; delete n[a.id]; return n })
      setMsg({ ok: true, text: 'Mensaje actualizado ✓' })
    } catch (err) {
      setMsg({ ok: false, text: err.response?.data?.detail || 'Error al guardar el mensaje' })
    } finally { setBusy(null) }
  }

  if (!ticketsAllianzConfigurada) {
    return (
      <div className="max-w-3xl mx-auto animate-fade-in">
        <div className="hero-eyebrow">Sandbox · pre-producción</div>
        <h1 className="hero-title text-4xl text-deep mb-2">Ticket Allianz Seguimiento</h1>
        <div className="card p-6 shadow-soft mt-4">
          <div className="flex items-center gap-2 text-amber-600 mb-2"><AlertTriangle size={18} /> Sección no configurada</div>
          <p className="text-muted text-sm">
            El gestor de tickets Allianz vive en un servicio aparte. Configurá la variable
            <code className="mx-1 px-1.5 py-0.5 rounded bg-bone-200 text-deep text-[12px]">VITE_TICKETS_ALLIANZ_API</code>
            con la URL de ese servicio y reconstruí el frontend.
          </p>
        </div>
      </div>
    )
  }

  const r = data?.resumen
  return (
    <div className="max-w-5xl mx-auto animate-fade-in">
      <div className="hero-eyebrow">{enVivo.length ? `En vivo · ${enVivo.join(' y ')}` : 'Sandbox · pre-producción'}</div>
      <h1 className="hero-title text-4xl text-deep mb-2">Ticket Allianz Seguimiento</h1>
      <p className="text-muted font-light mb-6">
        Por cada correo, el agente <b>propone</b> una acción y redacta el mensaje — pero <b>no envía nada</b> al
        cliente. Leé lo que decía el correo, revisá la respuesta, editala si hace falta y calificala
        <b> Buena</b>, <b>Regular</b> o <b>Mala</b> para que el agente mejore.
      </p>

      <div className="grid grid-cols-2 sm:grid-cols-3 gap-3 sm:gap-4 mb-6">
        <div className="card p-4 sm:p-5 shadow-soft min-w-0">
          <div className="text-[11px] uppercase tracking-wider text-muted">Tickets</div>
          <div className="text-3xl font-semibold text-deep">{r?.tickets ?? '—'}</div>
        </div>
        <div className="card p-4 sm:p-5 shadow-soft min-w-0">
          <div className="text-[11px] uppercase tracking-wider text-muted">Respuestas</div>
          <div className="text-3xl font-semibold text-deep">{r?.acciones ?? '—'}</div>
        </div>
        <div className="card p-4 sm:p-5 shadow-soft col-span-2 sm:col-span-1 min-w-0 flex flex-wrap items-center justify-between gap-2">
          <div>
            <div className="text-[11px] uppercase tracking-wider text-muted">Sin calificar</div>
            <div className="text-3xl font-semibold text-amber-600">{r?.pendientes ?? '—'}</div>
          </div>
          <button onClick={() => load()} className="text-cobalt-700 text-sm flex items-center gap-1.5">
            <RefreshCw size={14} /> Recargar
          </button>
        </div>
      </div>

      <EnvioReal estado={envio} onCambio={setEnvio} />

      <AbrirTramite onListo={(m) => { setMsg({ ok: true, text: `${m} ✓` }); load() }} />

      <div className="flex flex-wrap gap-2 mb-5">
        {[['', 'Tickets'], ['para_ceci', 'Para Ceci'], ['cobranza', 'Cobranzas']].map(([f, label]) => (
          <button key={f || 'todos'} id={`filtro-${f || 'tickets'}`} onClick={() => cambiarFiltro(f)}
            className={`text-[13px] px-3 py-1.5 rounded-lg border ${filtro === f ? 'bg-deep text-white border-deep' : 'border-border text-muted'}`}>
            {label}{f === 'para_ceci' && r?.para_ceci ? ` (${r.para_ceci})` : ''}{f === 'cobranza' && r?.cobranzas ? ` (${r.cobranzas})` : ''}
          </button>
        ))}
      </div>
      {filtro === 'cobranza' && (
        <>
          <p className="text-[12px] text-muted -mt-3 mb-5">
            Cargos automáticos que no pasaron (últimos 14 días). Se avisa al asesor y a ti; al cliente no, porque le
            escribe el equipo de cobranza.
          </p>
          <ResumenCobranza />
        </>
      )}

      {/* Filtros para revisar con orden: calificación, fecha y orden */}
      <div className="card p-4 shadow-soft mb-5">
        <div className="flex flex-wrap items-end gap-x-6 gap-y-3">
          <div>
            <div className="text-[11px] uppercase tracking-wider text-muted mb-1.5">Calificación</div>
            <div className="flex gap-1.5" role="group" aria-label="Filtrar por calificación">
              {OPCIONES_CALIF.map(([k, label]) => (
                <button key={k} id={`calif-${k}`} onClick={() => setF('calif', k)} aria-pressed={fil.calif === k}
                  className={`text-[13px] px-3 py-1.5 rounded-lg border ${fil.calif === k ? 'bg-deep text-white border-deep' : 'border-border text-muted'}`}>
                  {label} ({cuentas[k]})
                </button>
              ))}
            </div>
          </div>
          <div>
            <label htmlFor="fecha-desde" className="block text-[11px] uppercase tracking-wider text-muted mb-1.5">Desde</label>
            <input id="fecha-desde" type="date" value={fil.desde} max={fil.hasta || undefined} onChange={e => setF('desde', e.target.value)}
              className="text-[13px] border border-border rounded-lg px-2.5 py-1.5 bg-white/80" />
          </div>
          <div>
            <label htmlFor="fecha-hasta" className="block text-[11px] uppercase tracking-wider text-muted mb-1.5">Hasta</label>
            <input id="fecha-hasta" type="date" value={fil.hasta} min={fil.desde || undefined} onChange={e => setF('hasta', e.target.value)}
              className="text-[13px] border border-border rounded-lg px-2.5 py-1.5 bg-white/80" />
          </div>
          <div>
            <label htmlFor="orden-tickets" className="block text-[11px] uppercase tracking-wider text-muted mb-1.5">Ordenar por</label>
            <select id="orden-tickets" value={fil.orden} onChange={e => setF('orden', e.target.value)}
              className="text-[13px] border border-border rounded-lg px-2.5 py-1.5 bg-white/80">
              {OPCIONES_ORDEN.map(([k, label]) => <option key={k} value={k}>{label}</option>)}
            </select>
          </div>
          {hayFiltrosActivos(fil) && (
            <button id="limpiar-filtros" onClick={() => setFil(FILTROS_INICIALES)} className="text-[12px] text-cobalt-700 hover:underline pb-2">
              Limpiar filtros
            </button>
          )}
        </div>
        <div className="mt-2.5 text-[12px] text-muted">
          Mostrando {visibles.length} de {todos.length}.
          {(fil.desde || fil.hasta) && todos.length > 0 && !conFechas && (
            <span className="text-amber-700"> Este gestor todavía no manda la fecha de los tickets: el filtro por fecha queda sin efecto hasta actualizarlo.</span>
          )}
        </div>
      </div>

      {msg && (
        <div className={`mb-4 text-[13px] flex items-center gap-1.5 ${msg.ok ? 'text-emerald-600' : 'text-rose-600'}`}>
          {msg.ok ? <CheckCircle2 size={15} /> : <AlertTriangle size={15} />} {msg.text}
        </div>
      )}

      {loading ? (
        <div className="text-muted">Cargando…</div>
      ) : todos.length === 0 ? (
        <div className="card p-8 text-center text-muted shadow-soft">
          {filtro === 'cobranza' ? 'No hubo cargos rechazados en los últimos 14 días.' : 'No hay tickets para revisar 🎉'}
        </div>
      ) : visibles.length === 0 ? (
        <div className="card p-8 text-center text-muted shadow-soft">
          Ningún ticket coincide con los filtros.
          <button onClick={() => setFil(FILTROS_INICIALES)} className="ml-2 text-cobalt-700 hover:underline">Limpiar filtros</button>
        </div>
      ) : (
        <div className="space-y-5">
          {visibles.map(t => (
            <div key={t.id} id={`ticket-${t.id}`}
              className={`card shadow-soft overflow-hidden ${resaltado === t.id ? 'ring-2 ring-amber-400' : ''}`}>
              {/* Cabecera del ticket */}
              <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 px-5 py-3 bg-bone-100/60 border-b border-border/60">
                <div className="min-w-0">
                  <div className="font-semibold text-deep truncate">
                    Ticket {t.nro_ticket || (t.abierto_por === 'babilonia' ? 'pendiente (esperando que Allianz lo confirme)' : 's/n')}
                    {t.cliente_nombre ? <span className="text-muted font-normal"> · {t.cliente_nombre}</span> : null}
                    {t.delicado && <span className="ml-2 px-1.5 py-0.5 rounded bg-purple-100 text-purple-700 text-[10px] font-semibold">delicado</span>}
                  </div>
                  {t.asunto_hilo && <div className="text-[12px] text-muted truncate">{t.asunto_hilo}</div>}
                </div>
                <div className="flex items-center gap-2 shrink-0">
                  {t.creado && <span className="text-[11px] text-muted" title="Fecha de creación: la que usan los filtros y el orden">Creado {fechaLegible(t.creado)}</span>}
                  {t.vence &&<span className="text-[11px] text-muted flex items-center gap-1"><Clock size={12} />{String(t.vence).slice(0, 10)}</span>}
                  <span className={`px-2 py-0.5 rounded-full text-[10px] font-semibold ${estadoClass(t.estado)}`}>{t.estado}</span>
                </div>
              </div>

              {/* Etapa del proceso (Etapa 1): etapa, próximo recordatorio, por qué necesita a Ceci */}
              <ResumenEtapa t={t} />
              <SolicitudTommy t={t} onListo={(m) => { setMsg({ ok: true, text: `${m} ✓` }); load() }} />
              <AsignarIdentificacion t={t} onListo={() => { setMsg({ ok: true, text: 'Cliente y asesor asignados ✓' }); load() }} />
              <GuiaAportacion key={`guia-${t.id}-${t.guia_pendiente?.version}`} t={t}
                onListo={(m) => { setMsg({ ok: true, text: `${m || 'Listo'} ✓` }); load() }} />
              <MarcarEnviado t={t} onListo={() => { setMsg({ ok: true, text: 'Marcado como enviado ✓' }); load() }} />
              <ReexigirAllianz t={t} onListo={(m) => { setMsg({ ok: true, text: `${m} ✓` }); load() }} />
              {t.etapa && <LineaTiempo ticketId={t.id} />}

              {/* 1. Qué decía el correo */}
              {t.correo && (
                <div className="px-5 pt-4">
                  <div className="text-[11px] uppercase tracking-wider text-muted flex items-center gap-1.5 mb-1.5">
                    <Mail size={13} /> Lo que decía el correo
                  </div>
                  <div className="rounded-lg border border-border/60 bg-white/60 overflow-hidden">
                    <div className="px-3 py-2 border-b border-border/50 text-[12px] text-muted">
                      {t.correo.remitente && <span className="text-deep font-medium">{t.correo.remitente}</span>}
                      {t.correo.asunto && <span className="block truncate">Asunto: {t.correo.asunto}</span>}
                    </div>
                    <div className="px-3 py-2 text-[13px] text-deep/85 whitespace-pre-wrap max-h-48 overflow-y-auto">
                      {t.correo.cuerpo?.trim() || <span className="text-muted italic">— sin cuerpo —</span>}
                    </div>
                  </div>
                </div>
              )}

              {/* Acciones propuestas */}
              <div className="px-5 py-4 space-y-4">
                {t.acciones.length === 0 && (
                  <div className="text-[12px] text-muted">Sin acciones propuestas.</div>
                )}
                {t.acciones.map(a => (
                  <div key={a.id} className="rounded-lg border border-border/50 bg-bone-100/30 p-3.5">
                    {/* 2. Qué acción piensa hacer */}
                    <div className="flex items-center justify-between mb-2">
                      <div className="text-[11px] uppercase tracking-wider text-muted flex items-center gap-1.5">
                        <Target size={13} /> Acción del agente
                      </div>
                      <span className={`px-2 py-0.5 rounded-full text-[10px] font-semibold ${chipCalif(a.calificacion)}`}>
                        {a.calificacion === 'pendiente' ? 'sin calificar' : a.calificacion}
                      </span>
                    </div>
                    <div className="text-sm font-medium text-deep mb-3">
                      {ETIQUETA[a.tipo_accion] || a.tipo_accion}
                      <span className="text-[11px] text-muted font-normal"> · vía {a.canal}</span>
                      {a.editado && <span className="text-[10px] text-cobalt-700 ml-2">✎ editado a mano</span>}
                    </div>

                    {/* 3. Qué mensaje enviaría  /  5. Editar */}
                    <div className="text-[11px] uppercase tracking-wider text-muted flex items-center gap-1.5 mb-1.5">
                      <Send size={12} /> Mensaje que enviaría
                    </div>
                    {edit[a.id] !== undefined ? (
                      <div>
                        <textarea
                          className="w-full text-[13px] border border-border rounded-lg p-2 bg-white/80 min-h-[140px]"
                          value={edit[a.id]}
                          onChange={e => setEdit(s => ({ ...s, [a.id]: e.target.value }))}
                        />
                        <div className="flex gap-2 mt-2">
                          <button disabled={busy === a.id} onClick={() => guardarBorrador(a)}
                            className="btn-primary text-[12px] px-3 py-1.5">Guardar mensaje</button>
                          <button onClick={() => setEdit(s => { const n = { ...s }; delete n[a.id]; return n })}
                            className="text-[12px] px-3 py-1.5 text-muted">Cancelar</button>
                        </div>
                      </div>
                    ) : (
                      <>
                        <div className="text-[13px] text-deep/90 whitespace-pre-wrap bg-white/70 rounded-lg p-3 border border-border/50">
                          {a.borrador || <span className="text-muted italic">— sin mensaje —</span>}
                        </div>

                        {/* 4. Botones Buena / Regular / Mala + Editar */}
                        <div className="flex items-center gap-2 mt-3 flex-wrap">
                          <span className="text-[11px] text-muted mr-1">¿Cómo está la respuesta?</span>
                          {CALIFS.map(({ key, label, Icon, on, off }) => {
                            const sel = a.calificacion === key
                            return (
                              <button key={key} disabled={busy === a.id} onClick={() => calificar(a, key)}
                                className={`inline-flex items-center gap-1 text-[12px] px-3 py-1.5 rounded-lg border transition disabled:opacity-50 ${sel ? on : off}`}>
                                <Icon size={13} /> {label}
                              </button>
                            )
                          })}
                          {a.borrador != null && (
                            <button onClick={() => setEdit(s => ({ ...s, [a.id]: a.borrador || '' }))}
                              className="inline-flex items-center gap-1 text-[12px] px-3 py-1.5 rounded-lg border border-border text-muted ml-auto">
                              <Pencil size={13} /> Editar
                            </button>
                          )}
                        </div>
                        <ComentarioCeci a={a} busy={busy === a.id} onGuardar={(n) => guardarNota(a, n)} />
                        <AprobarCorreo a={a} onListo={(m) => { setMsg({ ok: true, text: `${m || 'Listo'} ✓` }); load() }} />
                        <EnvioFallido a={a} onListo={(m) => { setMsg({ ok: true, text: `${m || 'Listo'} ✓` }); load() }} />
                      </>
                    )}
                  </div>
                ))}
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}
