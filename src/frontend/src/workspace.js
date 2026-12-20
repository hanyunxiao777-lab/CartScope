const paths={
 grid:'M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z',
 chat:'M6 4h12a3 3 0 013 3v9a3 3 0 01-3 3h-9l-6 3V7a3 3 0 013-3z M8 10h8m-8 4h4',
 strategy:'M3 20h18M6 16V9M12 16V4M18 16v-5',
 db:'M4 6a8 3 0 1 0 16 0a8 3 0 1 0-16 0M4 6v12a8 3 0 0 0 16 0V6M4 12a8 3 0 0 0 16 0',
 plus:'M5 12h14M12 5v14', right:'M5 12h14m-6-6 6 6-6 6',
 arrow:'M5 19 19 5M6 5h13v13', time:'M12 7v5l3 2M3 12a9 9 0 1 0 18 0 9 9 0 1 0-18 0',
 cal:'M3 5h18v16H3zM7 3v4M17 3v4M3 10h18',
 ai:'M10 3q0 9 9 9-9 0-9 9 0-9-9-9 9 0 9-9z M19 2v6m-3-3h6',
 net_sales:'M3 18 10 11l4 4 7-10m-7 0h7v7',
 gross_sales:'M3 7v12q0 2 2 2h14q2 0 2-2V8H5q-4-1-1-4l13-2v6M21 12h-6v5h6',
 cancel_amount:'M3 10h12a5 5 0 110 10H8M9 4l-6 6 6 6',
 units:'M3 7l9-5 9 5v10l-9 5-9-5zM3 7l9 5 9-5M12 12v10M7 4.8l9 5',
 menu:'M4 6h16M4 12h16M4 18h16', search:'M10 3a7 7 0 1 0 0 14 7 7 0 1 0 0-14M16 16l5 5',
 file:'M5 2h9l5 5v15H5zM14 2v6h5M8 12h8M8 16h6'
}
const Glyph={props:['name'],setup:()=>({paths}),template:'<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path :d="paths[name]"/></svg>'}
const palette={net_sales:'#485df2',gross_sales:'#089d88',cancel_amount:'#e98539',units:'#9260dc'}
function formatted(n, digits=0){
 return n==null?'—':Number(n).toLocaleString('en-GB',{minimumFractionDigits:digits,maximumFractionDigits:digits})
}
function metricValue(n,k){return k==='units'?formatted(n):formatted(n,2)}
const Overview={
 props:['version','metrics','request','busy'],
 emits:['ask'],
 data:()=>({data:null,pending:true,months:0,keyName:'net_sales',hover:-1,error:'',serial:0,palette,
  labels:{net_sales:'销售总额减取消金额',gross_sales:'未扣除取消金额的销售额',cancel_amount:'取消交易的绝对金额',units:'正向销售的商品数量'}}),
 watch:{version:{immediate:true,handler(){this.load(0)}}},
 computed:{
  axis(){
   const values=this.data.series.map(m=>Number(m[this.keyName]))
   const max=Math.max(0,...values), min=Math.min(...values,0)
   const unit=10**Math.floor(Math.log10((max-min||1)/4))
   const step=[1,1.5,2,2.5,3,4,5,6,8,10].map(n=>n*unit).find(s=>Math.ceil(max/s)-Math.floor(min/s)<=5)||unit*10
   const low=Math.floor(min/step)*step
   const high=Math.max(low+step,Math.ceil(max/step)*step)
   const y=n=>100*(high-n)/(high-low)
   const ticks=Array.from({length:Math.round((high-low)/step)+1},(_,i)=>{
    const v=low+i*step
    return {y:y(v),label:Math.abs(v)>=10000?+(v/10000).toFixed(2)+'万':formatted(v,step<1?2:0)}
   })
   const points=values.map((n,i)=>({x:values.length===1?50:i*100/(values.length-1),y:y(n),...this.data.series[i]}))
   const coords=points.map(p=>p.x+','+p.y)
   const line=coords.join(' ')
   const solid=coords.filter((_,i)=>!points[i].partial).join(' ')
   const edges=points.slice(1).flatMap((p,i)=>p.partial||points[i].partial?[coords[i]+' '+coords[i+1]]:[])
   return {ticks,points,line,solid,edges,zero:y(0),maxMarket:Math.max(1,...this.data.markets.map(m=>Math.abs(m.net_sales)))}
  },
  focusPoint(){return this.axis.points[this.hover]},
  selected(){return this.data.series.at(-1)}
 },
 methods:{
  formatted,metricValue,
  async load(n){
   this.pending=true;this.error='';this.hover=-1
   const id=++this.serial
   try{
    const d=await this.request('/imports/'+this.version+'/overview?months='+n)
    if(id===this.serial){this.data=d;this.months=n}
   }catch(e){if(id===this.serial)this.error=e.message}
   finally{if(id===this.serial)this.pending=false}
  },
  mini(k){
   const a=this.data.series.map(r=>Number(r[k])),low=Math.min(...a),span=Math.max(...a)-low
   return a.map((n,i)=>[i*90/(a.length-1||1),27-23*(n-low)/(span||1)].join(',')).join(' ')
  },
  showLabel(i){
   const len=this.data.series.length, every=Math.ceil(len/7)
   return i===len-1 || (i%every===0&&len-i>every*.68+1)
  },
  drill(p){this.$emit('ask',p.start+' 至 '+p.end+'，按商品看'+this.metrics[this.keyName]+'前十')},
  market(m){this.$emit('ask',this.data.start+' 至 '+this.data.end+'，'+m.label+'按月看净销售额')},
 },
 template:`<section class="overview">
 <div class="hero"><div><h1>经营概览</h1><p v-if="data" class="range"><glyph name="cal"/>{{data.start}} 至 {{data.end}}　·　{{$root.currency}}</p></div>
 <div class="segments"><button v-for="(s,i) in ['近 6 个月','近 12 个月','全部时间']" :disabled="pending" :class="{on:months===[6,12,0][i]}" @click="load([6,12,0][i])">{{s}}</button></div></div>
 <div v-if="error" role="alert" class="error">{{error}} <button @click="load(months)">重试</button></div>
 <article v-if="pending&&!data" class="waiting"><span class="loader"></span>正在汇总交易明细…</article>
 <div v-if="data" :aria-busy="pending">
 <div class="stats">
 <button class="stat" v-for="(color,k) in palette" :style="{'--ink':color}" :aria-pressed="k===keyName" :title="labels[k]+'，点击查看趋势'" @click="keyName=k">
 <span><i><glyph :name="k"/></i>{{metrics[k]}}</span>
 <strong>{{metricValue(data.totals[k],k)}}</strong>
 <svg class="spark" viewBox="0 0 90 30" preserveAspectRatio="none" aria-hidden="true"><defs><linearGradient :id="'grad'+k" x1="0" x2="0" y1="0" y2="1"><stop :stop-color="color" stop-opacity=".18"/><stop offset="1" :stop-color="color" stop-opacity="0"/></linearGradient></defs><polygon :points="'0,30 '+mini(k)+' 90,30'" :fill="'url(#grad'+k+')'"/><polyline :points="mini(k)" fill="none" :stroke="color" stroke-width="1.6" vector-effect="non-scaling-stroke"/></svg></button>
 </div>
 <div class="analytics">
 <article class="series" :style="{'--ink':palette[keyName]}">
 <div class="hero"><h2>{{metrics[keyName]}}趋势</h2><small><i class="legend"></i>按月 · {{keyName==='units'?'件':$root.currency}}</small></div>
 <div class="plot" @mouseleave="hover=-1">
 <div class="gridline" v-for="tick in axis.ticks" :style="{top:tick.y+'%'}"><span>{{tick.label}}</span></div>
 <svg viewBox="0 0 100 100" preserveAspectRatio="none" class="area" aria-hidden="true">
 <defs><linearGradient id="area" x1="0" x2="0" y1="0" y2="1"><stop :stop-color="palette[keyName]" stop-opacity=".24"/><stop offset="1" :stop-color="palette[keyName]" stop-opacity=".015"/></linearGradient></defs>
 <polygon v-if="axis.points.length>1" :points="'0,'+axis.zero+' '+axis.line+' 100,'+axis.zero" fill="url(#area)"/>
 <polyline v-for="edge in axis.edges" :points="edge" fill="none" stroke="#e98539" stroke-width="2" stroke-dasharray="5 4" vector-effect="non-scaling-stroke"/>
 <polyline :points="axis.solid" fill="none" :stroke="palette[keyName]" stroke-linejoin="round" stroke-width="2.5" vector-effect="non-scaling-stroke"/></svg>
 <template v-for="(p,i) in axis.points">
 <small v-if="showLabel(i)" class="xlabel" :style="{left:p.x+'%'}">{{p.month.slice(2).replace('-','/')}}</small>
 <button class="hit" :disabled="busy" :aria-label="p.month+metrics[keyName]+metricValue(p[keyName],keyName)+'，查看商品排名'" :style="{left:p.x+'%',width:100/Math.max(axis.points.length-1,1)+'%','--pos':p.y+'%'}" :class="{hovered:hover===i,partial:p.partial,single:axis.points.length===1}" @focus="hover=i" @blur="hover=-1" @mouseenter="hover=i" @click="drill(p)"></button>
 </template>
 <div class="tooltip" v-if="focusPoint" :style="{left:focusPoint.x+'%',top:Math.max(focusPoint.y,30)+'%',transform:'translate('+(-focusPoint.x)+'%,-110%)'}">{{focusPoint.month}} {{focusPoint.partial?'· 非整月':''}}<b>{{focusPoint.observed?metricValue(focusPoint[keyName],keyName):'无交易记录'}}</b>点击查看商品排名</div>
 </div>
 <small class="hint partial-note" v-if="selected.partial||data.series[0].partial">橙色标记为非整月{{selected.partial?'，末月仅统计至 '+selected.end:''}}。</small><small class="hint" v-else>点击月份，按商品进一步分析。</small>
 </article>
 <article class="markets"><div class="hero"><h2>市场排名</h2><small>净销售额 · {{$root.currency}}</small></div>
 <button v-for="(m,i) in data.markets" :disabled="busy||!m.can_filter" :title="m.can_filter?'查看'+m.label+'月度趋势':m.country" @click="market(m)">
 <span>{{i+1}}</span><b>{{m.label}}</b><span>{{metricValue(m.net_sales)}}</span>
 <i><em :style="{width:Math.abs(m.net_sales)*100/axis.maxMarket+'%',background:m.net_sales<0?'#d56858':''}"></em></i></button>
 </article>
 </div></div>
 </section>`
}

