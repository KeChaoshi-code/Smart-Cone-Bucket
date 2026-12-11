export interface GeocodeResult {
  regeocode?: {
    formattedAddress?: unknown
    addressComponent?: {streetNumber?: {street?: unknown}}
    roads?: {name?: unknown; distance?: unknown}[]
  }
}
export interface RoadNameResult {name: string; kind: 'road' | 'address'}
function clean(value: unknown) {return typeof value==='string'?value.trim().slice(0,200):''}
export function roadFromGeocode(result: GeocodeResult): RoadNameResult | undefined {
  const address=result.regeocode
  if(!address)return undefined
  const street=clean(address.addressComponent?.streetNumber?.street)
  if(street)return {name:street,kind:'road'}
  const nearby=(address.roads??[]).flatMap(road=>{
    const name=clean(road.name),distance=typeof road.distance==='number'||typeof road.distance==='string'&&road.distance.trim()!==''?Number(road.distance):NaN
    return name&&Number.isFinite(distance)&&distance>=0&&distance<=200?[{name,distance}]:[]
  }).sort((a,b)=>a.distance-b.distance)[0]
  if(nearby)return {name:nearby.name,kind:'road'}
  const formatted=clean(address.formattedAddress)
  return formatted?{name:formatted,kind:'address'}:undefined
}
