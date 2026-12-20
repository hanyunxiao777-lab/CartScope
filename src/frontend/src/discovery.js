window.DiscoveryPanel={
 props:['profile','roles','file','request'],
 data(){return {...this.profile.proposal,report:null,pending:false,error:''}},
 computed:{
  fields(){return this.profile.fields},
  targets(){return this.fields.map((f,i)=>i).filter(i=>['金额','数值'].includes(this.roles[i])||this.roles[i]==='类别'&&this.fields[i].levels)},
  times(){return this.roles.map((r,i)=>r==='时间'?i:-1).filter(i=>i>=0)},
  ids(){return this.roles.map((r,i)=>r==='标识'?i:-1).filter(i=>i>=0)},
  levels(){return this.fields[this.target]?.levels||[]},
  needsEvent(){return this.roles[this.target]==='类别'&&!this.positive},
  lead(){return this.report?.findings.find(x=>x.stable)},
  method(){return this.target<0?'字段分布与关联复验':(this.positive?'事件率对比':'均值对比')+' · 单条件搜索 → 组合筛选 → 留出复验'}
 },
 created(){
  if(!this.targets.includes(this.target)){this.target=-1;this.positive=''}
  if(!this.times.includes(this.time))this.time=-1
  if(!this.ids.includes(this.entity))this.entity=-1
  if(this.entity>=0)this.time=-1
 },
 methods:{
  label(rule){return rule.replace(/([>≤] )(-?\d+\.\d{6,})(?![\deE])/g,(_,sign,value)=>sign+'约 '+Number(value).toPrecision(5))},
  format(x){return this.positive?(x*100).toFixed(2)+'%':x.toLocaleString('zh-CN',{maximumSignificantDigits:6})},
  diff(d){return (d>0?'+':'')+(this.positive?(100*d).toFixed(2)+' 个百分点':this.format(d))},
  size(v,values){return (Math.abs(v)/(Math.max(...values.map(Math.abs))||1)*100)+'%'},
  async run(){
   if(this.pending||this.needsEvent)return
   this.report=null;this.pending=true;this.error=''
   try{
    const body=new FormData()
    body.append('file',this.file);body.append('op','discover')
    body.append('options',JSON.stringify({roles:this.roles,target:this.target,positive:this.positive,time:this.time,entity:this.entity}))
    this.report=await this.request('/tables',body)
   }catch(e){this.error=e.message}finally{this.pending=false}
  },
  download(){
   const link=document.createElement('a')
   link.href=URL.createObjectURL(new Blob([JSON.stringify({preparation:this.$root.provenance,source:this.profile.key,fields:this.fields.map((f,i)=>[f.name,this.roles[i]]),targetIndex:this.target,positive:this.positive,time:this.time,entity:this.entity,...this.report},null,2)],{type:'application/json'}))
   link.download='CartScope-exploration.json';link.click();setTimeout(()=>URL.revokeObjectURL(link.href),1000)
  },
  print(){window.print()}
 },
 template:`<section class="discovery">
 <div class="hero"><h3>自主探索</h3><small>本机计算 · 不调用外部模型</small></div>
 <p>每行作为一条观测。请核对目标，并在下方字段表中忽略结果发生后才有的字段。若一单多行，请先按订单汇总再研究订单转化。</p>
 <fieldset class="map-grid" :disabled="pending" @change="report=null;error=''">
 <label>分析目标<select aria-label="分析目标" v-model="target" @change="positive=''"><option :value="-1">探索分布与关联</option><option v-for="i in targets" :value="i">{{fields[i].name}}</option></select></label>
 <label v-if="levels.length">关注事件<select aria-label="关注事件" v-model="positive"><option value="">{{roles[target]==='类别'?'请选择事件':'按数值均值分析'}}</option><option v-for="v in levels" :value="v">{{v}}</option></select></label>
 <label v-if="target>=0 && times.length">时间留出<select aria-label="时间留出" v-model="time" @change="entity=-1"><option :value="-1">不按时间划分</option><option v-for="i in times" :value="i">{{fields[i].name}}</option></select></label>
 <label v-if="target>=0&&ids.length">同一实体不跨组<select aria-label="同一实体不跨组" v-model="entity" @change="time=-1"><option :value="-1">不指定实体</option><option v-for="i in ids" :value="i">{{fields[i].name}}</option></select></label>
 </fieldset>
 <p v-if="ambiguous&&target<0">有多个候选目标，请选择你关注的指标。</p>
 <p v-if="time>=0||entity>=0">{{entity>=0?'按实体隔离，统计单位仍为行。':'按日期先后划分。'}} 时间和实体隔离二选一。</p>
 <div class="actions"><button class="primary" :disabled="pending||needsEvent" @click="run">{{pending?'正在探索…':'开始自主分析'}}</button><small>{{method}}</small></div>
 <p v-if="error" role="alert">{{error}}</p>
 <div v-if="report" class="discovery-result">
 <div class="hero"><h3>{{file.name}} · 探索报告</h3><div class="actions"><button @click="download">下载证据</button><button @click="print">打印 / PDF</button></div></div>
 <p v-if="report.target">{{report.target}} {{positive?'= '+positive+' 的发生率':'均值'}} · <b>{{format(report.mean)}}</b> · 有效 {{report.valid}} 行</p>
 <div class="insight" v-if="lead"><b :title="lead.rule">{{label(lead.rule)}}</b><p>复验组与其余记录相比，{{positive?'事件率':'均值'}}{{diff(lead.validation.delta)}}。符合条件 {{lead.validation.n}} 行，对照 {{lead.validation.other}} 行。</p></div>
 <p v-else-if="report.target">本轮未发现通过复验的群体差异。请查看样本量、特征及候选证据。</p>
 <p v-if="report.split">{{report.split}} · 发现 {{report.train}} 行 · 复验 {{report.test}} 行 · 排除 {{report.excluded}} 行</p>
 <ol><li v-for="step in report.trace">{{step}}</li></ol>
 <div class="chart-grid"><div class="mini" v-for="chart in report.charts"><b>{{chart.title}}</b><div class="explore-row" v-for="[k,n] in chart.bars"><span>{{k}}</span><div><i :style="{width:size(n,chart.bars.map(x=>x[1]))}"></i></div><strong>{{n}}</strong></div></div></div>
 <article v-for="link in report.links" class="mini"><b>{{link.a}} × {{link.b}}</b><p>Spearman ρ · 发现 {{link.discovery.toFixed(3)}} → 复验 {{link.validation.toFixed(3)}} · {{link.n}} 行 · {{link.stable?'同向且绝对值达到 0.5':'未复现'}}</p></article>
 <article v-for="f in report.findings" class="mini">
 <div class="hero"><b :title="f.rule">{{label(f.rule)}}</b><small>{{f.stable?'通过复验':'证据不足'}}</small></div>
 <p>发现集差异 {{diff(f.discovery.delta)}} · {{f.discovery.n}} 对 {{f.discovery.other}} 行</p>
 <template v-if="f.validation">
 <div v-for="(v,i) in [f.validation.value,f.validation.base]" class="explore-row"><span>{{i?'其余记录':'符合条件'}} · {{i?f.validation.other:f.validation.n}}</span><div><i :style="{width:size(v,[f.validation.value,f.validation.base]),background:v<0?'#c1663c':i?'#94a5ba':'#087d75'}"></i></div><strong>{{format(v)}}</strong></div>
 <small>复验差异 {{diff(f.validation.delta)}} · 原始 p 值 {{f.validation.p===0?"小于浮点精度":f.validation.p.toPrecision(3)}} · 柱长表示绝对值</small></template><p v-else>复验分组样本不足。</p>
 </article>
 <details><summary>特征、排除项与检验口径</summary><p>{{report.features.join(' / ')||'无可用特征'}}</p><p v-for="item in report.skipped">{{item}}</p>
 <p>保留 {{report.duplicates}} 条完全重复记录。分位数和类别在发现集选取。每次对比排除条件字段无效的记录。两组各至少 15 行，且占比至少 5%。事件采用 Fisher 精确检验，均值采用 Welch 检验。最多复验 5 条，方向一致且 Bonferroni 校正后 p &lt; 0.05 才标记通过。</p></details>
 <p>阈值显示为近似值时，可下载证据查看精确值。这些是统计关联，不能解释因果。同一实体多行、重复试探和季节性可能影响检验结果。请在新数据中再次核对。</p>
 </div></section>`
}