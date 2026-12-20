window.BudgetReview={
 props:['report','budget','day','currency'],
 emits:['window'],
 data:()=>({choice:'auto',limit:'0.5',target:3,peek:''}),
 computed:{
   group(){return this.report.budgets[this.budget]},
   selected(){return this.choice==='auto'?this.group.picks[this.limit]:this.choice},
   rows(){
     return Object.keys(this.group.windows[this.day]).map(name=>{
       const windows=Object.entries(this.group.windows).map(([d,r])=>({...r[name],d,dh:r[name].hits-r.X.hits,da:(r[name].amount??r[name].gbp)-(r.X.amount??r.X.gbp)}))
       const sum=k=>windows.reduce((n,r)=>n+r[k],0)
       return {name,windows,x:sum('recall_pp')/windows.length,y:sum('share_pp')/windows.length,worst:Math.min(...windows.map(r=>r.recall_pp)),hits:sum('hits'),dh:sum('dh'),da:sum('da')}
     }).sort((a,b)=>b.y-a.y)
   },
   picked(){return this.rows.find(r=>r.name===this.selected)},
   focus(){return this.rows.find(r=>r.name===this.peek)||this.picked},
   ci(){return this.group.audit[this.selected]?.ci95},
   segment(){return this.group.audit[this.selected]?.windows[this.day]},
   status(){
     if(this.picked.worst < -Number(this.limit))return '复购损失超限'
     return this.picked.y>=this.target?'点估计达标':'金额目标未达成'
   },
   domain(){
     const x=this.rows.map(r=>r.x),y=this.rows.map(r=>r.y)
     return [Math.min(-this.limit,...x)-.18,Math.max(...x)+.18,Math.min(...y)-.35,Math.max(this.target,...y)+.35]
   }
 },
 methods:{
   fmt(n){return (n>0?'+':'')+n.toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:2})},
   x(v){return 56+482*(v-this.domain[0])/(this.domain[1]-this.domain[0])},
   y(v){return 222-191*(v-this.domain[2])/(this.domain[3]-this.domain[2])},
   tick(j,i){return this.domain[j]+(this.domain[j+1]-this.domain[j])*i/4}
 },
 template:`
<div class="review">
 <div class="lab-line"><b>三期策略比较</b>
 <label>复购容忍 <select v-model="limit"><option v-for="v in ['0','0.25','0.5']" :value="v">{{v}} pp</option></select></label>
 <label>金额目标 <select v-model.number="target"><option v-for="v in [3,4,5]">{{v}}</option></select> pp</label>
 </div>
 <div class="lab-line"><button v-for="(label,key) in {auto:'验证期预选','E_cap0.3':'固定策略',X:'概率基准'}" :class="{active:choice===key}" @click="choice=key">{{label}}</button>
 <select aria-label="探索策略" v-model="choice"><option value="auto">自动 · {{group.picks[limit]}}</option><option v-for="r in rows" :value="r.name">{{r.name}}</option></select></div>
 <div class="lab-call">
 <b>{{status}}</b> · {{selected}} 对比 X　{{choice==='auto'?'验证期选定':'手动对照'}} 
 <div class="lab-kpis"><div>金额覆盖差<b>{{fmt(picked.y)}} pp</b></div><div>复购覆盖差<b>{{fmt(picked.x)}} pp</b></div><div>命中变化<b>{{picked.dh>0?'+':''}}{{picked.dh}} 人次</b></div><div>覆盖金额差 · {{currency}}<b>{{fmt(picked.da)}}</b></div></div>
 <small>按窗口等权平均，最差一期复购差 {{fmt(picked.worst)}} pp。验证期同时用于选权重和策略，结果仅作探索，不自动替换基准。</small>
 </div>
 <div class="live-grid">
 <div class="live-panel">
 <h3>复购与金额 · 38 种策略</h3>
 <svg class="lab-chart" viewBox="0 0 570 272" aria-label="实际回测覆盖差散点图">
 <rect :x="x(-limit)" y="31" :width="538-x(-limit)" :height="y(target)-31" fill="#e0f6ec"/>
 <g v-for="i in [0,1,2,3,4]">
 <path :d="'M56 '+y(tick(2,i))+' H538 M'+x(tick(0,i))+' 31 V222'" stroke="#e2e7ef"/>
 <text x="49" text-anchor="end" :y="y(tick(2,i))+4">{{tick(2,i).toFixed(1)}}</text>
 <text :x="x(tick(0,i))" y="239" text-anchor="middle">{{tick(0,i).toFixed(1)}}</text></g>
 <text x="56" y="19">金额覆盖差 ↑</text><text x="297" y="264" text-anchor="middle">复购覆盖差 →（百分点）</text>
 <path :d="'M56 '+y(target)+' H538 M'+x(-limit)+' 31 V222'" stroke="#008477" stroke-dasharray="5 3"/>
 <circle v-for="r in rows" :cx="x(r.x)" :cy="y(r.y)" :fill="r.name.startsWith('E')?'#485beb':'#008477'" stroke="white" r="5" @mouseenter="peek=r.name" @mouseleave="peek=''" @click="choice=r.name"><title>{{r.name}}</title></circle>
 <circle :cx="x(focus.x)" :cy="y(focus.y)" r="9" stroke="#1a2948" stroke-width="2" fill="none" pointer-events="none"/></svg>
 <small>蓝色为集成，绿色为 XGBoost。浅绿区为平均达标范围。</small>
 <p>{{focus.name}} · 复购 {{fmt(focus.x)}} pp · 金额 {{fmt(focus.y)}} pp</p>
 </div>
 <div class="live-panel"><h3>逐期核验 · 点击日期切换下方诊断</h3>
 <div class="lab-scroll"><table class="heat"><thead><tr><th>截止日</th><th>入选 / 命中</th><th>复购差</th><th>金额差</th></tr></thead>
 <tbody><tr v-for="r in picked.windows"><td><button :class="{active:r.d===day}" @click="$emit('window',r.d)">{{r.d}}</button></td><td>{{r.k}} / {{r.hits}}</td><td>{{fmt(r.recall_pp)}} {{r.recall_pp < -limit?'超限':''}}</td><td>{{fmt(r.share_pp)}} {{r.fallback?'已回退':''}}</td></tr></tbody></table></div>
 <p v-if="ci?.share && ci?.recall">95% 区间 · 金额 {{ci.share.map(fmt).join(' 至 ')}} pp，复购 {{ci.recall.map(fmt).join(' 至 ')}} pp</p>
 <small v-else>该策略未单独估计区间。</small>
 <p>选中窗口覆盖 {{(group.windows[day][selected].amount??group.windows[day][selected].gbp).toLocaleString('zh-CN')}} {{currency}}，基准 {{(group.windows[day].X.amount??group.windows[day].X.gbp).toLocaleString('zh-CN')}} {{currency}}。</p>
 <small>value 按预期金额排序，log 将金额对数加入复购评分，cap 限制预测复购损失。结果按实际复购逐期核验。</small>
 </div></div>
 <details v-if="segment" class="live-panel"><summary>{{day}} · {{selected}} 与基准的分群差异</summary>
 <div class="lab-scroll"><table class="heat"><thead><tr><th>客户群</th><th>候选</th><th>入选变化</th><th>命中变化</th><th>金额变化 · {{currency}}</th></tr></thead>
 <tbody><tr v-for="(r,key) in segment.groups"><td>{{({one:'一单',two_four:'二至四单',five_plus:'五单以上',cancel:'有取消记录',top_spend:'消费前 20%'})[key]}}</td>
 <td>{{r.n}}</td><td>{{r.k[2]}}</td><td>{{r.hits[2]}}</td><td>{{fmt((r.amount??r.gbp)[2])}}</td></tr></tbody></table></div>
 <small>使用同一全局名单。取消和高消费客户可能与其他组重叠。<span v-if="segment.without_largest_pp!=null">剔除当期最大客户金额后，金额覆盖差 {{fmt(segment.without_largest_pp)}} pp。</span></small></details>
 <details class="live-panel"><summary>六个候选模型 · 30 轮集成 · {{report.fits}} 次拟合 · {{report.elapsed.toFixed(1)}} 秒</summary>
 <div v-for="(w,name) in report.weights" class="lab-bar"><span>{{({X:'XGBoost',G:'LightGBM',L:'逻辑回归'})[name[0]]}} · {{name.endsWith('extended')?45:17}} 项</span><div><i :style="{width:w*100+'%'}"></i></div>{{(w*100).toFixed(1)}}%</div>
 <p v-for="(metrics,d) in report.validation">{{d}} · 验证 Brier 分数（越小越好）<br><small v-for="(score,k) in metrics">{{k}} {{score.toFixed(4)}}　</small></p>
 </details>
</div>`
}
window.LiveDiagnostics={
 props:{ensemble:Boolean},components:{BudgetReview:window.BudgetReview},
 data:()=>({bundle:null,archive:[],version:'',highlight:'',windows:[],day:'',rid:'',active:'',status:'',error:'',loading:false,waiting:false,cache:{},budget:20,curve:'recall',attr:'gain',expanded:false,groupMetric:'recall',marker:20,seq:0,confirm:false,narrow:false,models:{X1:'XGBoost',G1:'LightGBM',L1:'逻辑回归'},colors:{X1:'#4256d9',G1:'#008477',L1:'#bd651a'}}),
 mounted(){
  const versions=this.published
  const last=localStorage.getItem('dp-diagnostics-version')
  this.version=[last,this.$root.v].find(v=>versions.some(r=>r.id===v))||versions[0]?.id||''
  if(this.version)this.refresh()
 },
 beforeUnmount(){this.seq++;clearTimeout(this.timer)},
 computed:{
  currency(){return this.published.find(v=>v.id===this.version)?.currency||"原币"},
  published(){return this.$root.versions.filter(r=>r.state==='published')},
  result(){return this.ensemble?this.bundle?.windows[this.day]:this.cache[this.rid+'/'+this.day]},
  current(){return this.result.models.X1[this.budget/5-1]},
  top(){return [...this.result.features].sort((a,b)=>b[this.attr]-a[this.attr]).slice(0,this.expanded?100:8)},
  maxBar(){return Math.max(...this.top.map(r=>this.attr==='gain'?r.gain:Math.max(-r.negative,r.positive)),.00001)},
  maxY(){return this.curve==='lift'?Math.max(1.5,Math.ceil(Math.max(...Object.values(this.result.models).flat().map(r=>r.lift||0))*2)/2):1},
  groups(){return Object.entries(this.current.groups).map(([label])=>({label,cells:Object.keys(this.models).map(code=>{
    const g=this.result.models[code][this.budget/5-1].groups[label]
    const ratio=this.groupMetric==='recall'?(g.p?g.h/g.p:null):(g.k?g.h/g.k:null)
    return {...g,code,ratio}
  })}))}
 },
 methods:{
  fmt(n,d=0){return n==null?'—':n.toLocaleString('zh-CN',{minimumFractionDigits:d,maximumFractionDigits:d})},
  pct(n){return n==null?'—':this.fmt(n*100,1)+'%'},
  title(k){
   const raw=k.replace('missingindicator_','')
   const labels={...{"days_since": "截止日减去末次购买日", "gap_mean": "相邻购买日间隔均值", "gap_std": "购买日间隔总体标准差", "order_delta": "近30日订单数减前30日订单数", "recent_share": "近30日订单数 / 近90日订单数", "sku_count": "去重商品数", "units_per_order": "件数 / 订单数", "cancel_share": "取消单数 / 正向与取消单数之和", "amount": "订单金额合计", "aov": "订单金额均值", "maximum": "最大订单金额", "sd": "订单金额样本标准差", "avg_basket": "每单不同商品数的均值", "first_amt": "首单金额", "last_amt": "末单金额", "first_size": "首单商品种数", "last_size": "末单商品种数", "span": "首末单相隔天数", "last_relative": "末单金额 / 平均订单额", "sku_rate": "所购商品90日复购率均值", "max_rate": "所购商品复购率最大值", "mean_pop": "其他成熟买家数加一取对数的均值", "last_rate": "末单商品复购率均值", "rep_share": "购买两单及以上的商品比例", "top_share": "单个商品出现订单数的最高占比", "entropy": "商品订单频次自然对数熵", "weighted_rate": "商品订单频次加权复购率", "slope": "六个30日桶金额的线性斜率", "active_months": "非零金额桶数", "recent_amt_share": "近30日金额占比", "amt_change": "相邻两个30日桶金额差", "last90_share": "近90日金额占比", "gap_cv": "至少三个购买日的间隔标准差 / 均值", "overdue": "距末次购买天数 / 间隔均值", "median_gap": "间隔中位数", "last_gap": "末次间隔", "regularity_observed": "是否至少三个购买日", "alive": "BG/NBD 活跃概率", "purchase90": "BG/NBD 未来90日至少购买一次的概率", "observed_age": "距首个可见购买日天数", "repeat_days": "购买日数减一", "observed_span": "首末可见购买日跨度"},days_since:'距上次购买天数',gap_mean:'平均购买间隔',gap_std:'购买间隔波动',order_delta:'近期订单变化',recent_share:'近期订单占比',sku_count:'商品种类数',units_per_order:'每单件数',cancel_share:'取消订单占比'}
   const name=labels[raw]||raw.replace(/orders_(\d+)/,'近$1天订单数').replace(/active_days_(\d+)/,'近$1天购买天数')
   return name+(raw===k?'':' · 缺失')
  },
  async ensembleStatus(token,requested=''){
    const rows=await this.$root.req('/ml/ensemble?version_id='+encodeURIComponent(this.version))
    if(token!==this.seq)return
    this.archive=rows.filter(r=>r.status==='succeeded')
    const pending=rows.find(r=>['queued','running'].includes(r.status))
    this.active=pending?.id||''
    if(pending){
      sessionStorage.removeItem('dp-ensemble-'+this.version)
      const {name,info={}}=pending.progress||{}
      const phase={queued:'等待训练进程',running:'准备数据',features:'提取特征',fit:'拟合模型',freeze:'冻结策略',budget:'预算验证',publish:'保存结果'}
      this.status=[phase[name]||'正在训练',info.cutoff,info.model,info.total?info.step+' / '+info.total:'',info.budget?info.budget+'%':''].filter(Boolean).join(' · ')
      this.timer=setTimeout(()=>this.ensembleStatus(token).catch(()=>{if(token===this.seq){this.status='连接中断，正在恢复任务状态';this.timer=setTimeout(()=>this.refresh(),2500)}}),1600)
    }else{
      const r=rows[0]
      this.status=r&&r.status!=='succeeded'?'最近任务'+({cancelled:'已取消',failed:'失败',interrupted:'已中断'}[r.status]||r.status)+' '+(r.error||''):''
    }
    const good=this.archive.find(r=>r.id===requested)||this.archive[0]
    if(!good||good.id===this.rid)return
    const report=await this.$root.req('/ml/ensemble/'+good.id+'?version_id='+encodeURIComponent(this.version))
    if(token!==this.seq||report.version!==this.version||report.run!==good.id)return
    this.bundle=report;this.rid=good.id
    this.windows=Object.keys(report.windows).sort()
    this.day=this.windows.at(-1)
    this.models={X1:'XGBoost',G1:'LightGBM',L1:'逻辑回归',E:'加权集成'}
    this.colors.E='#9333ba'
  },
  async refresh(requested=''){
   const token=++this.seq
   clearTimeout(this.timer)
   this.error=this.status=this.rid=this.day=this.active='';this.bundle=null;this.archive=[];this.confirm=false;this.windows=[];this.loading=true
   localStorage.setItem('dp-diagnostics-version',this.version)
   try{
    if(this.ensemble)return await this.ensembleStatus(token,requested)
    const query='?version_id='+encodeURIComponent(this.version)
    const [latest,good]=await Promise.all([this.$root.req('/ml/latest'+query),this.$root.req('/experiments'+query)])
    if(token!==this.seq)return
    if(latest.id && ['running','queued'].includes(latest.status)){
      sessionStorage.removeItem('dp-train-'+this.version);this.active=latest.id;this.status='训练进行中 · '+latest.id.slice(0,8);this.poll(token)
    }else if(latest.id && latest.status!=='succeeded'){
      const info=await this.$root.req('/runs/'+latest.id)
      if(token!==this.seq)return
      this.status='最近任务'+({cancelled:'已取消',failed:'失败',interrupted:'中断'}[latest.status]||latest.status)+' '+(info.error||'')+(good.id?' · 展示上次成功结果':'')
    }
    if(!good.id)return
    const report=await this.$root.req('/experiments/'+good.id)
    if(token!==this.seq)return
    this.rid=good.id;this.windows=Object.keys(report.windows).sort()
    this.day=this.windows.at(-1)
    await this.load(token)
   }catch(e){if(token===this.seq)this.error=e.message}
   finally{if(token===this.seq)this.loading=false}
  },
  async load(token=this.seq){
    if(this.ensemble)return
    this.error='';const day=this.day,key=this.rid+'/'+day
    if(this.cache[key])return
    this.loading=true
    try{
     const r=await this.$root.req('/experiments/'+this.rid+'/diagnostics?'+new URLSearchParams({version_id:this.version,window:day}))
     if(token===this.seq&&r.version===this.version&&r.window===day&&r.run===this.rid)this.cache[key]=r
    }catch(e){if(token===this.seq)this.error=e.message}
    finally{if(token===this.seq)this.loading=false}
  },
  poll(token){
    this.timer=setTimeout(async()=>{
     if(token!==this.seq)return
     try{
      const r=await this.$root.req('/runs/'+this.active)
      if(token!==this.seq)return
      if(['running','queued'].includes(r.status)){this.status=r.status==='queued'?'等待训练进程':'正在训练与验证';this.poll(token)}
      else this.refresh()
     }catch{if(token===this.seq){this.status='连接中断，正在恢复任务状态';this.poll(token)}}
    },1800)
  },
  async submit(cancel=false){
    if(this.waiting||(!cancel&&(!this.confirm||this.active)))return
    this.waiting=true
    try{
      const key=(this.ensemble?'dp-ensemble-':'dp-train-')+this.version
      const idem=cancel?null:(sessionStorage.getItem(key)||crypto.randomUUID())
      if(!cancel)sessionStorage.setItem(key,idem)
      await this.$root.req(cancel?'/runs/'+this.active+'/cancel':this.ensemble?'/ml/ensemble':'/experiments',cancel?{}:{version_id:this.version,...(this.ensemble?{confirmed:true}:{})},'POST',idem)
      sessionStorage.removeItem(key)
      await this.refresh()
    }catch(e){this.error=e.message+'，请刷新状态后重试'}
    finally{this.waiting=false;this.confirm=false}
  },
  y(v){return 213-185*v/this.maxY},
  line(rows){
    const points=rows.filter(r=>r[this.curve]!=null).map(r=>(48+r.pct*5.1)+','+this.y(r[this.curve]))
    if(this.curve!=='lift')points.unshift('48,213')
    return points.join(' ')
  },
  save(){
   const a=document.createElement('a')
   a.href=URL.createObjectURL(new Blob([JSON.stringify({budget:this.budget,day:this.day,selection:this.bundle?{method:this.$refs.review.selected,choice:this.$refs.review.choice,target:this.$refs.review.target,limit:Number(this.$refs.review.limit),status:this.$refs.review.status}:undefined,...(this.bundle||this.result)},null,2)],{type:'application/json'}))
   a.download='CartScope-'+this.day+'-diagnostics.json';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000)
  }
 },
 template:`
<div class="live">
 <div class="lab-line">
 <strong>{{ensemble?'集成回测':'我的回测'}}</strong>
 <select aria-label="回测数据" v-if="published.length" v-model="version" :disabled="waiting" @change="refresh">
 <option v-for="v in published" :value="v.id">{{v.name}} · {{v.id.slice(0,6)}}</option></select>
 <select v-if="ensemble&&archive.length" aria-label="历史任务" :value="rid" :disabled="loading||waiting" @change="refresh($event.target.value)"><option v-for="r in archive" :value="r.id">{{new Date(r.created*1000).toLocaleString()}} · {{r.id.slice(0,6)}}</option></select>
 <select v-if="windows.length" aria-label="回测窗口" v-model="day" :disabled="loading" @change="load()"><option v-for="d in windows">{{d}}</option></select>
 <button v-if="version" @click="refresh" :disabled="waiting||loading">刷新状态</button>
 <button v-if="active" :disabled="waiting" @click="submit(true)">取消训练</button>
 <button v-else-if="version" :disabled="waiting||loading" @click="confirm=!confirm">{{confirm?'收起计划':'新建训练'}}</button>
 </div>
 <p v-if="!version">尚无已发布的数据。<button @click="$root.go(0)">前往数据管理</button></p>
 <div v-if="confirm" class="lab-call">{{ensemble?'使用 17 / 45 项特征训练六个分类器和一个金额模型。两期验证、三期测试，共 35 次拟合。比较 38 种策略和三档预算，保存汇总，不自动替换基准。':'在当前版本训练 XGBoost、LightGBM 和逻辑回归，使用 180 天交易预测随后 90 天复购。将运行本地滚动回测并保存模型。'}}<button class="primary" :disabled="waiting" @click="submit(false)">确认开始训练</button></div>
 <p v-if="status" role="status">{{status}}</p>
 <p v-if="error" role="alert">{{error}} <button @click="refresh">重试</button></p>
 <p v-if="loading">正在核验模型、客户集合和复购标签…</p>
 <p v-else-if="!rid&&version&&!active&&!error">当前版本尚无成功回测，请先新建训练。</p>
 <template v-if="result">
 <div class="lab-line"><b>历史验证 · 截止 {{day}}</b><small>实际标签 90 天 · {{currency}}</small>
 <button v-for="b in [10,20,30]" :class="{active:b===budget}" @click="budget=marker=b">{{b}}%</button>
 <button @click="save">下载汇总</button></div>
 <budget-review :currency="currency" ref="review" v-if="bundle" :key="rid" :report="bundle" :day="day" :budget="budget" @window="day=$event"></budget-review>
 <h3 v-if="bundle" style="margin:24px 0 10px">单期模型诊断 · {{day}} · 以下按复购概率排序</h3>
 <div class="lab-call">
 <b>XGBoost</b>　从 {{fmt(result.n)}} 人中选出 {{fmt(current.k)}} 人，命中 {{fmt(current.hits)}} 人
 <div class="lab-kpis"><div>复购覆盖<b>{{pct(current.recall)}}</b></div><div>销售额覆盖<b>{{pct(current.share)}}</b></div><div>Lift<b>{{fmt(current.lift,2)}}×</b></div><div>覆盖金额 · {{currency}}<b>{{fmt(current.amount,2)}}</b></div></div>
 <small>Lift 为入选客户复购率与全体复购率的比值。金额为名单内历史成交额，不代表营销增收。</small>
 </div>
 <div class="live-grid">
 <div class="live-panel">
 <h3>预算与收益</h3>
 <div class="lab-line"><button v-for="(label,k) in {recall:'累计复购',share:'累计金额',lift:'Lift'}" :class="{active:curve===k}" @click="curve=k">{{label}}</button></div>
 <svg class="lab-chart" viewBox="0 0 584 250" aria-label="三种模型随触达比例变化的表现">
 <g v-for="i in [0,1,2,3,4]"><path :d="'M48 '+y(maxY*i/4)+' H558'" stroke="#dfe5ed"/><text x="44" text-anchor="end" :y="y(maxY*i/4)+4">{{curve==='lift'?fmt(maxY*i/4,1):i*25+'%'}}</text><text :x="48+i*127.5" y="236" text-anchor="middle">{{i*25}}%</text></g>
 <path :d="curve==='lift'?'M48 '+y(1)+' H558':'M48 213 L558 28'" stroke="#98a3b7" stroke-dasharray="5 4"/>
 <path :d="'M'+(48+marker*5.1)+' 28 V213'" stroke="#94a3b8"/>
 <g v-for="(rows,k) in result.models" :opacity="highlight && k!==highlight ? 0.08 : 1"><polyline :points="line(rows)" :stroke="colors[k]" stroke-width="3" fill="none"/><circle v-if="rows[marker/5-1][curve]!=null" :cx="48+marker*5.1" :cy="y(rows[marker/5-1][curve])" r="5" :fill="colors[k]" stroke="white"/></g>
 <rect v-for="i in 20" :x="35+i*25.5" y="24" width="26" height="190" fill="transparent" @mouseenter="marker=i*5" @click="marker=i*5"/>
 </svg>
 <label>查看曲线 · 触达 {{marker}}%<input aria-label="曲线触达比例" type="range" min="5" max="100" step="5" v-model.number="marker"></label>
 <div class="lab-line"><button v-for="(label,k) in models" :class="{active:highlight===k}" :aria-pressed="highlight===k" @click="highlight=highlight===k?'':k" :style="{color:colors[k]}">● {{label}} {{curve==='lift'?fmt(result.models[k][marker/5-1].lift,2):pct(result.models[k][marker/5-1][curve])}}</button></div>
 <small>点击图例突出单个模型。虚线表示按总体比例覆盖。拖动滑块只查看曲线，不改变上方预算。</small>
 </div>
 <div class="live-panel">
 <h3>客户分群 · {{budget}}% 预算</h3>
 <div class="lab-line"><button :class="{active:groupMetric==='recall'}" @click="groupMetric='recall'">复购覆盖率</button><button :class="{active:groupMetric==='precision'}" @click="groupMetric='precision'">精准率</button></div>
 <div class="lab-scroll"><table class="heat"><thead><tr><th>近 180 天</th><th v-for="m in models">{{m}}</th></tr></thead><tbody><tr v-for="g in groups"><td>{{g.label}}</td><td v-for="c in g.cells" :title="'候选 '+c.n+' · 入选 '+c.k+' · 复购 '+c.p+' · 命中 '+c.h" :style="{background:c.ratio==null?'#eee':'rgba(66,86,217,'+(.05+.94*c.ratio)+')',color:c.ratio>.62?'white':'#14233d'}">{{pct(c.ratio)}}<br>{{c.h}} / {{groupMetric==='recall'?c.p:c.k}}</td></tr></tbody></table></div>
 <small>深色表示比例更高。命中人数 / {{groupMetric==='recall'?'组内复购人数':'组内入选人数'}}。各组沿用全局名单，取消与高消费客户可与订单组重叠。</small>
 </div>
 </div>

 <div class="live-panel">
 <div class="lab-line"><b>XGBoost · 特征解释</b><button :class="{active:attr==='gain'}" @click="attr='gain'">特征重要性</button><button :class="{active:attr==='magnitude'}" @click="attr='magnitude'">SHAP 贡献</button><button @click="expanded=!expanded">{{expanded?'收起':'全部特征'}}</button></div>
 <p v-if="attr==='gain'">按训练时所有分裂的总增益占比排序。</p>
 <p v-else><span style="color:#b45309">← 降低评分</span>　<span style="color:#4256d9">提高评分 →</span>　按平均绝对 SHAP 值排序，单位为对数几率。</p>
 <div class="live-feature" v-for="r in top" :title="r.name">
 <span>{{title(r.name)}}</span>
 <div v-if="attr==='gain'"><i :style="{width:100*r.gain/maxBar+'%'}"></i></div>
 <div v-else class="bidir"><i :style="{right:'50%',width:-50*r.negative/maxBar+'%',background:'#c76927'}"></i><i :style="{left:'50%',width:50*r.positive/maxBar+'%'}"></i></div>
 <b>{{attr==='gain'?pct(r.gain):fmt(r.magnitude,4)}}</b>
 <small v-if="attr==='magnitude'">{{fmt(r.negative,4)}} / +{{fmt(r.positive,4)}}</small>
 </div>
 <small v-if="attr==='magnitude'">两侧分别汇总全体候选的负、正贡献均值。条长反映本期模型行为，不表示因果效应。</small>
 </div>
 <details class="live-panel"><summary>计算依据与模型版本</summary>
 <p>回测 {{rid}} · 数据 {{version}} · XGBoost SHA-256 {{result.model_hash}}</p>
 <p>复购覆盖 {{current.hits}} / {{result.positives}}，金额覆盖 {{fmt(current.amount,3)}} / {{fmt(result.gross,3)}} {{currency}}。以未舍入数计算。</p>
 <template v-if="bundle"><p>训练截面 {{bundle.training[day].join('、')}}。SHAP 解释 45 项 XGBoost 子模型，未包含集成及金额排序的影响。缺失指示列由训练期生成。</p><p v-for="(s,k) in result.seconds">{{k}} · 拟合与评分 {{fmt(s,3)}} 秒</p></template>
 <template v-else><p v-for="(m,k) in models">{{m}} · 14 项特征 · 本期拟合 {{fmt(result.seconds[k],3)}} 秒</p></template>
 </details>
 </template>
</div>`
}
window.MLLab = {
 components:{LiveDiagnostics:window.LiveDiagnostics,DecisionAgent:window.DecisionAgent},
 data:()=>({live:location.hash==='#ensemble'?'ensemble':location.hash==='#diagnostics',sources:[],id:0,b:20,selected:'E_cap0.3',view:0,mode:0,hover:'',date:'',error:'',busy:false,history:[],message:'',role:'固定策略',step:0,plan:true,form:{id:0,b:20,target:3,tol:.5},tol:.5,target:3,validation:'',stamp:0}),
 mounted(){if(this.$root.mlQuestion||location.hash==='#decision')this.live='decision';this.load()},
 beforeUnmount(){this.abort()},
 computed:{
  source(){return this.sources[this.id]},
  group(){return this.source.budgets[this.b]},
  dates(){return Object.keys(this.group.windows)},
  ladder(){
    return [10,20,30].map(b=>{
      const group=this.source.budgets[b],name=this.role==='自动选型'?group.auto:this.selected
      const periods=Object.values(group.windows)
      const diff=(r,k)=>(r[name][k]-r.X[k])*100
      return {b,name,dx:Math.min(...periods.map(r=>diff(r,'recall'))),dy:periods.reduce((v,r)=>v+diff(r,'share'),0)/periods.length}
    })
  },
  rows(){
   const windows=this.group.windows
   return Object.keys(windows[this.dates[0]]).map(name=>{
    const periods=this.dates.map((d,i)=>{
     const r=windows[d][name],x=windows[d].X
     return {...r,d,n:this.group.counts[i],base:x,dx:100*(r.recall-x.recall),dy:100*(r.share-x.share),dh:r.hits-x.hits,da:r.amount-x.amount}
    })
    const sum=k=>periods.reduce((a,r)=>a+r[k],0)
    return {name,periods,dx:sum('dx')/periods.length,dy:sum('dy')/periods.length,dh:sum('dh'),da:sum('da'),hits:sum('hits'),k:sum('k'),worst:Math.min(...periods.map(r=>r.dx))}
   }).sort((a,b)=>b.dy-a.dy)
  },
  pick(){return this.rows.find(r=>r.name===this.selected)},
  detail(){return this.pick.periods.find(r=>r.d===this.date)||this.pick.periods[0]},
  focus(){return this.rows.find(r=>r.name===this.hover)||this.pick},
  ci(){return this.group.ci[this.selected]},
  ok(){return this.pick.worst>=-this.tol},
  status(){return !this.ok?'复购损失超限':this.pick.dy<this.target?'金额目标未达成':'点估计达标'},
  bounds(){
    const xs=this.rows.map(r=>r.dx),ys=this.rows.map(r=>r.dy)
    return [Math.min(...xs,-this.tol)-.18,Math.max(...xs,0)+.22,Math.min(...ys,0)-.4,Math.max(...ys,this.target)+.55]
  },
  key(){return [this.source.version,this.b,this.selected,this.role,this.tol,this.target].join('/')},
  models(){return Object.entries(this.source.weights).sort((a,b)=>b[1]-a[1])},
  metric(){const m=this.source.metrics;return m?.[this.validation]||Object.values(m||{})[0]}
 },
 methods:{
  async load(){
   this.error=''
   try{
    const response=await fetch('/assets/ml.json',{cache:'no-cache'})
    if(!response.ok)throw Error('回放资源不可用')
    const data=await response.json()
    for(const s of data)for(const b of [10,20,30]){
     const g=s.budgets[b]
     if(!Object.keys(g.windows).length)throw Error('没有成熟的 90 天窗口')
     for(const rows of Object.values(g.windows)){
      if(!rows.X||!rows[g.auto]||!rows['E_cap0.3'])throw Error('策略结果不完整')
      if(!rows.X.recall)throw Error('复购分母缺失，需重新核对标签')
      if(!rows.X.share)throw Error('金额分母缺失，需重新核对交易')
     }
    }
    this.sources=data
    try{this.history=JSON.parse(localStorage.getItem('dp-lab-v1')||'[]').filter(r=>r.key)}catch{this.message='历史记录不可读，请下载汇总留存'}
   }catch(e){this.error=e.message+'。请检查冻结数据并重试。'}
  },
  scale(k,v){
    const values=[0,...this.ladder.map(r=>r[k]),k==='dx'?-this.tol:this.target]
    const min=Math.min(...values),max=Math.max(...values)
    return 5+90*(v-min)/(max-min||1)
  },
  bar(k,v){
    const x=this.scale(k,v),zero=this.scale(k,0)
    return {left:Math.min(x,zero)+'%',width:Math.abs(x-zero)+'%',background:v<(k==='dx'?-this.tol:this.target)?'#be6426':'#09896c'}
  },
  num(x,d=2){return x.toLocaleString('zh-CN',{minimumFractionDigits:d,maximumFractionDigits:d})},
  pp(x){return (x>0?'+':'')+this.num(x)},
  px(v){const [l,r]=this.bounds;return 55+(v-l)*530/(r-l)},
  py(v){const [,,l,r]=this.bounds;return 252-(v-l)*218/(r-l)},
  tick(i,axis){const j=axis*2;return this.bounds[j]+i*(this.bounds[j+1]-this.bounds[j])/4},
  choose(name,role='探索策略'){this.selected=name;this.role=role;this.hover='';this.message='';this.view=0},
  budget(b){
    this.b=this.form.b=b
    this.choose(this.role==='自动选型'?this.group.auto:this.selected,this.role)
  },
  abort(){this.controller?.abort();this.stamp++;if(this.busy){this.busy=false;this.message='已中止，保留上次完整结果'}},
  async apply(){
    if(this.busy)return
    const {id,b,target,tol}=this.form
    if(![10,20,30].includes(b)||!Number.isFinite(target)||target<0||target>100||!Number.isFinite(tol)||tol<0||tol>100){this.message='请选择 10%、20%、30% 预算，阈值须在 0 至 100 之间';return}
    const token=++this.stamp
    this.busy=true;this.message='';this.step=0
    try{
      this.controller=new AbortController()
      const response=await fetch('/assets/ml.json',{signal:this.controller.signal,cache:'no-store'})
      if(!response.ok)throw Error('回放文件读取失败')
      const current=await response.json()
      if(current[id]?.version!==this.sources[id].version)throw Error('快照已变化，请刷新页面')
      const s=this.sources[id],g=s.budgets[b]
      for(const rows of Object.values(g.windows)){
        await new Promise(requestAnimationFrame)
        if(token!==this.stamp)return
        if(!rows.X||!rows[g.auto])throw Error('缺少基准或自动策略')
        this.step++
      }
      Object.assign(this,{id,b,target,tol,date:'',validation:'',plan:false})
      this.choose('E_cap0.3','固定策略')
      this.message='已核对 '+this.step+' 期结果 · 未重新训练'
    }catch(e){if(token===this.stamp)this.message=e.message+'，请重试'}
    finally{if(token===this.stamp)this.busy=false}
  },
  save(){
    const item={key:this.key,id:this.id,b:this.b,selected:this.selected,role:this.role,tol:this.tol,target:this.target,version:this.source.version,source:this.source.source,status:this.status,result:this.pick,ci:this.ci}
    const next=[item,...this.history.filter(r=>r.key!==this.key)].slice(0,20)
    try{localStorage.setItem('dp-lab-v1',JSON.stringify(next));this.history=next;this.message='已保存至本机 · 最近 20 份'}catch{this.message='本地空间不足，请下载汇总'}
  },
  restore(r){
    if(this.sources[r.id]?.version!==r.version){this.message='快照已更新，请下载原报告核对';return}
    this.form={id:r.id,b:r.b,tol:r.tol,target:r.target}
    Object.assign(this,this.form,{date:'',validation:'',plan:false})
    this.choose(r.selected,r.role)
  },
  download(r){
    const a=document.createElement('a')
    a.href=URL.createObjectURL(new Blob([JSON.stringify(r,null,2)],{type:'application/json'}))
    a.download='CartScope-'+r.version+'-'+r.b+'.json';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000)
  }
 },
 template:`
<div class="lab-switch"><button :class="{active:!live}" @click="live=false">历史样例</button><button :class="{active:live===true}" @click="live=true">我的回测</button><button :class="{active:live==='ensemble'}" @click="live='ensemble'">集成回测</button><button :class="{active:live==='decision'}" @click="live='decision'">决策助手</button></div>
 <decision-agent v-if="live==='decision'"></decision-agent><live-diagnostics v-else-if="live"  :key="String(live)" :ensemble="live==='ensemble'"></live-diagnostics>
 <div class="lab" v-else>
 <div v-if="error" role="alert">{{error}} <button @click="load">重新加载</button></div>
 <div v-else-if="!source">读取历史汇总…</div>
 <template v-else>
 <div class="lab-mobile"><button :class="{active:plan}" @click="plan=true">分析计划</button><button :class="{active:!plan}" @click="plan=false">分析报告</button></div>
 <div class="lab-left" :class="{hiddenSmall:!plan}">
 <h2>策略实验室</h2>
 <p>在有限触达预算内，能否覆盖更多销售额，同时守住复购人数？</p>
 <fieldset :disabled="busy">
 <label>历史样本<select v-model="form.id"><option v-for="(s,i) in sources" :value="i">{{s.source}} · {{s.unit}}</option></select></label>
 <label>触达预算<select v-model="form.b"><option v-for="n in [10,20,30]" :value="n">{{n}}% 的候选客户</option></select></label>
 <label>复购最多下降（百分点）<input type="number" min="0" max="100" step=".1" v-model.number="form.tol"></label>
 <label>金额至少提升（百分点）<input type="number" min="0" max="100" step=".1" v-model.number="form.target"></label>
 <button class="primary" @click="apply">确认并回放</button>
 </fieldset>
 <div v-if="busy">核对历史窗口 · {{step}} 期完成</div><button v-if="busy" @click="abort">中止回放</button>
 <p role="status">{{message}}</p>
 <small>仅使用冻结汇总。阈值调整用于复核，自动选型沿用原实验的 0.5 个百分点容忍度。</small>
 <h3>本机报告 · {{history.length}}</h3>
 <div class="lab-record" v-for="r in history" :key="r.key"><button :disabled="busy" @click="restore(r)">{{r.source}} · {{r.b}}%<br>{{r.selected}} · {{r.status}}</button><button @click="download(r)">下载</button></div>
 </div>
 <div class="lab-sheet" :inert="busy" :class="{hiddenSmall:plan}">
 <div class="lab-line"><strong>{{source.source}} / 历史回放</strong><small>{{dates.at(-1)}} · 基准 X · {{source.unit}}</small>
 <div><button v-for="n in [10,20,30]" :disabled="busy" :class="{active:b===n}" @click="budget(n)">{{n}}%</button></div>
 <button @click="save">保存报告</button><small v-if="message.startsWith('已保存')">{{message}}</small></div>
 <div class="lab-line"><button v-for="(name,i) in ['固定策略','自动选型','概率基准']" :class="{active:role===name}" @click="choose(['E_cap0.3',group.auto,'X'][i],name)">{{name}}</button><small>{{selected}} · {{pick.k}} 个触达名额</small></div>
 <div class="lab-call" aria-live="polite">
 <strong>{{status}}</strong> · {{pick.da>=0?'多':'少'}}覆盖 {{num(Math.abs(pick.da),id?3:2)}} {{source.unit}}，{{pick.dh>=0?'多':'少'}}命中 {{Math.abs(pick.dh)}} 人次
 <div class="lab-kpis">
 <button @click="view=2">金额覆盖差<b>{{pp(pick.dy)}} pp</b></button>
 <button @click="view=2">复购覆盖差<b>{{pp(pick.dx)}} pp</b></button>
 <button @click="view=2">命中人次<b>{{num(pick.hits,0)}}</b></button>
 </div>
 <small>{{dates.length}} 个测试窗口 · 最差一期复购 {{pp(pick.worst)}} pp。{{id?'历史探索结果，固定策略为事后候选。':'单期结果无法保证未来表现。'}}覆盖金额不代表新增收入。</small>
 </div>
 <div class="lab-line"><button v-for="(v,i) in ['策略比较','模型与特征','计算依据']" :class="{active:view===i}" @click="view=i">{{v}}</button></div>

 <template v-if="view===0">
 <div class="lab-line"><b>覆盖率权衡 · 38 种策略</b><button @click="mode=1-mode">{{mode?'查看散点图':'查看数据表'}}</button></div>
 <template v-if="!mode">
 <svg class="lab-chart" viewBox="0 0 610 300" aria-label="策略散点图，右上绿色区域达到平均目标，逐期结果见明细">
 <rect :x="px(-tol)" y="34" :width="585-px(-tol)" :height="py(target)-34" fill="#e3f6ef"/>
 <g v-for="i in [0,1,2,3,4]">
 <path :d="'M55 '+py(tick(i,1))+' H585 M'+px(tick(i,0))+' 34 V252'" stroke="#e3e8f0" fill="none"/>
 <text x="48" :y="py(tick(i,1))+4" text-anchor="end">{{num(tick(i,1),1)}}</text>
 <text :x="px(tick(i,0))" y="269" text-anchor="middle">{{num(tick(i,0),1)}}</text></g>
 <path :d="'M55 '+py(target)+' H585 M'+px(-tol)+' 34 V252'" stroke="#09896c" stroke-dasharray="5 4" fill="none"/>
 <text x="55" y="20">金额覆盖差 ↑</text><text x="325" y="293" text-anchor="middle">复购覆盖差 →（百分点）</text>
 <text x="585" text-anchor="end" y="20">目标 +{{target}}　容忍 −{{tol}}</text>
 <circle v-for="r in rows" :key="r.name" :cx="px(r.dx)" :cy="py(r.dy)" r="5" stroke="white" :fill="r.name.startsWith('E')?'#485beb':'#0d9488'" @mouseenter="hover=r.name" @mouseleave="hover=''" @click="choose(r.name)"><title>{{r.name}} · 复购 {{pp(r.dx)}} · 金额 {{pp(r.dy)}}</title></circle>
 <circle :cx="px(focus.dx)" :cy="py(focus.dy)" r="9" stroke="#17213c" stroke-width="2.5" fill="none" pointer-events="none"/>
 </svg>
 <small><span style='color:#0d9488'>●</span> X 单模型　<span style='color:#485beb'>●</span> E 集成　浅绿区为平均达标范围，仍需逐期核验。</small>
 <p>{{focus.name}}　复购 {{pp(focus.dx)}} pp　金额 {{pp(focus.dy)}} pp</p>
 </template>
 <div v-else class="lab-scroll"><table><thead><tr><th>策略</th><th>复购差</th><th>金额差</th><th>命中</th></tr></thead><tbody>
 <tr v-for="r in rows"><td><button :class="{active:selected===r.name}" @click="choose(r.name);mode=0">{{r.name}}</button></td><td>{{pp(r.dx)}}</td><td>{{pp(r.dy)}}</td><td>{{r.hits}}</td></tr></tbody></table></div>
 <h3>预算敏感性 · {{role}}</h3>
 <div class="lab-ladder"><span>预算</span><span>最差复购差</span><span>平均金额差</span></div>
 <button class="lab-ladder" v-for="r in ladder" :disabled="busy" :class="{active:b===r.b}" @click="budget(r.b)" :title="r.name">
 <b>{{r.b}}%</b><span v-for="k in ['dx','dy']"><span class="lab-track"><i :style="bar(k,r[k])"></i><em :style="{left:scale(k,k==='dx'?-tol:target)+'%'}"></em></span>{{pp(r[k])}}</span>
 </button>
 <small>各列独立刻度 · 竖线为门槛，橙色未达标。{{role==='自动选型'?'各档使用对应的自动策略。':'各档使用同一策略。'}}</small>
 <h3>逐期明细 · {{selected}}</h3>
 <div class="lab-scroll"><table><thead><tr><th>截止日</th><th>复购差</th><th>金额差</th><th>命中</th><th>覆盖金额</th></tr></thead>
 <tbody><tr v-for="r in pick.periods"><td><button @click="date=r.d;view=2">{{r.d}}</button></td><td>{{pp(r.dx)}} {{r.dx < -tol?'超限':''}}</td><td>{{pp(r.dy)}}</td><td>{{r.hits}}</td><td>{{num(r.amount,id?3:2)}}</td></tr></tbody></table></div>
 <p v-if="ci?.share && ci?.recall">95% 区间 · 复购 {{ci.recall.map(pp).join(' 至 ')}} pp，金额 {{ci.share.map(pp).join(' 至 ')}} pp</p><small v-else>该组合未提供置信区间。</small>
 </template>
 <template v-if="view===1">
 <h3>集成权重 · 30 轮验证投票</h3>
 <div class="lab-bar" v-for="[name,w] in models">
 <span>{{({X:'XGBoost',L:'逻辑回归',G:'LightGBM'})[name[0]]}} · {{source.sizes[+name.endsWith('compact')]}} 项</span>
 <div><i :style="{width:w*100+'%'}"></i></div>{{num(w*100,1)}}%</div>
 <p>{{id?'含商品、取消与购买周期特征。':'缺少商品及退款字段，使用缩减配方。'}} {{source.seconds?'整轮实验 '+num(source.seconds,1)+' 秒，拟合 '+source.fits+' 次。':'训练耗时未记录。'}}</p>
 <template v-if="metric"><select aria-label="验证窗口" v-model="validation"><option value="" disabled>选择验证窗口</option><option v-for="d in Object.keys(source.metrics)">{{d}}</option></select>
 <h3>验证集 · {{validation||Object.keys(source.metrics)[0]}}</h3>
 <table><thead><tr><th>配方</th><th>Brier ↓</th><th>AP ↑</th></tr></thead><tbody><tr v-for="(r,k) in metric"><td>{{k}}</td><td>{{num(r.brier,4)}}</td><td>{{num(r.ap,4)}}</td></tr></tbody></table></template>
 <small v-else>验证集逐模型指标未提供。</small>
 </template>
 <template v-if="view===2">
 <div class="lab-line"><b>证据 · {{source.version}}</b><select aria-label="证据窗口" v-model="date"><option value="" disabled>选择截止日</option><option v-for="d in dates">{{d}}</option></select></div>
 <p>{{detail.d}} · {{selected}} 对比 X · 未来 90 天正向成交</p>
 <p>名单口径 {{detail.n}} × {{b}}% 向下取整，入选 {{detail.k}} 人。</p>
 <div class="lab-scroll"><table><thead><tr><th>指标</th><th>基准</th><th>当前策略</th></tr></thead><tbody>
 <tr><td>复购覆盖</td><td v-for="r in [detail.base,detail]">{{r.hits}} / {{Math.round(detail.base.hits/detail.base.recall)}}<br>{{num(r.recall*100)}}%</td></tr>
 <tr><td>金额覆盖</td><td v-for="r in [detail.base,detail]">{{num(r.amount,id?3:2)}} / {{num(detail.base.amount/detail.base.share,id?3:2)}}<br>{{num(r.share*100)}}%</td></tr>
 <tr><td>精准率</td><td v-for="r in [detail.base,detail]">{{r.hits}} / {{r.k}}<br>{{num(100*r.hits/r.k)}}%</td></tr>
 </tbody></table></div>
 <p>分母按基准命中和未舍入覆盖率还原。差值按两种策略覆盖率相减后乘 100，跨期等权平均，金额与人次累加。</p>
 <p>X 按 XGBoost 复购概率排序，E 按集成概率排序。value 按概率乘条件金额，log 加入预期金额的对数项，cap 限制模型预测复购损失。实际超限按最差窗口判定。</p>
 <small>汇总快照 {{key}} · 不含客户标识或原始名单。</small>
 </template>
 </div></template></div>`
}
