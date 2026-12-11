import { eventSymbol, eventSymbols } from './event-symbols'
export function mapGlyph(kind: string): SVGSVGElement {
  const ns = 'http://www.w3.org/2000/svg'
  const svg = document.createElementNS(ns, 'svg')
  svg.setAttribute('viewBox','0 0 24 24'); svg.setAttribute('fill','none'); svg.setAttribute('stroke','currentColor'); svg.setAttribute('stroke-width','1.8'); svg.setAttribute('aria-hidden','true'); svg.setAttribute('stroke-linecap','round'); svg.setAttribute('stroke-linejoin','round')
  const shapes: Record<string,string[]> = {
    triangle:['m12 3 10 18H2z','M12 9v5','M12 17h.01'],
    task_target:['M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0','M16 12a4 4 0 1 1-8 0 4 4 0 0 1 8 0'],
    task_actual:['M5 5l14 14M19 5 5 19'],
    control:['M12 2v5M12 17v5M2 12h5M17 12h5','M19 12a7 7 0 1 1-14 0 7 7 0 0 1 14 0'],
    cone_parked:['M6 21V3h12l-2 4 2 4H6','M3 21h6'],
  }
  for (const d of shapes[kind] ?? (eventSymbols.some(symbol => symbol.type === kind) ? eventSymbol(kind).paths : shapes.triangle!)) { const path = document.createElementNS(ns,'path'); path.setAttribute('d',d); svg.append(path) }
  return svg
}
