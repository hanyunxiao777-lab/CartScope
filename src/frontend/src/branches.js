// A reversible data recipe lives alongside the conversation.
window.BranchEditor={
 props:['sid','request','question','local','fields','run','disabled'],
 data(){return {opened:false,hist:0,origin:null,children:[],entries:[],fieldsById:{},related:[],steps:[],title:'',preview:null,busy:false,error:'',baseId:this.sid,goal:'',rounds:0,
 labels:{pivot:'数据透视',add:'两列相加',group_share:'组内占比',group_delta:'偏离组均值',trim:'清理空格',fill:'填补缺失',drop_missing:'剔除空值',unique:'按键去重',number:'转数值',rename:'重命名',month:'提取月份',filter:'筛选',ratio:'比值',difference:'差值',product:'乘积',sum:'分组求和',mean:'分组均值',count:'分组计数',distinct:'分组去重计数',lag:'上次取值',rolling_mean:'历史均值',join:'关联辅表'}}},
 computed:{
  dist(){return this.preview?.distribution?.[this.hist]},
  path(){return '/tables/sessions/'+this.baseId+'/branches'},
  choices(){return readChats().filter(s=>s.sid!==this.baseId)},
  ids(){return [this.baseId,...this.related]},
  draft(){return JSON.stringify({recipe:{steps:this.steps},related:this.related})}
 },
 watch:{draft(){this.preview=null},run(){if(this.opened)this.refresh()}},
 async mounted(){await this.refresh()},
 methods:{
  async refresh(){
   try{
    const path='/tables/sessions/'+this.sid+'/branches'
    const info=await this.request(path)
    this.origin=info.origin;this.children=info.children
    if(this.opened)this.entries=await this.request(path+'/experiments')
   }catch(e){this.error=e.message}
  },
  async loadFields(){
   for(const id of this.ids){
    if(!this.fieldsById[id]){
     const d=await this.request('/tables/sessions/'+id)
     this.fieldsById[id]=d.profile.fields.filter(f=>!['忽略','空列'].includes(f.role)).map(f=>f.name)
    }
   }
  },
  addKey(s){(s.by??=[]).push('');if(s.op==='join')(s.right_by??=[]).push('')},
  cols(n,i){
   let fields=this.fieldsById[this.ids[n]]||[]
   for(const a of this.steps.slice(0,i)){
    if(a.op==='join'&&n===0)fields=fields.concat(this.cols(a.source,this.steps.indexOf(a)).filter(c=>![a.y,...(a.right_by||[])].includes(c)).map(c=>(a.out||'T'+a.source+'_')+c))
    else if((a.source||0)===n&&a.op!=='join'){
     if(['sum','mean','count','distinct'].includes(a.op))fields=[a.x,...(a.by||[]),a.out]
     else if(a.op==='pivot')fields=this.preview?.audit?.[this.steps.indexOf(a)]?.columns||[a.x]
     else if(a.op==='rename')fields=fields.map(c=>c===a.x?a.out:c)
     else if(a.out)fields=[...fields,a.out]
    }
   }
   return fields
  },
  async restore(){
    this.baseId=this.origin.parent;this.related=this.origin.spec.sources.slice(1).map(t=>t.id)
    this.steps=JSON.parse(JSON.stringify(this.origin.spec.recipe.steps))
    this.title=this.origin.spec.title+' · 修订'
    this.preview=null
    try{await this.loadFields()}catch(e){this.error=e.message}
  },
  exportSteps(){
   const a=document.createElement('a')
   a.download='cartscope-recipe.json'
   a.href=URL.createObjectURL(new Blob([JSON.stringify({format:1,sources:this.related.length,steps:this.steps},null,2)],{type:'application/json'}))
   a.click();setTimeout(()=>URL.revokeObjectURL(a.href),5000)
  },
  async importSteps(e){
   const file=e.target.files?.[0];e.target.value=''
   if(!file)return
   try{
    if(file.size>100000)throw Error('配方文件过大')
    const data=JSON.parse(await file.text())
    if(data.format!==1||!Array.isArray(data.steps)||!data.steps.length||data.steps.length>24||data.steps.some(a=>!a||!Object.hasOwn(this.labels,a.op)))throw Error('配方格式错误')
    if(data.sources!==this.related.length)throw Error('请按原顺序添加 '+data.sources+' 张辅表')
    if(!this.steps.length||confirm('用导入的配方替换当前草稿？')){this.steps=data.steps;this.error='';this.preview=null}
   }catch(err){this.error=err.message}
  },
  async inspect(i){
    this.busy=true;this.error=''
    try{
      const body=JSON.parse(this.draft)
      body.recipe.steps=body.recipe.steps.slice(0,i+1)
      this.preview={...await this.request(this.path+'/preview',body),partial:true,until:i+1}
    }catch(err){this.error=err.message}finally{this.busy=false}
  },
  jump(id,title){this.$root.openChat({sid:id,title})},
  move(i,d){this.steps.splice(i+d,0,this.steps.splice(i,1)[0])},
  async act(op){
   this.busy=true;this.error=''
   try{
    let body=JSON.parse(this.draft)
    if(op==='suggest'){
      if(!confirm('允许本轮向'+(this.local?'本机模型':this.$root.providerLabel)+'发送处理目标与所选表的字段概况？最多请求三次，可能覆盖当前草稿。'))return
      Object.assign(body,{question:this.goal||this.question,local_9b:this.local,connection_id:this.local?'':this.$root.providerId,allow_hosted:true})
      const r=await this.request(this.path+'/suggest',body)
      this.steps=r.recipe.steps;this.rounds=r.usage.calls
      await this.$nextTick()
      body=JSON.parse(this.draft);op='preview'
    }
    if(op==='commit'){
     const r=await this.request(this.path+'/commit',{...body,title:this.title.trim()||'分析分支',preview_id:this.preview.preview_id})
     const chat={sid:r.id,title:r.title}
     this.$root.rememberChat(chat);this.$root.openChat(chat)
    }else {this.hist=0;this.preview=await this.request(this.path+'/preview',body)}
   }catch(e){this.error=e.message}finally{this.busy=false}
  },
  async toggle(e){
    this.opened=e.target.open
    if(this.opened)try{await this.refresh();await this.loadFields()}catch(err){this.error=err.message}
  },
  async addSource(e){
    if(!e.target.value)return
    this.related.push(e.target.value);e.target.value=''
    try{await this.loadFields()}catch(err){this.related.pop();this.error=err.message}
  },
  download(){if(confirm('压缩包包含来源表的可用字段及其原始数据。确认下载到本机？'))location.href=api+'/tables/sessions/'+this.sid+'/branches/replay.zip?run_id='+encodeURIComponent(this.run||'')}
 },
 template:`<details class="dp-branch" @toggle.self="toggle">
 <summary>数据配方与版本 <small>{{origin?'衍生数据':'原表'}} · {{children.length}} 个分支</small></summary>
 <fieldset :disabled="busy||disabled">
 <div class="actions" v-if="origin"><button @click="jump(origin.parent,'来源表')">返回来源</button><button v-if="!origin.spec.frame_input" @click="restore">修订原配方</button><button @click="download">下载 Python 复现包（含数据）</button></div>
 <div v-if="children.length" class="actions"><button v-for="c in children" @click="jump(c.id,c.title)">{{c.title}} · {{c.rows}} 行 ↗</button></div>
 <p>在{{baseId===sid?'当前表':'来源表'}}上试算，保留原数据。关联前可先对辅表聚合。</p>
 <select aria-label="添加辅表" @change="addSource" :disabled="related.length>=4"><option value="">＋ 从历史会话添加辅表</option><option v-for="s in choices.filter(s=>!related.includes(s.sid))" :value="s.sid">{{s.title}}</option></select>
 <p v-for="(id,i) in related">T{{i+1}} · {{choices.find(c=>c.sid===id)?.title||id}} <button v-if="i===related.length-1" @click="related.pop()">移除</button></p>
 <div class="actions"><input v-model="goal" :placeholder="question||'描述处理目标，例如按客户汇总订单金额'" maxlength="1500"><button @click="act('suggest')" :disabled="!(goal||question)">Agent 拟定步骤</button></div>
 <small v-if="rounds">最近提案使用 {{rounds}} 次模型请求</small>
 <article v-for="(s,i) in steps" :key="i">
 <div class="actions"><b>{{i+1}}</b><select :value="s.op" @change="steps[i]={op:$event.target.value,x:''}"><option v-for="(v,k) in labels" :value="k">{{v}}</option></select>
 <select v-if="related.length" :value="s.source||0" @change="s.source=Number($event.target.value)"><option v-for="(id,n) in ids" :value="n" :disabled="!n&&s.op==='join'">{{n?'辅表 T'+n:'主表'}}</option></select>
 <button @click="inspect(i)">查看此步</button><button :disabled="!i" @click="move(i,-1)">↑</button><button :disabled="i===steps.length-1" @click="move(i,1)">↓</button><button @click="steps.splice(i,1)">移除</button></div>
 <div class="actions">
 <select v-model="s.x"><option value="">字段 / 分组键</option><option v-for="f in cols(s.op==='join'?0:s.source||0,i)">{{f}}</option></select>
 <select v-if="['pivot','group_share','group_delta','add','join','ratio','difference','product','sum','mean','distinct','lag','rolling_mean'].includes(s.op)" v-model="s.y"><option disabled :value="undefined">指标 / 右键</option><option v-for="f in cols(s.source||0,i)">{{f}}</option></select>
 <template v-if="['join','sum','mean','count','distinct'].includes(s.op)">
 <div v-for="(key,j) in s.by" class="actions">
 <select v-model="s.by[j]" aria-label="追加主键"><option value="">追加键</option><option v-for="f in cols(s.op==='join'?0:s.source||0,i)">{{f}}</option></select>
 <select v-if="s.op==='join'" v-model="s.right_by[j]" aria-label="追加辅键"><option value="">对应辅表键</option><option v-for="f in cols(s.source||0,i)">{{f}}</option></select>
 <button @click="s.by.splice(j,1);s.right_by?.splice(j,1)">移除键</button></div>
 <button v-if="(s.by||[]).length<5" @click="addKey(s)">＋ 追加{{s.op==='join'?'关联':'分组'}}键</button></template>
 <template v-if="s.op==='pivot'">
 <select v-model="s.reducer"><option v-for="(v,k) in {sum:'合计',mean:'平均',min:'最小',max:'最大',count:'行数',nunique:'去重数'}" :value="k">{{v}}</option></select>
 <select v-if="s.reducer!=='count'" v-model="s.pivot_value"><option disabled :value="undefined">透视度量</option><option v-for="f in cols(s.source||0,i)">{{f}}</option></select>
 <small>第一列为行维度，第二列为列维度，默认求和。试算后可选择生成列。</small></template>
 <select v-if="['lag','rolling_mean'].includes(s.op)" v-model="s.order"><option disabled :value="undefined">时间列</option><option v-for="f in cols(s.source||0,i)">{{f}}</option></select>
 <input v-if="s.op==='rolling_mean'" type="number" min="1" max="365" v-model.number="s.window" placeholder="历史条数，默认 3">
 <select v-if="s.op==='filter'" v-model="s.condition"><option v-for="(v,k) in {eq:'等于',ne:'不等于',gt:'大于',lt:'小于',ge:'至少',le:'至多'}" :value="k">{{v}}</option></select>
 <input v-if="['fill','filter'].includes(s.op)" v-model="s.value" placeholder="值">
 <input v-if="!['trim','number','unique','fill','filter','drop_missing'].includes(s.op)" v-model="s.out" :placeholder="s.op==='join'?'列名前缀':'新列名'">
 </div>
 <small v-if="preview?.audit[i]">T{{preview.audit[i].table}} · {{preview.audit[i].before}} → {{preview.audit[i].after}} 行 · 缺失 {{preview.audit[i].missing_before}} → {{preview.audit[i].missing}} <span v-if="preview.audit[i].matched!=null"> · 匹配 {{preview.audit[i].matched}} 行</span><span v-if="preview.audit[i].zero_denominator"> · {{preview.audit[i].zero_denominator}} 个零分母已置空</span><span v-for="(label,k) in preview.audit[i].pivot_labels"> · {{k}} = {{label}}</span></small>
 </article>
 <div class="actions"><button :disabled="steps.length>=24" @click="steps.push({op:'trim',x:'',source:0})">＋ 步骤</button><button @click="act('preview')">试算预览</button><button @click="exportSteps" :disabled="!steps.length">导出配方</button><button @click="$refs.importer.click()">导入配方</button><input ref="importer" type="file" hidden accept=".json" @change="importSteps"></div>
 <template v-if="preview"><p v-if="preview.partial">截至第 {{preview.until}} 步的主表 · 保存前请试算完整配方</p><p>{{preview.rows}} 行 · 前 8 行预览</p>
 <div v-if="dist" class="dp-series"><select v-model="hist" aria-label="查看分布"><option v-for="(d,i) in preview.distribution" :value="i">{{d.name}}</option></select> · 有效样本 {{dist.valid}}
<svg viewBox="0 0 480 116" role="img" aria-label="数值分布直方图"><g v-for="(n,i) in dist.counts"><rect :x="i*480/dist.counts.length" :y="110-94*n/Math.max(...dist.counts)" :width="480/dist.counts.length-3" :height="94*n/Math.max(...dist.counts)" fill="#23887d" rx="2"><title>{{dist.edges[i]}} 至 {{dist.edges[i+1]}} · {{n}} 行</title></rect><text :x="(i+.5)*480/dist.counts.length" :y="105-94*n/Math.max(...dist.counts)" text-anchor="middle" font-size="10">{{n}}</text></g></svg><small>{{dist.edges[0]}} — {{dist.edges.at(-1)}} · 按全表统计</small></div>
<div class="dp-grid"><table><thead><tr><th v-for="f in preview.fields">{{f}}</th></tr></thead><tbody><tr v-for="row in preview.sample"><td v-for="v in row">{{v??'—'}}</td></tr></tbody></table></div>
 <div class="actions" v-if="steps.length&&!preview.partial"><input v-model="title" placeholder="新版本名称" maxlength="80"><button class="primary" @click="act('commit')">保存并继续分析</button></div></template>
 <details v-if="entries.length"><summary>本表实验记录 · {{entries.length}}</summary><p>请核对目标、切分与评价口径后比较。</p><details v-for="r in entries"><summary>{{r.winner}} · {{r.metric}} {{r.validation}} · {{r.trials}} 次实验</summary><pre>{{JSON.stringify(r,null,2)}}</pre></details></details>
 </fieldset><p v-if="busy">处理中…</p><p role="alert" v-if="error">{{error}}</p>
 </details>`
}

