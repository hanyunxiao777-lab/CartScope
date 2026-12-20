const Measures={
 props:['columns','items','busy'],
 template:`<div><div class="actions" v-for="(m,i) in items">
 <select aria-label="汇总字段" v-model="m.column" :disabled="busy"><option v-for="c in columns">{{c}}</option></select>
 <select aria-label="汇总方式" v-model="m.op" :disabled="busy"><option v-for="(text,key) in {sum:'求和',mean:'均值',min:'最小',max:'最大',nunique:'去重计数',first:'组内唯一值',earliest:'最早日期',latest:'最晚日期'}" :value="key">{{text}}</option></select>
 <button @click="items.splice(i,1)" :disabled="busy">移除</button></div>
 <button :disabled="busy||items.length>=32" @click="items.push({column:columns[0],op:'nunique'})">＋ 添加汇总字段</button></div>`
}
window.BlendPanel={
 components:{Measures},
 props:['files','request'],
 emits:['ready','reset'],
 data:()=>({tables:[],main:0,calendar:'',bucket:'day',grain:[],measures:[],joins:[],busy:false,error:'',audit:[],built:false}),
 computed:{
  cols(){return this.tables[this.main]?.cols.map(c=>c.name)||[]},
  available(){return this.tables.map((_,i)=>i).filter(i=>i!==this.main&&!this.joins.some(j=>j.table===i))},
  config(){return {main:this.main,calendar:this.grain.includes(this.calendar)?this.calendar:"",bucket:this.bucket,grain:this.grain,measures:this.measures,joins:this.joins}}
 },
 watch:{config:{deep:true,handler(){if(this.built){this.built=false;this.audit=[];this.$emit('reset')}}}},
 mounted(){this.send(false)},
 methods:{
  columns(i){return this.tables[i].cols.map(c=>c.name)},
  labels(ms){return ['明细行数',...ms.map(m=>m.column+'·'+m.op)]},
  left(i){
   const names=this.grain.length?[...this.grain,...this.labels(this.measures)]:[...this.cols]
   for(const j of this.joins.slice(0,i)){
    const payload=j.mode==='aggregate'?this.labels(j.measures):this.columns(j.table).filter(c=>!j.right.includes(c))
    names.push(...payload.map(c=>'T'+(j.table+1)+'·'+c))
   }
   return names
  },
  add(i){
   const left=this.left(this.joins.length),right=this.columns(i)
   const norm=x=>x.split('·').pop().toLowerCase().replace(/[ _-]/g,'')
   const matches=left.map(a=>[a,right.find(b=>norm(a)===norm(b))]).filter(x=>x[1])
   const [a,b]=matches.find(([x])=>/id$|编号|单号|编码|代码/i.test(x))||['','']
   const field=this.tables[i].cols.find(x=>x.name===b)
   const mode=field&&field.unique+field.null<this.tables[i].rows?'aggregate':'lookup'
   this.joins.push({table:i,left:[a],right:[b],mode,measures:[],cutoff:"",event_time:""})
  },
  async send(build){
   this.error='';this.busy=true
   try{
    const form=new FormData()
    this.files.forEach(f=>form.append('files',f))
    if(build)form.append('recipe',JSON.stringify(this.config))
    const r=await this.request('/tables/blend',form)
    if(!build){this.tables=r.tables;return}
    const {csv,...meta}=r
    this.audit=[...r.audit,'分析表 · '+r.rows+' 行']
    this.built=true
    this.$emit('ready',new File([csv],'分析表.csv',{type:'text/csv'}),meta)
   }catch(e){this.error=e.message}finally{this.busy=false}
  }
 },
 template:`<div class="blend">
 <p v-if="busy">正在核对表结构和关联键…</p>
 <p v-if="error" role="alert">{{error}}</p>
 <fieldset v-if="tables.length" :disabled="busy">
 <h3>准备分析表</h3>
 <p>主表定义每行的含义。需要转换粒度时先汇总主表，再按顺序左关联。未添加的表不参与分析。</p>
 <div class="map-grid"><label>主表<select aria-label="主表" v-model="main" @change="grain=[];measures=[];joins=[]"><option v-for="(t,i) in tables" :value="i">T{{i+1}} · {{t.name}} · {{t.rows}} 行</option></select></label>
 <label>主表粒度<select aria-label="主表粒度" :value="grain[0]||''" @change="grain=$event.target.value?[$event.target.value]:[];measures=[];joins=[]"><option value="">每行一条，不汇总</option><option v-for="n in cols">{{n}}</option></select></label></div>
 <template v-if="grain.length">
 <div class="actions"><select v-for="(g,i) in grain.slice(1)" v-model="grain[i+1]"><option v-for="c in cols">{{c}}</option></select><button v-if="grain.length<3" @click="grain.push(cols.find(c=>!grain.includes(c))||'')">＋ 分组键</button><button v-if="grain.length>1" @click="grain.pop()">移除末键</button></div>
 <div class="map-grid"><label>时间归并<select aria-label="时间归并" v-model="calendar"><option value="">保留原值</option><option v-for="c in grain">{{c}}</option></select></label>
 <label v-if="grain.includes(calendar)">时间粒度<select v-model="bucket"><option value="day">按日</option><option value="week">按周（周一）</option><option value="month">按月（月初）</option></select></label></div>
 <p>保留分组键、明细行数和下列字段。组内唯一值可用于保留订单标签。</p><measures :items="measures" :columns="cols" :busy="busy"/></template>
 <article v-for="(j,i) in joins" :key="j.table">
 <div class="hero"><b>T{{j.table+1}} · {{tables[j.table].name}} · {{tables[j.table].rows}} 行</b><button @click="joins.splice(i)">移除此步及后续</button></div>
 <div class="map-grid" v-for="(v,k) in j.left">
 <label>当前表关联键<select aria-label="当前表关联键" v-model="j.left[k]"><option value="">请选择</option><option v-for="n in left(i)">{{n}}</option></select></label>
 <label>右表关联键<select aria-label="右表关联键" v-model="j.right[k]"><option value="">请选择</option><option v-for="c in tables[j.table].cols" :value="c.name">{{c.name}} · {{c.unique}} 个值</option></select></label></div>
 <div class="actions"><button v-if="j.left.length<3" @click="j.left.push('');j.right.push('')">＋ 复合键</button><button v-if="j.left.length>1" @click="j.left.pop();j.right.pop()">去掉末键</button>
 <select aria-label="关联方式" v-model="j.mode" @change="j.cutoff=j.event_time=''"><option value="lookup">右表键唯一，直接关联</option><option value="aggregate">按右表键汇总后关联</option></select></div>
 <div v-if="j.mode==='aggregate'" class="map-grid"><label>主表预测时点<select aria-label="主表预测时点" v-model="j.cutoff"><option value="">不限时间</option><option v-for="c in left(i)">{{c}}</option></select></label>
 <label>仅使用严格早于时点的明细<select aria-label="明细发生时间" v-model="j.event_time"><option value="">未指定时间列</option><option v-for="c in columns(j.table)">{{c}}</option></select></label></div>
 <measures v-if="j.mode==='aggregate'" :items="j.measures" :columns="columns(j.table)" :busy="busy"/></article>
 <div class="actions"><button v-for="i in available" @click="add(i)">＋ 关联 T{{i+1}} · {{tables[i].name}}</button></div>
 <p>请核对自动匹配的键，勿引入预测时尚不可见的未来信息。未匹配的行保留为空。</p>
 <button class="primary" @click="send(true)">生成分析表</button>
 <p v-for="a in audit">{{a}}</p></fieldset></div>`
}

