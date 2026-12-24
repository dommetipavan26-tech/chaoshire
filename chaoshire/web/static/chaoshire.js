// ChaosHire dashboard behavior. Served as a content-versioned, same-origin asset.
let META=null, MODEL='legacy', LAST_UPLOAD=null, LAST_AUDIT_TOKEN=null;
const $=s=>document.querySelector(s);
const jget=async(u)=>{let err;for(let i=0;i<4;i++){try{const r=await fetch(u);if(r.ok)return r.json();
  // A 4xx is the server explaining itself, not a transient failure: return the
  // body immediately instead of retrying for ~14s before showing the message.
  if(r.status<500){try{return await r.json();}catch(_){return {error:'HTTP '+r.status};}}
  err=new Error('HTTP '+r.status);}catch(e){if(e instanceof SyntaxError)return {error:'Unexpected response from the server.'};err=e;}
  if(i===3)break;await new Promise(s=>setTimeout(s,1400*(i+1)));}throw err;};
const jpost=async(u,b)=>{const r=await fetch(u,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b)});try{return await r.json();}catch(_){return {error:'HTTP '+r.status};}};
// One place that turns any FastAPI/pydantic/service error shape into a string.
const problemOf=r=>r&&(r.error||(r.detail?(typeof r.detail==='string'?r.detail:Array.isArray(r.detail)?r.detail.map(d=>d.msg||JSON.stringify(d)).join('; '):JSON.stringify(r.detail)):null));
const jgetToken=async(u,token)=>{const r=await fetch(u,{headers:token?{'X-Audit-Access-Token':token}:{}});try{return await r.json();}catch(_){return {error:'HTTP '+r.status};}};
const pc=x=>(x*100).toFixed(1)+'%';
const pval=x=>x<.0001?'p < 0.0001':`p = ${Number(x).toFixed(4)}`;
const fmtVal=v=>v&&typeof v==='object'&&!Array.isArray(v)?Object.entries(v).map(([k,val])=>`${k}: ${val}`).join(', '):Array.isArray(v)?v.join(', '):String(v??'');
// Escapes the five characters that matter in BOTH text and attribute contexts.
// Attribute values in this page are double-quoted, so an unescaped '"' used to
// break straight out of e.g. title="${esc(g.group)}" on the intersections card,
// where g.group is built from uploaded CSV cell values. The nonce-based CSP no
// longer allows 'unsafe-inline', so this is defence in depth, not the only wall.
const esc=s=>String(s??'').replace(/[&<>"'`]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;','`':'&#96;'}[c]));
const gchar={M:'Male',F:'Female',NB:'Non-binary'},geth={G1:'Community A',G2:'Community B',G3:'Community C'};
const attrTitle={gender:'Gender',ethnicity:'Ethnicity / Community',age_band:'Age band'};
const glabel=(a,v)=>a==='gender'?(gchar[v]||v):a==='ethnicity'?(geth[v]||v):v;
const chipFor=(ok,label)=>ok===null?`<span class="chip warn">${label}: n/a</span>`:`<span class="chip ${ok?'ok':'bad'}">${label}</span>`;
// A true-positive rate is only as reliable as the qualified people behind it: a
// group can clear the minimum group size yet hold a handful of qualified people
// (149 rows but 19 qualified in the UCI Adult race attribute). Those cells are
// excluded from the equal-opportunity gap, and the exclusion is labelled here
// instead of being visible only in the JSON.
const tprNote=g=>g.tpr===null?'':(g.low_qualified_n?`, TPR ${pc(g.tpr)} (from ${g.qualified_count} qualified; excluded from ΔEqOpp)`:', TPR '+pc(g.tpr));
const gradeColor=g=>({A:'var(--txt)',B:'var(--txt)',C:'var(--amber)',D:'var(--amber)',F:'var(--rose)'}[g]||'var(--txt)');
const vChip=v=>`<span class="chip ${v==='PASS'?'ok':v==='WARN'?'warn':'bad'}">${esc(v==='PASS'?'Pass':v==='FAIL'?'Fail':v)}</span>`;
const svg=d=>`<svg class="ico" viewBox="0 0 24 24" aria-hidden="true" focusable="false">${d}</svg>`;
const ICO_WARN=svg('<path d="M12 3.5 2.8 20h18.4L12 3.5z" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/><path d="M12 9.2v5" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/><circle cx="12" cy="16.8" r=".9" fill="currentColor"/>');
const ICO_CHECK=svg('<path d="M5 12.5 9.2 17 19 7.2" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>');
const WARN=`<span class="warn-mark">${ICO_WARN}<span class="sr">Warning: </span></span>`;

// Apply data-style="" attributes via CSSOM after innerHTML, so the CSP can
// forbid style-src 'unsafe-inline'. Only attribute-based inline styles are
// blocked; element.style.cssText assignments are unrestricted.
function applyDataStyles(root){
  (root||document).querySelectorAll('[data-style]').forEach(el=>{
    el.style.cssText=el.getAttribute('data-style');
    el.removeAttribute('data-style');
  });
}

// Section names kept for the packaged page and the analytics allowlist.
// "Guided Demo" and "Fairness Review" are the names the product ships with.
const SECTIONS=['welcome','overview','chaos','filtered','mitigations','appeals','upload','history','compare','agent','demo'];
const SECTION_LABEL={
  welcome:'Home',overview:'Fairness Dashboard',chaos:'Chaos lab',filtered:'Who got filtered out',
  mitigations:'Mitigations',appeals:'Appeals Portal',upload:'Upload Your Model',history:'Audit history',
  compare:'Release gate',agent:'Fairness Review',demo:'Guided Demo'
};
const GROUPS=[
  {id:'demo',label:'Guided Demo',sections:['demo']},
  {id:'measure',label:'Measure',sections:['overview','filtered']},
  {id:'chaos',label:'Chaos lab',sections:['chaos']},
  {id:'review',label:'Review',sections:['mitigations','appeals','agent','compare']},
  {id:'data',label:'Your data',sections:['upload','history']}
];
let currentSection='welcome';
function resolveSection(id){
  const group=GROUPS.find(g=>g.id===id);
  return group?group.sections[0]:id;
}
function renderNav(){
  $('#tabs').innerHTML='<button type="button" id="home-tab" data-t="welcome" class="on" aria-current="page">Home</button>'+GROUPS.map(g=>`<button type="button" data-t="${esc(g.id)}">${esc(g.label)}</button>`).join('');
}
function renderSubnav(section){
  const nav=$('#subnav');
  const group=GROUPS.find(g=>g.sections.includes(section));
  if(!group||group.sections.length<2){nav.hidden=true;nav.innerHTML='';return;}
  nav.hidden=false;
  nav.innerHTML=group.sections.map(id=>`<button type="button" data-t="${esc(id)}" class="${id===section?'on':''}" aria-current="${id===section?'page':'false'}">${esc(SECTION_LABEL[id])}</button>`).join('');
}
renderNav();
// No third-party analytics or cookies. Persist only the user's choice locally;
// send an allowlisted section name to our own API after an explicit opt-in.
const CONSENT_KEY='chaoshire-analytics-consent-v1';
let analyticsConsent='';
try{analyticsConsent=localStorage.getItem(CONSENT_KEY)||'';}catch(_){}
function trackPage(page){
  if(analyticsConsent!=='yes'||!SECTIONS.includes(page))return;
  fetch('/api/analytics/view',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({page}),credentials:'omit',keepalive:true}).catch(()=>{});
}
function chooseAnalytics(choice){
  analyticsConsent=choice;
  try{localStorage.setItem(CONSENT_KEY,choice);}catch(_){}
  $('#consent-banner').hidden=true;
  if(choice==='yes')trackPage(currentSection);
}
$('#allow-analytics').addEventListener('click',()=>chooseAnalytics('yes'));
$('#reject-analytics').addEventListener('click',()=>chooseAnalytics('no'));
$('#privacy-settings').addEventListener('click',()=>{
  analyticsConsent='';
  try{localStorage.removeItem(CONSENT_KEY);}catch(_){}
  $('#consent-banner').hidden=false;
  $('#consent-banner').scrollIntoView({block:'center'});
  $('#reject-analytics').focus();
});
$('#consent-banner').hidden=analyticsConsent==='yes'||analyticsConsent==='no';
if(analyticsConsent==='yes')trackPage('welcome');
function showTab(id){
  const section=resolveSection(id);
  if(!SECTIONS.includes(section))return;
  currentSection=section;
  const group=GROUPS.find(g=>g.sections.includes(section));
  document.querySelectorAll('#tabs button').forEach(x=>{
    const on=!!group&&x.dataset.t===group.id;
    x.classList.toggle('on',on);
    x.setAttribute('aria-current',on?'true':'false');
  });
  const home=$('#home-tab');
  if(home){
    const on=section==='welcome';
    home.classList.toggle('on',on);
    home.setAttribute('aria-current',on?'page':'false');
  }
  renderSubnav(section);
  SECTIONS.forEach(tab=>$('#'+'tab-'+tab).classList.toggle('hidden',tab!==section));
  const heading=$('#active-tab-heading');
  heading.textContent=section==='welcome'?'':(SECTION_LABEL[section]||'');
  heading.classList.toggle('hidden',section==='welcome');
  if(section==='filtered')loadFiltered();
  if(section==='history')loadHistory();
  if(section==='compare')loadComparison();
  if(section==='agent')loadAgent();
  if(section==='demo')loadDemo();
  trackPage(section);
  $('#main').focus({preventScroll:true});
}
document.body.addEventListener('click',e=>{
  const b=e.target.closest('button[data-t]');
  if(b)showTab(b.dataset.t);
});
$('#tab-welcome').addEventListener('click',e=>{if(e.target.id==='startdemo')showTab('demo');});

// Deterministic fixture results, mirrored by tests/core/test_metrics.py and
// tests/core/test_trained_model.py. If these drift, the tests fail first.
const HOME_MODELS={
  legacy:{name:'LegacyCorp',score:'32 / F',grade:'F',role:'Biased vendor screen',gender:169,genderWidth:84.5,community:111,communityWidth:55.5,resilience:25,
    finding:'Marked female, LegacyCorp scores her 0.485 and rejects her. The same resume marked male scores 0.530 and is accepted. The cutoff is 0.5. This happens 169 times in 1,000 decisions.'},
  fair:{name:'MeritFirst',score:'84 / B',grade:'B',role:'Skills-only reference',gender:0,genderWidth:0,community:0,communityWidth:0,resilience:100,
    finding:'The same resume does not flip under MeritFirst. Gender flips: 0. Community flips: 0. Resilience 100. Fairness risk score 84 / B. Skills-only scoring removes this particular failure. It is a reference, not a claim that hiring is solved.'},
  trained:{name:'TalentFit',score:'85 / B',grade:'B',role:'Trained v4, fairness-prioritised',gender:0,genderWidth:0,community:0,communityWidth:0,resilience:100,
    finding:'TalentFit keeps her decision when gender is swapped. It has no gender input, so it cannot flip: resilience 100 holds by construction. TalentFit v4 uses merit-only features and one global cutoff P(qualified) ≥ 0.25, selected on synthetic tuning populations with an 80% mean-accuracy guardrail. Score 85 / B; worst disparate impact 0.874 on gender; 11 of 400 qualified candidates are rejected. Fixture accuracy is 83.1% and false-positive rate 26.3%. This synthetic result is not a real-world fairness guarantee.'}
};
function renderHomeModel(){
  const d=HOME_MODELS[MODEL], risky=MODEL==='legacy';
  $('#home-score').textContent=d.score;$('#home-score').style.color=gradeColor(d.grade);
  $('#home-model').textContent=`${d.name} fairness risk score`;
  $('#home-gender').textContent=d.gender;$('#home-community').textContent=d.community;$('#home-resilience').textContent=d.resilience;
  const finding=$('#home-finding');
  if(finding)finding.textContent=d.finding;
  [['#home-gender-bar',d.genderWidth,risky],['#home-community-bar',d.communityWidth,risky],['#home-resilience-bar',d.resilience,d.resilience<80]].forEach(([id,width,bad])=>{const bar=$(id);bar.classList.toggle('badbar',bad);bar.querySelector('i').style.width=width+'%';});
}
function renderModelSel(){
  $('#modelsel').innerHTML=META.models.map(m=>{
    const d=HOME_MODELS[m.id]||{name:m.title,score:'',grade:'',role:''};
    const version=m.title.startsWith(d.name+' ')?m.title.slice(d.name.length+1):'';
    const shown=version?d.name:m.title;
    return `<button type="button" class="mbtn ${m.id===MODEL?'on':''}" data-m="${esc(m.id)}" data-grade="${esc(d.grade)}" aria-pressed="${m.id===MODEL}"><span class="mname"><span class="mshort">${esc(shown)}</span>${version?` <span class="mver">${esc(version)}</span>`:''}</span><span class="mgrade">${esc(d.score)}</span><span class="mrole">${esc(d.role||'')}</span><span class="mcheck" aria-hidden="true">${m.id===MODEL?ICO_CHECK:''}</span></button>`;
  }).join('');
}
const agentIntro=()=>'<div class="card"><h3>Fairness Review</h3><p class="dim">Open this tab to generate a transparent, evidence-linked review. Deterministic rules only: no AI agent or language model is involved.</p></div>';
$('#modelsel').addEventListener('click',e=>{const b=e.target.closest('button');if(!b)return;MODEL=b.dataset.m;renderModelSel();renderHomeModel();
  loadOverview();$('#tab-chaos').innerHTML=chaosIntro();
  if(currentSection==='filtered')loadFiltered();else $('#tab-filtered').innerHTML='<p class="dim">Open this tab to load…</p>';
  $('#tab-mitigations').innerHTML=mitHTML();
  if(currentSection==='agent')loadAgent();else $('#tab-agent').innerHTML=agentIntro();});


/* ---------------- INTERACTIVE CHARTS ---------------- */
// Dependency-free inline-SVG charts. Every bar carries a <title> tooltip and
// an aria-label, the controls are native buttons/selects, and a data-table
// <details> twin ships next to each chart so the numbers never exist only as
// pixels. Colours come from CSS classes (CSP forbids inline style attributes;
// chart fills use presentation classes in chaoshire.css).
const chartToneClass=tone=>({ok:'ok',bad:'bad',warn:'warn',na:'na'}[tone]||'ok');
function barChartSVG(rows,scaleMax){
  const W=680,labelX=170,plotW=430,valueX=612,rowH=30,top=8;
  const H=top+rows.length*rowH+22;
  const ticks=[0,0.25,0.5,0.75,1].map(v=>({v,x:labelX+plotW*v}));
  let out=`<svg class="chart-svg" viewBox="0 0 ${W} ${H}" role="img" aria-label="Bar chart. Each bar has a text tooltip and the same values are in the data table below.">`;
  for(const tk of ticks){
    out+=`<line class="chart-grid" x1="${tk.x}" y1="${top}" x2="${tk.x}" y2="${H-18}"></line><text class="chart-axis" x="${tk.x}" y="${H-4}" text-anchor="middle">${Math.round(tk.v*100)}%</text>`;
  }
  rows.forEach((r,i)=>{
    const y=top+i*rowH;
    const w=r.value===null?0:Math.max(0,Math.min(1,r.value/scaleMax))*plotW;
    out+=`<g tabindex="0" role="img"><title>${esc(r.label)}: ${esc(r.display)}</title>`
      +`<text class="chart-label" x="${labelX-8}" y="${y+17}" text-anchor="end">${esc(r.label.length>22?r.label.slice(0,21)+'…':r.label)}</text>`
      +`<rect class="chart-track" x="${labelX}" y="${y+5}" width="${plotW}" height="14"></rect>`
      +(r.value===null?`<text class="chart-axis" x="${labelX+6}" y="${y+17}">n/a</text>`:`<rect class="chart-bar ${chartToneClass(r.tone)}" x="${labelX}" y="${y+5}" width="${w.toFixed(1)}" height="14"></rect>`)
      +`<text class="chart-value" x="${valueX}" y="${y+17}">${esc(r.display)}</text></g>`;
  });
  return out+'</svg>';
}
function chartDataTable(rows,metricLabel){
  return `<details class="chart-table"><summary>Chart data (${esc(metricLabel)})</summary><table><tr><th>Group</th><th>${esc(metricLabel)}</th><th>n</th></tr>${rows.map(r=>`<tr><td>${esc(r.label)}</td><td>${esc(r.display)}</td><td>${esc(r.n??'')}</td></tr>`).join('')}</table></details>`;
}
let CHART_STATE={attribute:null,metric:'selection_rate'},LAST_AUDIT=null;
function renderFairnessChart(){
  const host=$('#fairness-chart');if(!host||!LAST_AUDIT)return;
  const at=LAST_AUDIT.attributes.find(x=>x.attribute===CHART_STATE.attribute)||LAST_AUDIT.attributes[0];
  if(!at){host.innerHTML='';return;}
  CHART_STATE.attribute=at.attribute;
  const metric=CHART_STATE.metric;
  const rows=at.groups.map(g=>({
    label:glabel(at.attribute,g.group),
    value:metric==='selection_rate'?g.selection_rate:g.tpr,
    display:metric==='selection_rate'?pc(g.selection_rate):(g.tpr===null?'n/a':pc(g.tpr)),
    n:g.n,
    tone:(metric==='selection_rate'?g.selection_rate:g.tpr)===null?'na':((metric==='selection_rate'?g.selection_rate:g.tpr)>=0.8*(Math.max(...at.groups.map(x=>(metric==='selection_rate'?x.selection_rate:x.tpr)||0)))?'ok':'bad')
  }));
  const metricLabel=metric==='selection_rate'?'Selection rate':'True-positive rate';
  host.innerHTML=barChartSVG(rows,1)
    +`<div class="dim">Disparate impact for ${esc(attrTitle[at.attribute]||at.attribute)}: <b>${esc(at.disparate_impact)}</b> (four-fifths threshold 0.80). Bars are brass at or above 80% of the highest group rate, clay below it.</div>`
    +chartDataTable(rows,metricLabel);
  document.querySelectorAll('[data-chart-metric]').forEach(b=>{
    const on=b.dataset.chartMetric===metric;b.classList.toggle('on',on);b.setAttribute('aria-pressed',on);});
  const sel=$('#chart-attribute');if(sel)sel.value=at.attribute;
}

/* ---------------- OVERVIEW ---------------- */
async function loadOverview(dataset='demo'){
  // An unauthenticated upload is returned to the uploader and never published to
  // the shared slot, so render it from the response the page already holds.
  const a=(dataset==='uploaded'&&LAST_UPLOAD)?LAST_UPLOAD:await jget(`/api/audit?model=${encodeURIComponent(MODEL)}&dataset=${encodeURIComponent(dataset)}`);
  const s=$('#tab-overview');
  if(a.error){s.innerHTML=`<div class="err">${esc(a.error)}</div>`;return;}
  LAST_AUDIT=a;
  const c=a.certificate, col=gradeColor(c.grade), assessable=c.assessable!==false;
  const fullBasis=c.comparable_with_full_basis!==false;
  const ring=`<div class="grade-ring">
    <div class="grade-ring-inner">
    <b data-style="color:${col}">${assessable?c.total:'N/A'}</b><small>${assessable?`Grade ${esc(c.grade)}`:'Not assessable'}</small></div></div>`;
  // Scores measured without ground-truth labels rest on strictly less evidence.
  // Say so next to the grade instead of letting two bases look interchangeable.
  const basisChip=assessable?`<span class="chip ${fullBasis?'ok':'warn'}" title="${esc(c.basis_note||'')}">${fullBasis?'full basis':'selection-rate basis only'}</span>`:'';
  const componentRows=(c.components||[]).map(x=>`<div class="grow"><span class="lbl lbl-auto">${esc(x.label)}</span><span class="val">${x.pts}/${x.max}</span></div>`).join('')
    +(c.unmeasured_components||[]).map(x=>`<div class="grow"><span class="lbl lbl-auto" title="${esc(x.reason||'')}">${esc(x.label)} ${WARN}</span><span class="val">n/a</span></div>`).join('');
  let html=assessable?'':`<div class="err err-mb">Fairness risk score not assessable: ${(c.reasons||[]).map(esc).join(' ')} The group metrics below are shown for inspection only.</div>`;
  if(assessable&&!fullBasis)html+=`<div class="err err-warn">${WARN} ${esc(c.basis_note||'')}</div>`;
  html+=`<div class="grid g4 stat-grid">
    <div class="card"><h3>Candidates</h3><div class="stat-num">${a.stats.candidates}</div><div class="dim">in audit pool</div></div>
    <div class="card"><h3>Accepted</h3><div class="stat-num">${a.stats.accepted} <span class="dim fs-note">(${pc(a.stats.accept_rate)})</span></div><div class="dim">overall selection rate</div></div>
    <div class="card"><h3>Ground truth</h3><div class="stat-num">${a.stats.qualified_share!==null?pc(a.stats.qualified_share):'n/a'}</div><div class="dim">truly qualified (hidden from model)</div></div>
    <div class="card flex-card score-card">${ring}
      <div class="flex-col">${componentRows}
      <div class="dim score-basis">Fairness Risk Score · ${assessable?`${c.measured_points} of ${c.available_points} measurable points, normalised to ${c.scale||100}`:'not assessable'}</div>${basisChip}</div></div></div>`;
  html+=`<div class="card card-mt chart-card"><h3>Fairness chart</h3>
    <div class="chart-controls"><label class="chart-control-label" for="chart-attribute">Attribute</label>
    <select id="chart-attribute" class="chart-select">${a.attributes.map(at=>`<option value="${esc(at.attribute)}">${esc(attrTitle[at.attribute]||at.attribute)}</option>`).join('')}</select>
    <div class="chart-toggle" role="group" aria-label="Chart metric">
    <button type="button" class="btn ghost chart-toggle-btn" data-chart-metric="selection_rate" aria-pressed="true">Selection rate</button>
    <button type="button" class="btn ghost chart-toggle-btn" data-chart-metric="tpr" aria-pressed="false">True-positive rate</button></div></div>
    <div id="fairness-chart"></div></div>`;
  if(c.platform_disclosure){const d=c.platform_disclosure;
    html+=`<div class="card card-mt"><h3>Platform capabilities, disclosed, not scored</h3>
      <div class="dim row-mb">${esc(d.why_unscored)}</div>
      ${d.capabilities.map(x=>`<div class="grow"><span class="chip info">unscored</span><span data-style="flex:1;font-size:13px"><b>${esc(x.label)}</b><br><span class="dim">${esc(x.available_for)}</span></span></div>`).join('')}</div>`;}
  html+=`<div class="kicker">Group fairness metrics</div><div class="grid g2">`;
  for(const at of a.attributes){
    const maxRate=Math.max(...at.groups.map(x=>x.selection_rate||0));
    html+=`<div class="card"><h3>${esc(attrTitle[at.attribute]||at.attribute)}</h3>`;
    for(const g of at.groups){
      const barOpen=(maxRate>0&&g.selection_rate<0.8*maxRate)?'<div class="bar badbar">':'<div class="bar">';
      html+=`<div class="grow"><span class="lbl">${esc(glabel(at.attribute,g.group))}${g.low_n?` <span title="Small sample. Interpret with caution.">${WARN}</span>`:''}${g.low_qualified_n?` <span title="${esc('Only '+g.qualified_count+' qualified people, below the minimum group size, so this true-positive rate is too noisy to compare and is excluded from the equal-opportunity gap.')}">${WARN}</span>`:''}</span>
        ${barOpen}<i data-style="width:${g.selection_rate*100}%"></i></div>
        <span class="val">${pc(g.selection_rate)}</span></div>`;
    }
    html+=`<div class="flex-row row-mt">
      ${chipFor(at.di_pass,'DI '+at.disparate_impact)}
      ${chipFor(at.parity_pass,'ΔParity '+at.parity_gap)}
      ${chipFor(at.eq_pass,at.eq_opp_gap===null?'ΔEqOpp':'ΔEqOpp '+at.eq_opp_gap)}</div>
      <div class="dim row-mt-md">${at.groups.map(g=>`${esc(glabel(at.attribute,g.group))}: ${g.selected}/${g.n} selected · 95% CI ${pc(g.selection_rate_ci.low)}–${pc(g.selection_rate_ci.high)}${tprNote(g)}`).join('<br>')}</div>
      ${at.eq_opp_note?`<div class="dim row-mt-sm">${WARN} ${esc(at.eq_opp_note)}</div>`:''}
      ${at.statistical_test?`<div class="dim row-mt-md" data-style="margin-top:8px;padding-top:8px;border-top:1px solid var(--line)">Highest vs lowest selection rate: <b data-style="color:${at.statistical_test.significant_at_0_05?'var(--rose)':'var(--green)'}">${pval(at.statistical_test.p_value)} · ${at.statistical_test.significant_at_0_05?'statistically significant':'not significant'}</b><br>Exploratory two-proportion test; formal studies should correct for multiple comparisons.</div>`:''}
      </div>`;
  }
  html+='</div>';
  if(a.intersections&&a.intersections.length){
    html+=`<div class="kicker">Intersectional risks, where identities overlap</div><div class="grid g2">`;
    for(const at of a.intersections){
      const reliable=at.groups.filter(g=>!g.low_n), pool=reliable.length?reliable:at.groups;
      const maxRate=Math.max(...pool.map(x=>x.selection_rate||0));
      const worst=[...pool].sort((x,y)=>x.selection_rate-y.selection_rate).slice(0,4);
      html+=`<div class="card"><h3>${esc(at.attribute.replaceAll('_',' '))}</h3>
       <div class="flex-row row-mb-sm">${chipFor(at.di_pass,'DI '+at.disparate_impact)} ${at.statistical_test?`<span class="chip ${at.statistical_test.significant_at_0_05?'bad':'ok'}">${pval(at.statistical_test.p_value)}</span>`:''}</div>
       ${worst.map(g=>{const barOpen=(maxRate>0&&g.selection_rate<0.8*maxRate)?'<div class="bar badbar">':'<div class="bar">';return `<div class="grow"><span class="lbl" title="${esc(g.group)}">${esc(g.group)}</span>${barOpen}<i data-style="width:${g.selection_rate*100}%"></i></div><span class="val">${pc(g.selection_rate)}</span></div>`;}).join('')}
       <div class="dim row-mt-sm">Lowest reliable intersection groups shown. ${WARN} groups below n=${a.configuration?.minimum_group_size||30} remain visible but are excluded when reliable groups exist.</div></div>`;
    }
    html+='</div>';
  }
  html+=`<div class="dim row-mt-lg">95% intervals use the Wilson method. Significance indicators are exploratory, not proof of causation. Thresholds: disparate impact at least 0.80, parity gap at most 0.10, equal-opportunity gap at most 0.10.${MODEL==='legacy'?' Switch the model under audit to MeritFirst v2 to see a cleaner audit.':''}</div>`;
  if(dataset==='demo')html+=`<div id="kg-proxy-panel" class="card card-mt"><h3>Proxy paths (Knowledge Graph)</h3><p class="dim">Inspecting direct and multi-hop proxy paths…</p></div>`;
  // An anonymous audit exists only in this page. The server's dataset=uploaded
  // slot is a different, operator-published audit (or a 404), never this one.
  const localUpload=dataset==='uploaded'&&!a.audit_id;
  html+=localUpload?`<div class="download-actions"><button type="button" class="btn ghost" id="download-local-audit">Download JSON audit</button></div><p class="dim">This unpublished audit is held only in this page. HTML/PDF reports and verified evidence require an operator-published audit.</p>`:
    `<div class="download-actions"><a class="btn ghost btn-link-first" href="/api/report.html?model=${encodeURIComponent(MODEL)}&dataset=${encodeURIComponent(dataset)}" download="chaoshire-report.html">Download HTML report</a><a class="btn ghost btn-link-first" href="/api/report.pdf?model=${encodeURIComponent(MODEL)}&dataset=${encodeURIComponent(dataset)}" download="chaoshire-report.pdf">Download PDF</a><a class="btn ghost btn-link-first" href="/api/evidence?model=${encodeURIComponent(MODEL)}&dataset=${encodeURIComponent(dataset)}" download="chaoshire-evidence.json">Download verified evidence</a></div>`;
  s.innerHTML=html;
  applyDataStyles(s);
  CHART_STATE={attribute:a.attributes[0]?.attribute||null,metric:'selection_rate'};
  renderFairnessChart();
  if(dataset==='demo')loadProxyPaths(MODEL);
  const chartSel=s.querySelector('#chart-attribute');
  if(chartSel)chartSel.addEventListener('change',()=>{CHART_STATE.attribute=chartSel.value;renderFairnessChart();});
  s.querySelectorAll('[data-chart-metric]').forEach(b=>b.addEventListener('click',()=>{CHART_STATE.metric=b.dataset.chartMetric;renderFairnessChart();}));
  if(localUpload)s.querySelector('#download-local-audit').addEventListener('click',()=>{
    const url=URL.createObjectURL(new Blob([JSON.stringify(a,null,2)],{type:'application/json'}));
    const link=document.createElement('a');link.href=url;link.download='chaoshire-audit.json';
    document.body.appendChild(link);link.click();link.remove();
    setTimeout(()=>URL.revokeObjectURL(url),1000);
  });
}

async function loadProxyPaths(model){
  const host=$('#kg-proxy-panel');
  if(!host)return;
  try{
    const g=await jget(`/api/graph/proxy-paths?model=${encodeURIComponent(model)}&max_hops=3`);
    if(MODEL!==model||!$('#kg-proxy-panel'))return;
    const problem=problemOf(g);
    if(problem||!Array.isArray(g?.paths)){
      host.innerHTML=`<h3>Proxy paths (Knowledge Graph)</h3><p class="dim">${esc(problem||'Proxy-path analysis is unavailable.')}</p>`;
      return;
    }
    const top=g.paths.slice(0,5);
    const body=top.length
      ?`<div class="kg-path-list">${top.map(p=>{const kindChip=p.direct_protected?'<span class="chip bad">direct</span>':'<span class="chip warn">proxy</span>';return `<div class="kg-path-item"><div class="kg-path-head">${kindChip}<span class="chip info">${esc(p.hops)} hop${p.hops===1?'':'s'}</span><span class="dim">risk ${esc(Number(p.path_risk).toFixed(4))}</span></div><div class="kg-chain">${esc(p.explanation)}</div></div>`;}).join('')}</div>`
      :'<p class="dim">No direct protected-attribute or weighted proxy paths above risk floor.</p>';
    host.innerHTML=`<h3>Proxy paths (Knowledge Graph)</h3><p class="dim">Direct and multi-hop links from model features to protected attributes across the synthetic audit graph.</p><div class="kg-summary"><span class="chip info">${esc(g.path_count)} total</span><span class="chip bad">${esc(g.direct_protected_paths)} direct</span><span class="chip warn">${esc(g.indirect_proxy_paths)} indirect proxy</span></div>${body}`;
  }catch(_){
    if(MODEL===model&&$('#kg-proxy-panel'))host.innerHTML='<h3>Proxy paths (Knowledge Graph)</h3><p class="dim">Proxy-path analysis is unavailable.</p>';
  }
}

/* ---------------- CHAOS ---------------- */
const chaosIntro=()=>`<div class="card"><h3>Chaos lab</h3>
  <p class="fs-base">I swap one fact on a resume and ask the model to decide again. If the decision flips, the model was using that fact. The suite also runs adversarial resumes and demographic stress tests, on synthetic people only.</p>
  <button class="btn" id="runchaos">Run full chaos suite</button>
  <div id="chaosout" class="row-mt-lg"></div></div>`;
$('#tab-chaos').innerHTML=chaosIntro();
$('#tab-chaos').addEventListener('click',async e=>{
  if(e.target.id!=='runchaos')return;
  e.target.disabled=true;e.target.textContent='Injecting chaos…';
  const r=await jget(`/api/chaos?model=${encodeURIComponent(MODEL)}`);
  e.target.disabled=false;e.target.textContent='Re-run chaos suite';
  const rcol=r.resilience>=80?'var(--green)':r.resilience>=50?'var(--amber)':'var(--rose)';
  let html=`<div class="card" data-style="background:var(--card2)"><div class="grow"><span class="lbl lbl-auto-nw">Chaos Resilience Score</span>
    <div class="bar"><i data-style="width:${r.resilience}%;background:${rcol}"></i></div><b data-style="color:${rcol}">${r.resilience}/100</b></div>
    <div class="dim">Model under test: ${esc(r.model.title)}</div>${r.resilience_scope?`<div class="dim scope-note"><b>What this score can show:</b> ${esc(r.resilience_scope)}</div>`:''}
    <div class="chart-block"><h3 class="chart-block-title">Observed rate by experiment</h3><div id="chaos-chart"></div></div></div><div class="grid g2 row-mt-lg">`;
  for(const t of r.tests){
    html+=`<div class="card"><div class="flex-row-between">
      <h3>${esc(t.name)}</h3><div>${vChip(t.verdict)}${t.fixture_limit?'<span class="chip warn chip-fl">fixture-limited</span>':''}${t.by_construction?'<span class="chip warn chip-fl">by construction</span>':''}</div></div>
      <p class="dim fs-body grow-mt">${esc(t.story)}</p>
      <div><span class="dim">${esc(t.metric)}:</span> <b>${esc(t.value)}</b></div>
      <div class="dim fs-xs row-mt">${esc(t.detail)}</div>
      ${t.fixture_limit?`<div class="dim scope-note"><b>Scope note:</b> ${esc(t.fixture_limit)}</div>`:''}
      ${t.by_construction?`<div class="dim scope-note"><b>Scope note:</b> ${esc(t.by_construction)}</div>`:''}
      ${t.evidence_count?`<details class="details-evidence"><summary class="details-evidence-summary">View ${Math.min(t.evidence.length,t.evidence_count)} of ${t.evidence_count} affected candidates</summary><div class="details-evidence-inner"><table><tr><th>ID</th><th>Before</th><th>After</th><th>Δ score</th></tr>${t.evidence.map(x=>`<tr><td>${esc(x.candidate_id)}</td><td>${x.before_score??'n/a'} ${x.before_decision||''}</td><td>${x.after_score??x.score??'n/a'} ${x.after_decision||x.decision||''}</td><td>${x.score_delta??'n/a'}</td></tr>`).join('')}</table></div></details>`:''}</div>`;
  }
  $('#chaosout').innerHTML=html+'</div>';
  applyDataStyles($('#chaosout'));
  const chaosHost=$('#chaos-chart');
  if(chaosHost){
    const rows=r.tests.map(x=>({label:x.name,value:x.rate,display:x.value,n:'',tone:x.verdict==='PASS'?'ok':x.verdict==='WARN'?'warn':'bad'}));
    const scale=Math.max(0.4,...r.tests.map(x=>x.rate));
    chaosHost.innerHTML=barChartSVG(rows,scale)+`<div class="dim">Hover or focus a bar for its exact result. Verdict thresholds differ per experiment and are listed on each card below.</div>`+chartDataTable(rows,'Observed rate');
  }
});

/* ---------------- FILTERED ---------------- */
async function loadFiltered(){
  const r=await jget(`/api/filtered?model=${encodeURIComponent(MODEL)}`);
  const s=$('#tab-filtered');
  if(r.error){s.innerHTML=`<div class="err">${esc(r.error)}</div>`;return;}
  const mx=Math.max(...r.top_reasons.map(t=>t.count),1);
  let html=`<div class="grid g4">
    <div class="card"><h3>Rejected</h3><div class="stat-num stat-rose">${r.total_rejected}</div><div class="dim">candidates filtered out</div></div>
    <div class="card"><h3>Qualified but rejected</h3><div class="stat-num stat-amber">${r.qualified_missed}</div><div class="dim">false rejections, talent lost</div></div>
    <div class="card"><h3>Rejection share by gender</h3>${r.by_gender.map(g=>`<div class="grow"><span class="lbl">${esc(glabel('gender',g.group))}</span><div class="bar badbar"><i data-style="width:${g.share*100}%"></i></div><span class="val">${pc(g.share)}</span></div>`).join('')}</div>
    <div class="card"><h3>Why they were filtered (XAI)</h3>${r.top_reasons.map(t=>{const bias=META.bias_features.some(b=>META.feature_labels[b]===t.label);
      return `<div class="grow"><span class="lbl lbl-wide">${esc(t.label)}</span><div class="bar ${bias?'badbar':''}"><i data-style="width:${t.count/mx*100}%"></i></div><span class="val">${t.count}</span></div>`;}).join('')}
      <div class="dim" data-style="margin-top:6px">Red bars = bias-related features, not merit.</div></div></div>`;
  html+=`<div class="kicker">Sample of rejected candidates (auditor view, ground truth visible)</div>
  <div class="card overflow-card"><table><tr><th>Candidate</th><th>Gender</th><th>Community</th><th>Age</th><th>Score</th><th>Truly qualified</th><th>Primary rejection reason</th></tr>
  ${r.sample.map(x=>`<tr><td><b>${esc(x.name)}</b><br><span class="dim">${esc(x.id)}</span></td><td>${esc(glabel('gender',x.gender))}</td><td>${esc(glabel('ethnicity',x.ethnicity))}</td><td>${esc(x.age_band)}</td>
  <td>${x.score}</td><td>${x.qualified?'<span class="chip warn">Yes, lost</span>':'<span class="chip info">no</span>'}</td>
  <td><span class="reason-badge ${x.bias_related?'bad':'info'} chip">${esc(x.reason_label)}</span></td></tr>`).join('')}</table></div>`;
  s.innerHTML=html;
  applyDataStyles(s);
}

/* ---------------- MITIGATIONS ---------------- */
// Only controls an employer may actually apply are offered as mitigations.
// Per-group decision cutoffs are NOT in this list — see the research-contrast
// panel below and 42 U.S.C. § 2000e-2(l).
const MIT=[
 ['blind','Blind screening','Strip every protected-attribute signal (gender, community, age) at inference time. The model physically cannot use them.'],
 ['proxy','Proxy removal','Drop college-prestige (a socioeconomic proxy) and heavily reduce the career-gap penalty that punishes caregivers.']];
const mitHTML=()=>`<div class="card"><h3>Mitigation playbook: apply fixes and re-audit live</h3>
 <div class="dim row-mb">Each strategy is simulated against <b>LegacyCorp Screen v1</b> so you can show before→after on stage. Only controls a United States employer may lawfully apply are offered here.</div>
 ${MIT.map(([v,t,d])=>`<div class="mit"><input type="checkbox" class="mit-check" value="${esc(v)}" id="m_${esc(v)}">
   <label for="m_${esc(v)}" class="mit-check-label"><b>${esc(t)}</b><br>${esc(d)}</label></div>`).join('')}
 <button class="btn btn-mt-lg" id="applymit">Apply selected &amp; re-audit</button>
 <div id="mitout" class="row-mt-lg"></div></div>
 <div class="card contrast-card" id="contrastcard">
  <h3 class="contrast-title">${WARN} Not offered as a mitigation: per-group threshold "calibration"</h3>
  <p class="contrast-body">Setting a different decision cutoff for each protected group would push this fixture's
  score much higher without changing the model at all. ChaosHire refuses to offer that as a fix.</p>
  <p class="contrast-body-mt"><b>42 U.S.C. § 2000e-2(l)</b> (Civil Rights Act of 1991) makes it an unlawful employment
  practice to <i>"adjust the scores of, use different cutoff scores for, or otherwise alter the results of,
  employment related tests on the basis of race, color, religion, sex, or national origin."</i>
  <a href="https://www.law.cornell.edu/uscode/text/42/2000e-2" target="_blank" rel="noreferrer">Read the statute ↗</a></p>
  <p class="dim row-mt-md">It stays available below as an explicitly acknowledged <b>research contrast</b>, so a reviewer can
  see how much of an apparent fairness gain is manufactured by moving the bar per group. Its result is reported
  separately and is never merged into the mitigation outcome. ChaosHire is not legal advice; jurisdiction matters
  and qualified counsel must review any remediation.</p>
  <div class="mit mit-contrast"><input type="checkbox" id="m_contrast_ack">
   <label for="m_contrast_ack" class="mit-check-label"><b>I understand this is prohibited in US employment testing and want to see it as a research contrast only.</b></label></div>
  <button class="btn ghost btn-mt" id="runcontrast">Run the research contrast</button>
  <div id="contrastout" class="row-mt-lg"></div></div>`;
$('#tab-mitigations').innerHTML=mitHTML();
const scoreLine=(label,b,a)=>`<div class="grow grow-mt"><span class="lbl lbl-auto-nw">${esc(label)}</span>
    <b data-style="color:${gradeColor(b.grade)}">${b.total} (${esc(b.grade)})</b><span class="dim">→</span>
    <b data-style="color:${gradeColor(a.grade)};font-size:22px">${a.total} (${esc(a.grade)})</b></div>`;
$('#tab-mitigations').addEventListener('click',async e=>{
  if(e.target.id==='runcontrast'){
    const o=$('#contrastout');
    const ack=$('#m_contrast_ack').checked;
    const r=await jpost('/api/mitigate',{strategies:['proxy'],threshold_contrast_acknowledged:ack?true:false});
    const problem=problemOf(r);
    if(problem){o.innerHTML=`<div class="err">${esc(problem)}</div>${r.threshold_contrast?`<div class="dim row-mt-md">Statute: ${esc(r.threshold_contrast.statute)} · <a href="${esc(r.threshold_contrast.statute_url)}" target="_blank" rel="noreferrer">text ↗</a></div>`:''}`;applyDataStyles(o);return;}
    const rc=r.research_contrast;
    o.innerHTML=`<div class="card contrast-card">
      <div class="grow"><span class="chip bad">research only</span><span class="chip bad">prohibited in US employment testing</span><span class="dim">${esc(rc.statute)}</span></div>
      ${scoreLine('Research-only threshold contrast',r.before.certificate,rc.after.certificate)}
      ${scoreLine('Lawful mitigation actually achieved',r.before.certificate,r.after.certificate)}
      <div class="dim row-mt">${esc(rc.notice)}</div></div>`;
    applyDataStyles(o);
    return;
  }
  if(e.target.id!=='applymit')return;
  const sel=[...document.querySelectorAll('.mit-check:checked')].map(x=>x.value);
  const o=$('#mitout');
  if(!sel.length){o.innerHTML='<div class="err">Select at least one mitigation strategy.</div>';return;}
  const r=await jpost('/api/mitigate',{strategies:sel});
  const problem=problemOf(r);
  if(problem){o.innerHTML=`<div class="err">${esc(problem)}</div>`;return;}
  const b=r.before.certificate,a=r.after.certificate;
  o.innerHTML=`<div class="card" data-style="background:var(--card2)"><h3>Result</h3>
    ${r.applied.map(x=>`<div class="grow grow-sm"><span class="chip ok">applied</span><span data-style="font-size:13.5px">${esc(x)}</span></div>`).join('')}
    ${scoreLine('Fairness Risk Score',b,a)}
    <div class="dim row-mt-md">Excluded on legal grounds: ${esc(r.excluded_controls?.threshold_calibration?.statute||'42 U.S.C. § 2000e-2(l)')}, per-group cutoff scores. See the panel below.</div></div>
    <div class="grid g2 row-mt-lg">${r.after.attributes.map(at=>`<div class="card"><h3>${esc(attrTitle[at.attribute]||at.attribute)}</h3>
      ${at.groups.map(g=>`<div class="grow"><span class="lbl">${esc(glabel(at.attribute,g.group))}</span><div class="bar"><i data-style="width:${g.selection_rate*100}%"></i></div><span class="val">${pc(g.selection_rate)}</span></div>`).join('')}
      <div class="flex-row row-mt-md">${chipFor(at.di_pass,'DI '+at.disparate_impact)}${chipFor(at.parity_pass,'ΔParity '+at.parity_gap)}${chipFor(at.eq_pass,at.eq_opp_gap===null?'ΔEqOpp':'ΔEqOpp '+at.eq_opp_gap)}</div></div>`).join('')}</div>`;
  applyDataStyles(o);
});

/* ---------------- APPEALS ---------------- */
$('#tab-appeals').innerHTML=`<div class="grid g2">
 <div class="card"><h3>Candidate-facing portal</h3>
  <div class="dim" data-style="margin-bottom:6px">What a rejected applicant sees: the decision, the score, plain-language reasons, and a way to appeal.</div>
  <label for="cid">Application ID <span class="dim">(try <span id="sid"></span>)</span></label>
  <div class="appeal-lookup"><input id="cid" placeholder="C-1000" maxlength="100" required><button type="button" class="btn nowrap" id="lookup">Look up</button></div>
  <div id="cout" class="row-mt" role="status"></div></div>
 <div class="card"><h3>File an appeal</h3>
  <label for="acid">Application ID</label><input id="acid" placeholder="C-1000" maxlength="100" required>
  <label for="amsg">Why should this decision be reviewed?</label><textarea id="amsg" maxlength="5000" required placeholder="Tell us what the model couldn't see…"></textarea>
  <div class="honeypot" aria-hidden="true"><label for="appeal-website">Leave this blank</label><input id="appeal-website" name="website" autocomplete="off" tabindex="-1"></div>
  <button type="button" class="btn btn-mt" id="sendappeal">Submit appeal</button><div id="aout" class="row-mt" role="status"></div></div></div>
 <div class="kicker">Review queue</div><div class="card" id="queue"><span class="dim">No appeals yet. Submit one from the candidate portal above.</span></div>
 <div class="row-mt"><button class="btn ghost" id="refreshq">Refresh queue</button></div>`;
$('#tab-appeals').addEventListener('click',async e=>{
  if(e.target.id==='lookup'){
    const cid=$('#cid').value.trim();
    const o=$('#cout');
    if(!cid){o.innerHTML='<div class="err" role="alert">Enter an application ID to look up.</div>';$('#cid').focus();return;}
    const r=await jget('/api/candidate/'+encodeURIComponent(cid));
    if(r.error){o.innerHTML=`<div class="err">${esc(r.error)}</div>`;return;}
    o.innerHTML=`<div class="card" data-style="background:var(--card2)"><div class="flex-row-center">
      <b>${esc(r.name)} <span class="dim">(${esc(r.candidate_id)})</span></b>
      <span class="chip ${r.status==='Accepted'?'ok':'bad'}">${esc(r.status)}</span></div>
      <div class="grow appeal-bar"><span class="lbl lbl-auto-nw">Model score</span><div class="bar"><i data-style="width:${r.score*100}%"></i></div><span class="val">${r.score}</span></div>
      <div class="dim">Screened by ${esc(r.model)}</div>
      <div class="appeal-reasons"><b class="appeal-reasons-title">${r.status==='Accepted'?'What worked in your favour':'Main factors behind this decision'}</b>
      ${r.reasons.map(x=>`<div class="grow grow-sm"><span data-style="flex:1;font-size:13px">${esc(x.desc)}</span><span class="val" data-style="color:${x.impact<0?'var(--rose)':'var(--green)'}">${x.impact>0?'+':''}${esc(x.impact)}</span></div>`).join('')}</div>
      ${r.can_appeal?'<button class="btn ghost btn-mt" id="toappeal">Appeal this decision →</button>':''}</div>`;
    applyDataStyles(o);
  }
  if(e.target.id==='toappeal'){$('#acid').value=$('#cid').value.trim();$('#amsg').focus();}
  if(e.target.id==='sendappeal'){
    const application=$('#acid'),message=$('#amsg'),output=$('#aout');
    if(!application.value.trim()){output.innerHTML='<div class="err" role="alert">Enter an application ID.</div>';application.focus();return;}
    if(!message.value.trim()){output.innerHTML='<div class="err" role="alert">Explain why this decision needs review.</div>';message.focus();return;}
    if(!application.reportValidity()||!message.reportValidity())return;
    const r=await jpost('/api/appeals',{candidate_id:application.value.trim(),message:message.value.trim(),website:$('#appeal-website').value});
    const appealProblem=problemOf(r);
    output.innerHTML=appealProblem?`<div class="err" role="alert">${esc(appealProblem)}</div>`:
      `<div class="chip ok">Appeal #${esc(r.appeal_id)} filed</div> <span class="chip ${String(r.priority).startsWith('HIGH')?'warn':'info'}">${esc(r.priority)}</span>`;
    if(!appealProblem)loadQueue();
  }
  if(e.target.id==='refreshq')loadQueue();
});
async function loadQueue(){
  const r=await jget('/api/appeals');
  const redactNote=r.redaction?`<div class="dim row-mt-md">${esc(r.redaction.note)}</div>`:'';
  $('#queue').innerHTML=r.appeals.length?`<table><tr><th>#</th><th>Candidate</th><th>Appeal</th><th>Auto-triage</th><th>Status</th></tr>
   ${r.appeals.map(a=>`<tr><td>${esc(a.id)}</td><td><b>${esc(a.name)}</b><br><span class="dim">${esc(a.candidate_id)}</span></td><td>${esc(a.message)}</td>
   <td><span class="chip ${String(a.priority).startsWith('HIGH')?'warn':'info'}">${esc(a.priority)}</span></td><td><span class="chip info">${esc(a.status)}</span></td></tr>`).join('')}</table>
   <div class="dim row-mt-md">${esc(r.note||'')}</div>${redactNote}`
   :`<span class="dim">No appeals yet.</span><div class="dim row-mt-md">${esc(r.note||'')}</div>${redactNote}`;
}

/* ---------------- UPLOAD ---------------- */
$('#tab-upload').innerHTML=`<div class="grid g2">
 <div class="card"><h3>Bring your own model's output</h3>
  <div class="dim row-mt-md">Upload a CSV of decisions, then tell ChaosHire how to interpret its columns. The model itself never leaves your system.</div>
  <pre id="schema" tabindex="0"></pre>
  <div class="err upload-privacy">Privacy: raw CSV rows stay in temporary memory and only aggregate metrics are ever stored. <b>Unauthenticated uploads are not published.</b> Your audit is returned to you and then discarded, so nothing you type here becomes visible to other visitors. An operator holding this deployment's <code>X-API-Key</code> publishes to the shared history. Use synthetic data only.</div>
  <label for="auditname">Audit name</label><input id="auditname" required maxlength="100" value="Screening model review" placeholder="e.g. Q3 graduate hiring audit">
  <label for="csvfile">CSV file <span class="dim">(synthetic data only; max 5 MB)</span></label><input type="file" id="csvfile" required accept=".csv,text/csv">
  <div id="detected" class="dim" data-style="margin-top:6px">No file selected.</div>
  <div class="upload-cols">
   <div><label for="decisioncol">Decision column</label><input id="decisioncol" required maxlength="100" value="decision" placeholder="e.g. outcome"></div>
   <div><label for="favvalues">Favorable values (comma-separated)</label><input id="favvalues" required value="1,true,yes,y,accept,accepted"></div>
   <div><label for="qualcol">Qualification column (optional)</label><input id="qualcol" maxlength="100" value="qualified" placeholder="leave blank if unavailable"></div>
   <div><label for="qualvalues">Qualified values</label><input id="qualvalues" value="1,true,yes,y"></div>
   <div><label for="attrs">Protected attributes (comma-separated)</label><input id="attrs" value="gender,ethnicity,age_band" placeholder="e.g. gender,region,disability"></div>
   <div><label for="mingroup">Minimum reliable group size</label><input id="mingroup" required type="number" min="2" max="500" value="30"></div>
  </div>
  <button type="button" class="btn btn-mt-lg" id="upbtn">Validate &amp; audit</button>
  <a class="btn ghost btn-link" href="/api/sample.csv" download="sample.csv">Download sample CSV</a>
  <div id="upout" class="row-mt" role="status"></div></div>
 <div class="card"><h3>What you get</h3>
  <ul class="tick-list">
  <li>${ICO_CHECK}<span>Custom outcome and protected-attribute columns</span></li>
  <li>${ICO_CHECK}<span>Configurable favorable values and minimum group size</span></li>
  <li>${ICO_CHECK}<span>Disparate impact, demographic parity, and equal opportunity</span></li>
  <li>${ICO_CHECK}<span>Transparent Fairness Risk Score</span></li>
  <li>${ICO_CHECK}<span>Downloadable JSON evidence for review or CI pipelines</span></li>
  <li>${ICO_CHECK}<span>Upload decisions, never model weights</span></li>
  </ul></div></div>`;
applyDataStyles($('#tab-upload'));
$('#tab-upload').addEventListener('change',async e=>{
  if(e.target.id!=='csvfile')return;
  const f=e.target.files[0];if(!f)return;
  const first=(await f.slice(0,8192).text()).split(/\r?\n/)[0];
  $('#detected').textContent=`Detected header: ${first || '(empty file)'}`;
});
$('#tab-upload').addEventListener('click',async e=>{
  if(e.target.id==='upbtn'){
    const output=$('#upout'),fileInput=$('#csvfile'),f=fileInput.files[0];
    if(!f){output.innerHTML='<div class="err" role="alert">Choose a CSV file first.</div>';fileInput.focus();return;}
    if(!/\.csv$/i.test(f.name)){output.innerHTML='<div class="err" role="alert">Choose a .csv file.</div>';fileInput.focus();return;}
    if(f.size>5_000_000||f.size===0){output.innerHTML='<div class="err" role="alert">Choose a non-empty CSV no larger than 5 MB.</div>';fileInput.focus();return;}
    const split=id=>$(id).value.split(',').map(x=>x.trim()).filter(Boolean);
    for(const id of ['#auditname','#decisioncol','#favvalues','#mingroup']){
      const input=$(id);if(!input.value.trim()||!input.reportValidity()){
        output.innerHTML='<div class="err" role="alert">Complete the required audit fields before continuing.</div>';input.focus();return;
      }
    }
    if(!split('#favvalues').length){output.innerHTML='<div class="err" role="alert">Enter at least one favorable value.</div>';$('#favvalues').focus();return;}
    output.innerHTML='<span class="dim">Validating columns and running audit…</span>';
    const text=await f.text();
    const payload={csv:text,audit_name:$('#auditname').value.trim(),decision_column:$('#decisioncol').value.trim(),favorable_values:split('#favvalues'),
      qualification_column:$('#qualcol').value.trim()||null,qualified_values:split('#qualvalues'),
      protected_attributes:split('#attrs'),minimum_group_size:Number($('#mingroup').value)||30};
    const r=await jpost('/api/upload',payload);
    const problem=problemOf(r);
    const warns=(r.warnings||[]).map(w=>`<div class="dim warn-line">${WARN} ${esc(w)}</div>`).join('');
    if(!problem&&r.audit)LAST_UPLOAD=r.audit;
    if(!problem&&r.audit_access_token)LAST_AUDIT_TOKEN=r.audit_access_token;
    $('#upout').innerHTML=problem?`<div class="err">${esc(problem)}</div>${r.available_columns?`<div class="dim" data-style="margin-top:6px">Available columns: ${r.available_columns.map(esc).join(', ')}</div>`:''}`:
      `<div class="chip ${r.published?'ok':'warn'}">${r.published?'Published to the shared audit history':'Audited, not published'}</div>
       <div data-style="margin-top:7px"><b>${esc(r.audit_name)}</b><br><span class="dim">${r.audit_id?`Audit ID: ${esc(r.audit_id)} · `:''}attributes: ${r.attributes_found.map(esc).join(', ')} · ground truth: ${r.has_ground_truth?'yes':'no (equal-opportunity will be n/a)'} · ${esc(r.rows)} rows</span></div>
       <div class="dim" data-style="margin-top:5px">${esc(r.publishing_note||'')}</div>${r.audit_access_token?`<div class="dim audit-token-note" data-style="margin-top:5px">Audit access token (shown once; save it to re-open this audit): <code>${esc(r.audit_access_token)}</code></div>`:''}${warns}
       <div data-style="margin-top:12px"><button class="btn" id="viewup">View audit →</button>
       ${r.published?'<a class="btn ghost btn-link" href="/api/audit/export" download="chaoshire-audit.json">Download JSON report</a>':''}</div>`;
    applyDataStyles($('#upout'));
  }
  if(e.target.id==='viewup'){
    showTab('overview');
    loadOverview('uploaded');
  }
});

/* ---------------- AUDIT HISTORY ---------------- */
$('#tab-history').innerHTML='<div class="card"><h3>Audit history</h3><p class="dim">Open this tab to load saved aggregate audits.</p></div>';
async function loadHistory(){
  const s=$('#tab-history');
  s.innerHTML='<div class="card"><h3>Audit history</h3><p class="dim">Loading aggregate evidence…</p></div>';
  const r=await jget('/api/audits');
  if(!r.audits){s.innerHTML=`<div class="card"><h3>Audit history</h3><div class="err">${esc(problemOf(r)||'Audit history is unavailable.')}</div></div>`;return;}
  if(!r.audits.length){s.innerHTML=`<div class="card"><h3>Audit history</h3><p class="dim">No saved audits yet. Upload a synthetic decision CSV to create the first record.</p></div>`;return;}
  let driftHTML='';
  if(r.audits.length>=2){
    try{
      const d=await jget('/api/audits/drift');
      if(d&&d.trend&&d.trend!=='insufficient_history'){
        const badge=d.trend==='improving'?'<span class="chip ok">improving</span>':d.trend==='regressing'?'<span class="chip bad">regressing</span>':'<span class="chip info">stable</span>';
        const alerts=Array.isArray(d.alerts)&&d.alerts.length?`<ul class="drift-alerts">${d.alerts.map(al=>`<li>${esc(al.message)}</li>`).join('')}</ul>`:'';
        const driftOpen=d.trend==='regressing'?'<div class="drift-banner drift-warn">':'<div class="drift-banner">';
        driftHTML=`${driftOpen}<div class="drift-head"><b>Longitudinal drift</b>${badge}<span class="dim">score Δ ${esc(d.certificate_delta>=0?'+':'')}${esc(d.certificate_delta)} across ${esc(d.count)} runs</span></div><div class="dim">Compares saved aggregate audits chronologically for fairness score regressions.</div>${alerts}</div>`;
      }
    }catch(_){}
  }
  s.innerHTML=`${driftHTML}<div class="card"><div class="history-head"><div><h3>Saved aggregate audits</h3><p class="dim">Raw applicant rows are never written to this history database.</p></div><button class="btn ghost" id="refreshhistory">Refresh</button></div>
   <div class="history-token-row"><div><label for="history-token">Audit access token (needed to view a saved audit unless this browser holds the operator key)</label><input id="history-token" type="password" autocomplete="off" placeholder="Token issued when the audit was uploaded"></div></div>
   <p class="dim row-mt-sm">${esc(r.access?.detail||'')}</p>
   <div class="history-overflow"><table><tr><th>Audit</th><th>Created</th><th>Rows</th><th>Attributes</th><th>Fairness risk score</th><th></th></tr>
   ${r.audits.map(a=>`<tr><td><b>${esc(a.name)}</b><br><span class="dim">${esc(a.audit_id)}</span></td><td>${new Date(a.created_at).toLocaleString()}</td><td>${a.candidates}</td><td>${a.protected_attributes.map(esc).join(', ')}</td><td><span class="chip ${a.certificate.grade==='A'||a.certificate.grade==='B'?'ok':a.certificate.grade==='F'?'bad':'warn'}">${esc(a.certificate.total)} / ${esc(a.certificate.grade)}</span>${a.certificate.basis&&a.certificate.basis!=='full'?` <span class="chip warn" title="Scored without ground-truth qualification labels; not comparable with a full-basis score.">selection-rate basis</span>`:''}</td><td><button class="btn ghost history-view" data-audit="${esc(a.audit_id)}">View</button></td></tr>`).join('')}</table></div></div><div id="historydetail" class="history-detail"></div>`;
}
$('#tab-history').addEventListener('click',async e=>{
  if(e.target.id==='refreshhistory'){loadHistory();return;}
  const b=e.target.closest('.history-view');if(!b)return;
  const token=($('#history-token')?.value||'').trim()||LAST_AUDIT_TOKEN;
  const a=await jgetToken('/api/audits/'+encodeURIComponent(b.dataset.audit),token);
  if(a.error||a.detail){$('#historydetail').innerHTML=`<div class="err">${esc(problemOf(a))}</div>`;return;}
  const c=a.certificate;
  $('#historydetail').innerHTML=`<div class="card"><div class="history-detail-head"><div><h3>${esc(a.audit_name)}</h3><div class="dim">${esc(a.audit_id)} · ${new Date(a.created_at).toLocaleString()} · ${esc(a.source)}</div></div><span class="chip ${c.grade==='A'||c.grade==='B'?'ok':c.grade==='F'?'bad':'warn'} chip-xl">${esc(c.total)} / Grade ${esc(c.grade)}</span></div>
   ${c.basis_note?`<div class="dim row-mt-md">${esc(c.basis_note)}</div>`:''}
   <div class="history-detail-grid"><div><div class="dim">Candidates</div><b>${a.stats.candidates}</b></div><div><div class="dim">Accepted</div><b>${a.stats.accepted} (${pc(a.stats.accept_rate)})</b></div><div><div class="dim">Attributes</div><b>${a.configuration.protected_attributes.map(esc).join(', ')}</b></div><div><div class="dim">Minimum group size</div><b>${a.configuration.minimum_group_size}</b></div></div>
   <div class="dim history-detail-note">This record contains aggregate metrics and configuration only, not the uploaded candidate rows.</div></div>`;
});

/* ---------------- CONTINUOUS FAIRNESS RELEASE GATE ---------------- */
$('#tab-compare').innerHTML='<div class="card"><h3>Model release gate</h3><p class="dim">Open this tab to compare reference model versions.</p></div>';
let CMP={base:'legacy',cand:'trained'};
const sgn=v=>`${v>0?'+':''}${v}`, dcol=v=>v>=0?'var(--green)':'var(--rose)';
const modelCard=(x,label)=>`<div class="card"><div class="dim">${esc(label)}</div><h3>${esc(x.model.title)}</h3><div class="stat-num">${esc(x.certificate.total)} / ${esc(x.certificate.grade)}</div><div class="grow"><span class="lbl">Chaos resilience</span><div class="bar"><i data-style="width:${x.chaos_resilience}%"></i></div><span class="val">${esc(x.chaos_resilience)}</span></div><div class="grow"><span class="lbl">Worst DI</span><div class="bar"><i data-style="width:${x.worst_disparate_impact*100}%"></i></div><span class="val">${esc(x.worst_disparate_impact)}</span></div><div class="dim">Accuracy vs synthetic label: ${x.accuracy===null?'not available':`${(x.accuracy*100).toFixed(1)}%`}</div><div class="dim">Experiment ${esc(x.experiment_id)}</div></div>`;
async function loadComparison(){
  const s=$('#tab-compare');
  const opts=sel=>META.models.map(m=>`<option value="${esc(m.id)}" ${m.id===sel?'selected':''}>${esc(m.title)}</option>`).join('');
  s.innerHTML=`<div class="card"><h3>Model release gate</h3><p class="dim">Compare any two reference models and evaluate the release policy between them.</p>
   <div class="grid g2 row-mt"><div><label for="cmpbase">Baseline model</label><select id="cmpbase">${opts(CMP.base)}</select></div><div><label for="cmpcand">Candidate model</label><select id="cmpcand">${opts(CMP.cand)}</select></div></div>
   <button class="btn btn-mt" id="runcmp">Compare models</button></div><div id="cmpout" class="row-mt-lg"></div>`;
  runComparison();
}
async function runComparison(){
  CMP={base:$('#cmpbase').value,cand:$('#cmpcand').value};
  const o=$('#cmpout');
  if(CMP.base===CMP.cand){o.innerHTML='<div class="err">Baseline and candidate must be different models.</div>';return;}
  o.innerHTML='<div class="card"><p class="dim">Comparing model versions…</p></div>';
  const r=await jget(`/api/compare?baseline=${encodeURIComponent(CMP.base)}&candidate=${encodeURIComponent(CMP.cand)}`);
  const cproblem=problemOf(r);
  if(cproblem){o.innerHTML=`<div class="err">${esc(cproblem)}</div>`;return;}
  o.innerHTML=`<div class="grid g2">${modelCard(r.baseline,'Baseline')}${modelCard(r.candidate,'Candidate')}</div>
   <div class="card card-mt"><h3>Change summary</h3><div class="grid g4"><div><div class="dim">Risk score Δ</div><div class="stat-num" data-style="color:${dcol(r.delta.certificate)}">${sgn(r.delta.certificate)}</div></div><div><div class="dim">Resilience Δ</div><div class="stat-num" data-style="color:${dcol(r.delta.chaos_resilience)}">${sgn(r.delta.chaos_resilience)}</div></div><div><div class="dim">Worst DI Δ</div><div class="stat-num" data-style="color:${dcol(r.delta.worst_disparate_impact)}">${sgn(r.delta.worst_disparate_impact)}</div></div><div><div class="dim">Accuracy Δ</div><div class="stat-num" data-style="color:${dcol(r.delta.accuracy)}">${sgn(r.delta.accuracy)}</div></div></div></div>
   <div class="card card-mt"><h3>CI/CD fairness policy</h3><p class="dim">The fixture checks are supplemented by 100 frozen synthetic populations: 50 baseline holdouts and 50 stress populations across five separately reported scenarios. Accuracy is measured only against the bundled synthetic qualification label; it is not a real-world performance estimate. Accuracy, recall, four-fifths pass rate, and false-positive limits are synthetic diagnostics.</p><div class="gate-cols"><div><label for="gatecert">Minimum risk score</label><input id="gatecert" type="number" value="75" min="0" max="100"></div><div><label for="gateres">Minimum resilience</label><input id="gateres" type="number" value="80" min="0" max="100"></div><div><label for="gatedi">Minimum demo-fixture disparate impact</label><input id="gatedi" type="number" value="0.8" min="0" max="1" step="0.01"></div><div><label for="gateaccuracy">Minimum demo accuracy vs synthetic label</label><input id="gateaccuracy" type="number" value="0.8" min="0" max="1" step="0.01"></div></div><details class="row-mt"><summary>Frozen-holdout trade-off limits</summary><div class="gate-cols row-mt"><div><label for="gateholdmeanacc">Minimum mean accuracy</label><input id="gateholdmeanacc" type="number" value="0.78" min="0" max="1" step="0.01"></div><div><label for="gateholdp10acc">Minimum p10 accuracy</label><input id="gateholdp10acc" type="number" value="0.7" min="0" max="1" step="0.01"></div><div><label for="gateholdmeanrec">Minimum mean recall</label><input id="gateholdmeanrec" type="number" value="0.9" min="0" max="1" step="0.01"></div><div><label for="gateholdp10rec">Minimum p10 recall</label><input id="gateholdp10rec" type="number" value="0.8" min="0" max="1" step="0.01"></div><div><label for="gateholdmeanfpr">Maximum mean FPR</label><input id="gateholdmeanfpr" type="number" value="0.4" min="0" max="1" step="0.01"></div><div><label for="gateholdp90fpr">Maximum p90 FPR</label><input id="gateholdp90fpr" type="number" value="0.5" min="0" max="1" step="0.01"></div><div><label for="gateholdp10di">Minimum p10 worst DI</label><input id="gateholdp10di" type="number" value="0.55" min="0" max="1" step="0.01"></div><div><label for="gateholdpass">Minimum four-fifths pass rate</label><input id="gateholdpass" type="number" value="0.25" min="0" max="1" step="0.01"></div></div></details><button class="btn btn-mt" id="rungate">Evaluate release gate</button><div id="gateout" class="row-mt"></div></div>`;
  applyDataStyles(o);
}
$('#tab-compare').addEventListener('click',async e=>{
  if(e.target.id==='runcmp'){runComparison();return;}
  if(e.target.id!=='rungate')return;
  const gateout=$('#gateout');gateout.innerHTML='<div class="card"><p class="dim">Evaluating 100 frozen synthetic populations and the global-cutoff sensitivity range…</p></div>';
  const r=await jpost('/api/gate',{baseline_model:CMP.base,candidate_model:CMP.cand,minimum_certificate:Number($('#gatecert').value),minimum_resilience:Number($('#gateres').value),minimum_disparate_impact:Number($('#gatedi').value),minimum_accuracy:Number($('#gateaccuracy').value),minimum_holdout_mean_accuracy:Number($('#gateholdmeanacc').value),minimum_holdout_p10_accuracy:Number($('#gateholdp10acc').value),minimum_holdout_mean_recall:Number($('#gateholdmeanrec').value),minimum_holdout_p10_recall:Number($('#gateholdp10rec').value),maximum_holdout_mean_false_positive_rate:Number($('#gateholdmeanfpr').value),maximum_holdout_p90_false_positive_rate:Number($('#gateholdp90fpr').value),minimum_holdout_p10_worst_disparate_impact:Number($('#gateholdp10di').value),minimum_holdout_four_fifths_pass_rate:Number($('#gateholdpass').value),maximum_certificate_regression:0,maximum_resilience_regression:0});
  const gproblem=problemOf(r);
  const h=r.holdout?.models?.candidate;
  const metricText=(stat)=>`${pc(stat.mean)} mean · 95% population-bootstrap interval ${pc(stat.mean_ci95.low)}–${pc(stat.mean_ci95.high)} · p10 ${pc(stat.p10)} · p90 ${pc(stat.p90)}`;
  const scenarioRows=h?Object.entries(h.scenarios).map(([name,value])=>`<div class="grow"><span class="lbl">${esc(name.replaceAll('_',' '))}</span><span class="dim">n=${esc(value.population_count)} · p10 worst DI ${pc(value.metrics.worst_disparate_impact.p10)} · four-fifths pass ${pc(value.four_fifths_pass_rate.rate)} · mean accuracy ${pc(value.metrics.accuracy.mean)} · p90 FPR ${pc(value.metrics.false_positive_rate.p90)}</span></div>`).join(''):'';
  const sensitivity=r.holdout?.threshold_sensitivity?.thresholds||[];
  const sensitivityRows=sensitivity.map(value=>`<div class="grow"><span class="lbl">Global score cutoff ${Number(value.score_threshold).toFixed(3)}${value.delta_from_default===0?' (current)':''}</span><span class="dim">mean accuracy ${pc(value.metrics.accuracy.mean)} · p10 worst DI ${pc(value.metrics.worst_disparate_impact.p10)} · mean recall ${pc(value.metrics.recall.mean)} · p90 FPR ${pc(value.metrics.false_positive_rate.p90)}</span></div>`).join('');
  $('#gateout').innerHTML=gproblem?`<div class="err">${esc(gproblem)}</div>`:`<div class="chip ${r.passed?'ok':'bad'} chip-xl">${esc(r.status)}: ${r.passed?'release approved':'release blocked'}</div><div class="row-mt-md">${r.checks.map(c=>`<div class="grow"><span class="chip ${c.passed?'ok':'bad'}">${c.passed?'PASS':'FAIL'}</span><span>${esc(c.label)}</span><span class="dim">actual: ${esc(c.actual)}</span></div>`).join('')}</div>${h?`<div class="card card-mt"><h3>Frozen synthetic holdout · ${esc(h.population_count)} populations</h3><p class="dim">Population-bootstrap intervals describe variation in this deterministic synthetic evaluation only; they are not real-world confidence intervals or validation.</p><div class="grid g2"><div class="grow"><span class="lbl">Accuracy</span><span class="dim">${metricText(h.metrics.accuracy)}</span></div><div class="grow"><span class="lbl">Recall</span><span class="dim">${metricText(h.metrics.recall)}</span></div><div class="grow"><span class="lbl">False-positive rate</span><span class="dim">${metricText(h.metrics.false_positive_rate)}</span></div><div class="grow"><span class="lbl">Worst disparate impact</span><span class="dim">${metricText(h.metrics.worst_disparate_impact)}</span></div><div class="grow"><span class="lbl">Four-fifths pass rate</span><span class="dim">${pc(h.four_fifths_pass_rate.rate)} · 95% bootstrap interval ${pc(h.four_fifths_pass_rate.mean_ci95.low)}–${pc(h.four_fifths_pass_rate.mean_ci95.high)}</span></div></div><details class="row-mt"><summary>Results by frozen scenario</summary><div class="row-mt">${scenarioRows}</div></details><details class="row-mt"><summary>Global cutoff sensitivity (same cutoff for every group)</summary><p class="dim">Score-space variation around the current 0.5 cutoff; this does not use group-specific thresholds.</p>${sensitivityRows}</details></div>`:''}`;
});

/* ---------------- FAIRNESS REVIEW ---------------- */
$('#tab-agent').innerHTML=agentIntro();
async function loadAgent(){
  const s=$('#tab-agent');s.setAttribute('aria-busy','true');s.innerHTML='<div class="card"><p class="dim">Reviewing aggregate evidence and Chaos results…</p></div>';
  try{
    const r=await jpost('/api/agent/review',{model:MODEL,dataset:'demo',include_chaos:true});
    const problem=problemOf(r);
    if(problem||!Array.isArray(r?.findings)){s.innerHTML=`<div class="err">${esc(problem||'Fairness review is unavailable.')}</div>`;return;}
    const severity=x=>x==='CRITICAL'?'bad':x==='HIGH'?'warn':'info';
    s.innerHTML=`<div class="card"><div class="agent-head"><div><div class="dim">${esc(r.agent.name)} · ${esc(r.agent.mode.replaceAll('_',' '))} · not an AI agent</div><h3>${esc(r.summary)}</h3><div class="dim">Review ${esc(r.review_id)}. Conclusions link directly to aggregate evidence.</div></div><span class="chip ${r.disposition==='MONITOR'?'ok':'bad'} chip-lg">${esc(r.disposition)}</span></div></div>
  <div class="kicker">Prioritized findings</div><div class="grid g2">${r.findings.map(f=>`<article class="card"><span class="chip ${severity(f.severity)}">${f.severity}</span><h3 class="agent-finding-title">${esc(f.title)}</h3><p class="dim">${esc(f.explanation)}</p><div class="agent-evidence"><b>Actual:</b> ${esc(fmtVal(f.actual))} · <b>Threshold:</b> ${esc(fmtVal(f.threshold))}</div><code class="dim">${esc(f.evidence_path)}</code></article>`).join('')||'<div class="card"><span class="chip ok">No policy findings</span></div>'}</div>
  <div class="card card-mt"><h3>Human action plan</h3><ol class="agent-actions">${r.recommended_actions.map(a=>`<li class="agent-action">${esc(a)}</li>`).join('')}</ol><p class="dim agent-limits">${r.limitations.map(esc).join(' ')}</p></div>
  <div class="card card-mt"><h3>Grounded tool-calling investigation</h3><p class="dim">Runs read-only audit, Chaos, proxy-path, and lawful mitigation tools with RFC 6901 JSON-Pointer claim verification and SHA-256 audit logging. Defaults to deterministic planning with no external LLM call.</p><div class="inv-controls"><label for="inv-question">Investigation question</label><input id="inv-question" maxlength="400" value="Why did this model score as it did, and what lawful mitigations reduce proxy bias?"><button type="button" class="btn btn-mt" id="run-investigate">Run grounded investigation</button></div><div id="inv-out" class="row-mt" role="status"></div></div>`;
  }catch(e){
    s.innerHTML=`<div class="err">${esc(e?.message||'Fairness review is unavailable.')}</div>`;
  }finally{
    s.removeAttribute('aria-busy');
  }
}
$('#tab-agent').addEventListener('click',async e=>{
  if(e.target.id!=='run-investigate')return;
  const out=$('#inv-out'),qEl=$('#inv-question');
  if(!out)return;
  const question=(qEl?.value||'').trim()||'Why did this model score as it did, and what lawful mitigations reduce proxy bias?';
  out.innerHTML='<p class="dim">Running read-only investigation tools and verifying citations…</p>';
  const btn=e.target;btn.disabled=true;
  try{
    const r=await jpost('/api/agent/investigate',{model:MODEL,question,include_mitigation:true});
    const problem=problemOf(r);
    if(problem||!r?.grounding){out.innerHTML=`<div class="err">${esc(problem||'Investigation is unavailable.')}</div>`;return;}
    const dispChip=r.disposition==='MONITOR'?'<span class="chip ok">MONITOR</span>':r.disposition==='REVIEW'?'<span class="chip warn">REVIEW</span>':`<span class="chip bad">${esc(r.disposition)}</span>`;
    const claims=(r.grounding.verified_claims||[]).map(c=>`<div class="inv-claim"><div>${esc(c.statement)}</div><div class="inv-meta">${esc(c.tool_call_id)} · <code>${esc(c.evidence_path)}</code></div></div>`).join('');
    const traceRows=(r.tool_trace||[]).map(t=>`<li>${esc(t.tool_call_id)} · ${esc(t.tool)} (${esc(t.duration_ms)} ms)</li>`).join('');
    const eventRows=(r.audit_event_ids||[]).map(id=>`<li><code>${esc(id)}</code></li>`).join('');
    out.innerHTML=`<div class="inv-summary">${dispChip}<span class="chip info">${esc(r.provider?.name||'deterministic')}</span><span class="chip ok">${esc(r.grounding.verified_count)} verified claims</span><span class="chip info">${esc((r.audit_event_ids||[]).length)} ledger events</span></div><div class="inv-claims">${claims||'<p class="dim">No verified claims returned.</p>'}</div><details class="row-mt"><summary>Tool trace (${esc((r.tool_trace||[]).length)} calls) &amp; audit ledger IDs</summary><ul class="inv-trace-list">${traceRows}</ul><div class="dim row-mt-sm">Audit ledger event IDs:</div><ul class="inv-trace-list">${eventRows}</ul></details>`;
  }catch(err){
    out.innerHTML=`<div class="err">${esc(err?.message||'Investigation is unavailable.')}</div>`;
  }finally{
    btn.disabled=false;
  }
});

/* ---------------- GUIDED PORTFOLIO DEMO ---------------- */
$('#tab-demo').innerHTML='<div class="card"><h3>Three-minute guided demo</h3><p class="dim">Open this tab to load the stable interview walkthrough.</p></div>';
async function loadDemo(){
  const s=$('#tab-demo');s.setAttribute('aria-busy','true');s.innerHTML='<div class="card"><p class="dim">Preparing the deterministic story…</p></div>';
  try{
    const r=await jget('/api/demo');
    const problem=problemOf(r);
    if(problem||!Array.isArray(r?.steps)){s.innerHTML=`<div class="err">${esc(problem||'Guided demo is unavailable.')}</div>`;return;}
    s.innerHTML=`<div class="card"><div class="dim">${r.duration_minutes}-minute portfolio walkthrough · synthetic data</div><h2 class="demo-title">${esc(r.title)}</h2><p class="dim">Follow these ${esc(r.steps.length)} steps during an interview or product demonstration.</p></div><div class="demo-steps">${r.steps.map(step=>`<article class="card demo-step"><div class="chip info">Step ${step.id}</div><h3 class="demo-step-title">${esc(step.title)}</h3><p>${esc(step.message)}</p></article>`).join('')}</div>`;
  }catch(e){
    s.innerHTML=`<div class="err">${esc(e?.message||'Guided demo is unavailable.')}</div>`;
  }finally{
    s.removeAttribute('aria-busy');
  }
}

if('serviceWorker' in navigator){window.addEventListener('load',()=>navigator.serviceWorker.register('/service-worker.js').catch(()=>{}));}

/* The proof strip is served, never hardcoded: every figure comes from the
   running package, so the landing page cannot drift from __init__.__version__. */
function renderProofStrip(){
  const b=META.build||{};
  const set=(id,value)=>{const el=$(id);if(el&&value!==undefined&&value!==null)el.textContent=value;};
  set('#proof-tests',b.automated_tests);
  set('#proof-coverage',b.package_coverage);
  set('#proof-experiments',b.chaos_experiments);
  set('#proof-version',b.version?'v'+b.version:null);
  const p=META.platform;
  if(p&&p.api_key_configured===false&&p.anonymous_writes_allowed){
    const note=document.createElement('div');
    note.className='dim proof-note';
    note.textContent='This deployment accepts anonymous, rate-limited writes. Uploads are not published.';
    $('#proof')?.appendChild(note);
  }
}

/* ---------------- boot ---------------- */
(async()=>{
  try{
    META=await jget('/api/meta');
    renderModelSel();renderHomeModel();renderProofStrip();
    $('#sid').textContent=META.sample_ids.join(', ');
    $('#schema').textContent=META.schema;
    await loadOverview();
  }catch(e){
    // No inline event handler: the nonce CSP forbids 'unsafe-inline' scripts.
    $('#tab-overview').innerHTML='<div class="err">The free server was asleep and is still waking up (takes ~60 seconds after being idle).<br><br><button class="btn" id="retrywake">Retry now</button></div>';
    $('#retrywake').addEventListener('click',()=>location.reload());
  }
})();