const stages={restored:'已恢复断点',tool:'调用',observe:'读取结果',repair:'修正 SQL',resolve:'读取条件',plan:'生成计划',validate:'核对口径',run_query:'执行查询',replan:'调整调查方向',verify:'复核结果',validation:'验证选参',backtest:'回测',importing:'已读明细'}
function followRun(id,onStage,read){
 // Only the server's settled event ends a stream. Replayed clarification
 // events from a previous revision must not terminate a resumed job.
 return new Promise((resolve,reject)=>{
  let stream,timer,checking=false,done=false
  const cleanup=()=>{done=true;stream?.close();clearTimeout(timer)}
  const check=async()=>{
   if(checking||done)return
   checking=true;clearTimeout(timer)
   try{
    const state=await read('/runs/'+id)
    if(!['queued','running'].includes(state.status)){cleanup();resolve(state);return}
    timer=setTimeout(check,stream?10000:1200)
   }catch(e){cleanup();reject(e)}
   finally{checking=false}
  }
  if(window.EventSource){
   stream=new EventSource('/api/v1/runs/'+id+'/events')
   for(const [name,label] of Object.entries(stages)){
    stream.addEventListener(name,e=>onStage(label,JSON.parse(e.data)))
   }
   const fallback=()=>{stream?.close();stream=null;check()}
   stream.onerror=fallback
   stream.addEventListener('settled',fallback)
   timer=setTimeout(check,10000)
  }else check()
 })
}
