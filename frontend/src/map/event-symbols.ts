/** One visual vocabulary for map providers, legends and event location previews. */
export const eventSymbols = [
  {type:'vehicle_breakdown',label:'车辆故障',color:'#a65c10',paths:['M3 13l2-6h11l3 6v6H3z','M4 13h14M6 17h.01M16 17h.01','M6 19v2M16 19v2','M17 4l3-2M20 7h3']},
  {type:'traffic_accident',label:'交通事故',color:'#c5394e',paths:['M1 15v-4h2l2-4h4l2 5v3H1z','M23 15v-4h-2l-2-4h-4l-2 5v3h10z','M3 11h7M14 11h7','M3 15v3M9 15v3M15 15v3M21 15v3','M12 2v3M8 3l1 2M16 3l-1 2']},
  {type:'road_maintenance',label:'道路养护',color:'#18776b',paths:['m4 4 3-3 4 4-3 3z','m9 9 8 8','m14 16 3-3 5 5c-1 4-4 5-7 4z']},
  {type:'facility_repair',label:'设施抢修',color:'#4765ba',paths:['M14 3a6 6 0 0 0-7 8l-5 5a3 3 0 0 0 6 4l5-5a6 6 0 0 0 8-7l-4 3-4-4z']},
  {type:'temporary_construction',label:'临时施工',color:'#a95c30',paths:['M3 8h18v8H3z','M6 16v5M18 16v5','m3 14 6-6m0 8 8-8m0 8 4-4']},
  {type:'other',label:'其他事件',color:'#70627f',paths:['M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0','M9.5 8a2.5 2.5 0 1 1 4 2c-1.5 1-1.5 1.5-1.5 3','M12 17h.01']},
] as const
export function eventSymbol(type?: string) {
  return eventSymbols.find(symbol => symbol.type === type) ?? eventSymbols[5]
}
