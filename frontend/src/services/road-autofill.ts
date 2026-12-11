import type { Coordinate } from '../map/projection'
import type { RoadNameResult } from '../map/road-name'
export interface RoadAutofillState {name:string;status:'idle'|'loading'|'road'|'address'|'manual'|'missing'|'error'}
export class RoadAutofill {
  private generation=0
  private state:RoadAutofillState
  private lookup:(point:Coordinate)=>Promise<RoadNameResult|undefined>
  constructor(state:RoadAutofillState,lookup:(point:Coordinate)=>Promise<RoadNameResult|undefined>){this.state=state;this.lookup=lookup}
  async select(point?:Coordinate) {
    const generation=++this.generation
    this.state.name='';this.state.status=point?'loading':'idle'
    if(!point)return
    try {
      const result=await this.lookup(point)
      if(generation!==this.generation)return
      this.state.name=result?.name??'';this.state.status=result?.kind??'missing'
    }catch {if(generation===this.generation)this.state.status='error'}
  }
  edit(name:string){this.generation++;this.state.name=name;this.state.status='manual'}
  cancel(){this.generation++}
}
