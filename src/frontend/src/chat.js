function readChats(){
 try{return JSON.parse(localStorage.getItem('datapilot:chat')||'[]').filter(s=>/^tab_[a-f0-9]{32}$/.test(s.sid)&&typeof s.title==='string')}catch{return []}
}
const taskLabels={python:'自定义 Python 计算',explore:'深度探索',profile:'数据质量',aggregate:'分组统计',features:'特征工程',classification:'分类预测',regression:'回归预测',cluster:'无监督分群',stats:'统计分析'}
const calls={ProfileDataset:'读取表格画像',InspectDataQuality:'检查数据质量',PrepareDataset:'准备分析数据',GenerateFeatures:'构造候选特征',InferAnalysisTask:'判断分析方法',StatisticalAnalysis:'统计检验',TrainModels:'训练并比较模型',OptimizeDecision:'优化业务决策',Aggregate:'聚合计算',EvaluateModels:'比较模型',EvaluateFeatures:'评估特征',ExplainModel:'解释模型',BuildVisualization:'准备图表',GenerateReport:'生成报告',AskUser:'确认分析条件'}
const eventLabels={agent_return:'专家交还任务',handoff:'专家接手',agent_step:'执行反馈',batch_group:"组合验证",batch_round:"搜索轮次完成",tool_repair:"请求修正工具调用",tool_repaired:"修正通过参数校验",checkpoint:"断点已保存",experiment_replay:"重新拟合已确认方案",queued:'等待执行',running:'开始分析',requirements:'识别目标',plan:'规划分析步骤',replan:'调整下一步',tool:'调用工具',plan_created:'制定实验计划',experiment_replan:'调整实验方案',experiment_started:'开始实验',experiment_completed:'实验完成',experiment_rejected:'方案未通过检查',experiment_locked:'锁定候选方案',verify:'验证结果',recovery:'恢复已有结果',completed:'报告已生成',failed:'执行失败',interrupted:'执行中断',cancelled:'已取消',needs_input:'等待确认'}
function displayNumber(v,percent=false){
 return typeof v==='number'&&Number.isFinite(v)?(percent?(v*100).toFixed(2)+'%':v.toLocaleString('zh-CN',{maximumFractionDigits:5})):'—'
}
function summarizeEvent(k,d){
 if(k==='handoff'||k==='agent_step'){
   const role=({understanding:'数据理解',preparation:'数据准备',insight:'探索分析',features:'特征工程',modeling:'建模',verification:'核验',visualization:'可视化',supervisor:'调度'})[d.role]||d.role
   return [role,d.tool,d.status==='error'?'执行失败':'',d.refs?.length?'引用 '+d.refs.join(', '):''].filter(Boolean).join(' · ')
 }
 if(k==="batch_group")return "G"+d.group+" · 折外指标 "+Number(d.cv).toFixed(4)+" · 已拟合 "+d.fits+" 次"
 if(k==="batch_round")return "本轮 "+d.groups+" 组 · 剩余 "+d.remaining.groups+" 组"
 if(k==="tool_repair")return d.hint
 if(k==="tool_repaired")return "第"+d.attempt+"次提交"
 if(k==='checkpoint')return d.trained?'训练已完成':d.count+' 轮实验'
 if(k==='experiment_replay')return 'E'+d.id
 if(k==='requirements')return taskLabels[d.task]||'探索数据'
 if(k==='tool')return (calls[d.tool]||d.tool)+(d.reason?' · '+d.reason:'')
 if(k==='experiment_started')return 'E'+d.id+' · '+d.family
 if(k==='plan_created'||k==='experiment_replan')return 'E'+d.id+' · '+d.family+(d.features==='screen'?' · 业务特征筛选':' · 基础特征')+(d.tune?' · 调参':'')+(d.based_on?' · 参考 E'+d.based_on:'')
 if(k==='experiment_completed')return 'E'+d.id+' · '+(d.status==='ok'||d.validation!=null?'验证值 '+displayNumber(d.validation):'未完成')+' · '+displayNumber(d.seconds)+' 秒'
 if(k==='experiment_locked')return d.count+' 轮'+(d.fits?' · '+d.fits+' 次拟合':'')
 if(k==='verify')return d.gaps?.join('，')||'通过'
 return d.reason||''
}
const FailureReport={
 props:['turn'],
 computed:{info(){return this.turn.failure_report||{}}},
 methods:{label(name){return calls[name]||({RunPython:'Python 计算',TransformFrame:'表格变换',RunSQL:'SQL 查询'})[name]||name}},
 template:`<article class="failure-report" role="status">
 <small>分析报告 · 未完成</small><h2>{{turn.question}}</h2>
 <h3>{{info.phase?'最后阶段 · '+info.phase:'本轮未完成'}}</h3>
 <p>{{info.reason||'本轮没有生成可核验的分析结果。'}}</p>
 <p v-if="info.last_error">最近报错的工具 · {{label(info.last_error)}}</p>
 <template v-if="info.gaps?.length"><h3>未通过的检查</h3>
 <ul><li v-for="gap in info.gaps">{{gap}}</li></ul></template>
 <template v-else-if="info.objectives?.length"><h3>尚未完成整体验收的目标</h3>
 <ul><li v-for="goal in info.objectives">{{goal}}</li></ul></template>
 <template v-if="Object.keys(info.completed||{}).length">
 <h3>已执行成功的步骤</h3>
 <ul><li v-for="(n,key) in info.completed" :key="key">{{label(key)}} × {{n}}</li></ul>
 <p>这些步骤已运行成功，结果尚未通过整体验收。</p></template>
 <p v-if="info.tool_errors">期间有 {{info.tool_errors}} 次工具调用报错，其中可能包含已恢复的步骤。</p>
 <h3>下一步</h3><p>{{info.next_step||'请返回对话，检查数据和问题后重试。'}}</p>
 <p v-if="turn.checkpoint">本轮已保存实验进度，可返回对话恢复。</p>
 </article>`
}
const ChatStudio={
 props:['attachment','request'],emits:['lock','remember','forget'],
 components:{BranchEditor:window.BranchEditor,AdaptivePanel:window.AdaptivePanel},
 data(){return {failureTurn:null,versions:[],auxiliary:[],frameVersion:0,staticLookup:false,allowCode:false,deep:false,meaning:'',recipe:'',related:'',leftKey:'',rightKey:'',branch:0,budget:15,tree:true,bars:true,saving:false,pinned:'',focus:0,control:0,sid:'',parent:'',question:this.attachment?.draft||'',allow:false,provider:this.$root.providerId||(!this.$root.cfg.configured?'local':''),busy:false,turns:[],error:'',pause:null,result:null,idx:0,job:'',state:'',closed:false,profile:null,progress:[],stream:null,pending:'',view:0,style:'bar',eventLabels,labels:taskLabels}},
 computed:{
  local(){return this.provider==='local'},
  modelLabel(){return this.local?this.$root.cfg.local_model:this.$root.providerLabel},
  pane:{get(){return this.$root.mobilePane},set(value){this.$root.mobilePane=value}},
  offlineFlow(){return this.deep&&!!this.recipe.trim()},
  pathways(){
    const ns=this.report?.nodes||[]
    if(!this.tree)return ns.map(n=>({n,depth:0}))
    const walk=(id,depth)=>ns.filter(n=>n.step.parent===id).flatMap(n=>[{n,depth},...walk(n.id,depth+1)])
    return walk(0,0)
  },
  file(){return this.attachment?.file||{name:this.attachment?.title||'表格'}},
  report(){return this.result?.records[this.idx]?.report},
  rows(){return this.report?.search?.experiments||[]},
  current(){return this.rows.find(e=>e.id===this.focus)},
  reference(){return this.rows.find(e=>e.id===this.control)},
  recoverable(){return this.turns.filter(t=>['failed','cancelled','interrupted'].includes(t.status)&&!this.turns.some(u=>u.retry_of===t.id))},
  percent(){return ['预算内召回率','约束精确率','准确率','Macro F1'].includes(this.report?.metric)},
  decision(){return this.report?.decision?.actual||this.report?.frontier?.selected},
  cards(){
   const r=this.report;if(!r)return []
   const a=r.decision?.actual||r.frontier?.selected
   if(!r.metric&&a?.recall!=null)return [['测试召回率',this.fmt(a.recall,true)],['精确率',this.fmt(a.precision,true)],['命中 / 选中',a.hits+' / '+a.selected]]
   if(r.task==='explore')return [['节点',r.nodes.length],['发现',r.findings.length],['模型请求',r.calls]]
   if(r.task==='python')return [['输入行',r.used],['缺失单元格',r.missing],['输出项',r.items.length]]
   if(r.task==='aggregate')return [['有效行',this.fmt(r.used)],['分组数',r.groups],['已展示',r.items.length]]
   if(r.stats)return [['参与分析',this.fmt(r.stats.rows)],['留出样本',this.fmt(r.stats.test)],['通过复验',(r.stats.findings||[]).filter(f=>f.stable).length]]
   if(r.task==='features')return [['特征总数',r.features.length],['衍生特征',r.derived.length],['跳过',r.skipped.length]]
   if(r.task==='profile')return [['行数',r.rows],['字段数',r.fields.length],['重复行',r.duplicates]]
   return [['验证 · '+r.metric,this.fmt(r.validation,this.percent)],['测试 · '+r.metric,this.fmt(r.score,this.percent)],[r.stability!=null?'稳定性 ARI':'测试基线',this.fmt(r.stability??r.baseline,this.percent)]]
  },
  charts(){
   const r=this.report,sets=[]
   if(!r)return sets
   const add=(title,rows,pct=false)=>{const points=(rows||[]).map(t=>Array.isArray(t)?{label:t[0],value:t[1]}:t).filter(t=>Number.isFinite(t.value));if(points.length)sets.push({title,points,pct})}
   add('实验进展 · 验证集',this.rows.map(e=>['E'+e.id+' · '+e.family,e.validation]),this.percent)
   add('方案对比 · 验证集',r.comparison,this.percent)
   add(r.task==='cluster'?'分群特征差异':'特征重要性',r.importance)
   add(r.diagnostic_title||'模型诊断',r.diagnostic)
   add('分组统计',r.items?.map(x=>[x.key,x.value]))
   add('字段缺失量',r.fields?.map(f=>[r.frame_columns?.[f.i]??this.profile.fields[f.i]?.name,f.missing]))
   for(const c of r.stats?.charts||[])add(c.title,c.bars)
   add('复验差异',r.stats?.findings?.map(f=>[f.rule,f.validation?.delta]))
   const designs=(this.result.charts||[]).filter(c=>c.ref===this.idx+1&&c.points?.length)
   for(const c of designs.reverse()){
    const i=c.axes?-1:sets.findIndex(s=>!s.axes&&s.points.length===c.points.length&&s.points.every((p,j)=>p.label===c.points[j].label&&p.value===c.points[j].value))
    if(i>=0)sets.splice(i,1)
    sets.unshift({...c,pct:c.view==='comparison'&&this.percent})
   }
   return sets
  },
  chart(){return this.charts[this.view]||this.charts[0]},
  bounds(){
   const axis=k=>{const a=this.chart.points.map(p=>p[k]);return [Math.min(...a),Math.max(...a)]}
   const [l,r]=axis('x'),[b,t]=axis('value')
   return {l,r,b,t,x:n=>60+480*(r===l?.5:(n-l)/(r-l)),y:n=>245-210*(b===t?.5:(n-b)/(t-b))}
  },
  scale(){const v=(this.chart?.points||[]).map(p=>p.value),lo=Math.min(0,...v),hi=Math.max(0,...v);return n=>100*(n-lo)/(hi-lo||1)}
 },
 async mounted(){
   if(!this.attachment)return
   this.lock(true)
   try{
    if(this.attachment.sid){
      this.sid=this.attachment.sid
      this.versions=JSON.parse(localStorage.getItem('datapilot:definitions:'+this.sid)||'[]')
      this.meaning=this.versions.at(-1)?.text||''
      const data=await this.refresh()
      const pin=this.attachment.pin
      if(pin){
        this.track(pin.rid);await this.show(pin.rid)
        this.select(pin.view.record);this.view=pin.view.chart;this.style=pin.view.style
        this.focus=pin.view.focus||this.focus;this.control=pin.view.control||this.control
        this.pinned=pin.title
        return
      }
      const last=this.turns.at(-1)
      const prior=this.turns.filter(t=>t.status==='succeeded').at(-1)
      if(last?.failure_report||last?.status==='failed'){this.showFailure(last);return}
      if(prior&&!['queued','running','needs_input'].includes(last.status)){this.track(prior.id);await this.show(prior.id)}
      if(last&&['queued','running','needs_input'].includes(last.status)){this.pending=last.question;await this.follow(last.id)}
    }else{
      const form=new FormData();form.append('file',this.file)
      const data=await this.request('/tables/sessions',form)
      this.sid=data.session_id;this.profile=data.profile
      this.$emit('remember',{sid:this.sid,title:this.file.name})
    }
   }catch(e){this.error=e.message}finally{this.lock(false)}
 },
 beforeUnmount(){this.closed=true;this.stream?.close();this.$emit('lock',false)},
 methods:{
  exportFlow(){
    const link=document.createElement('a')
    link.download='cartscope-flow.json';link.href=URL.createObjectURL(new Blob([JSON.stringify({workflow:this.report.workflow,schema_names:this.report.profile.fields.map(f=>f.name)},null,2)],{type:'application/json'}))
    link.click();setTimeout(()=>URL.revokeObjectURL(link.href),5000)
  },
  rememberMeaning(){
    const key='datapilot:definitions:'+this.sid
    const prior=JSON.parse(localStorage.getItem(key)||'[]')
    prior.push({at:new Date().toISOString(),text:this.meaning})
    localStorage.setItem(key,JSON.stringify(prior.slice(-10)))
    this.versions=prior.slice(-10)
  },
  sources(){return readChats().filter(v=>v.sid!==this.sid)},
  copyFlow(){this.deep=true;this.pane='chat';this.recipe=JSON.stringify({workflow:this.report.workflow,schema_names:this.report.profile.fields.map(f=>f.name)},null,2);this.question='按已有分析流程重新计算'},
  options(){
    if(!this.deep)return null
    const saved=this.recipe.trim()?JSON.parse(this.recipe):{}
    if(this.recipe.trim()&&(!saved.workflow?.length||!Array.isArray(saved.workflow)))throw Error('请填入有效工作流')
    return {limit:this.budget,workflow:saved.workflow||[],schema_names:saved.schema_names||[],semantics:this.meaning,related:this.related,left:this.leftKey,right:this.rightKey,focus:this.branch}
  },
  fmt:displayNumber,
  lock(b){this.busy=b;this.$emit('lock',b||!!this.pause)},
  tail(){this.$nextTick(()=>{const el=this.$refs.feed;if(el)el.scrollTop=el.scrollHeight})},
  async refresh(){const d=await this.request('/tables/sessions/'+this.sid);this.turns=d.turns;this.profile=d.profile;return d},
  track(id){
   this.stream?.close();this.progress=[]
   const stream=this.stream=new EventSource(api+'/runs/'+id+'/events')
   for(const k of Object.keys(eventLabels))stream.addEventListener(k,e=>{
    if(this.stream!==stream)return
    const data=JSON.parse(e.data)
    this.progress.push({label:eventLabels[k],detail:summarizeEvent(k,data)})
    this.tail()
   })
   stream.addEventListener('settled',()=>stream.close())
  },
  async saveFrame(id){
    if(this.saving||this.busy)return
    this.saving=true
    try{
      const saved=await this.request('/tables/sessions/'+this.sid+'/branches/frames/'+this.parent+'/'+id,{})
      this.$root.openChat({sid:saved.id,title:saved.title})
    }catch(e){this.error=e.message}finally{this.saving=false}
  },
  async save(){
    if(this.saving||!this.result)return
    const title=prompt('报告名称（删除原会话时报告也会删除）',this.turns.find(t=>t.id===this.parent)?.question.slice(0,120)||this.file.name)
    if(!title?.trim())return
    this.saving=true
    try{
      await this.request('/tables/sessions/'+this.sid+'/results/'+this.parent+'/save',{title:title.trim(),record:this.idx,chart:this.view,style:this.style,focus:this.focus,control:this.control})
      this.pinned=title.trim();await this.$root.refreshPins()
    }catch(e){this.error=e.message}finally{this.saving=false}
  },
  async retry(t){
    if(this.busy||this.pause||!confirm('允许继续使用原模型（'+(t.local_9b?'本机模型':t.connection_id?this.$root.cfg.connections?.find(x=>x.id===t.connection_id)?.model||'已失效的临时连接':'配置模型')+'）处理本轮问题和摘要？'+(t.checkpoint?'已完成的实验方案可能需要重新拟合。':'将从头开始。')))return
    this.lock(true);this.error='';this.pane='chat'
    try{
      const r=await this.request('/runs/'+t.id+'/retry',{})
      this.pending=t.question;this.result=null;this.parent='';await this.follow(r.run_id)
    }catch(e){this.error=e.message}finally{this.lock(false)}
  },
  showFailure(t){this.result=null;this.parent='';this.failureTurn=t;this.pane='report';this.tail();this.$nextTick(()=>{if(this.$refs.paper)this.$refs.paper.scrollTop=0})},
  async show(id){
    this.failureTurn=null
    const d=await this.request('/tables/sessions/'+this.sid+'/results/'+id)
    this.parent=id;this.result=d;this.branch=0;
    if(d.records[d.main-1].report.task==='explore'){this.deep=true;if(!this.versions.length)this.meaning=d.records[d.main-1].report.confirmed||''}
    this.select(d.main-1);this.pane='report';this.tail()
  },
  select(i){this.idx=i;this.frameVersion=this.result?.records[i]?.preparation?.frame||0;this.staticLookup=false;this.pinned=''
    const best=this.rows.find(e=>this.report.winner?.startsWith('E'+e.id+' '))||this.rows.at(-1)
    this.focus=best?.id||0;this.control=best?.based_on||this.rows.find(e=>e.id!==this.focus)?.id||0;this.view=0;this.style=this.charts[0]?.style||'bar';this.$nextTick(()=>{if(this.$refs.paper)this.$refs.paper.scrollTop=0})},
  async open(id){if(this.busy||this.pause)return;this.lock(true);this.error=''
    try{this.track(id);await this.show(id)}catch(e){this.error=e.message}finally{this.lock(false)}},
  async follow(id){
   this.failureTurn=null;this.job=id;this.track(id)
   while(!this.closed){
    const run=await this.request('/runs/'+id);this.state=run.status
    if(['queued','running'].includes(run.status)){await new Promise(r=>setTimeout(r,700));continue}
    await this.refresh()
    if(run.status==='needs_input'){this.pause=run;return}
    this.job='';this.pending=''
    if(run.status==='succeeded'){await this.show(id);this.question='';return}
    if(run.failure_report||run.status==='failed'){
      this.showFailure(this.turns.find(t=>t.id===id)||{id,question:this.question,failure_report:run.failure_report});return
    }
    throw Error(run.error||'本轮分析已停止')
   }
  },
  async send(choice){
   if(this.busy||!this.sid||(!this.pause&&(!this.question.trim()||(!this.offlineFlow&&!this.allow))))return
   this.lock(true);this.error='';this.pane='chat'
   try{
    const r=this.pause?await this.request('/runs/'+this.job+'/resume',{revision:this.pause.revision,choice}):
      await this.request('/runs',{session_id:this.sid,parent_turn_id:this.parent||null,parent_record:this.parent?this.idx+1:null,question:this.question.trim(),allow_hosted:!this.offlineFlow,local_9b:this.local,connection_id:this.offlineFlow||this.local?"":this.provider,frame_version:this.deep?null:this.frameVersion,static_lookup:!this.deep&&this.staticLookup,auxiliary:this.deep?[]:this.auxiliary,allow_code:this.allowCode&&!this.deep,explore:this.options()})
    this.recipe='';this.auxiliary=[];this.staticLookup=false;this.frameVersion=0;this.allowCode=false;this.pending=this.pending||this.question;this.pause=null;this.allow=false;this.result=null;this.parent=''
    await this.follow(r.run_id)
   }catch(e){this.error=e.message}finally{this.lock(false)}
  },
  async cancel(){try{await this.request('/runs/'+this.job+'/cancel',{});if(this.pause){this.pause=null;this.job='';this.pending='';this.lock(false);await this.refresh();const t=this.turns.at(-1);if(t?.failure_report)this.showFailure(t)}}catch(e){this.error=e.message}},
  async remove(){if(!confirm('删除本表和本表的分析记录？已生成的分支数据会保留，但依赖本表的配方将无法重新计算或打包。'))return
   try{await this.request('/tables/sessions/'+this.sid,null,'DELETE');localStorage.removeItem('datapilot:definitions:'+this.sid);this.$emit('forget',this.sid)}catch(e){this.error=e.message}},
  download(){
   const url=URL.createObjectURL(new Blob([JSON.stringify(this.result,null,2)],{type:'application/json'}))
   const link=document.createElement('a');link.href=url;link.download='CartScope-'+this.parent+'.json';link.click();setTimeout(()=>URL.revokeObjectURL(url),1000)
  }
 },

template:`<section class="studio pilot" :class="'pane-'+pane">
<div class="mobile-panes segments"><button :class="{on:pane==='chat'}" @click="pane='chat'">分析对话</button><button :class="{on:pane==='report'}" @click="pane='report'">分析报告</button></div>
<section class="conversation">
<div v-if="sid" class="slot-head"><strong>分析对话</strong><button v-if="sid" :disabled="busy||!!pause" @click="remove">删除会话</button></div>
<div class="feed" ref="feed">
<div v-if="!turns.length&&!pending" class="intro"><span class="bot"><glyph name="ai"></glyph></span><h3>{{sid?'想从这份数据中了解什么？':'从一份表格开始'}}</h3>
<p>{{sid?'输入问题，或选择下方的分析选项。':'拖入 CSV 或 Excel，副本保存在本机。'}}</p>
<button v-if="!sid" class="primary" :disabled="busy" @click="$root.$refs.file.click()">{{busy?'正在读取…':'选择表格'}}</button></div>
<button class="turn" v-for="t in turns" :key="t.id" :class="{picked:t.id===parent}" :disabled="busy||!!pause||(!t.failure_report&&!['succeeded','failed'].includes(t.status))" @click="(t.failure_report||t.status==='failed')?showFailure(t):open(t.id)">{{t.question}}<small>{{t.id===parent?'当前报告':t.status==='succeeded'?'查看报告 ↗':(t.failure_report||t.status==='failed')?'查看未完成报告 ↗':eventLabels[t.status]||t.status}}</small></button>
<button v-for="t in recoverable" :disabled="busy||!!pause" @click="retry(t)">{{t.checkpoint?'恢复实验':'重新运行'}} · {{t.question.slice(0,18)}}</button>
<p v-if="pending&&turns.at(-1)?.id!==job" class="turn">{{pending}}</p>
<ol aria-live="polite"><li v-for="p in progress"><b>{{p.label}}</b> {{p.detail}}</li></ol>
<p v-if="busy"><span class="loader"></span> {{job?'正在分析…':'正在读取…'}}</p>
<div v-if="pause"><p>{{pause.question}}</p><button v-for="v in pause.options" :disabled="busy" @click="send(v)">{{v}}</button></div>
</div>
<div class="compose"><p role="alert" v-if="error">{{error}}</p>
<button v-if="job" @click="cancel">停止分析</button>
<template v-if="!pause&&!busy">
<div class="analysis-options"><button v-if="sid" class="attach" @click="$root.$refs.file.click()">{{file.name}} · 更换表格</button>
<label><input type="checkbox" v-model="deep" @change="allow=false"> 深度探索</label>
<label v-if="!deep"><input type="checkbox" v-model="allowCode"> 允许隔离 Python 计算（仅数值列）</label></div>
<label v-if="!deep&&parent&&Object.keys(result?.frames||{}).length">追问数据
<select v-model.number="frameVersion" @change="auxiliary=[];staticLookup=false"><option :value="0">原始主表</option><option v-for="(v,id) in result.frames" :value="Number(id)">V{{id}} · {{v.purpose}}</option></select></label>
<label v-if="!deep&&(auxiliary.length||frameVersion)"><input type="checkbox" v-model="staticLookup"> 确认本轮关联辅表在预测前已知，且不含未来信息或目标结果，允许用于训练</label>
<details v-if="!deep&&sid&&!frameVersion&&sources().length"><summary>本轮关联辅表 · {{auxiliary.length}} / 4</summary>
<p>从已上传的会话选择，允许模型读取字段概况并在本地关联。</p>
<label v-for="s in sources()" :key="s.sid"><input type="checkbox" v-model="auxiliary" :value="s.sid" :disabled="auxiliary.length>=4&&!auxiliary.includes(s.sid)"> {{s.title}}</label></details>

<details v-if="deep"><summary>分析预算、业务口径与流程</summary>
<select v-model.number="budget"><option :value="6">快速 · 6 节点</option><option :value="15">标准 · 15 节点</option><option :value="30">深入 · 30 节点</option></select>
<textarea maxlength="800" placeholder="本会话确认的字段解释与业务规则，可保存最近10版，不要填写隐私" v-model="meaning"></textarea>
<button :disabled="!sid" @click="rememberMeaning">确认并保存口径</button><select v-if="versions.length" @change="meaning=$event.target.value"><option disabled selected>恢复历史版本</option><option v-for="v in versions" :value="v.text">{{v.at.slice(0,16)}} · {{v.text.slice(0,12)}}</option></select>
<select v-model="related"><option value="">不关联其他表</option><option v-for="s in sources()" :value="s.sid">{{s.title}}</option></select>
<div v-if="related"><input v-model="leftKey" placeholder="本表列，均空自动匹配"><input v-model="rightKey" placeholder="右表唯一键"></div>
<textarea v-model="recipe" placeholder="可粘贴已保存流程 JSON；留空由模型自主规划"></textarea>
<small>填写流程后只按步骤重算，忽略提问中的新指令。关联表字段和确认口径也随授权发送。</small></details>
<textarea v-model="question" @keydown.ctrl.enter.prevent="send()" :placeholder="parent?'输入新问题，或说明想继续哪条建议…':'例如，哪些因素与访客下单有关？'"></textarea>

<div class="actions"><small v-if="offlineFlow">本地重算，不调用模型</small><div class="consent" v-else><label><input type="checkbox" v-model="allow"> 本轮授权 {{modelLabel}} 接收分析上下文</label><details><summary>发送范围</summary><p>包括问题、字段、摘要与匹配案例。{{local?'':'开启向量检索时，问题也会发给向量模型。'}}</p></details></div>
<div class="run-controls"><model-picker v-if="!offlineFlow" table="table" :value="provider" @change="provider=$event;allow=false;$root.chooseProvider(local?'':provider)"></model-picker><button class="primary" :disabled="!sid||(!allow&&!offlineFlow)||!question.trim()" @click="send()">运行分析 ↗</button></div></div>
</template></div></section>
<section class="paper"><div class="slot-head"><strong>分析报告</strong><button @click="pane='chat'">返回对话</button><div v-if="result" class="actions"><button :disabled="saving||busy" @click="save">保存报告</button><button @click="download">导出 JSON</button></div></div>
<div class="paper-scroll" ref="paper">
<branch-editor v-if="sid" :key="sid" :sid="sid" :request="request" :question="question" :local="local" :run="parent" :disabled="busy||!!pause"></branch-editor>
<failure-report v-if="failureTurn" :turn="failureTurn"></failure-report>
<div v-else-if="!report" class="waiting"><svg width="84" height="62" viewBox="0 0 84 62"><path d="M10 55V39M30 55V24M50 55V33M70 55V9" stroke="#63b7ac" stroke-width="10" stroke-linecap="round"/></svg>
<h2>{{pause?'等待补充信息':busy?'正在处理数据':'暂无分析报告'}}</h2><p>分析完成后可查看指标、图表和证据。</p></div>
<template v-else>
<details v-if="result.verification?.coverage?.length">
<summary>分析条件与证据</summary>
<p v-for="(item, idx) in result.verification.coverage" :key="idx">{{item.goal}} · {{item.ref ? '结果 #' + item.ref : '未验证'}} — {{item.basis}}</p>
</details>
<div role="status" v-if="result.verification?.partial"><strong>部分完成</strong>
<template v-for="goal in result.verification.goals"><p v-if="goal.state==='supported'">已核验 · {{goal.objective}}<br>{{goal.basis}}</p></template>
<p v-if="!result.verification.issues?.length">{{result.method}}</p>
<section class="gap-detail" v-for="item in result.verification.issues" :key="item.goal">
 <b>{{item.goal}}</b><p>{{item.reason}}</p><p>下一步 · {{item.next_step}}</p>
</section>
<ul v-if="!result.verification.issues?.length"><li v-for="gap in result.verification.gaps" :key="gap">尚未核验 · {{gap}}</li></ul></div>
<p v-if="pinned">已保存 · {{pinned}}</p>
<div class="actions" v-if="result.records.length>1"><button v-for="(rec,i) in result.records" :class="{primary:i===idx}" @click="select(i)">{{labels[rec.report.task]||rec.report.task}}</button></div>
<h2>{{labels[report.task]||report.task}} {{report.metric||''}}</h2>
<p>{{turns.find(t=>t.id===parent)?.question}}</p>
<section v-if="result.synthesis"><h3>综合发现</h3><article v-for="s in result.synthesis.sections"><button @click="select(s.ref-1)">证据 #{{s.ref}} · V{{s.frame}}</button> <b>{{s.title}}</b><p>{{s.interpretation}}</p><ul v-if="s.evidence"><li v-for="e in s.evidence" :key="e.id"><button :title="e.source" @click="select(e.ref-1)">{{e.id}}</button> {{e.text}}</li></ul><ul v-else><li v-for="fact in s.facts">{{fact}}</li></ul></article><p>{{result.synthesis.limitation}}</p></section>
<details v-if="report.frame_training" open><summary>派生表训练 · V{{report.frame_training.frame}}</summary>
<p>先切分原表，用 {{report.frame_training.fit_rows}} 行训练样本拟合。{{report.frame_training.static_lookup?'含用户确认的静态辅表。':''}}</p>
<p v-for="f in report.frame_training.fitted">{{f.column}} · {{f.groups}} 个训练组 · {{f.unseen}} 行未匹配</p></details>
<details v-if="result.frames&&Object.keys(result.frames).length"><summary>数据变换 · 当前版本 V{{result.records[idx].preparation?.frame||0}}</summary>
<article v-for="(v,id) in result.frames" :key="id">
<b>V{{v.parent}} → V{{id}} · {{v.purpose}}</b>
<p v-for="s in v.audit">{{s.op}} · 表 {{s.table}} · {{s.before}} → {{s.after}} 行 <span v-if="s.matched!=null">匹配 {{s.matched}} 行</span><span v-if="s.zero_denominator"> · 零分母 {{s.zero_denominator}}</span>
<span v-for="(label,k) in s.pivot_labels"> · {{k}} = {{label}}</span></p>
<button :disabled="saving||busy" @click="saveFrame(id)">保存 V{{id}} 为新表并继续分析</button>
<details><summary>查看完整配方</summary><pre>{{JSON.stringify(v.steps,null,2)}}</pre></details></article></details>
<details v-if="report.task==='python'" open><summary>核对计算依据 · 结果未独立验证</summary>
<p>{{report.purpose}}</p><p>输入列（依次） {{report.columns.map(i=>report.frame_columns?.[i]??profile.fields[i]?.name).join('、')}}</p><p v-for="(n,k) in report.methods">{{k}} × {{n}}</p><pre>{{report.code}}</pre></details>
<template v-if="report.task==='explore'">
<details><summary>字段质量与关联依据</summary><pre>{{JSON.stringify({profile:report.profile,lineage:report.lineage},null,2)}}</pre></details>
<p>{{report.grain}} · {{report.profile.rows}} 行 · 重复 {{report.profile.duplicates}} 行</p>
<section class="plot"><h3>发现与证据</h3>
<p v-if="report.discovery">探索样本 {{report.discovery.train}} 行 · 留出 {{report.discovery.holdout}} 行 · 候选关系 {{report.discovery.candidates}} 组。按当前行序切分，组别在探索集锁定。</p>
<p v-if="!report.findings.length">尚无可验证的发现，请检查分支与数据质量。</p>
<p v-for="f in report.findings"><button @click="branch=f.ref">#{{f.ref}}</button> {{f.text}}</p>
<small>探索性结果不能说明因果。多重检验校正未消除自适应选题偏差。</small></section>
<section class="plot"><div class="actions"><strong>分析路径</strong><button @click="tree=!tree">{{tree?'按时间':'按分支'}}</button><button @click="bars=!bars">{{bars?'查看表格':'查看图表'}}</button></div>
<article v-for="v in pathways" :key="v.n.id" :style="{marginLeft:Math.min(v.depth,5)*14+'px',borderLeft:'2px solid '+(v.n.closed?'#aaa':'#118780'),padding:'8px 12px'}">
<button :class="{primary:branch===v.n.id}" @click="branch=branch===v.n.id?0:v.n.id">#{{v.n.id}} {{v.n.step.op}} · {{v.n.closed?'剪枝':v.n.status==='ok'?'完成':'未通过'}}</button>
<p>{{v.n.step.why}}</p><template v-if="v.n.step.alternative"><p>其他解释 · {{v.n.step.alternative}}</p><p>反证条件 · {{v.n.step.falsifier}}</p><strong>{{v.n.result.verdict}}</strong></template><small>{{v.n.result.issue||v.n.result.method}} {{v.n.result.cutoff}}</small>
<div v-if="branch===v.n.id">
<p v-if="v.n.result.check">实际样本 · 探索 {{v.n.result.initial.n}}，留出 {{v.n.result.check.n}}。按同一批假设进行 Holm 校正。</p>
<table v-if="v.n.result.check?.means"><thead><tr><th>锁定组别</th><th>留出样本</th><th>均值或比例</th></tr></thead><tbody><tr v-for="(g,j) in v.n.result.spec.groups"><td>{{g}}</td><td>{{v.n.result.check.counts[j]}}</td><td>{{fmt(v.n.result.check.means[j])}}</td></tr></tbody></table>
<table v-if="v.n.result.points"><tbody><tr v-for="pair in v.n.result.points"><td>{{pair[0]}}</td><td v-if="bars" style="width:50%"><div :style="{background:pair[1]<0?'#db8948':'#118780',height:'9px',width:100*Math.abs(pair[1])/Math.max(1e-12,...v.n.result.points.map(p=>Math.abs(p[1])))+'%'}"></div></td><td>{{fmt(pair[1])}}</td></tr></tbody></table>
<details><summary>参数与证据</summary><pre>{{JSON.stringify(v.n,null,2)}}</pre></details>
<button @click="deep=true;pane='chat';question='继续核查上次分析的 #'+v.n.id+' 分支，寻找其他解释'">沿此分支追问</button></div></article>
<p>结束记录 · {{report.stop}}</p><small>规划说明由模型生成，指标与是否入选以节点计算证据为准。</small>
<button :disabled="!report.workflow.length" @click="copyFlow">编辑并复用流程</button><button :disabled="!report.workflow.length" @click="exportFlow">下载流程 JSON</button>
<p v-for="c in report.changes">#{{c.ref}} 相比上次 #{{c.prior}} · {{c.metric}} 变化 {{fmt(c.delta)}}</p></section>
</template>
<p v-if="report.winner"><b>入选方案 · {{report.winner}}</b></p><div class="numbers"><div v-for="c in cards">{{c[0]}}<strong>{{c[1]}}</strong></div></div>
<div v-if="decision?.recall!=null&&report.metric">
<p>测试召回率 {{fmt(decision.recall,true)}} · 精确率 {{fmt(decision.precision,true)}} · 命中 / 选中 {{decision.hits}} / {{decision.selected}}</p>
<p role="alert" v-if="decision.selected===0">本次决策未选中任何样本，精确率无定义。请结合召回率判断模型是否适合业务目标。</p>
<p role="alert" v-else-if="decision.recall===0">未命中正例，请检查分类目标和决策阈值。</p>
</div>
<section class="plot" v-if="report.search?.feature_value">
<h3>原始字段预测价值 · 训练折</h3>
<p>{{report.search.feature_value.diagnosis || report.search.feature_value.reason}} · 诊断拟合 {{report.search.feature_value.fits}} 次</p>
<details v-if="report.search.feature_value.fields?.length"><summary>字段贡献与稳定性</summary>
<p>正值表示移除或打乱后平均精度下降。未验证的字段不作删列判断。</p>
<p v-for="f in report.search.feature_value.fields" :key="f.index">{{f.field}} · 置换损失 {{fmt(f.permutation,true)}} · 删列损失 {{f.drop==null?'未验证':fmt(f.drop,true)}} {{f.drop==null?'':f.wins+'/3 折为正'}}</p>
</details></section>
<section class="plot" v-if="report.recall_constraint">
<p v-if="report.search?.stop_reason">停止依据 · {{report.search.stop_reason}}</p>
<p v-if="report.search?.promotion">选模依据 · {{report.search.promotion.reason}} {{report.search.promotion.reference || ''}}</p>
<details v-if="report.search?.promotion?.checks?.length"><summary>查看基线对照</summary><p v-for="item in report.search.promotion.checks" :key="item.candidate">{{item.candidate}} · 验证增益 {{fmt(item.gain,true)}} · {{item.passed?'通过':item.reasons.join('，')}}</p></details>
<p v-if="report.search?.selection">验证精确率领先方案 {{report.search.selection.leader}} · 通过基线保护与召回筛选后入选 {{report.search.selection.chosen}}</p>
<p v-if="report.recall_constraint.priority">业务偏好 · {{({precision:'优先精确率，同分少触达',contacts:'尽量少触达',robust:'优先保障召回',profit:'最大化净收益',coverage:'优先覆盖'})[report.recall_constraint.priority]}} · 触达 {{decision.selected}} · 误报 {{decision.fp}}</p>
<p v-if="report.recall_constraint.risk">验证正例 {{report.recall_constraint.risk.positives}} · 折间召回标准差 {{fmt(report.recall_constraint.risk.spread,true)}} · 保守估计 {{fmt(report.recall_constraint.risk.lower,true)}} · {{report.recall_constraint.risk.at_risk?'存在跌破下限风险':'已留出召回余量'}}</p>
<details v-if="report.search?.batch && report.search.decisions?.length"><summary>查看决策证据</summary><p v-for="(d,i) in report.search.decisions" :key="i">{{d.citation?.strategy}} {{d.citation?.text || d.reason}}</p></details>
<h3>召回率下限 {{fmt(report.recall_constraint.floor,true)}}</h3>
<p>验证召回率 {{fmt(report.recall_constraint.validation_recall,true)}} · 测试召回率 {{fmt(decision.recall,true)}} · {{report.recall_constraint.test_met?'测试达标':'测试未达标'}}</p>
<p>{{report.conclusion}}</p>
<table><thead><tr><th>实验</th><th>验证精确率</th><th>验证召回率</th><th>阈值</th><th>约束</th></tr></thead>
<tbody><tr v-for="e in rows.filter(t=>t.constraint)"><td>E{{e.id}}</td><td>{{fmt(e.constraint.precision,true)}}</td><td>{{fmt(e.constraint.recall,true)}}</td><td>{{fmt(e.constraint.threshold)}}</td><td>{{e.constraint.met?'达标':'不参与选模'}}</td></tr></tbody></table>
</section>
<section class="plot" v-if="report.search?.batch">
<h3>实验预算与组合搜索</h3>
<p v-if="report.search.field_audit?.some(f=>!f.arithmetic)">禁止算术组合的字段 · {{report.search.field_audit.filter(f=>!f.arithmetic).map(f=>f.field).join('、')}}</p>
<p>轮次 {{report.search.rounds.length}} / {{report.search.limits.rounds}} · 组合 {{report.search.groups.length}} / {{report.search.limits.groups}} · 拟合 {{report.search.fits}} / {{report.search.limits.fits}}</p>
<p>计算 {{Number(report.search.ml_seconds).toFixed(1)}} / {{report.search.limits.seconds}} 秒 · 独立验证 {{report.search.experiments.length}} / {{report.search.limits.validation}} 组</p>
<details><summary>训练集三折搜索记录</summary>
<table><thead><tr><th>方案</th><th>模型</th><th>新增特征编号</th><th>折外得分</th><th>优于基线折数</th></tr></thead>
<tbody><tr v-for="g in report.search.groups" :key="g.id"><td>G{{g.id}}</td><td>{{g.family}}</td><td>{{g.ids.join('、')||'基线'}}</td><td>{{fmt(g.cv)}}</td><td>{{g.ids.length&&g.stability?g.stability.wins+'/3':'—'}}</td></tr></tbody></table>
<p v-for="f in report.search.pool">#{{f.candidate}} · {{report.search.numeric_fields[f.left]}} {{({ratio:'÷',product:'×',difference:'−'})[f.op]}} {{report.search.numeric_fields[f.right]}}</p>
</details></section>
<section class="plot" v-if="report.search?.ablations?.length">
<h3>{{report.search.batch?'业务特征 · 组合对照':'业务特征 · 单变量对照'}}</h3>
<article v-for="a in report.search.ablations">
<div v-for="r in report.search.recipes[a.id]">
<strong>E{{a.id}} · {{r.meaning.name}} · {{a.source==="agent"?"Agent 提出":a.source==="system"?"系统恢复方案":"历史方案"}}</strong>
<p>{{r.left}} {{({ratio:'÷',product:'×',difference:'−'})[r.op]}} {{r.right}}</p>
<p v-if="!report.search.batch">业务假设 · {{r.meaning.hypothesis}}</p>
</div><p v-if="report.search.batch">组合假设 · {{report.search.recipes[a.id][0].meaning.hypothesis}}</p>
<p>对比 E{{a.control}} · 验证{{report.metric}}变化 {{fmt(a.gain*(percent?100:1))}}{{percent?' 个百分点':''}} · 误报变化 {{a.delta_fp}} · 漏报变化 {{a.delta_fn}}</p>
<b>{{!a.meets_floor?'召回未达标':a.improved?'本次验证有提升':'本次未观察到提升'}}</b>
</article></section>
<section class="plot" v-if="current">
<div class="actions"><strong>验证集对照</strong>
<select v-model="focus" aria-label="实验方案"><option v-for="e in rows" :value="e.id">E{{e.id}} · {{e.family}}</option></select>
<template v-if="rows.length>1">对比<select aria-label="参照实验" v-model="control"><option v-for="e in rows" :value="e.id">E{{e.id}} · {{e.family}}</option></select></template></div>
<p v-if="reference&&focus!==control&&current.validation!=null&&reference.validation!=null">
{{report.metric}} · E{{focus}} 相对 E{{control}} {{current.validation>=reference.validation?'增加':'减少'}}
{{fmt(Math.abs(current.validation-reference.validation)*(percent?100:1))}}{{percent?' 个百分点':''}} · {{report.higher?'越高越好':'越低越好'}}</p>
<p v-else-if="reference&&focus===control">请选择不同实验进行比较。</p>
<div v-for="e in [current,reference].filter((v,i)=>v&&(!i||focus!==control))" :key="e.id">
<details><summary>E{{e.id}} · {{e.model||e.family}} · {{fmt(e.validation,percent)}} · 查看依据</summary>
<p>{{e.plan}} <button v-if="e.based_on" @click="control=e.based_on">对比来源 E{{e.based_on}}</button></p>
<p>分区依据 · {{report.split}}</p>
<p>训练折得分（{{e.cv_metric||report.metric}}） · {{e.fold_scores?.map(v=>fmt(v,percent)).join(' / ')||'未记录'}}</p>
<p>实验指纹 · {{e.fingerprint}}</p>
<pre>{{JSON.stringify({run:parent,version:result.version,record:idx+1,experiment:e,recipes:report.search.recipes?.[e.id]},null,2)}}</pre></details>
</div></section>
<section v-if="chart" class="plot">
<div class="actions"><select v-model="view" @change="style=charts[$event.target.selectedIndex]?.style||'bar'" aria-label="图表内容"><option v-for="(c,i) in charts" :value="i">{{c.title}}</option></select>
<button v-for="(label,s) in chart.axes?{[chart.style]:'图形',table:'数据表'}:{bar:'条形图',dot:'点图',line:'折线',table:'数据表'}" :class="{primary:style===s}" @click="style=s">{{label}}</button></div>
<p v-if="chart.rationale">证据 #{{chart.ref}} · {{chart.rationale}}</p>
<div v-if="chart.axes" class="dp-science">
<p>{{chart.axes.join(' · ')}} ｜ 完整样本 {{chart.used}} · 排除 {{chart.omitted}} 行</p>
<p v-if="chart.review?.overlapping_points">展示样本中有 {{chart.review.overlapping_points}} 个点与其他点重叠，点数不代表频数。</p>
<p v-if="chart.review?.empty_bins">有 {{chart.review.empty_bins}} 个空区间，可追问调整分箱数。</p>
<table v-if="style==='table'"><thead><tr><th>{{chart.style==='scatter'?chart.axes[0]:'项目'}}</th><th>{{chart.style==='scatter'?chart.axes[1]:'数值'}}</th></tr></thead>
<tbody><tr v-for="p in chart.points"><td>{{p.label}}</td><td>{{p.value}}</td></tr></tbody></table>
<template v-else-if="chart.style==='heatmap'">
<small>{{chart.plan.method}} · 橙色 −1　白色 0　青色 +1</small>
<table><thead><tr><th></th><th v-for="a in chart.axes">{{a}}</th></tr></thead><tbody>
<tr v-for="(a,i) in chart.axes"><th>{{a}}</th><td v-for="p in chart.points.filter(p=>p.i===i)" :title="p.label+' '+p.value" :style="{background:'rgba('+(p.value<0?'222,117,55,':'17,137,132,')+Math.abs(p.value)*.65+')'}">{{p.value.toFixed(2)}}</td></tr>
</tbody></table></template>
<template v-else-if="chart.style==='scatter'">
<svg viewBox="0 0 600 310" role="img" :aria-label="chart.title">
<path d="M60 35 V245 H540" fill="none" stroke="#94aaa9"/>
<g font-size="12" fill="#486265"><text x="60" y="20">{{chart.axes[1]}}</text><text x="300" y="290" text-anchor="middle">{{chart.axes[0]}}</text>
<text x="60" y="265">{{fmt(bounds.l)}}</text><text x="540" y="265" text-anchor="end">{{fmt(bounds.r)}}</text>
<text x="55" y="40" text-anchor="end">{{fmt(bounds.t)}}</text><text x="55" y="245" text-anchor="end">{{fmt(bounds.b)}}</text></g>
<circle v-for="p in chart.points" :cx="bounds.x(p.x)" :cy="bounds.y(p.value)" r="4" fill="#118780" opacity=".65"><title>{{p.x}} · {{p.value}}</title></circle></svg>
<small>展示 {{chart.points.length}} / {{chart.used}} 个点 · 悬停查看坐标</small></template>
<template v-else><small>分箱频数 · 悬停查看区间</small>
<svg viewBox="0 0 600 245" role="img" :aria-label="chart.title"><g v-for="(p,i) in chart.points" :transform="'translate('+(10+i*580/chart.points.length)+',0)'">
<rect :width="580/chart.points.length-1" :y="215-scale(p.value)*1.9" :height="scale(p.value)*1.9" fill="#118780"><title>{{p.label}} · {{p.value}}</title></rect>
<text v-if="chart.points.length<=16" :y="210-scale(p.value)*1.9" font-size="11">{{p.value}}</text></g>
<text x="10" y="235">{{chart.points[0].low}}</text><text x="590" y="235" text-anchor="end">{{chart.points.at(-1).high}}</text></svg></template>
</div>
<div v-else-if="style==='line'||style==='dot'"  class="dp-series">
<svg viewBox="0 0 600 195" role="img" :aria-label="chart.title">
<path v-for="v in [0,1,2,3,4]" :d="'M22 '+(15+v*40)+' H578'" stroke="#dbe5e7"/>
<path :d="'M22 '+(175-scale(0)*1.6)+' H578'" stroke="#94aaa9"/>
<polyline v-if="style==='line'" fill="none" stroke="#127e77" stroke-width="2" :points="chart.points.map((p,i)=>[22+556*i/Math.max(1,chart.points.length-1),175-scale(p.value)*1.6].join(',')).join(' ')"/>
<circle v-for="(p,i) in chart.points" :cx="22+556*i/Math.max(1,chart.points.length-1)" :cy="175-scale(p.value)*1.6" r="4" fill="#127e77"><title>{{p.label}} · {{fmt(p.value,chart.pct)}}</title></circle>
</svg><small>{{chart.points[0].label}} → {{chart.points.at(-1).label}} · 按当前结果顺序 · 悬停查看数值</small>
</div>
<div v-else-if="style==='bar'" class="bars"><div v-for="p in chart.points"><span>{{p.label}}</span><i><em :style="{left:Math.min(scale(0),scale(p.value))+'%',width:Math.abs(scale(0)-scale(p.value))+'%',background:p.value<0?'#db8361':''}"></em></i><b>{{fmt(p.value,chart.pct)}}</b></div></div>
<table v-else><thead><tr><th>项目</th><th>数值</th></tr></thead><tbody><tr v-for="p in chart.points"><td>{{p.label}}</td><td>{{p.value}}</td></tr></tbody></table>
</section>
<section v-if="report.search?.class_audit" class="plot">
<h3>分类质量自检 · 验证集</h3>
<p>正类 {{report.search.class_audit.positive}} · {{report.search.class_audit.validation_positive}} / {{report.search.class_audit.validation_rows}} · 多数类准确率 {{fmt(report.search.class_audit.majority_accuracy,true)}}</p>
<p>统一选模指标 {{report.metric}} · {{report.search.metric_choices?.length?'Agent 根据验证反馈选择':'沿用默认指标'}} · 阈值来自训练集折外预测</p>
<table><thead><tr><th>实验</th><th>阈值目标</th><th>准确率</th><th>召回率</th><th>精确率</th><th>Macro F1</th></tr></thead>
<tbody><template v-for="row in rows"><tr v-for="(q,k) in row.quality"><td>E{{row.id}}</td><td>{{k==='accuracy'?'准确率':'Macro F1'}}</td><td>{{fmt(q.accuracy,true)}}</td><td :style="{color:q.zero_recall?'#ab3423':''}">{{fmt(q.recall,true)}}</td><td>{{fmt(q.precision,true)}}</td><td>{{fmt(q.macro_f1,true)}}</td></tr></template></tbody></table>
<p v-if="decision">测试准确率 {{fmt(decision.accuracy,true)}} · 漏报 {{decision.missed}} · 误报 {{decision.fp}}</p>
</section>
<section v-if="rows.some(e=>e.errors)" class="plot">
<h3>错误样本分析 · 验证集</h3>
<p>按{{report.search.search_metric||report.metric}}策略划分。正值表示错误组取值偏大，负值表示偏小。差异反映相关性。</p>
<details v-for="e in rows.filter(row=>row.errors)" :key="e.id" :open="e.id===1">
<summary>E{{e.id}} · {{e.family}} · 误报 {{e.errors.fp.errors}} · 漏报 {{e.errors.fn.errors}}</summary>
<p v-for="r in report.search.recipes?.[e.id]">基于 E{{e.based_on}} 构造 {{r.left}} {{({ratio:'÷',product:'×',difference:'−'})[r.op]}} {{r.right}}</p>
<table><thead><tr><th>对照</th><th>字段</th><th>有效错误数</th><th>错误组中位数</th><th>正确组中位数</th><th>秩相关效应</th></tr></thead>
<tbody><template v-for="(g,k) in e.errors"><tr v-for="s in g.signals"><td>{{k==='fp'?'误报 / 正确负例':'漏报 / 正确正例'}}</td><td>{{report.search.numeric_fields[s.field]}}</td><td>{{s.support}}</td><td>{{fmt(s.error_median)}}</td><td>{{fmt(s.correct_median)}}</td><td>{{fmt(s.effect)}}</td></tr></template></tbody></table></details>
<table v-if="report.error_comparison"><thead><tr><th>测试集对照</th><th>方案</th><th>召回率</th><th>精确率</th></tr></thead>
<tbody><tr v-for="(arm,k) in report.error_comparison"><td>{{k==='plain'?'未加交互':'增加交互'}}</td><td>{{arm.name}}</td><td>{{fmt(arm.test.recall,true)}}</td><td>{{fmt(arm.test.precision,true)}}</td></tr></tbody></table>
</section>
<section v-if="rows.length" class="plot"><h3>实验对比 · 验证集</h3>
<table><thead><tr><th>编号</th><th>模型</th><th>特征</th><th>调参</th><th>验证值</th><th>增益</th><th>耗时（秒）</th></tr></thead>
<tbody><tr v-for="e in rows"><td><button @click="focus=e.id;control=e.based_on||rows.find(t=>t.id!==focus)?.id||0">E{{e.id}}</button></td><td>{{e.family}}</td><td>{{e.features==='screen'?'筛选':e.features==='base'?'基础':e.features}}</td><td>{{e.tune?'是':'否'}}</td><td>{{fmt(e.validation,percent)}}</td><td>{{fmt(e.gain,percent)}}</td><td>{{fmt(e.seconds)}}</td></tr></tbody></table><p v-for="e in rows" :key="e.id"><b>E{{e.id}}</b> {{e.plan}} <small v-if="e.based_on">依据 E{{e.based_on}}</small></p></section>
<details v-if="profile?.proposal&&['classification','regression','cluster','stats'].includes(report.task)" open><summary>分析详情</summary>
<adaptive-panel :key="parent+'-'+idx" :profile="profile" :roles="profile.fields.map(f=>f.role)" :file="file" :agent-report="report" :request="request"></adaptive-panel></details>
<details><summary>查看本次分析的原始证据与校验记录</summary><pre>{{JSON.stringify({record:result.records[idx],verification:result.verification},null,2)}}</pre></details>
<section v-if="result.synthesis?.suggestions?.length" class="next-questions">
<h3>值得继续探索的问题</h3>
<p>本轮分析已结束。以下方案尚未执行，如需继续，请在对话框输入新的分析要求。</p>
<article v-for="(idea,n) in result.synthesis.suggestions" :key="n">
<strong>{{n+1}}. {{idea.question}}</strong>
<p>{{idea.motivation}} <small>依据 #{{idea.ref}}</small></p>
<p><b>建议方法</b>　{{idea.plan}}</p>
</article></section>
</template></div></section></section>`,
 watch:{sid(){this.auxiliary=[]},question(q){if(!this.sid)this.$root.question=q}}
}

