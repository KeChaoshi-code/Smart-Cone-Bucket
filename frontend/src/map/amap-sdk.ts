import { gcjToWgs, wgsToGcj } from './coordinates'
import { roadFromGeocode } from './road-name'
import type { GeocodeResult, RoadNameResult } from './road-name'
import type { Coordinate } from './projection'
import { validCoordinate } from './projection'
import type { SearchArea } from './search-area'
export interface AMapLngLat { getLng(): number; getLat(): number }
export interface AMapOverlay { setMap(map: AMapInstance | null): void }
export interface AMapMarker extends AMapOverlay { setPosition(point: Coordinate): void }
export interface AMapInstance {
  on(type: string, listener: (event: { lnglat: AMapLngLat }) => void): void
  getZoom(): number
  getCenter(): AMapLngLat
  setZoom(zoom: number): void
  setZoomAndCenter(zoom: number, center: Coordinate): void
  setFitView(overlays: AMapOverlay[], immediately?: boolean, padding?: number[], maxZoom?: number): void
  panBy(x: number, y: number): void
  addControl(control: unknown): void
  remove(overlays: AMapOverlay | AMapOverlay[]): void
  destroy(): void
}
export interface PlaceResult { id: string; name: string; address: string; position: Coordinate }
interface SearchResult { poiList?: { pois?: { id: string; name: string; address?: string; location?: AMapLngLat }[] } }
interface DistrictResult { districtList?: { adcode: string; name: string; level: string; center: AMapLngLat; boundaries?: AMapLngLat[][] }[] }
export interface AMapSDK {
  plugin?: (names: string[], ready: () => void) => void
  Geocoder?: new (options: Record<string, unknown>) => {getAddress(point: Coordinate, callback: (status: string, result: GeocodeResult | string) => void): void}
  Map: new (host: HTMLElement, options: Record<string, unknown>) => AMapInstance
  Marker: new (options: Record<string, unknown>) => AMapMarker
  Polyline: new (options: Record<string, unknown>) => AMapOverlay
  Polygon: new (options: Record<string, unknown>) => AMapOverlay
  Pixel: new (x: number, y: number) => unknown
  Scale: new (options?: Record<string, unknown>) => unknown
  PlaceSearch: new (options: Record<string, unknown>) => { search(keyword: string, callback: (status: string, result: SearchResult | string) => void): void }
  DistrictSearch: new (options: Record<string, unknown>) => { search(keyword: string, callback: (status: string, result: DistrictResult | string) => void): void }
}
declare global {
  interface Window { AMap?: AMapSDK; _AMapSecurityConfig?: { serviceHost: string }; __riskAmapReady?: () => void }
}
export function amapKey(): string { return (import.meta.env?.VITE_AMAP_KEY || '').trim() }
let loading: Promise<AMapSDK> | undefined
let attempt = 0
async function withPlugins(sdk: AMapSDK): Promise<AMapSDK> {
  if (sdk.Scale && sdk.PlaceSearch && sdk.DistrictSearch) return sdk
  if (!sdk.plugin) throw new Error('地图搜索插件不可用，请刷新页面')
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('地图插件加载超时')), 10000)
    sdk.plugin!(['AMap.Scale','AMap.PlaceSearch','AMap.DistrictSearch'], () => {
      clearTimeout(timer)
      if (sdk.Scale && sdk.PlaceSearch && sdk.DistrictSearch) resolve(sdk)
      else reject(new Error('地图搜索插件不可用'))
    })
  })
}
export function loadAmap(): Promise<AMapSDK> {
  if (!amapKey()) return Promise.reject(new Error('地图服务未配置'))
  if (window.AMap) return withPlugins(window.AMap)
  if (loading) return loading
  loading = new Promise<AMapSDK>((resolve, reject) => {
    window._AMapSecurityConfig = { serviceHost: `${location.origin}/_AMapService` }
    const script = document.createElement('script')
    const callback = `__riskAmapReady_${++attempt}`
    const callbacks = window as unknown as Record<string, unknown>
    let settled = false
    const timeout = setTimeout(() => fail(), 15000)
    function fail() {
      if (settled) return
      settled = true; clearTimeout(timeout); script.remove(); delete callbacks[callback]
      reject(new Error('地图服务暂不可用'))
    }
    callbacks[callback] = () => {
      if (settled) return
      if (!window.AMap) { fail(); return }
      settled = true; clearTimeout(timeout); delete callbacks[callback]; resolve(window.AMap)
    }
    script.async = true; script.referrerPolicy = 'strict-origin-when-cross-origin'
    const url = new URL('https://webapi.amap.com/maps')
    url.search = new URLSearchParams({ v: '2.0', key: amapKey(), callback, plugin: 'AMap.Scale,AMap.PlaceSearch,AMap.DistrictSearch,AMap.Geocoder' }).toString()
    script.src = url.toString(); script.onerror = fail; document.head.append(script)
  }).then(withPlugins).catch(error => { loading = undefined; throw error })
  return loading
}
export async function searchPlaces(keyword: string, city?: string, suppliedSDK?: AMapSDK): Promise<PlaceResult[]> {
  const sdk = suppliedSDK ?? await loadAmap()
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('地点查询超时，请稍后重试')), 10000)
    try { new sdk.PlaceSearch({ pageSize: 6, extensions: 'base', citylimit: !!city, ...(city ? { city } : {}) }).search(keyword, (status, result) => {
      clearTimeout(timer)
      try {
      if (status === 'no_data') { resolve([]); return }
      if (status !== 'complete' || typeof result === 'string') { reject(new Error('地点查询暂不可用，请在地图上直接标注')); return }
      const places: PlaceResult[] = []
      for (const poi of result.poiList?.pois ?? []) {
        if (!poi.location || typeof poi.location.getLng !== 'function' || typeof poi.location.getLat !== 'function') continue
        const point: Coordinate = [poi.location.getLng(), poi.location.getLat()]
        if (validCoordinate(point)) places.push({ id: poi.id, name: poi.name, address: poi.address || '', position: gcjToWgs(point) })
      }
      resolve(places)
      } catch { reject(new Error('地点查询结果无效，请稍后重试')) }
    }) } catch { clearTimeout(timer); reject(new Error('地点查询暂不可用')) }
  })
}

