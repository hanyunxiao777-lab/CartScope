const api='/api/v1'
const app=Vue.createApp({
 mixins:[splitWorkbench],
 data:()=>({providerId:'',casePage:0,caseFilter:"",caseOpen:false,caseBusy:false,caseData:{items:[]},caseTitle:'',caseText:'',caseQuery:'',caseHits:[],caseMsg:'',mlQuestion:'',chatBusy:false,pins:[],chatHistory:readChats(),chatKey:0,chatFile:null,tabs:['数据管理','分析对话','复购策略','经营概览','策略实验室'],
 toolStart:'',toolEnd:'',knowledgeRows:[],noteType:"定义",noteTerm:"",noteText:"",tab:1,drawer:false,sources:[],blending:false,prepared:null,provenance:null,sourceSerial:0,generic:false,fileSerial:0,uploading:false,preview:null,mapping:{},pendingFile:null,reading:false,inspectTab:0,searching:false,filter:'',draft:'',panel:'图表',sessionSeq:0,scoreSeq:0,customer:'',proofIndex:0,
 starters:['哪些字段缺失较多？','比较各组的主要指标。','查找异常值并说明判断依据。'],retailStarters:['英国上月净销售额为什么下降？','按商品看上月净额前十','首购客户留存'],cfg:{},info:null,people:null,profile:null,versions:[],v:'',sid:'',turns:[],histories:[],parent:'',question:'',pause:null,
 failureTurn:null,retryId:'',trace:[],status:'',busy:false,error:'',allow:false,out:null,proof:null,offset:0,rid:'',experiment:null,expID:'',
 windowKey:'2011-09-01',budget:20,model:'X1',compare:'L1',simulation:null,forecast:'',cancelled:false,
 prompts:['英国上月净销售额为什么下降？','还是这五家，按周看','按商品看上月净额前十','首购客户留存']}),
 computed:{
  currency(){return this.versions.find(item=>item.id===this.v)?.currency||'原币'},
  providerLabel(){const p=this.cfg.connections?.find(x=>x.id===this.providerId);return p?p.model+' · '+p.host:this.cfg.model},
  filteredCases(){const q=this.caseFilter.toLowerCase();return this.caseData.items.filter(x=>(x.term+" "+x.content).toLowerCase().includes(q))},
  mappingError(){
   if(!this.preview)return ''
   const missing=this.preview.required.filter(k=>!this.mapping[k])
   if(missing.length)return '待匹配 · '+missing.map(k=>this.field(k)).join('、')
   const used=Object.values(this.mapping).filter(Boolean)
   return new Set(used).size===used.length?'':'同一列只能匹配一个字段'
  },
  anonymousOnly(){const c=this.info?.summary?.counts;return c&&c.sale+c.cancel>0&&c.anonymous===c.sale+c.cancel},
  historyList(){return this.histories.filter(s=>s.v===this.v&&(s.title||'新分析').includes(this.filter.trim()))},
  currentTurn(){return this.completed.find(r=>r.id===this.parent)},
  ready(){return this.info?.state==='published'},
  completed(){return this.turns.filter(t=>['succeeded','empty'].includes(t.status))},
  trend(){return ['day','week','month'].includes(this.out?.plan.dimension)||this.out?.plan.method==='trend'},
  matrix(){
    if(this.out?.plan.operation!=='retention')return {}
    const m={}
    for(const r of this.out.rows)(m[r.entity]??=[]).push(r)
    return m
  },
  cancellationNote(){
    const effect=this.out?.diagnosis?.cancel_effect
    if(effect==null || !Number.isFinite(Number(effect)))return ''
    if(Number(effect)===0)return '取消金额与基期持平，没有影响净销售额的变化。'
    const value=this.amount(Math.abs(Number(effect)), 'net_sales')
    return effect<0 ? `取消金额比基期多了 ${value}，净销售额因此减少了 ${value}。`
                    : `取消金额比基期少了 ${value}，净销售额因此增加了 ${value}。`
  },
  waterfall(){
    const r=this.out?.diagnosis
    if(r?.net_change==null||this.out.rows[0]?.base_net_sales==null)return []
    const base=Number(this.out.rows[0].base_net_sales),end=base+Number(r.net_change)
    const mid=base+Number(r.gross_change),hi=Math.max(base,mid,end,0),lo=Math.min(0,base,mid,end)
    const y=v=>155-(v-lo)*126/(hi-lo||1)
    return [['基期净额',0,base],['销售总额变化',base,mid],['取消订单的影响',mid,end],['本期净额',0,end]].map(([name,a,b],i)=>({name,x:32+i*175,y:Math.min(y(a),y(b)),height:Math.abs(y(b)-y(a)),value:(b-a).toFixed(2),fill:i===0||i===3?'#274e6a':a>b?'#ca7250':'#168673'}))
  },
 },
 async mounted(){
  this.cfg=await this.req('/bootstrap')
  await this.reload()
  await this.refreshPins() 
  const restore=localStorage.getItem('version')
  this.v=this.versions.find(d=>d.id===restore)?.id||this.versions[0]?.id||''
  if(this.v)await this.choose(true)
   if(!this.reading&&!this.preview&&["#lab","#diagnostics","#ensemble","#decision"].includes(location.hash))this.go(4)
 },
 methods:{
  chooseProvider(id){this.providerId=id;this.allow=false},
  openPane(view){this.mobilePane=view;this.go(1)},
  caseSwitch(page){this.casePage=page;this.caseMsg='';this.caseHits=[]},
  caseExample(){
   if((this.caseTitle||this.caseText)&&!confirm('用示例替换当前未保存的草稿？'))return
   this.caseSwitch(1);this.caseTitle='排查新客复购率下降'
   this.caseText='适用场景：比较不同月份的首购客户。\n分析步骤：按首购月份分组，比较首次下单后 30 天内再次购买的客户占比，再按获客渠道拆分。\n核对口径：排除观察期不足 30 天的客户，单独检查退款订单。无法仅凭相关性认定原因。'
  },
  async caseAction(action='list',id=''){
   if(this.caseBusy)return
   if(action==='index'&&!confirm('将所有有效案例的标题和方法发送给配置的向量模型，并同步向量索引。可能产生费用，确认继续？'))return
   if(action==='delete'&&!confirm('删除案例并停止引用？已同步的向量将在下次同步时清除。'))return
   if(action==='list'){this.caseSwitch(0);this.caseFilter=''}
   this.caseOpen=true;this.drawer=false;this.caseBusy=true;this.caseMsg='';this.caseHits=[]
   try{
    if(action==='search'){
     const result=await this.req('/cases/search',{question:this.caseQuery})
     this.caseHits=result.hits
     this.caseMsg=({hybrid:'混合检索',local:'本地检索',disabled:'已关闭检索',fallback:'向量服务不可用，已使用本地检索'})[result.mode]+' · '+result.hits.length+' 条匹配'+(result.hits.length?'':'。请换个问法，或添加相关案例。')
    }else{
     const path='/cases'+(action==='delete'?'/'+id:action==='index'?'/index':'')
     this.caseData=await this.req(path,action==='save'?{term:this.caseTitle,content:this.caseText,confirmed:true}:action==='index'?{}:null,action==='delete'?'DELETE':undefined)
     if(action==='save'){this.caseTitle=this.caseText=this.caseFilter='';this.caseSwitch(0);this.caseMsg='案例已保存'}
     if(action==='index')this.caseMsg='向量同步完成'
    }
   }catch(e){this.caseMsg=e.message}finally{this.caseBusy=false}
  },
  formatted,
  field(k){return ({sheet:'表序号',pos:'原始行',invoice:'订单',sku:'商品编号',title:'商品名',price:'单价',qty:'数量',stamp:'交易时间',customer:'客户',country:'市场'})[k]||k},
  async refreshPins(){this.pins=await this.req('/tables/sessions/library')},
  openPin(p){
    this.library=false
    const title=this.chatHistory.find(s=>s.sid===p.sid)?.title||p.title
    this.openChat({sid:p.sid,title,pin:p})
  },
  async unpin(p){
    try{await this.req('/tables/sessions/library/'+p.id,null,'DELETE');await this.refreshPins()}
    catch(e){this.error=e.message}
  },
  newChat(){this.chatFile=null;this.chatKey++;this.fresh()},
  openChat(s){this.mobilePane='chat';this.chatFile=s;this.chatKey++;this.go(1)},
  pickChat(files){if(this.chatBusy||this.busy||this.pause||!files.length)return
   if(this.tab===0||files.length>1)return this.previewFiles(files)
   this.attachChat(files[0])},
  attachChat(file){if(!file||this.chatBusy)return
    this.openChat({file,title:file.name,draft:this.question});this.question='';this.error=''},
  rememberChat(s){this.chatFile=s;this.chatHistory=[s,...this.chatHistory.filter(h=>h.sid!==s.sid)].slice(0,80);this.storeChats()},
  storeChats(){try{localStorage.setItem('datapilot:chat',JSON.stringify(this.chatHistory))}catch{this.error='浏览器未保存历史索引'}},
  forgetChat(sid){this.pins=this.pins.filter(p=>p.sid!==sid);this.chatHistory=this.chatHistory.filter(h=>h.sid!==sid);this.storeChats();this.newChat()},
  go(i){this.tab=i;this.drawer=false;if(i===1)this.tail();window.scrollTo(0,0);if(i===2&&this.ready&&!this.anonymousOnly&&!this.expID)this.loadReport()},
  async loadReport(){
   const v=this.v
   const id=(await this.req('/experiments?version_id='+encodeURIComponent(v))).id
   if(v!==this.v||!id||this.expID)return
   const result=await this.req('/experiments/'+id)
   if(v!==this.v||this.expID)return
   this.expID=id;this.experiment=result;await this.simulate()
  },
  fresh(q=''){
   if(this.chatBusy)return;this.chatFile=null
   if(this.busy)return
   this.resetSheet();this.mobilePane='chat';this.sessionSeq++;this.sid=this.retryId=this.parent='';this.turns=[];this.pause=this.out=this.proof=this.profile=this.people=null
   this.allow=false;this.question=q;this.draft='';this.error='';this.go(1)
   this.$nextTick(()=>this.$refs.composer?.focus())
  },
  async notes(action,ref){
   const v=this.v,path='/library/'+v
   let rows
   if(action==='save'){
     if(!confirm('保存到当前数据版本？案例与纠错可能随授权的模型问题发送，请先确认已脱敏。'))return
     rows=await this.req(path,{kind:this.noteType,term:this.noteTerm.trim(),content:this.noteText.trim(),confirmed:true})
     this.noteTerm=this.noteText=''
   }else if(action==='remove') rows=await this.req(path+'/'+ref,undefined,'DELETE')
   else rows=await this.req(path)
   if(v===this.v)this.knowledgeRows=rows
  },
  drillPoint(b){
    const p=this.out.plan, row=this.out.rows[b.i]
    if(!row || !['country','sku','month','day'].includes(p.dimension))return
    const x=String(row.entity)
    this.question=p.dimension==='sku'?'查看商品 '+x+' 的净销售额趋势':p.dimension==='country'?'查看 '+x+' 的净销售额趋势':'查看 '+x+' 的商品销售排名'
    this.mobilePane='chat';this.$nextTick(()=>this.$refs.composer?.focus())
  },
  toolName(name){return ({Research:'统计分析',CompareModels:'复购比较',Review:'更新调查方向',Recall:'取回历史结果',Measure:'计算经营指标',CohortMeasure:'固定客户名单并复算',SchemaLink:'检索表结构与关联键',RunSQL:'执行只读 SQL',Breakdown:'分解销售变化',Contributors:'核算分项贡献',Finish:'选取报告证据',AskUser:'确认分析口径'})[name]||name},
  percent(x){return x==null?'—':(x*100).toFixed(2)+'%'},
  label(k){const a={entity:'对象',offset:'月份差',rate:'留存率 %',count:'回购人数',size:'首购人数'}
   if(a[k])return a[k]
   const m=k.match(/^(base|delta|pct|running)_(.+)$/)
   return m?({base:'基期',delta:'变化',pct:'变化 % ',running:'累计'})[m[1]]+this.label(m[2]):this.cfg.metrics[k]||k},
  async req(path,body,method,idem){
   const headers={'X-CSRF-Token':this.cfg.csrf||''}
   if(idem)headers['Idempotency-Key']=idem
   if(body && !(body instanceof FormData)){headers['Content-Type']='application/json';body=JSON.stringify(body)}
   const res=await fetch(api+path,{method:method||(body?'POST':'GET'),headers,body})
   const value=await res.json()
   if(!res.ok)throw Error(value.message||JSON.stringify(value.detail))
   return value
  },
  async reload(){this.versions=await this.req('/imports');this.histories=await this.req('/sessions')},
  async choose(home=false){
   this.toolStart=this.toolEnd=""
   const version=this.v
   localStorage.setItem('version',version)
   this.resetSheet();this.saved=[];this.sessionSeq++;this.scoreSeq++;this.info=null;this.uploading=this.allow=false;this.inspectTab=0
   this.draft=this.question=this.error=this.filter=this.expID=this.retryId=this.sid=this.parent=this.forecast=''
   this.turns=[];this.out=this.experiment=this.simulation=this.proof=this.pause=this.people=this.profile=null
   const info=await this.req('/imports/'+version)
   if(version!==this.v)return
   this.knowledgeRows=[];this.noteTerm=this.noteText=""
   this.info=info
   if(this.ready)await this.notes()
   if(home&&!this.reading&&!this.preview)this.go(1)
   if(this.ready)await this.refreshSaved()
  },
  async job(path,body,existing=''){
   if(this.busy)throw Error('请先等待当前操作完成')
   if(this.pause&&!path.endsWith('/resume'))throw Error('请先在经营问数中确认或停止当前分析')
   this.tracking=path.startsWith('/runs');if(this.tracking){this.failureTurn=null;this.mobilePane='chat';this.tail()}
   this.error='';this.busy=true;this.status='正在提交';this.pause=null;this.rid='';this.trace=[]
   try{
    const run_id=existing||(await this.req(path,body)).run_id
    this.rid=run_id
    this.status=path==='/experiments'?'正在训练并回测':path==='/imports'?'检查交易明细':'正在处理'
    const r=await followRun(run_id,(label,x)=>{
      if(this.rid===run_id){this.trace.push(label+' '+(this.toolName(x.tool)||x.dimension||x.model||x.rows||''));this.tail()}
    },this.req)
    if(r.status==='needs_input'){this.pause=r;return null}
    if(r.task==='ask'&&(r.failure_report||r.status==='failed')){
     const turn=this.turns.find(t=>t.id===run_id)||this.turns.find(t=>t.id===this.retryId)
     this.retryId=run_id
     this.showFailure({id:run_id,question:this.submitted||turn?.question||this.question||'本轮分析',failure_report:r.failure_report})
     return null
    }
    if(r.status==='cancelled')return null
    if(!['succeeded','empty'].includes(r.status)){if(r.task==='ask')this.retryId=run_id;throw Error(r.error||'运行中断，请重试')}
    return r
    }finally{
     try{if(this.tracking&&this.sid&&this.rid)await this.refreshThread()}
     finally{this.tracking=this.busy=false;this.submitted='';this.tail()}
   }
  },
  async stop(){if(this.rid)await this.req('/runs/'+this.rid+'/cancel',{});this.pause=null;if(this.sid&&!this.busy){await this.refreshThread();const t=this.turns.at(-1);if(t?.failure_report)this.showFailure(t)}},
  async imported(r){if(!r)return;await this.reload();this.v=r.import_id;await this.choose()},
  prepareSources(){this.blending=true;this.generic=true;this.prepared=null;this.provenance=null;this.sourceSerial++},
  onPrepared(file,meta){this.prepared=file;this.provenance=meta;this.fileSerial++},
  async previewFiles(list){
   const files=Array.from(list)
   if(!files.length||this.busy||this.reading||this.pause)return
   if(files.length===1)return this.previewFile(files[0])
   this.go(0);this.clearImport();this.sources=files;this.pendingFile=files[0];this.preview={};this.prepareSources()
  },
  clearImport(){this.blending=false;this.sources=[];this.prepared=null;this.provenance=null;this.preview=this.pendingFile=null;this.mapping={}},
  async previewFile(file){
   if(!file||this.busy||this.pause||this.reading)return
   this.go(0);this.uploading=true;this.clearImport();this.error=''
   if(file.size>100*1024**2)throw Error('文件超过 100 MiB')
   this.reading=true
   try{
    const body=new FormData();body.append('file',file)
    const preview=await this.req('/imports/preview',body)
    this.fileSerial++;this.generic=preview.required.filter(k=>!preview.suggested[k]).length>=2
    this.sources=[file];this.mapping={...preview.suggested};this.pendingFile=file;this.preview=preview
   }finally{this.reading=false}
  },
  async upload(){
   if(this.mappingError||!this.pendingFile||this.busy||this.pause)return
   const body=new FormData();body.append('file',this.pendingFile)
   const changes=Object.entries(this.mapping).filter(([k,v])=>this.preview.suggested[k]!==v||(!v&&this.preview.ambiguous.includes(k)))
   if(this.preview.currency)changes.push(['currency',this.preview.currency])
   body.append('mapping',JSON.stringify(Object.fromEntries(changes)))
   const r=await this.job('/imports',body)
   if(r){await this.imported(r);this.go(0);this.clearImport()}
  },
  async activate(){
    if(!this.ready){
     this.busy=true;this.rid='';this.status='正在发布数据';this.trace=[]
     try{
      await this.req('/imports/'+this.v+'/publish',{source_hash:this.info.summary.source_hash})
      await this.reload();await this.choose()
     }finally{this.busy=false}
    }
    if(this.tab===0)this.fresh()
  },
  async loadSession(id,saved=null){
   if(this.chatBusy)return;this.chatFile=null
   if(this.busy)return
   this.resetSheet()
   const seq=++this.sessionSeq
   const turns=await this.req('/sessions/'+id+'/turns')
   if(seq!==this.sessionSeq)return
   this.sid=id;this.turns=turns;this.question=this.error='';this.allow=false;this.out=null
   const latest=turns.at(-1)
   this.retryId=['failed','interrupted','cancelled'].includes(latest?.status)?latest.id:''
   this.parent=saved?.view.turn||this.completed.at(-1)?.id||'';this.pause=null
   this.go(1);this.tail()
   const paused=turns.filter(t=>t.status==='needs_input').at(-1)
   if(paused){
    const pending=await this.req('/runs/'+paused.id)
    if(seq!==this.sessionSeq)return
    if(pending.status==='needs_input'){this.rid=paused.id;this.pause=pending}
   }
   if(!saved&&['running','queued'].includes(latest?.status)){
    await this.shown(await this.job('/runs',null,latest.id))
    return
   }
   if(!saved&&(latest?.failure_report||latest?.status==='failed')){this.showFailure(latest);return}
   await this.view(saved?.view.offset||0,saved)
   this.mobilePane=this.parent&&!this.pause?'report':'chat';this.tail()
  },
  async erase(){
   const path='/sessions/'+this.sid
   const preview=await this.req(path,undefined,'DELETE')
   if(!confirm('删除本会话和关联的 '+preview.affected.length+' 次运行、'+preview.reports+' 份保存的报告？'))return
   await this.req(path+'?confirm=true',undefined,'DELETE')
   await this.reload();await this.choose()
  },
  showFailure(turn){
   this.resetSheet();this.out=null;this.failureTurn=turn;this.mobilePane='report'
   this.$nextTick(()=>{if(this.$refs.paper)this.$refs.paper.scrollTop=0})
  },
  async retryTurn(){await this.shown(await this.job('/runs/'+this.retryId+'/retry',{}))},
  async localTool(method,title){
   if(this.busy)return
   const start=this.toolStart||this.info.summary.first,end=this.toolEnd||this.info.summary.last
   const spec=method==='budget'?{budget:this.budget,model:this.model,compare:this.compare}:{method,start,end}
   this.fresh(title+' · '+(method==='budget'?this.model+' / '+this.compare+' '+this.budget+'%':start+' — '+end))
   await this.ask(spec)
  },
  async ask(analysis=null){
   if(analysis instanceof Event)analysis=null
   if(!this.question.trim()||this.busy||this.pause)return
   if((this.providerId||this.cfg.mode==='hosted')&&!this.allow)return
   if(!this.sid){
    this.busy=true;this.status='准备会话';this.rid=''
    try{this.sid=(await this.req('/sessions',{version_id:this.v})).session_id}
    finally{this.busy=false}
   }
   this.submitted=this.question
   const allow_hosted=this.allow
   this.allow=false
   await this.shown(await this.job('/runs',{question:this.question,session_id:this.sid,parent_turn_id:this.parent||null,connection_id:this.providerId,allow_hosted,analysis}))
  },
  async resume(choice){await this.shown(await this.job('/runs/'+this.rid+'/resume',{choice,revision:this.pause.revision}))},
  async shown(r){
   if(!r)return
   this.retryId='';this.parent=r.turn_id;this.question='';this.allow=false
   this.mobilePane='report';this.tail();await this.view()
  },
  async train(){
    const r=await this.job('/experiments',{version_id:this.v})
    if(!r)return
    this.forecast='';this.expID=r.run_id;
    this.experiment=await this.req('/experiments/'+this.expID);await this.simulate()
  },
  async showMembers(origin,offset){
    const q=new URLSearchParams({reveal:true})
    if(origin){q.set('origin',origin);q.set('offset',offset)}
    const id=this.parent
    const data=await this.req('/results/'+id+'/members?'+q)
    if(id!==this.parent)return
    this.people=data.customers
    this.profile=null
  },
  async showCustomer(id){
    const turn=this.parent
    this.customer=id;this.profile=null
    const data=await this.req('/results/'+turn+'/customers/'+encodeURIComponent(id))
    if(turn===this.parent&&this.customer===id)this.profile=data
  },
  async simulate(){
    if(this.experiment && !this.experiment.windows[this.windowKey])this.windowKey=Object.keys(this.experiment.windows).sort().at(-1)
    const q=new URLSearchParams({window:this.windowKey,b:this.budget,model:this.model,compare:this.compare})
    const seq=++this.scoreSeq
    this.simulation=null
    const data=await this.req('/scores/'+(this.forecast||this.expID)+'/budget?'+q)
    if(seq===this.scoreSeq)this.simulation=data
  },
  async predict(){const r=await this.job('/scores',{experiment_id:this.expID,model:this.model,cutoff:this.info.summary.last});if(r){this.forecast=r.run_id;await this.simulate()}},
  async download(format,result_id){
   if(format==='xlsx'&&!confirm('导出当前范围的完整客户编号？'))return
   const r=await this.job('/exports',{result_id,format,confirmed:format==='xlsx',window:this.windowKey,model:this.model,budget:this.budget})
   if(r)location.href=api+'/files/'+r.file_id
  }
 }
})
if(window.BlendPanel)app.component('blend-panel',window.BlendPanel)
app.component('glyph',Glyph)
app.component('overview',Overview)
app.config.errorHandler=(e,vm)=>{if(vm)vm.$root.error=e.message;else console.error(e)}
app.component('ml-lab', window.MLLab || {template:'<p>策略实验室需要新版静态资源，请重启本地 API 服务后刷新。</p>'})
if(typeof tableExplorer!=='undefined')app.component('table-explorer',tableExplorer)
app.component('failure-report',FailureReport)
app.component('chat-studio',ChatStudio)
app.component('model-picker',{
 props:['value','disabled','table'],emits:['change'],
 data:()=>({endpoint:'',model:'',message:'',pending:false}),
 methods:{
  select(e){
   const id=e.target.value
   if(id==='manage'){
    e.target.value=this.value
    this.message=''
    this.$refs.dialog.showModal()
   }else this.$emit('change',id)
  },
  close(){this.$refs.secret.value='';this.message=''},
  async add(){
   if(this.pending)return
   this.pending=true;this.message=''
   try{
    const entry=await this.$root.req('/connections',{endpoint:this.endpoint,model:this.model,key:this.$refs.secret.value.trim()})
    this.$root.cfg.connections=[...(this.$root.cfg.connections||[]),entry]
    this.$emit('change',entry.id)
    this.endpoint=this.model=''
    this.$refs.dialog.close()
   }catch(e){this.message=e.message}finally{this.pending=false}
  },
  async remove(p){
   if(!confirm('移除 '+p.model+'？依赖此连接的历史任务将无法重试。'))return
   this.pending=true
   try{
    await this.$root.req('/connections/'+p.id,null,'DELETE')
    const root=this.$root
    root.cfg.connections=root.cfg.connections.filter(x=>x.id!==p.id)
    if(root.providerId===p.id)root.chooseProvider('')
    if(this.value===p.id)this.$emit('change','')
   }catch(e){this.message=e.message}finally{this.pending=false}
  }
 },
 template:`<div class="model-picker">
 <select aria-label="选择分析模型" :disabled="disabled" :value="value" @change="select">
 <option value="">{{!table&&$root.cfg.mode==='demo'?'本地规则':($root.cfg.model||'默认模型')+($root.cfg.configured?'':' · 未配置')}}</option>
 <option v-if="table" value="local">{{$root.cfg.local_model||'本机模型'}} · 本机</option>
 <option v-for="p in $root.cfg.connections" :key="p.id" :value="p.id">{{p.model}} · {{p.host}}</option>
 <option value="manage">＋ 添加或管理 API…</option>
 </select>
 <dialog ref="dialog" class="model-dialog" aria-label="模型连接" @close="close" @cancel.stop @keydown.esc.stop>
 <div class="hero"><h2>模型连接</h2><button type="button" aria-label="关闭模型设置" @click="$refs.dialog.close()">×</button></div>
 <div v-for="p in $root.cfg.connections" :key="p.id" class="provider-row"><span>{{p.model}} · {{p.host}}</span><button type="button" :disabled="pending" @click="remove(p)">移除</button></div>
 <form v-if="$root.cfg.custom_connections!==false" @submit.prevent="add" autocomplete="off">
 <p>添加兼容 OpenAI Chat Completions 的服务。分析模型需要支持工具调用。</p>
 <label>API 地址（Base URL）<input type="url" v-model.trim="endpoint" placeholder="https://api.openai.com/v1" required maxlength="512"></label>
 <small>填写根地址，省略 /chat/completions。本机可用 http://127.0.0.1:8089/v1</small>
 <label>模型 ID<input v-model.trim="model" placeholder="填写服务商提供的模型名" required maxlength="150"></label>
 <label>API Key<input ref="secret" type="password" placeholder="本机无密钥服务可留空" autocomplete="new-password" maxlength="4096"></label>
 <p>重启后清除连接。添加时不发请求，请仅授权可信服务。</p>
 <p role="alert" v-if="message">{{message}}</p>
 <button class="primary" :disabled="pending||!model||!endpoint">添加并选用</button>
 </form><p v-else>临时连接需用 python run.py 启动一体化工作台。</p>
 </dialog></div>`
})
app.mount('#app')
