window.DecisionAgent={
 data:()=>({v:'',sid:'',parent:'',rows:[],q:'',mode:'',day:'',budget:'',loss:'',target:'',agree:false,strict:false,rounds:0,retrain:false,error:'',draft:null,report:null,loading:false,processing:'',progress:'',purpose:'',consent:false,seq:0,scope:false}),
 computed:{
   published(){return this.$root.versions.filter(v=>v.state==='published')},
   plan(){return this.draft?.plan||this.report?.plan},
   r(){return this.report?.result},
   key(){return 'dp-decision-'+this.v},
   disabled(){return this.loading||!!this.processing},
   current(){return this.published.find(x=>x.id===this.v)}
 },
 mounted(){
   this.v=this.published.find(x=>x.id===this.$root.v)?.id||this.published[0]?.id
   const incoming=this.$root.mlQuestion
   this.$root.mlQuestion=''
   if(this.v)this.open(incoming)
 },
 beforeUnmount(){clearTimeout(this.timer);this.seq++},
 methods:{
   fmt(x,d=2){return x==null?'未测':x.toLocaleString('zh-CN',{minimumFractionDigits:d,maximumFractionDigits:d})},
   sign(x){return (x>0?'+':'')+this.fmt(x)},
   async open(incoming=''){
    this.seq++;clearTimeout(this.timer)
    this.rows=[];this.sid=localStorage.getItem(this.key)||'';this.processing='';this.reset()
    this.q=incoming||''
    if(incoming&&this.$root.parent)this.scope=true
    if(!this.sid)return
    this.loading=true
    try{await this.list();const latest=this.rows[0];if(latest&&['queued','running'].includes(latest.status))this.poll(latest.id)
      else if(!incoming&&latest?.status==='succeeded')await this.select(latest.id)
    }catch(e){this.error=e.message}finally{this.loading=false}
   },
   reset(){
    Object.assign(this,{parent:'',q:'',mode:'',day:'',budget:'',loss:'',target:'',strict:false,agree:false,rounds:0,retrain:false,report:null,draft:null,purpose:'',consent:false,error:'',scope:false})
   },
   async list(){this.rows=await this.$root.req('/ml/decisions?session_id='+this.sid)},
   async select(id){
    this.reset();this.loading=true
    try{this.report=await this.$root.req('/ml/decisions/'+id+'?session_id='+this.sid);this.parent=id}
    catch(e){this.error=e.message}finally{this.loading=false}
   },
   async propose(){
    if(this.disabled||this.scope)return
    this.error='';this.loading=true;this.draft=null;this.consent=false
    try{
     if(!this.sid){this.sid=(await this.$root.req('/sessions',{version_id:this.v})).session_id;localStorage.setItem(this.key,this.sid)}
     const input={session_id:this.sid,question:this.q||'全店复购与销售额覆盖分析',parent:this.parent||null,strict:this.strict,agree90:this.agree,rounds:this.rounds,retrain:this.retrain}
     for(const k of ['mode','day','budget','loss','target'])if(this[k]!=='')input[k]=this[k]
     this.draft=await this.$root.req('/ml/plans',input)
     this.report=null
    }catch(e){this.error=e.message}finally{this.loading=false}
   },
   async run(){
    if(!this.draft||this.disabled)return
    this.loading=true;this.error=''
    try{
     const path='/ml/plans/'+this.draft.plan_id
     const ref={session_id:this.sid,plan_hash:this.draft.plan_hash}
     await this.$root.req(path+'/confirm',{...ref,confirmed:true})
     const task=await this.$root.req(path+'/runs',ref)
     this.poll(task.run_id)
    }catch(e){this.error=e.message}finally{this.loading=false}
   },
   async poll(id){
    this.processing=id;const token=this.seq
    try{
     const run=await this.$root.req('/runs/'+id)
     if(token!==this.seq)return
     if(['running','queued'].includes(run.status)){
      this.progress=run.status==='queued'?'等待本地工作进程':'正在执行已确认计划'
     }else{
      await this.list();this.processing=''
      if(run.status==='succeeded')await this.select(id)
      else{this.draft=null;this.error=run.error||'任务中止，可重新规划'}
      return
     }
    }catch{this.progress='连接中断，正在恢复'}
    this.timer=setTimeout(()=>this.poll(id),1500)
   },
   async cancel(){try{await this.$root.req('/runs/'+this.processing+'/cancel',{})}catch(e){this.error=e.message}},
   async download(list){
    try{
     let blob
     if(list){
      if(!this.consent||this.purpose.trim().length<2)return
      const res=await fetch('/api/v1/ml/decisions/'+this.parent+'/export',{method:'POST',headers:{'X-CSRF-Token':this.$root.cfg.csrf,'Content-Type':'application/json'},body:JSON.stringify({session_id:this.sid,confirmed:true,list_hash:this.r.list_hash,purpose:this.purpose})})
      if(!res.ok)throw Error('名单校验失败，请重新打开报告并确认')
      blob=await res.blob();this.consent=false
     }else blob=new Blob([JSON.stringify(this.report,null,2)],{type:'application/json'})
     const a=document.createElement('a');a.href=URL.createObjectURL(blob);a.download='CartScope-'+this.parent.slice(0,8)+(list?'.csv':'.json');a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000)
    }catch(e){this.error=e.message}
   }
 },
 template:`
<div class="decision">
 <div class="lab-line"><strong>经营决策 · 本地规划</strong>
 <select v-if="published.length" :disabled="disabled" aria-label="决策数据" v-model="v" @change="open()"><option v-for="s in published" :value="s.id">{{s.name}} · {{s.id.slice(0,6)}}</option></select>
 <button v-if="parent" :disabled="disabled" @click="reset">新建全店分析</button></div>
 <p v-if="!v">请先在数据管理中发布数据。</p>
 <div v-else class="decision-grid">
 <div class="lab-left">
 <h3>{{parent?'基于 '+parent.slice(0,8)+' 追问':'描述你的目标'}}</h3>
 <p v-if="scope">当前问数可能包含局部筛选。此工具只支持全店。<button @click="scope=false">另建全店分析</button></p>
 <fieldset :disabled="disabled||scope" @input="draft=null">
 <textarea aria-label="决策问题" rows="4" maxlength="500" v-model.trim="q" placeholder="历史回测，预算20%，复购最多降0.5个百分点，销售额覆盖能提升3个百分点吗？"></textarea>
 <div class="chips"><button @click="q='历史回测，触达20%，复购最多下降0.5个百分点，金额提升3个百分点';draft=null">历史验证</button>
 <button @click="q='预测未来90天，触达20%，复购最多下降0.5个百分点';draft=null">未来预测</button>
 <button v-if="parent" @click="q='预算改为10%';draft=null">改为 10%</button></div>
 <details><summary>手动补充参数</summary>
 <small>问题中明确的数字优先。留空时沿用父轮。</small>
 <label>分析类型<select v-model="mode"><option value="">从问题识别</option><option value="history">历史回测</option><option value="forecast">预测未来 90 天</option></select></label>
 <label>截止日<input type="date" v-model="day"></label>
 <label>触达预算<select v-model="budget"><option value="">未指定</option><option v-for="b in [10,20,30]" :value="b">{{b}}%</option></select></label>
 <label>复购容忍（百分点）<select v-model="loss"><option value="">未指定</option><option v-for="b in [0,0.25,0.5]" :value="b">{{b}}</option></select></label>
 <label>金额目标（百分点）<input type="number" min="0" max="100" v-model.number="target"></label>
 <label>额外验证轮数<select v-model="rounds"><option v-for="i in [0,1,2]" :value="i">{{i}}</option></select></label>
 <label><input type="checkbox" v-model="agree">同意按未来 90 天计算</label>
 <label><input type="checkbox" v-model="strict">硬约束 · 保留 X 概率基准</label>
 <label><input type="checkbox" v-model="retrain">重新训练历史模型</label>
 </details>
 <button class="primary" @click="propose">检查数据并生成计划</button>
 </fieldset>
 <div v-if="processing">{{progress}} <button @click="cancel">中止任务</button></div>
 <p v-if="error" role="alert">{{error}}</p>
 <h3>决策记录</h3>
 <button v-for="row in rows" :disabled="disabled||row.status!=='succeeded'" class="branch" :class="{active:row.id===parent}" @click="select(row.id)">{{row.question}}<br><small>{{row.id.slice(0,8)}} · {{row.status==='succeeded'?'已保存':row.error||row.status}}</small></button>
 </div>
 <div class="lab-sheet">
 <template v-if="plan">
 <div class="lab-line"><strong>{{plan.mode==='history'?'历史对照':'未来 90 天预测'}} · 全店</strong><small>{{plan.day}} · 预算 {{plan.budget}}% · {{current?.currency||'原币'}}</small></div>
 <p>{{plan.question}}</p>
 <div v-if="draft" class="lab-call">
 <h3>请确认本轮范围</h3>
 <p>过去 180 天有成交的客户 {{plan.profile.candidates}} 人。按预算选 {{plan.profile.budget_sizes[plan.budget]}} 人。复购损失上限 {{plan.loss}} 个百分点，金额覆盖目标 +{{plan.target}} 个百分点。</p>
 <p>{{plan.source?'复用回测 '+plan.source.slice(0,8):'新建 35 次拟合的集成回测'}} · {{plan.fixed?'保持原名单':plan.reuse_scores?'复用分数，重新排序':'17 / 45 项特征'}} · 最多 {{plan.max_fits}} 次拟合</p>
 <p>{{plan.strict?'按 X 基准排序，不能保证未来达标。':'按验证期选型，非基准预测仅作模拟。'}}附加验证 {{plan.rounds}} 轮。</p>
 <small>验证 {{plan.validation.join('、')}} · 回测 {{plan.windows.join('、')}}</small>
 <p><button class="primary" :disabled="disabled" @click="run">确认计划并执行</button></p>
 </div>
 <template v-if="r">
 <div class="lab-call" v-if="r.mode==='history'">
 <b>{{r.recommendation}} · {{r.reason}}</b>
 <div class="lab-kpis"><div>金额覆盖差<b>{{sign(r.share_pp)}} pp</b></div><div>复购覆盖差<b>{{sign(r.recall_pp)}} pp</b></div><div>命中变化<b>{{r.hit_delta}} 人次</b></div></div>
 <p>{{r.policy}} 对比 X · 三期历史覆盖金额变化 {{sign(r.amount_delta)}} {{current?.currency||'原币'}}。最差一期复购 {{sign(r.worst)}} pp。</p>
 <small v-if="r.ci?.share&&r.ci?.recall">95% 区间 · 金额 {{r.ci.share.map(sign).join(' 至 ')}} pp，复购 {{r.ci.recall.map(sign).join(' 至 ')}} pp。</small>
 </div>
 <div class="lab-call" v-else>
 <strong>{{r.simulation?'仅模拟 · 不提供名单':'基准预测'}} · {{r.policy}}</strong>
 <div class="lab-kpis"><div>候选 / 入选<b>{{r.n}} / {{r.k}}</b></div><div>预计复购人数<b>{{fmt(r.expected_hits,1)}}</b></div><div>预期金额 · {{current?.currency||'原币'}}<b>{{fmt(r.expected_amount)}}</b></div></div>
 <p>观察到期日 {{r.due}}。{{r.reason}}</p>
 </div>
 <div v-if="r.rows" class="lab-scroll"><table><thead><tr><th>窗口</th><th>命中 / 复购</th><th>复购差</th><th>金额差</th></tr></thead><tbody><tr v-for="w in r.rows"><td>{{w.day}}</td><td>{{w.hits}} / {{w.positive}}</td><td>{{sign(w.recall_pp)}} {{w.recall_pp < -plan.loss?'超限':''}}</td><td>{{sign(w.share_pp)}}</td></tr></tbody></table></div>
 <p v-if="report.exploration">{{report.exploration.stop}}</p>
 <p v-for="t in report.exploration?.trials">{{t.hypothesis}} · Brier {{t.errors.map(x=>fmt(x,5)).join(' / ')}} · {{t.keep?'保留':'淘汰'}}</p>
 <button v-if="plan.parent" :disabled="disabled" @click="select(plan.parent)">返回父轮</button>
 <button @click="download(false)">下载汇总</button>
 <details v-if="r.mode==='forecast'&&!r.simulation"><summary>本机名单导出</summary>
 <input placeholder="填写用途" v-model="purpose" maxlength="120">
 <label><input type="checkbox" v-model="consent">确认导出客户标识及预测分数</label>
 <button :disabled="!consent||purpose.trim().length<2" @click="download(true)">下载预测名单</button></details>
 </template>
 <h3>数据体检与工具链</h3>
 <p>{{plan.profile.days}} 天交易 · 匿名行占比 {{fmt(plan.profile.anonymous_rate*100)}}% · 版本 {{v.slice(0,8)}}</p>
 <ol><li v-for="tool in plan.tools">{{tool}}</li></ol>
 <details><summary>计算依据与证据</summary>
 <p>字段 {{plan.profile.fields.join('、')}}</p>
 <p v-if="r">回测 {{r.evidence}} · 本次拟合 {{report.fits}} 次</p>
 <p v-for="w in r?.rows">{{w.day}} · 入选 {{w.k}}，复购覆盖 {{w.hits}} / {{w.positive}}，基准命中 {{w.base_hits}}。金额覆盖 {{fmt(w.amount,3)}} / {{fmt(w.gross,3)}}，基准金额 {{fmt(w.base_amount,3)}}。</p>
 <p>{{plan.mode==='history'?'差值按各期覆盖率差乘 100 后等权平均，金额和命中按人次累加。验证期选型仅作探索。':'预计复购人数为入选概率之和。预期金额为复购概率与条件消费额乘积之和。'}}</p>
 <small>计划摘要 {{(draft||report).plan_hash}}</small></details>
 </template>
 <template v-else><h2>预算有限，应该优先联系哪些客户？</h2><p>输入触达比例、可接受的复购损失与金额目标。先核对全店数据和计算计划，确认后才会执行。</p><p>支持历史策略对照、未来 90 天预测与同一批候选的预算追问。当前使用本地规则解析，不调用外部模型。</p></template>
 </div></div></div>`
}
