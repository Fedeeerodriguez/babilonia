// Filtros y orden de la lista de Ticket Allianz Seguimiento (para que Ceci revise en orden).
// Todo se calcula en el navegador sobre lo que ya devolvió la API del gestor: no cambia nada del servidor.

export const FILTROS_INICIALES = { calif: 'todos', desde: '', hasta: '', orden: 'prioridad' }

export const OPCIONES_CALIF = [
  ['todos', 'Todos'],
  ['sin_calificar', 'Sin calificar'],
  ['calificados', 'Calificados'],
]

export const OPCIONES_ORDEN = [
  ['prioridad', 'Prioridad del gestor'],
  ['nuevos', 'Más nuevos primero'],
  ['antiguos', 'Más antiguos primero'],
  ['actividad', 'Última actividad'],
  ['vence', 'Vence antes'],
]

// Un ticket está "sin calificar" si le queda alguna respuesta del agente sin calificar; "calificado" si tiene
// respuestas y ya están todas calificadas. Un ticket sin respuestas no es ninguno de los dos.
export function estadoCalificacion(t) {
  const acciones = t.acciones || []
  if (acciones.some(a => (a.calificacion || 'pendiente') === 'pendiente')) return 'sin_calificar'
  return acciones.length ? 'calificados' : 'sin_respuestas'
}

// El gestor guarda las fechas en UTC y a veces las manda sin zona ("YYYY-MM-DD HH:MM:SS" o sin "Z").
// Se interpretan como UTC y se pasan a la hora de quien mira: si no, un ticket de las 23:59 en México
// caería en el día siguiente.
const aDate = (v) => {
  if (!v) return null
  const s = String(v).trim()
  if (/^\d{4}-\d{2}-\d{2}$/.test(s)) return null           // solo día: no hay hora que convertir
  const conZona = /(Z|[+-]\d{2}:?\d{2})$/i.test(s)
  const d = new Date(conZona ? s : `${s.replace(' ', 'T')}Z`)
  return Number.isNaN(d.getTime()) ? null : d
}

const dosDig = (n) => String(n).padStart(2, '0')

// "YYYY-MM-DD" en hora local; '' si no hay fecha.
export const dia = (v) => {
  if (!v) return ''
  const d = aDate(v)
  if (!d) return String(v).slice(0, 10)
  return `${d.getFullYear()}-${dosDig(d.getMonth() + 1)}-${dosDig(d.getDate())}`
}

// Para mostrar en la tarjeta del ticket: "29/12/26 15:04" (hora local). '' si no hay fecha.
export const fechaLegible = (v) => {
  const d = aDate(v)
  if (!d) return v ? String(v).slice(0, 10) : ''
  return d.toLocaleString('es-MX', { dateStyle: 'short', timeStyle: 'short', hour12: false })
}

// Fecha del ticket para filtrar: cuándo se creó; si la API todavía no la manda, la última actividad.
export const fechaDelTicket = (t) => dia(t.creado || t.ultima_actividad)

export function cantidadesCalificacion(items) {
  const n = { todos: items.length, sin_calificar: 0, calificados: 0 }
  for (const t of items) {
    const e = estadoCalificacion(t)
    if (e === 'sin_calificar') n.sin_calificar += 1
    else if (e === 'calificados') n.calificados += 1
  }
  return n
}

// Si la API no manda la fecha, no hay con qué filtrar por fecha: el panel avisa en vez de vaciar la lista.
export const hayFechas = (items) => items.some(t => fechaDelTicket(t))

const claveFecha = (t, campo) => String(t[campo] || '')

export function aplicarFiltros(items, f) {
  let r = items
  if (f.calif === 'sin_calificar') r = r.filter(t => estadoCalificacion(t) === 'sin_calificar')
  else if (f.calif === 'calificados') r = r.filter(t => estadoCalificacion(t) === 'calificados')

  if ((f.desde || f.hasta) && hayFechas(items)) {
    r = r.filter(t => {
      const d = fechaDelTicket(t)
      if (!d) return false
      if (f.desde && d < f.desde) return false
      if (f.hasta && d > f.hasta) return false
      return true
    })
  }

  // sort es estable: los empates conservan el orden del gestor. Sin dato, el ticket va al final.
  const porFecha = (campo, sentido) => (a, b) => {
    const x = claveFecha(a, campo), y = claveFecha(b, campo)
    if (!x && !y) return 0
    if (!x) return 1
    if (!y) return -1
    return x === y ? 0 : (x < y ? -sentido : sentido)
  }
  if (f.orden === 'nuevos') r = [...r].sort(porFecha('creado', -1))
  else if (f.orden === 'antiguos') r = [...r].sort(porFecha('creado', 1))
  else if (f.orden === 'actividad') r = [...r].sort(porFecha('ultima_actividad', -1))
  else if (f.orden === 'vence') r = [...r].sort(porFecha('vence', 1))
  return r
}

export const hayFiltrosActivos = (f) =>
  f.calif !== 'todos' || !!f.desde || !!f.hasta || f.orden !== 'prioridad'