window.AdaptivePanel={
 props:['file','profile','roles','request','agentReport'],
 data(){return {strategy:"off",rankGroup:-1,objective:"default",cursor:null,tolerance:1,budget:20,reward:10,cost:3,miss:0,deep:false,history:-1,...this.profile.proposal,target:this.profile.proposal.model_target??this.profile.proposal.target,task:'auto',report:this.agentReport||null,pending:false,error:'',names:{auto:'自动选择',classification:'分类',regression:'回归',cluster:'聚类',stats:'统计分析'}}},
 computed:{
  front(){return this.report?.frontier},
  point(){return this.front?.points[this.cursor??this.front.index]},
  advanced(){return this.deep && this.binary && ['recall','profit','pareto'].includes(this.objective)},
  rankFields(){return this.roles.map((r,i)=>['类别','标识'].includes(r)&&i!==this.target?i:-1).filter(i=>i>=0)},
  binary(){return this.fields[this.target]?.levels?.length===2 && ['auto','classification'].includes(this.task)},
  canRegress(){return this.target>=0 && (this.task==='regression'||(this.task==='auto'&&!this.binary&&this.roles[this.target]!=='类别'))},
  fields(){return this.profile.fields},
  targets(){return this.fields.map((f,i)=>i).filter(i=>['金额','数值','类别'].includes(this.roles[i])&&this.fields[i].unique>1)},
  ids(){return this.roles.map((r,i)=>r==='标识'?i:-1).filter(i=>i>=0)},
  times(){return this.roles.map((r,i)=>r==='时间'?i:-1).filter(i=>i>=0)},
  hint(){
   if(this.task!=='auto')return '指定方法 · '+this.names[this.task]
   if(this.target<0)return '无目标 · 检查分群结构，证据不足时采用统计分析'
   return this.roles[this.target]==='类别'||this.fields[this.target].unique===2?'离散目标 · 推荐分类':'按数值估计，编码标签可手动指定分类'
  }
 },
 created(){
  if(!this.targets.includes(this.target))this.target=-1
  if(!this.times.includes(this.time))this.time=-1
  if(!this.ids.includes(this.entity))this.entity=-1
  if(this.entity>=0)this.time=-1
 },
 methods:{
  fmt(x){return x==null?'—':x.toLocaleString('zh-CN',{maximumSignificantDigits:5})},
  width(x,rows){return Math.abs(x)/(Math.max(...rows.map(r=>Math.abs(r[1])))||1)*100+'%'},
  async run(){
   this.pending=true;this.error='';this.report=null;this.cursor=null
   const body=new FormData()
   body.append('file',this.file);body.append('op','adaptive')
   body.append('options',JSON.stringify({strategy:this.advanced?this.strategy:'off',rank_group:this.advanced && ['rank','both'].includes(this.strategy) && this.rankFields.includes(this.rankGroup)?this.rankGroup:-1,objective:this.deep?this.objective:'default',tolerance:this.tolerance,budget:this.budget,reward:this.reward,cost:this.cost,miss:this.miss,deep:this.deep,task:this.task,history:this.time>=0 && this.target>=0 && !["stats","cluster"].includes(this.task) && this.ids.includes(this.history)?this.history:-1,target:this.target,positive:this.target<0?'':this.positive,roles:this.roles,time:this.time,entity:this.entity}))
   try{this.report=await this.request('/tables',body)}catch(e){this.error=e.message}finally{this.pending=false}
  },
  download(){
   const a=document.createElement('a')
   a.href=URL.createObjectURL(new Blob([JSON.stringify({source:this.profile.key,preparation:this.$root.provenance,roles:this.roles,fields:this.fields.map(f=>f.name),report:this.report},null,2)],{type:'application/json'}))
   a.download='CartScope-model.json';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),2000)
  },
  print(){document.body.classList.add('print-model');try{window.print()}finally{document.body.classList.remove('print-model')}}
 },
 template:`<section class="discovery auto-model">
 <template v-if="!agentReport">
 <div class="hero"><h3>自适应分析</h3><small>本地训练 · 不发送数据</small></div>
 <p>每行作为一条观测。请在下方字段表忽略事后字段、标签衍生列及敏感列。若分析单位不符，可先使用多表关联 / 粒度转换。</p>
 <fieldset class="map-grid" :disabled="pending" @change="report=null;error=''">
 <label>建模目标<select aria-label="建模目标" v-model="target" :disabled="task==='cluster'" @change="positive='';objective='default'"><option :value="-1">无目标 · 探索结构</option><option v-for="i in targets" :value="i">{{fields[i].name}}</option></select></label>
 <label>任务类型<select aria-label="任务类型" v-model="task" @change="objective='default';if(task==='cluster'){target=-1;positive=''}"><option v-for="(text,k) in names" :value="k">{{text}}</option></select></label>
 <label v-if="target>=0 && !['stats','cluster'].includes(task)">实验预算<select v-model="deep" aria-label="实验预算"><option :value="false">快速对照</option><option :value="true">深度实验 · 三折筛选与调参</option></select><small v-if="deep">按模型独立筛选，五类基础模型，耗时较长。</small></label>
 <template v-if="deep && (binary || canRegress)">
 <label>业务目标<select aria-label="业务目标" v-model="objective"><option value="default">{{binary?'平衡类别 · Macro F1':'平均绝对误差 · MAE'}}</option>
 <option v-if="binary" value="pareto">校准与帕累托前沿</option><option v-if="binary" value="recall">预算内最大召回</option><option v-if="binary" value="profit">模拟净值最大化</option><option v-if="binary" value="accuracy">准确率最大化</option>
 <option v-if="canRegress" value="rmse">加重大误差惩罚 · RMSE</option></select></label>
 <template v-if="binary && objective!=='default'">
 <label>正类<select aria-label="业务正类" v-model="positive"><option value="">请选择</option><option v-for="v in fields[target].levels" :value="v">{{v}}</option></select></label>
 <label v-if="advanced">扩展模型<select aria-label="扩展模型" v-model="strategy"><option value="off">仅基础模型</option><option value="rank">Ranking · 排序学习</option><option value="stack">Stacking · 折外集成</option><option value="both">Ranking + Stacking · 联合对照</option></select><small v-if="strategy!=='off'">独立参加验证，不保证胜出。折外集成训练耗时较长。</small></label>
 <label v-if="advanced && ['rank','both'].includes(strategy)">排序训练批次<select aria-label="排序训练批次" v-model="rankGroup"><option :value="-1">模拟批次 · 最多 128 条</option><option v-for="i in rankFields" :value="i">{{fields[i].name}}</option></select><small>优先使用同一活动或同一时间窗口的批次。最终预算在全体记录间分配。</small></label>
 <label v-if="objective!=='accuracy'">最多选取 (%)<input v-model.number="budget" type="number" min="0.01" max="100" step="0.01"></label>
 <label v-if="objective==='pareto'">召回容差（百分点）<input type="number" min="0" max="100" step="0.1" v-model.number="tolerance"></label>
 <template v-if="['profit','pareto'].includes(objective)">
 <label>每命中收益<input type="number" min="0.01" v-model.number="reward"></label><label>每次触达成本<input type="number" min="0" v-model.number="cost"></label><label>每次漏判成本<input type="number" min="0" v-model.number="miss"></label>
 <small>默认值为示例假设。净值 = 命中收益 − 全部触达成本 − 漏判成本。无法据此推断营销增量。</small></template></template></template>
 <label v-if="times.length">时间划分<select aria-label="建模时间" v-model="time" @change="entity=-1"><option :value="-1">不按时间</option><option v-for="i in times" :value="i">{{fields[i].name}}</option></select></label>
 <label v-if="time>=0 && ids.length && target>=0 && !['stats','cluster'].includes(task)">滚动历史主体<select v-model="history"><option :value="-1">不构造历史窗口</option><option v-for="i in ids" :value="i">{{fields[i].name}}</option></select><small>每行一个事件，按预测时点逐笔回看。需确保此前事件和金额当时已知。</small></label>
 <label v-if="ids.length">实体隔离<select aria-label="建模实体" v-model="entity" @change="time=-1"><option :value="-1">未指定</option><option v-for="i in ids" :value="i">{{fields[i].name}}</option></select></label>
 <label v-if="task==='stats' && target>=0 && fields[target].levels">统计关注事件<select v-model="positive"><option value="">不指定</option><option v-for="v in fields[target].levels">{{v}}</option></select></label>
 </fieldset>
 <p v-if="ambiguous && target<0">存在多个候选指标。若要预测，请先选定目标。</p>
 <div class="actions"><button class="primary" @click="run" :disabled="pending">{{pending?'计算中…':'运行自适应分析'}}</button><small>{{hint}}</small></div>
 <p role="alert" v-if="error">{{error}}</p>
 </template>
 <div class="discovery-result" v-if="report">
 <div class="hero"><h3>{{file.name}} · {{names[report.task]}} {{report.target}}</h3><div class="actions"><button @click="download">导出建模证据</button><button @click="print">打印分析报告</button></div></div>
 <p v-for="item in $root.provenance?.audit">{{item}}</p>
 <ol><li v-for="t in report.trace">{{t}}</li></ol>
 <p v-for="s in (report.skipped||[]).filter(x=>x.includes('重复计权'))">{{s}}</p>
 <p v-if="report.sizes">{{report.split}} · 训练 / 验证 / 测试 {{report.sizes.join(' / ')}} 行 · 排除 {{report.excluded}} 行</p>
 <template v-if="report.stats"><p v-for="t in report.stats.trace">{{t}}</p>
 <div class="chart-grid"><div class="mini" v-for="c in report.stats.charts"><b>{{c.title}}</b><div class="explore-row" v-for="[n,v] in c.bars"><span>{{n}}</span><div><i :style="{width:width(v,c.bars)}"></i></div>{{v}}</div></div></div>
 <p v-for="f in report.stats.findings">{{f.rule}} · {{f.stable?'通过复验':'证据不足'}} · 复验差 {{fmt(f.validation?.delta)}}</p>
 <p v-for="f in report.stats.links">{{f.a}} × {{f.b}} · 复验相关系数 {{fmt(f.validation)}}</p></template>
 <template v-else>
 <div class="insight"><b>{{report.winner}} · 测试 {{report.metric}} {{fmt(report.score)}}</b><p>{{report.conclusion}}</p>
 <small v-if="report.baseline!=null">同一测试集基线 {{fmt(report.baseline)}}</small><small v-else>换种子一致性 ARI {{fmt(report.stability)}}</small></div>
 <div class="chart-grid">
 <article class="mini" v-for="c in [{title:'验证集 · '+report.metric+(report.higher?' ↑':' ↓'),bars:report.comparison},{title:report.diagnostic_title,bars:report.diagnostic},{title:report.task==='cluster'?'标准化中心差异':'特征置换影响',bars:report.importance}].filter(c=>c.bars)">
 <b>{{c.title}}</b><div class="explore-row" v-for="[n,v] in c.bars"><span>{{n}}</span><div><i :style="{width:width(v,c.bars),background:v<0?'#c56c47':'#108374'}"></i></div>{{fmt(v)}}</div></article>
 </div>
 <section v-if="front" class="decision-panel">
 <h4>验证集 · 触达成本与召回率</h4>
 <p>正类 {{front.positive}} · 预算 {{front.budget}}% · 召回下限 {{fmt(front.floor*100)}}%（最高召回减 {{front.tolerance}} 个百分点）。在可行点中选择净值最高的配额。</p>
 <p>每命中收益 {{front.reward}}，每次触达成本 {{front.cost}}，每次漏判成本 {{front.miss}}。净值为模拟值。</p>
 <svg viewBox="0 0 520 185" style="width:100%;max-height:300px" role="img" aria-label="帕累托前沿，横轴触达成本，纵轴召回率">
 <path d="M48 12V150H503" stroke="#78918f" fill="none"/>
 <g v-for="t in [0,0.5,1]" font-size="11" fill="#54706e">
 <text x="42" :y="154-t*135" text-anchor="end">{{fmt(t*front.points.at(-1).recall*100)}}%</text>
 <text :x="48+t*447" y="168" text-anchor="middle">{{fmt(t*front.points.at(-1).cost)}}</text></g>
 <line x1="48" x2="495" :y1="150-135*front.floor/(front.points.at(-1).recall||1)" :y2="150-135*front.floor/(front.points.at(-1).recall||1)" stroke="#c47138" stroke-dasharray="4 4"/>
 <polyline :points="front.points.map(p=>[48+447*p.cost/(front.points.at(-1).cost||1),150-135*p.recall/(front.points.at(-1).recall||1)].join(',')).join(' ')" stroke="#078577" fill="none" stroke-width="2.5"/>
 <circle :cx="48+447*point.cost/(front.points.at(-1).cost||1)" :cy="150-135*point.recall/(front.points.at(-1).recall||1)" r="5" fill="#c47138"/>
 <text x="262" y="182" text-anchor="middle" font-size="11">模拟触达成本</text></svg>
 <input aria-label="浏览帕累托方案" style="width:100%" type="range" min="0" :max="front.points.length-1" :value="cursor??front.index" @input="cursor=Number($event.target.value)">
 <p>{{point===front.points[front.index]?'推荐配额':'验证集预览'}} · {{point.model}} · 触达 {{point.selected}} · 成本 {{fmt(point.cost)}} · 召回 {{fmt(point.recall*100)}}% · 净值 {{fmt(point.net)}}</p>
 <button type="button" @click="cursor=null">回到推荐点</button>
 <h4>测试集 · 锁定配额复核</h4>
 <p>满预算参照 {{front.reference_model}}。拖动只改变验证集预览。保序同分按原始得分、行序处理。</p>
 <article class="mini" v-for="[label,d] in [['满预算',front.reference],['同配额未校准',front.raw_policy],['推荐配额',front.selected]]">
 <b>{{label}} · 触达 {{d.selected}} · 命中 {{d.hits}} · 召回 {{fmt(d.recall*100)}}%</b>
 <p>成本 {{fmt(d.cost)}} · 模拟净值 {{fmt(d.net)}} · 截断分数 {{fmt(d.cutoff)}}</p></article>
 <h4>概率校准 · 测试集</h4>
 <p>Brier {{fmt(front.raw.brier)}} → {{fmt(front.calibrated.brier)}} · ECE {{fmt(front.raw.ece)}} → {{fmt(front.calibrated.ece)}}（越低越好）</p>
 <p v-for="a in front.calibration">{{a.model}} · {{a.method}} · 验证 Brier {{Object.entries(a.validation).map(([k,v])=>k+' '+fmt(v.brier)).join(' / ')}}</p>
 </section>
 <section v-if="report.decision" class="decision-panel">
 <h4>测试决策 · 正类 {{report.decision.positive}} · 最多 {{report.decision.capacity}} 条</h4>
 <p>候选 {{report.decision.candidate}} · {{report.decision.threshold==null?'不选取':report.decision.threshold===0?'按得分排序至上限':'得分 ≥ '+fmt(report.decision.threshold)+'，超额按得分截断'}}。同分按原顺序。{{report.decision.constant!=null?'最终采用常量策略。':''}}</p>
 <p v-if="report.decision.objective==='profit'">模拟净值 = 命中 × {{report.decision.reward}} − 触达 × {{report.decision.cost}} − 漏判 × {{report.decision.miss}}。仅为假设回放。</p>
 <article class="mini" v-for="[label,d] in [['候选固定 0.5',report.decision.control],['最终策略',report.decision.actual]]">
 <b>{{label}} · 选取 {{d.selected}} · 命中 {{d.hits}} · 误选 {{d.fp}} · 漏判 {{d.missed}}</b>
 <p>召回率 {{fmt(d.recall)}} · 精确率 {{fmt(d.precision)}} · 准确率 {{fmt(d.accuracy)}} · Macro F1 {{fmt(d.macro_f1)}} <span v-if="report.decision.objective==='profit'"> · 模拟净值 {{fmt(d.net)}}</span></p></article></section>
 <section v-if="report.advanced">
 <h4>Ranking / Stacking · 验证对照</h4>
 <p v-if="report.advanced.group">排序训练分组 · {{report.advanced.group}}。排序得分仅用于比较优先级。</p>
 <p v-if="report.advanced.meta_rows">二层逻辑回归 · {{report.advanced.meta_rows}} 条折外训练记录</p>
 <article class="mini" v-for="m in report.advanced.candidates">
 <b>{{m.name}} · 验证 {{report.metric}} {{fmt(m.validation)}}</b>
 <p v-if="m.inputs.length">基模型 {{m.inputs.join(' / ')}}</p>
 <small v-if="report.decision">{{m.threshold==null?'不选取':m.threshold===0?'按预算排序':'折外阈值 '+fmt(m.threshold)}}</small></article>
 <p v-for="s in report.advanced.skipped">{{s}}</p></section>
 <section v-if="report.competition?.length">
 <h4>训练集三折实验 · {{report.metric}} {{report.higher?'↑':'↓'}}</h4>
 <p>每组至少两折改善，分类目标平均增幅超过 0.001 或回归误差相对降幅超过 0.5% 才保留。按三折均值选前两名调参。独立验证集决定最终模型。</p>
 <article class="mini" v-for="m in report.competition">
 <b>{{m.family}} · {{m.error || m.setting}} {{m.parameter}}</b>
 <template v-if="!m.error">
 <p v-if="report.decision">折外策略 {{m.threshold==null?"不选取":m.threshold===0?"按得分排序":"阈值 "+fmt(m.threshold)}}</p>
 <p v-if="m.balanced!=null">原分布 {{fmt(m.unweighted)}} · 类别加权 {{fmt(m.weighted)}} · {{m.balanced?"采用加权":"保留原分布"}}</p>
 <p>基础 {{fmt(m.base)}} → 筛选后 {{fmt(m.cv)}} → 调参后 {{fmt(m.final_cv)}} · 验证 {{fmt(m.validation)}}</p>
 <p v-for="g in m.groups">{{g.label}} · {{g.reason}} <small v-if="g.gains">各折净改善 {{g.gains.map(v=>fmt(v)).join(' / ')}}</small> <small v-if="g.ablation">反向消融净贡献 {{g.ablation.map(v=>fmt(v)).join(' / ')}}</small></p>
 <p v-if="m.fields?.length">保留 {{m.fields.join(" / ")}}</p>
 <small v-for="t in m.tuning">{{t.label}} {{t.error || fmt(t.score)}}　</small>
 </template></article></section>
 <section v-if="report.experiments?.length && !report.competition?.some(m=>m.validation!=null)">
 <h4>业务特征实验 · 验证集 {{report.metric}}</h4>
 <p>逐组加入线性模型。Macro F1 增幅须超过 0.001，MAE 相对降幅须超过 0.5%。最终按验证表现选模型。</p>
 <article class="mini" v-for="b in report.experiments">
 <b>{{b.label}} · {{b.decision}} · {{b.used?'最终采用':'最终未用'}}</b>
 <p>{{b.reason}}</p><small>{{b.fields.join(' / ')}}</small>
 <p v-if="b.before!=null">{{fmt(b.before)}} → {{fmt(b.after)}} · 净改善 {{fmt(b.gain)}}</p>
 <small v-if="b.review">{{b.review}} · 验证集按顺序三等分，完整分段净改善 {{b.segment_gains.map(v=>fmt(v)).join(" / ") || "样本不足"}}。仅作诊断。</small>
 </article></section>
 <p v-for="s in report.segments">群 {{s.group}} · {{s.traits.map(t=>t[0]+' '+fmt(t[1])).join(' / ')}}</p>
 <p v-if="report.importance && report.task!=='cluster'">对验证集最多 800 行，基础衍生列随原字段打乱，业务特征独立打乱 3 次。正值表示指标变差，负值表示打乱后反而改善。柱长为绝对值，不能解释因果。</p>
 </template>
 <details v-if="report.features"><summary>候选 {{report.features.length}} · 衍生 {{report.derived.length}} · 排除 {{report.skipped.length}}</summary><p v-if="report.selected_features">最终输入 {{report.selected_features.join(" / ") || "基线"}}</p><p>{{report.features.join(' / ')}}</p><p v-for="s in report.skipped">{{s}}</p></details>
 </div></section>`
}