export async function searchDistricts(keyword: string, sdk: AMapSDK): Promise<SearchArea[]> {
  const normalized = keyword.trim().replace(/市$/, '')
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('城市查询超时')), 10000)
    try { new sdk.DistrictSearch({ subdistrict: 0, extensions: 'all', level: /[区县]$/.test(keyword) ? 'district' : 'city' }).search(keyword, (status, result) => {
      clearTimeout(timer)
      try {
        if (status === 'no_data') { resolve([]); return }
        if (status !== 'complete' || typeof result === 'string') { reject(new Error('城市查询暂不可用')); return }
        const areas: SearchArea[] = []
        for (const district of result.districtList ?? []) {
          // Never silently treat an unrelated broad province as the searched city.
          if (district.name.replace(/市$/, '') !== normalized || !['city','district','province'].includes(district.level)) continue
          if (district.level === 'province' && !['重庆','上海','北京','天津'].includes(normalized)) continue
          const point: Coordinate = [district.center.getLng(), district.center.getLat()]
          const rings = (district.boundaries ?? []).map(ring => ring.map(p => [p.getLng(), p.getLat()] as Coordinate)).filter(ring => ring.length >= 3 && ring.every(validCoordinate))
          if (!validCoordinate(point) || !rings.length) continue
          areas.push({ id: `city-${district.adcode}`, kind: 'city', name: district.name, address: '行政区范围内的道路事件', position: gcjToWgs(point), boundaries: rings.map(ring => ring.map(gcjToWgs)) })
        }
        resolve(areas)
      } catch { reject(new Error('城市边界数据无效')) }
    }) } catch { clearTimeout(timer); reject(new Error('城市查询暂不可用')) }
  })
}
export async function searchLocations(keyword: string, city?: string, suppliedSDK?: AMapSDK): Promise<SearchArea[]> {
  const sdk = suppliedSDK ?? await loadAmap()
  const [districts, places] = await Promise.allSettled([searchDistricts(keyword, sdk), searchPlaces(keyword, city, sdk)])
  if (districts.status === 'rejected' && places.status === 'rejected') throw new Error('地图搜索暂不可用，请检查高德配置或稍后重试')
  return [ ...(districts.status === 'fulfilled' ? districts.value : []), ...(places.status === 'fulfilled' ? places.value.map(place => ({ ...place, kind: 'place' as const, radiusM: 2000 })) : []) ]
}

export async function reverseGeocode(point: Coordinate, suppliedSDK?: AMapSDK): Promise<RoadNameResult | undefined> {
  if (!validCoordinate(point)) throw new Error('现场坐标无效')
  const sdk = suppliedSDK ?? await loadAmap()
  if (!sdk.Geocoder) {
    await new Promise<void>((resolve,reject)=>{
      const timer=setTimeout(()=>reject(new Error('道路查询超时')),10000)
      if (!sdk.plugin) {clearTimeout(timer);reject(new Error('道路查询插件不可用'));return}
      try {sdk.plugin(['AMap.Geocoder'],()=>{clearTimeout(timer);if(sdk.Geocoder)resolve();else reject(new Error('道路查询插件不可用'))})}
      catch {clearTimeout(timer);reject(new Error('道路查询插件不可用'))}
    })
  }
  return new Promise((resolve,reject)=>{
    const timer=setTimeout(()=>reject(new Error('道路查询超时，请手动填写')),10000)
    try {new sdk.Geocoder!({extensions:'all',radius:200,batch:false}).getAddress(wgsToGcj(point),(status,result)=>{
      clearTimeout(timer)
      try {
        if(status==='no_data'){resolve(undefined);return}
        if(status!=='complete'||typeof result==='string'){reject(new Error('道路查询暂不可用'));return}
        resolve(roadFromGeocode(result))
      } catch {reject(new Error('道路查询结果无效'))}
    })}catch {clearTimeout(timer);reject(new Error('道路查询暂不可用'))}
  })
}
