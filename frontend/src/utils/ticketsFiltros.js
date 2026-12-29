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

// "YYYY-MM-DD" de una fecha ISO o "YYYY-MM-DD HH:MM:SS"; '' si no hay.
const dia = (v) => (v ? String(v).slice(0, 10) : '')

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
