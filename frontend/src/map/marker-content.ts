import type { Marker } from './adapter'
import { mapGlyph } from './glyph'
import { eventSymbol } from './event-symbols'
export function markerContent(node: HTMLButtonElement, marker: Marker) {
  const shape = document.createElement('span'); shape.className = 'marker-shape'
  const symbol = marker.kind === 'event' ? eventSymbol(marker.eventType) : undefined
  if (symbol) {
    shape.append(mapGlyph(symbol.type))
    node.style.setProperty('--event-color',symbol.color)
    node.dataset.eventType=symbol.type
  } else {
    node.style.removeProperty('--event-color'); delete node.dataset.eventType
    if (['triangle', 'task_target', 'task_actual', 'cone_parked'].includes(marker.kind)) shape.append(mapGlyph(marker.kind))
    else { const letter = document.createElement('span'); letter.textContent = marker.kind === 'master_cone' ? 'M' : marker.kind === 'slave_cone' ? 'S' : '!'; shape.append(letter) }
  }
  const caption = document.createElement('span'); caption.className = 'marker-caption'; caption.textContent = symbol ? `${symbol.label} · ${marker.label}` : marker.label
  node.replaceChildren(shape, caption); node.title = `${symbol ? symbol.label+' · ' : ''}${marker.label} · ${marker.status}`
  node.setAttribute('aria-pressed',String(marker.selected === true))
  node.type = 'button'; node.setAttribute('aria-label', node.title)
}
