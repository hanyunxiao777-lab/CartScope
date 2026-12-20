const tableExplorer={
 components:{AdaptivePanel:window.AdaptivePanel||{template:'<span></span>'},DiscoveryPanel:window.DiscoveryPanel||{template:'<p>请启动新版服务后刷新。</p>'}},
 props:['file','request'],
 data:()=>({question:'',hosted:false,note:'',profile:null,roles:[],metric:-1,group:-1,op:'count',period:'month',result:null,loading:false,error:''}),
 computed:{
  fields(){return this.profile?.fields||[]},
  metrics(){return this.fields.map((f,i)=>i).filter(i=>['金额','数值'].includes(this.roles[i]))},
  groups(){return this.fields.map((f,i)=>i).filter(i=>['时间','类别'].includes(this.roles[i]))},
  time(){return this.roles[this.group]==='时间'},
  scale(){return Math.max(0,...(this.result?.items||[]).map(x=>Math.abs(x.value)))||1},
  title(){return (this.group<0?'全表':this.fields[this.group].name+(this.time?(this.period==='month'?'按月':'按日'):'分组'))+' · '+(this.op==='count'?'记录数':(this.fields[this.metric]?.name||'请选择指标')+(this.op==='sum'?'合计':'平均值'))}
 },
 mounted(){this.run(true)},
 methods:{
  async plan(){
   if(this.loading||!this.question.trim())return
   this.loading=true;this.error='';this.result=null;this.note=''
   const hosted=this.hosted
   this.hosted=false
   try{
    const fields=this.fields.map((f,i)=>({name:f.name,role:this.roles[i]}))
    const data=await this.request('/tables/plan',{fields,question:this.question,hosted})
    this.metric=data.metric;this.group=data.group;this.op=data.op
    this.period=data.period==='category'?'month':data.period
    this.note=(hosted?'模型规划 · ':'本地解析 · ')+data.reason+' 请核对下方方案再执行。'
   }catch(e){this.error=e.message}finally{this.loading=false}
  },
  recommend(){
   this.note=''
   this.result=null
   const money=this.metrics.filter(i=>this.roles[i]==='金额')
   this.metric=money.length===1?money[0]:this.metrics.length===1?this.metrics[0]:-1
   this.op=money.length?'sum':this.metrics.length?'mean':'count'
   const times=this.groups.filter(i=>this.roles[i]==='时间')
   this.group=times.length===1?times[0]:times.length?-1:this.groups.find(i=>this.fields[i].unique<=50)??-1
  },
  save(){
   try{localStorage.setItem('table:'+this.profile.key,JSON.stringify(this.roles));this.error='已在此浏览器记住该文件的字段角色'}catch{this.error='浏览器未允许本地保存'}
  },
  async run(first){
   this.loading=true;this.error='';this.result=null
   const body=new FormData();body.append('file',this.file)
   if(!first)for(const [key,value] of Object.entries({op:this.op,metric:this.metric,group:this.group,period:this.time?this.period:'category'}))body.append(key,value)
   try{
    const data=await this.request('/tables',body)
    if(!first){this.result=data;return}
    this.profile=data
    let saved
    try{saved=JSON.parse(localStorage.getItem('table:'+data.key))}catch{}
    this.roles=this.fields.map((f,i)=>saved?.[i]||f.role)
    this.recommend()
   }catch(e){this.error=e.message}finally{this.loading=false}
  }
 },
 template:`<div class="explore">
 <p>只读取首张表 · 上限 100 万个数据单元格 · 手动分析临时读取文件，Agent 提问后保留本地会话。</p>
 <p v-if="error" role="status">{{error}}</p>
 <p v-if="loading">正在读取并计算…</p>
 <template v-if="profile">
 <h3>{{profile.rows.toLocaleString()}} 行 · {{fields.length}} 列 · {{profile.duplicates}} 行完全重复</h3>
 <table-conversation :file="file" :roles="roles" :profile="profile" :request="request"></table-conversation>
 <adaptive-panel v-if="profile.proposal" :key="'ml'+JSON.stringify(roles)" :profile="profile" :roles="roles" :file="file" :request="request"></adaptive-panel>
 <discovery-panel v-if="profile.proposal" :key="JSON.stringify(roles)" :profile="profile" :roles="roles" :file="file" :request="request"></discovery-panel>
 <p>重复行保留。请核对自动推断的字段角色，标识列默认不参与分析。</p>
 <div class="schema"><table><thead><tr><th>字段</th><th>分析角色</th><th>缺失</th><th>不同值</th><th>分布</th></tr></thead>
 <tbody><tr v-for="(f,i) in fields"><td>{{f.name}}</td><td><select :aria-label="f.name+'的角色'" v-model="roles[i]" @change="recommend" :disabled="loading||f.role==='空列'"><option v-for="r in ['时间','标识','金额','数值','类别','忽略','空列']" :disabled="r==='空列'">{{r}}</option></select></td><td>{{f.missing}}</td><td>{{f.unique}}</td><td>{{f.detail||'—'}}</td></tr></tbody></table></div>
 <button @click="save">记住字段角色</button>
 <div class="table-ask">
 <h3>向这张表提问</h3>
 <p>支持单列分组、按月或按日统计、求和、平均值和记录数。暂不支持条件筛选。</p>
 <div class="entry"><input aria-label="表格问题" v-model="question" :disabled="loading" maxlength="500" @input="note='';result=null" @keydown.enter.prevent="plan" placeholder="例如，按渠道看平均浏览次数"><button class="primary" :disabled="loading||!question.trim()" @click="plan">生成分析计划</button></div>
 <label v-if="$root.cfg.mode==='hosted'"><input type="checkbox" v-model="hosted" :disabled="loading">仅本次授权模型接收问题、可分析列名及角色。请勿包含敏感信息。</label>
 <p v-if="note">{{note}}</p>
 </div>
 <h3>{{note?'待确认计划':'推荐分析'}} · {{title}}</h3>
 <p v-if="op!=='count'&&metric<0">存在多个候选指标，请选定计算口径。</p>
 <div class="map-grid" @change="result=null">
 <label>分组<select v-model="group" :disabled="loading"><option :value="-1">全表</option><option v-for="i in groups" :value="i">{{fields[i].name}}</option></select></label>
 <label v-if="time">时间粒度（UTC）<select v-model="period" :disabled="loading"><option value="month">月</option><option value="day">日</option></select></label>
 <label>计算方式<select v-model="op" :disabled="loading"><option value="count">记录数</option><option value="sum" :disabled="!metrics.length">求和</option><option value="mean" :disabled="!metrics.length">平均值</option></select></label>
 <label v-if="op!=='count'">指标列<select v-model="metric" :disabled="loading"><option :value="-1">请选择</option><option v-for="i in metrics" :value="i">{{fields[i].name}}</option></select></label>
 </div>
 <button class="primary" :disabled="loading||(op!=='count'&&metric<0)" @click="run(false)">执行表格分析</button>
 <template v-if="result"><h3>{{title}}</h3>
 <p>参与 {{result.used}} 行 · 排除缺失或无效值 {{result.excluded}} 行 · 共 {{result.groups}} 组 {{result.groups>20?(time?'仅显示最近 20 期':'仅显示数值前 20 组'):''}} · 原始单位</p>
 <details v-if="result.sql"><summary>查看 SQL 与计算依据</summary><p>临时表 records · dimension 为 {{result.dimension}} · measure 为 {{result.measure}}。先按所选粒度转换时间，再剔除分组或指标无效的行。时间结果按正序展示。</p><pre style="white-space:pre-wrap">{{result.sql}}</pre></details>
 <div class="explore-row" v-for="x in result.items"><span>{{x.key}}</span><div><div :style="{width:Math.abs(x.value)/scale*100+'%',background:x.value<0?'#c96b49':'#208c82',height:'12px',borderRadius:'3px'}"></div></div><strong>{{x.value.toLocaleString('zh-CN',{maximumSignificantDigits:12})}}</strong></div>
 </template></template></div>`
}
const tableConversation = {
 props:['file','profile','roles','request'],
 components:{AdaptivePanel:window.AdaptivePanel},
 data(){return {sid:'',parent:'',question:'',allow:false,busy:false,turns:[],error:'',pause:null,
   result:null,idx:0,job:'',state:'',snapshot:'',closed:false}},
 computed:{
   source(){return 'datapilot:table:'+this.profile.key},
   record(){return this.result?.records[this.idx]},
   report(){return this.record?.report},
   changed(){return this.sid && this.snapshot!==JSON.stringify(this.roles)}
 },
 async mounted(){
   let sid
   try{sid=localStorage.getItem(this.source)}catch{}
   if(!sid || !/^tab_[a-f0-9]{32}$/.test(sid))return
   this.busy=true
   try{
    const data=await this.request('/tables/sessions/'+sid)
    if(data.version_id!==this.profile.key)return
    this.sid=sid;this.snapshot=JSON.stringify(data.profile.fields.map(f=>f.role));this.turns=data.turns
    const last=data.turns.at(-1)
    const prior=data.turns.filter(t=>t.status==='succeeded').at(-1)
    if(prior)await this.show(prior.id)
    if(last && ['queued','running','needs_input'].includes(last.status))await this.follow(last.id)
   }catch(e){this.error=e.message}finally{this.busy=false}
 },
 beforeUnmount(){this.closed=true},
 methods:{
   async show(id){
    const data=await this.request('/tables/sessions/'+this.sid+'/results/'+id)
    this.result=data;this.parent=id;this.idx=data.main-1
   },
   async follow(id){
    this.job=id
    while(!this.closed){
     const run=await this.request('/runs/'+id)
     this.state=run.status
     if(['queued','running'].includes(run.status)){
      await new Promise(resolve=>setTimeout(resolve,700));continue
     }
     this.turns=(await this.request('/tables/sessions/'+this.sid)).turns
     if(run.status==='needs_input'){this.pause=run;return}
     this.job=''
     if(run.status==='succeeded'){await this.show(id);this.question='';return}
     throw Error(run.error||'分析已停止')
    }
   },
   async send(choice){
    if(this.busy)return
    this.busy=true;this.error=''
    try{
     if(this.pause){
      const r=await this.request('/runs/'+this.job+'/resume',{revision:this.pause.revision,choice})
      this.pause=null
      await this.follow(r.run_id)
      return
     }
     if(!this.sid){
      const form=new FormData()
      const snapshot=JSON.stringify(this.roles)
      form.append('file',this.file);form.append('roles',snapshot);form.append('expected',this.profile.key)
      const data=await this.request('/tables/sessions',form)
      this.sid=data.session_id;this.snapshot=snapshot
      try{localStorage.setItem(this.source,this.sid)}catch{}
     }
     const r=await this.request('/runs',{session_id:this.sid,parent_turn_id:this.parent||null,
       question:this.question,allow_hosted:this.allow})
     this.allow=false
     await this.follow(r.run_id)
    }catch(e){this.error=e.message}finally{this.busy=false}
   },
   async cancel(){
    try{await this.request('/runs/'+this.job+'/cancel',{})
      if(this.pause){this.pause=null;this.job=''}
    }catch(e){this.error=e.message}
   },
   async remove(){
    if(!confirm('删除这份表格的本地会话、源文件副本及全部分析结果？'))return
    try{
     await this.request('/tables/sessions/'+this.sid,null,'DELETE')
     this.sid=this.parent=this.snapshot=this.error=this.job='';this.turns=[];this.result=null;this.pause=null
     try{localStorage.removeItem(this.source)}catch{}
    }catch(e){this.error=e.message}
   }
 },
 template:`<section class="discovery">
 <div class="hero"><h3>表格分析 Agent</h3><small>{{sid?'已绑定版本 '+profile.key.slice(0,10):'自然语言选工具 · 本机计算'}}</small></div>
 <p>首次提问会在本机保存文件副本、字段角色和分析记录。重新选择相同文件可继续追问。</p>
 <div class="actions"><button v-for="t in turns" :disabled="busy||!!pause||t.status!=='succeeded'" :class="{primary:parent===t.id}" @click="show(t.id).catch(e=>error=e.message)">{{t.question.slice(0,36)}}</button></div>
 <template v-if="pause"><p>{{pause.question}}</p><button v-for="v in pause.options" :disabled="busy" @click="send(v)">{{v}}</button></template>
 <template v-else>
 <textarea v-model.trim="question" aria-label="表格 Agent 分析需求" maxlength="1500" rows="3" style="width:100%;padding:12px;resize:vertical" :disabled="busy" placeholder="例如：每行是一次访问。预测是否成交，按时间验证，最多触达 20%，优先覆盖更多购买者。"></textarea>
 <p v-if="!$root.cfg.configured">当前未配置模型密钥。可先使用下方本地自适应分析。</p>
 <label v-else><input type="checkbox" v-model="allow" :disabled="busy">授权本轮及澄清使用模型。发送问题、历史问题与方案、字段名和角色、统计摘要、标准正类提示与模型评估摘要。请勿输入敏感信息。</label>
 <p v-if="changed">当前角色与已保存版本不同。请还原角色或删除旧会话后重新提问。</p>
 <button class="primary" :disabled="busy||!question||!allow||changed||!$root.cfg.configured" @click="send()">{{busy?(state==='running'?'正在调用工具…':'正在处理…'):parent?'继续追问':'让 Agent 分析'}}</button>
 </template>
 <button v-if="job" @click="cancel">取消任务</button>
 <button v-if="sid&&!busy&&!pause" @click="remove">删除表格会话</button>
 <p role="alert" v-if="error">{{error}}</p>
 <template v-if="result">
 <p>{{result.trace.map(t=>t.tool).join(' → ')}}</p>
 <details><summary>查看工具记录与纠错</summary><pre style="white-space:pre-wrap">{{JSON.stringify(result.trace,null,2)}}</pre></details>
 <p v-if="result.method">模型方法说明 · {{result.method}}</p>
 <div class="actions"><button v-for="(r,i) in result.records" :class="{primary:idx===i}" @click="idx=i">#{{i+1}} {{r.report.task}}</button></div>
 <details><summary>分析参数及准备步骤</summary><pre style="white-space:pre-wrap">{{JSON.stringify([record.preparation,record.options],null,2)}}</pre></details>
 <template v-if="report.task==='aggregate'"><p>{{report.dimension}} · {{report.measure}} · {{record.options.op}} · {{report.used}} 行</p><p v-for="x in report.items">{{x.key}}　{{x.value}}</p></template>
 <template v-else-if="report.task==='profile'"><p>{{report.rows}} 行 · 重复 {{report.duplicates}} 行</p><p v-for="f in report.fields">{{profile.fields[f.i].name}} · {{f.role}} · 缺失 {{f.missing}} · 不同值 {{f.unique}}</p></template>
 <template v-else-if="report.task==='features'"><p>分区 {{report.sizes.join(' / ')}}</p><p>{{report.features.join(' · ')}}</p><p v-for="v in report.skipped">{{v}}</p></template>
 <adaptive-panel v-else :key="parent+'-'+idx" :profile="profile" :roles="roles" :file="file" :request="request" :agent-report="report"></adaptive-panel>
 </template></section>`
}
tableExplorer.components.TableConversation=tableConversation

