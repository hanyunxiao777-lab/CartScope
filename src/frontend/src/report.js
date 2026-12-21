// Report state is separate from the immutable analysis results on the server.
const splitWorkbench={
 data:()=>({
  mobilePane:'chat',library:false,saved:[],saveBox:false,title:'',saving:false,
  chart:'',metric:'',baseline:'',comparison:null,comparisonOffset:0,
  compareRequest:0,loadIndex:0,submitted:'',tracking:false,proofTurn:'',savedTitle:'',
  pendingReport:false
 }),
 computed:{
  focusNumber(){return this.numberOf(this.parent)},
  alternatives(){return this.completed.filter(t=>t.id!==this.parent)},
  displayMetrics(){
   if(!this.out||!this.out.rows.length)return []
   if(this.out.plan.operation==='retention')return []
   if(this.out.plan.operation==='sql'){
    return Object.keys(this.out.rows[0]).filter(k=>k!=='entity'&&this.out.rows.every(r=>typeof r[k]==='number'&&Number.isFinite(r[k])))
   }
   return this.out.plan.metrics.filter(k=>this.out.rows.some(r=>r[k]!=null))
  },
  chartChoices(){
   if(!this.out?.rows.length)return []
   if(this.out.plan.operation==='retention')return ['留存矩阵']
   if(!this.displayMetrics.length)return []
   if(this.waterfall.length&&this.metric==='net_sales')return ['瀑布图','柱状图']
   if(this.out.rows.length===1)return ['柱状图']
   return this.trend?['折线图','柱状图']:['柱状图','折线图']
  },
  panels(){return [...(this.chartChoices.length?['图表']:[]),'明细','结果对比','核验与 SQL','执行过程']},
  plot(){
   if(!this.out||!this.metric)return {points:[],ticks:[]}
   const rows=this.out.rows, single=rows.length===1
   const field=this.metric, base='base_'+field
   let values=rows.map((r,i)=>({
    name:String(r.entity??Object.values(r).find(v=>typeof v==='string')??('第 '+(this.offset+i+1)+' 行')),
    n:r[field]==null?null:Number(r[field]),i
   }))
   if(single&&rows[0][base]!=null)values=[{name:'基期',n:Number(rows[0][base]),i:0},{...values[0],name:'本期'}]
   const nums=values.filter(p=>p.n!=null).map(p=>p.n)
   const lo=Math.min(...nums,0),hi=Math.max(...nums,0),range=(hi-lo)||1
   const y=n=>220-(n-lo)*188/range, zero=y(0)
   const w=Math.max(620,Math.min(16000,values.length*26+88))
   const step=(w-96)/values.length
   const points=values.map((p,i)=>({...p,x:78+step*(i+.5),y:y(p.n??0),show:i%Math.ceil(values.length/Math.max(1,(w-96)/86))===0}))
   const ticks=Array.from({length:5},(_,i)=>({n:lo+range*i/4,y:y(lo+range*i/4)}))
   return {points,ticks,zero,w,bw:Math.min(95,step*.62)}
  },
  reportHeading(){
   const p=this.out.plan
   if(p.operation==='insight')return ({trend:'趋势与异常',segments:'客户频次分布',paired:'客户配对分析',basket:'购物篮分析',budget:'复购模型对比'})[p.method]
   if(p.operation==='sql')return '只读查询结果'
   if(p.operation==='retention')return '首购客户留存分析'
   if(this.waterfall.length)return '净销售额变化分解'
   const group={country:'市场',customer:'客户',sku:'商品',invoice:'订单',month:'月度',week:'周度',day:'每日'}
   const name=this.label(this.metric||p.metrics[0]||'')
   return (group[p.dimension]||'')+name+(this.trend?'趋势':p.dimension==='period'?'汇总':'排名')
  },
  reportScope(){
   return this.out?this.describe(this.out.plan):''
  }
 },
 methods:{
  numberOf(id){return this.turns.findIndex(t=>t.id===id)+1},
  describe(p){
   const dims={period:'汇总',customer:'按客户',invoice:'按订单',country:'按市场',sku:'按商品',day:'按天',month:'按月',week:'按周',custom:'SQL'}
   const scope=[p.start+' 至 '+p.end,p.country||'全部市场',dims[p.dimension]]
   if(p.exclude_country)scope.push('排除 '+p.exclude_country)
   if(p.cohort_id)scope.push((p.exclude?'排除':'限定')+'第 '+this.numberOf(p.cohort_id)+' 轮客户')
   if(p.sku)scope.push((p.whole_order?'含此商品的整单 · ':'SKU ')+p.sku)
   if(p.customer)scope.push('指定客户')
   if(p.limit)scope.push('前 '+p.limit+' 名')
   return scope.filter(Boolean).join(' · ')
  },
  money(k){return ['gross_sales','net_sales','aov','cancel_amount'].includes(k)},
  amount(n,k){
   if(n==null)return '—'
   if(this.money(k))return (Number(n)<0?'−':'')+formatted(Math.abs(n),2)
   return formatted(n,Number.isInteger(Number(n))?0:2)
  },
  tick(n){return Math.abs(n)>=10000?+(n/10000).toFixed(2)+'万':Number(n.toFixed(2))},
  stage(s){
   const dims={customer:'客户',sku:'商品',country:'市场',period:'汇总',week:'周',month:'月',day:'日',invoice:'订单'}
   const detail=this.toolName(s.tool)||dims[s.dimension]||s.dimension||''
   return (stages[s.name]||'确认口径')+' '+detail+(s.rows!=null?' · '+s.rows+' 行':'')
  },
  tail(){this.$nextTick(()=>{const feed=this.$refs.feed;if(feed)feed.scrollTop=feed.scrollHeight})},
  resetSheet(){
   this.failureTurn=null
   this.compareRequest++;this.loadIndex++
   this.submitted=this.savedTitle=this.baseline=this.metric=this.chart=this.proofTurn=''
   this.comparison=null;this.comparisonOffset=this.proofIndex=0
   this.saveBox=this.library=this.pendingReport=false
   this.mobilePane='chat'
  },
  async refreshSaved(){
   const version=this.v
   const records=await this.req('/reports?version_id='+encodeURIComponent(version))
   if(version===this.v)this.saved=records
  },
  async browse(){
   this.drawer=false;this.library=true
   try{await this.refreshPins();if(this.ready)await this.refreshSaved()}catch(e){this.error=e.message}
  },
  async openSaved(s){
   if(this.busy||s.v!==this.v)return
   this.library=false
   await this.loadSession(s.sid,s)
  },
  startSave(){
   this.title=(this.savedTitle||this.currentTurn.question).slice(0,120)
   this.saveBox=true
   this.$nextTick(()=>this.$refs.titleInput?.select())
  },
  async saveReport(){
   if(!this.title.trim()||this.saving||!this.out)return
   this.saving=true
   try{
    const record=await this.req('/reports',{title:this.title.trim(),turn:this.parent,chart:this.chart,
     panel:this.panel,metric:this.metric,baseline:this.baseline||null,offset:this.offset,
     comparison_offset:this.comparisonOffset,row:this.panel==='核验与 SQL'?this.proofIndex:this.offset,
     baseline_evidence:this.panel==='核验与 SQL'&&this.proofTurn!==this.parent})
    if(record.v===this.v){this.saved.unshift(record);this.savedTitle=record.title}
   }finally{this.saving=false;this.saveBox=false}
  },
  async forget(s){
   if(!confirm('移除这份保存的报告？原始对话和查询结果将保留。'))return
   await this.req('/reports/'+s.id,undefined,'DELETE')
   this.saved=this.saved.filter(x=>x.id!==s.id)
   if(s.title===this.savedTitle)this.savedTitle=''
  },
  async selectTurn(id){
   if(this.busy||this.pause)return
   this.parent=id;this.mobilePane=id?'report':'chat';this.allow=false
   await this.view()
  },
  async changeComparison(offset=0){
   const seq=++this.compareRequest
   this.comparisonOffset=offset;this.comparison=null;this.proofTurn='';this.proof=null
   if(!this.baseline)return
   const r=await this.req('/results/'+this.parent+'/comparison?baseline='+this.baseline+'&cursor='+offset)
   if(seq===this.compareRequest)this.comparison=r
  },
  async openPanel(name){
   this.panel=name
   if(name==='核验与 SQL'&&(!this.proof||this.proofTurn!==this.parent))await this.evidence(0)
   if(name==='结果对比'&&!this.comparison&&this.alternatives.length){
    if(!this.baseline)this.baseline=this.currentTurn.parent||this.alternatives.at(-1).id
    await this.changeComparison(this.comparisonOffset)
   }
  },
  async view(n=0,saved=null){
   this.failureTurn=null
   const id=this.parent,seq=++this.loadIndex
   const state=saved?.view
   this.offset=n;this.proof=this.people=this.profile=this.out=this.comparison=null
   this.proofTurn='';this.compareRequest++;this.baseline=state?.baseline||''
   this.comparisonOffset=state?.comparison_offset||0;this.savedTitle=saved?.title||''
   this.pendingReport=!!id
   if(!id)return
   try{
    const next=await this.req('/results/'+id+'/rows?cursor='+n+'&limit=500')
    if(seq!==this.loadIndex||id!==this.parent)return
    this.out=next
    this.metric=this.displayMetrics.includes(state?.metric)?state.metric:this.displayMetrics[0]||''
    this.chart=this.chartChoices.includes(state?.chart)?state.chart:this.chartChoices[0]||''
    this.panel=this.panels.includes(state?.panel)?state.panel:n?'明细':this.panels[0]
    if(this.panel==='核验与 SQL')await (state.baseline_evidence?this.evidence(state.row,this.baseline):this.evidence(state.row-n))
    if(this.panel==='结果对比')await this.changeComparison(this.comparisonOffset)
    this.$nextTick(()=>{if(this.$refs.paper)this.$refs.paper.scrollTop=0})
   }finally{if(seq===this.loadIndex)this.pendingReport=false}
  },
  async evidence(i,from=this.parent){
   const id=this.parent,index=from===id?this.offset+i:i
   this.proof=null;this.panel='核验与 SQL';this.proofIndex=index;this.proofTurn=from
   const info=await this.req('/claims/'+from+'?row='+index)
   if(id===this.parent&&index===this.proofIndex&&this.proofTurn===from){
    this.proof={index,row:from===id?this.out.rows[i]:null,...info}
    if(this.$refs.paper)this.$refs.paper.scrollTop=0
   }
  },
  async refreshThread(){
   const sid=this.sid
   const [turns,history]=await Promise.all([this.req('/sessions/'+sid+'/turns'),this.req('/sessions')])
   if(sid===this.sid){this.turns=turns;this.histories=history}
  }
 }
}
