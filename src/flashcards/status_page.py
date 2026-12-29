"""The /status page: the Life Compass status page (PAGE_HTML) copied as is; only stage names and wording differ. Fed by monitor.py."""
import ast
import json
import os

from .config import PROJECT_ROOT

PAGE = r"""<!doctype html>
<html lang="en" dir="ltr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>Pipeline status</title>
<style>
:root{--bg:#f6f7f9;--card:#ffffff;--text:#1c2430;--mute:#4b5567;--line:#e3e7ee;--track:#e3e7ee;--ink:#475467;--ok:#17703f;--okbg:#e6f4ec;--warn:#9c5400;--warnbg:#fff1dc;--bad:#b42318;--badbg:#fde8e6}
@media(prefers-color-scheme:dark){:root{--bg:#12161c;--card:#1b212a;--text:#e8ecf2;--mute:#b3bdcb;--line:#2a323d;--track:#2a323d;--ink:#a9b4c4;--ok:#5fd195;--okbg:#17352a;--warn:#f0b35c;--warnbg:#3a2c14;--bad:#ff8a80;--badbg:#42201d}}
html{color-scheme:light dark}*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:16px/1.6 "Segoe UI",Tahoma,sans-serif}
main{max-width:860px;margin:0 auto;padding:16px}
h1{font-size:20px;margin:4px 0 12px}h2{font-size:15px;color:var(--mute);margin:22px 0 8px;font-weight:600}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px 16px;margin-bottom:12px}
.row{display:flex;align-items:center;gap:12px}
.title{font-weight:600}.sub{color:var(--mute);font-size:14px}.hint{font-size:14px;color:var(--mute);margin-top:6px}
.num{direction:ltr;unicode-bidi:isolate;white-space:nowrap}
.hero{display:flex;align-items:center;gap:14px}
.dot{width:52px;height:52px;border-radius:50%;display:flex;align-items:center;justify-content:center;font-size:26px;font-weight:700;flex:none;border:2px solid var(--ink);color:var(--ink);background:var(--track)}
.dot.lv-ok{border-color:var(--ok);color:var(--ok);background:var(--okbg)}.dot.lv-attention{border-color:var(--warn);color:var(--warn);background:var(--warnbg)}.dot.lv-action{border-color:var(--bad);color:var(--bad);background:var(--badbg)}
.hsent{font-size:18px;font-weight:600}
.note{border-radius:8px;padding:8px 10px;margin-top:10px;font-size:16px;border:1px solid var(--line);color:var(--text)}
.note.warn{background:var(--warnbg);color:var(--warn);border-color:transparent}.note.bad{background:var(--badbg);color:var(--bad);border-color:transparent}
.raw{direction:ltr;text-align:left;font:13px/1.4 Consolas,monospace;color:var(--mute);margin-top:6px;word-break:break-word}
.flow{display:flex;align-items:flex-start;gap:4px;margin:12px 0 4px}
.col{display:flex;flex-direction:column;align-items:center;gap:6px}
.node{border-radius:50%;display:flex;align-items:center;justify-content:center;border:2px solid var(--mute);color:var(--mute);font-size:16px;font-weight:700}
.n-done{background:var(--track);border-color:var(--ink);color:var(--ink)}
.n-cur{background:var(--card);border-color:var(--ink);color:var(--ink);border-width:3px}
.n-warn{background:var(--warnbg);border-color:var(--warn);color:var(--warn);border-width:3px}
.lb{font-size:13px;color:var(--mute);text-align:center;width:72px;line-height:1.3}
.ln{flex:1;min-width:10px;height:3px;border-radius:2px;background:var(--track);margin-top:18px}.ln.d{background:var(--ink)}
.par{display:flex;gap:6px;border:1px dashed var(--mute);border-radius:12px;padding:4px 8px}
.par .col{margin-top:2px}
.meter{margin-top:12px}.mh{display:flex;justify-content:space-between;gap:10px;font-size:16px;margin-bottom:6px}
.trk{position:relative;height:10px;border-radius:5px;background:var(--track)}
.trk>i{position:absolute;top:0;bottom:0;inset-inline-start:0;border-radius:5px;background:var(--ink)}
.trk>b{position:absolute;top:-4px;bottom:-4px;width:2px;background:var(--text)}
.meter.warn .trk>i{background:var(--warn)}
.hist{margin-top:12px}
.strip{display:flex;flex-wrap:wrap;gap:3px;align-items:center;margin:6px 0}
.sq{min-width:20px;height:20px;padding:0 3px;box-sizing:border-box;border-radius:4px;display:inline-flex;align-items:center;justify-content:center;font-size:13px;font-weight:700;line-height:1}
.line1{font-size:14px;color:var(--mute);padding:4px 6px}
.rsep{width:2px;height:20px;background:var(--line);margin:0 3px;border-radius:1px}
.lgi.z{display:none}.lgi.z .sq{background:transparent;color:var(--mute);border:1px solid var(--line)}.lgi.nz{color:var(--ink);font-weight:600}
.lgd{display:flex;flex-wrap:wrap;gap:6px 14px;margin:8px 0;font-size:13px;color:var(--mute)}.lgi{display:inline-flex;gap:5px;align-items:center}
.h-ok,.h-part,.h-bad{color:var(--card)}.h-ok{background:var(--ink)}.h-part{background:var(--ink)}.h-run{border:2px dashed var(--ink);color:var(--ink)}.h-bad{background:var(--warn)}
.gap{font-size:13px;color:var(--mute);border:1px dashed var(--mute);border-radius:6px;padding:0 6px;margin:0 3px;white-space:nowrap}
.qhead{display:flex;flex-wrap:wrap;align-items:baseline;gap:4px 14px}.qbig{font-size:26px;font-weight:700}.qbig.w{color:var(--warn)}
.keys{display:grid;gap:6px;margin-top:12px}
.cell{position:relative;height:52px;border-radius:6px;background:var(--track);overflow:hidden}
.cell>b{position:absolute;bottom:0;left:0;right:0;background:var(--ink)}
.allshut .cell>b{background:var(--warn)}
.klb{font-size:13px;color:var(--mute);text-align:center;margin-top:4px}
details.more{margin-top:4px}details.more>summary{cursor:pointer;color:var(--mute);font-size:14px;padding:8px 0}
.tsum{display:inline-flex;align-items:center;gap:8px;font-size:16px}
.tdot{width:24px;height:24px;border-radius:50%;display:flex;align-items:center;justify-content:center;font-size:13px;font-weight:700;border:2px solid var(--ink);color:var(--ink);background:var(--track);flex:none}
.tdot.w{border-color:var(--warn);color:var(--warn);background:var(--warnbg)}
.tsum.w{color:var(--warn);font-weight:600}
.trow{display:flex;align-items:center;gap:10px;padding:7px 0;border-bottom:1px solid var(--line);font-size:16px}.trow:last-child{border-bottom:0}
.item{padding:10px 0;border-bottom:1px solid var(--line)}.item:last-child{border-bottom:0;padding-bottom:2px}.item:first-child{padding-top:2px}.it{font-weight:600}
.hint.attention{color:var(--warn)}
.foot{color:var(--mute);font-size:13px;margin-top:18px}
.foot.stale{color:var(--bad);font-weight:700;font-size:14px}
main.old>*:not(#hero):not(.foot){opacity:.45}
.conn{display:inline-flex;align-items:center;font-size:14px;font-weight:600;border:1px solid var(--line);border-radius:14px;padding:2px 10px;margin-inline-start:10px;vertical-align:middle;color:var(--ink);background:var(--card)}
.conn.ok{color:var(--ok);border-color:var(--ok);background:var(--okbg)}.conn.attention{color:var(--warn);border-color:var(--warn);background:var(--warnbg)}.conn.action{color:var(--bad);border-color:var(--bad);background:var(--badbg)}
@media(max-width:600px){main{padding:10px}.flow{gap:2px}.col{min-width:0;flex:0 1 auto}.lb{width:auto;max-width:56px}
.flow .node{width:26px!important;height:26px!important;font-size:13px}.ln{min-width:2px;margin-top:12px}.par{gap:2px;padding:4px 2px}.keys{gap:3px}.klb{overflow-wrap:anywhere}}
</style>
</head>
<body><main>
<h1><bdi>Pipeline</bdi> status<span id="conn" class="conn attention">⚠ connecting...</span></h1>
<div id="hero" class="card hero">Loading...</div>
<div id="health"></div>
<div id="warns"></div>
<div id="videos"></div>
<div id="abandonedbox"><div id="abandoned"></div></div>
<h2>Today’s quota</h2><div id="quota" class="card"></div>
<div id="tasksbox"><h2>Background tasks</h2><div id="tasks" class="card"></div></div>
<div id="recentbox"><h2>Recent videos</h2><div id="recent" class="card"></div></div>
<div id="errors"></div>
<div class="foot" id="foot"></div>
</main>
<script>
const $=id=>document.getElementById(id);
const ISO=/[A-Za-z][A-Za-z0-9._-]*(?: [A-Za-z][A-Za-z0-9._-]*)*/g;
function iso(s){return String(s).replace(ISO,m=>"\u2068"+m+"\u2069")}
function el(tag,cls,text){const e=document.createElement(tag);if(cls)e.className=cls;if(text!==undefined)e.textContent=iso(text);return e}
function plural(n,one,two,few,many){if(n===1)return one;if(n===2)return two;if(n>=3&&n<=10)return n+" "+few;return n+" "+many}
function dur(s){
  if(s==null)return"-";s=Math.max(0,Math.round(s));
  if(s<60)return plural(s,"1 second","2 seconds","seconds","seconds");
  const m=Math.floor(s/60);
  if(m<60)return plural(m,"1 minute","2 minutes","minutes","minutes");
  const h=Math.floor(m/60),r=m%60,hs=plural(h,"1 hour","2 hours","hours","hours");
  if(h>=48){const days=Math.floor(h/24),rest=h%24,ds=plural(days,"1 day","2 days","days","days");return rest?ds+" "+plural(rest,"1 hour","2 hours","hours","hours"):ds}
  return r?hs+" "+plural(r,"1 minute","2 minutes","minutes","minutes"):hs
}
function ago(s){return s==null?"-":s<5?"just now":dur(s)+" ago"}
function clock(iso_){try{return new Date(iso_).toLocaleString("en-GB",{hour:"2-digit",minute:"2-digit",day:"numeric",month:"short"})}catch(e){return iso_||""}}
function hm(ms){try{return new Date(ms).toLocaleTimeString("en-GB",{hour:"2-digit",minute:"2-digit"})}catch(e){return""}}
const FLOW=[["transcribe"],["extract"],["review"],["rules"],["anki"],["sync"]];
const STEPS_AR=[["transcribe","Transcribe"],["extract","Extract"],["review","Review"],["rules","Rules"],["anki","Anki"],["sync","Sync"]];
const AT_GLYPH={ok:"✓",cut:"✂",busy:"503",net:"net",timeout:"⏱",quota:"cap",youtube:"YT",other:"?",none:"∅",running:"▶"};
const AT_NAME={ok:"succeeded",cut:"reply cut off at max tokens",busy:"Google busy (503)",net:"network drop",timeout:"timed out",quota:"quota",youtube:"YouTube sign-in",other:"other cause",none:"run stopped before a request",running:"running now"};
function atCls(k){return k==="ok"?"ok":(k==="running"?"run":"bad")}
const GL={ok:"✓",running:"▶",attention:"⚠",action:"✕"};
function paint(e){
  const base=Number(e.dataset.s),gone=(Date.now()-Number(e.dataset.t))/1000;
  if(e.dataset.mode==="down"){const left=base-gone;e.textContent=left>0?e.dataset.pre+dur(left):e.dataset.after}
  else e.textContent=e.dataset.pre+dur(base+gone)
}
function tick1(node,s,pre,mode,after){
  const e=el("span","tick");e.dataset.s=s;e.dataset.t=Date.now();e.dataset.pre=pre||"";e.dataset.mode=mode||"up";e.dataset.after=after||"";
  node.append(e);paint(e);return e
}
setInterval(()=>document.querySelectorAll(".tick").forEach(paint),1000);
function slowWait(v){return !!v.waiting_for_model&&v.wait_longest_seconds!=null&&v.waiting_seconds!=null&&v.waiting_seconds>v.wait_longest_seconds}
function nodeEl(v,s,sz){
  let cls="todo",g="";
  if(s.state==="done"){cls="done";g="✓"}
  else if(s.state==="current"){
    if(v.state!=="running"){cls="warn";g=v.state==="interrupted"?"⚠":"⏳"}
    else if(slowWait(v)){cls="warn";g="⏳"}
    else{cls="cur";g="▶"}
  }
  const n=el("div","node n-"+cls,g);n.style.width=sz+"px";n.style.height=sz+"px";
  const c=el("div","col");c.append(n,el("span","lb",s.ar));return c
}
function flow(v){
  const map={};v.steps.forEach(s=>{map[s.key]=s});
  const box=el("div","flow");
  FLOW.forEach((grp,i)=>{
    if(i){const last=FLOW[i-1][FLOW[i-1].length-1],prev=map[last];box.append(el("div","ln"+(prev&&prev.state==="done"?" d":"")))}
    if(grp.length===1){const s=map[grp[0]];if(s)box.append(nodeEl(v,s,40))}
    else{const par=el("div","par");grp.forEach(k=>{const s=map[k];if(s)par.append(nodeEl(v,s,32))});box.append(par)}
  });
  return box
}
function waitDetail(v){
  if(!v.waiting_for_model)return"";
  let s="";
  if(v.wait_model)s+=" · on "+(v.wait_key||"key")+" · "+v.wait_model;
  return s
}
function waitBox(v){
  if(!v.waiting_for_model||v.waiting_seconds==null||!v.wait_limit_seconds)return null;
  const lim=v.wait_limit_seconds,cur=Math.min(v.waiting_seconds,lim),lng=v.wait_longest_seconds,slow=slowWait(v);
  const box=el("div","meter"+(slow?" warn":""));
  const head=el("div","mh");head.append(el("span",null,"Waiting for Google"),el("span","sub","for "+dur(v.waiting_seconds)+" · limit "+dur(lim)));
  const bar=el("div","trk"),i=document.createElement("i");i.style.width=Math.min(100,100*cur/lim)+"%";bar.append(i);
  if(lng){const m=document.createElement("b");m.style.insetInlineStart=Math.min(100,100*lng/lim)+"%";bar.append(m)}
  box.append(head,bar);
  const cap=[];
  if(lng)cap.push("line = longest successful request so far ("+dur(lng)+")"+(slow?" · this one is slower":""));
  const wd=waitDetail(v).replace(/^ · /,"");if(wd)cap.push(wd);
  if(cap.length)box.append(el("div","sub",cap.join(" · ")));
  return box
}
function nextBox(v){
  if(v.state==="running")return null;
  const box=el("div","meter");
  if(v.next_seconds!=null&&v.next_total_seconds){
    const h=el("div","mh");h.append(el("span",null,"Next attempt"));
    const sp=el("span","sub");tick1(sp,v.next_seconds,"in ","down","in under 2 minutes");h.append(sp);
    const bar=el("div","trk"),i=document.createElement("i");i.style.width=Math.max(2,Math.min(100,100*(1-v.next_seconds/v.next_total_seconds)))+"%";bar.append(i);
    box.append(h,bar)
  }else if(v.next_ar)box.append(el("div","sub",v.next_ar));
  else return null;
  return box
}
function history(v){
  const h=v.history||{},at=h.attempts||[],shown=at.filter(a=>a.kind!=="gap").length;
  const box=fold("h:"+v.video_id,el("span",null,"Attempt history ("+(h.attempts_total||0)+")"));box.classList.add("hist");
  box.append(el("div","sub","Each square is one model attempt (oldest on the left)"+(h.attempts_total>shown?" · last "+shown+" of "+h.attempts_total:"")));
  const strip=el("div","strip");
  at.forEach(a=>{
    if(a.kind==="gap"){strip.append(el("span","gap","⏸ "+dur(a.minutes*60)+" with no run"));return}
    if(a.run_start&&strip.children.length)strip.append(el("span","rsep"));
    const q=el("span","sq h-"+atCls(a.kind),AT_GLYPH[a.kind]||"?");q.title=clock(a.at)+" · "+a.ar;strip.append(q)
  });
  box.append(strip);
  if(shown>1){const t0=at.find(a=>a.kind!=="gap").at,t1=[...at].reverse().find(a=>a.kind!=="gap").at,span=(Date.parse(t1)-Date.parse(t0))/1000;
    box.append(el("div","sub","This strip runs from "+clock(t0)+" to "+clock(t1)+(span>=60?" (span "+dur(span)+")":"")+". The counts below cover all attempts ("+h.attempts_total+").")) }
  if(!h.attempts_total)box.append(el("div","sub","No attempts recorded for this video yet."));
  const cnt=h.attempt_counts||{},lg=el("div","lgd");
  Object.keys(AT_NAME).forEach(k=>{const it=el("span","lgi "+(cnt[k]?"nz":"z"));it.append(el("span","sq h-"+atCls(k),AT_GLYPH[k]),el("span",null,AT_NAME[k]+": "+(cnt[k]||0)));lg.append(it)});
  box.append(lg);
  if(at.some(r=>r.kind==="gap"))box.append(el("div","hint","⏸ = no run during this period (the computer was probably asleep or off). A thin line between squares = a new run."));
  return box
}
let LAST_OK=0,LAST_D=null,INFLIGHT=false,ES_STATE="none";
function connUpdate(){
  const c=$("conn");if(!c)return;
  const age=(Date.now()-LAST_OK)/1000;let lv,txt;
  if(!LAST_OK){lv="attention";txt="⚠ connecting..."}
  else if(age<=12&&ES_STATE==="open"){lv="ok";txt="✓ live"}
  else if(age<=12){lv="attention";txt="⚠ not live: polling every few seconds"}
  else if(age<=30){lv="attention";txt="⚠ no message for "+dur(Math.floor(age))}
  else{lv="action";txt="✕ disconnected for "+dur(Math.floor(age))}
  c.className="conn "+lv;c.textContent=txt
}
setInterval(connUpdate,1000);
function foot(){
  if(!LAST_D)return;
  const f=$("foot"),age=(Date.now()-LAST_OK)/1000,l=LAST_D.listener||{},old=age>20;
  f.className="foot"+(old?" stale":"");
  document.querySelector("main").classList.toggle("old",old);
  f.textContent=(old?"⚠ the page is not updating: last successful update ":"last update ")+ago(Math.floor(age))+" ("+clock(LAST_D.now)+") · listener started"+(l.since_seconds!=null?" "+ago(l.since_seconds+age):"")+" · updates live";
}
setInterval(foot,1000);
const OPEN_RAW=new Set();
function fold(key,label,open){
  const d=document.createElement("details");d.className="more";d.open=OPEN_RAW.has(key)||!!open;
  const s=el("summary");s.append(label);
  s.addEventListener("click",()=>{if(d.open)OPEN_RAW.delete(key);else OPEN_RAW.add(key)});
  d.append(s);return d
}
function heroBox(level,text,sub){
  const b=$("hero");b.replaceChildren();
  b.append(el("div","dot lv-"+level,GL[level]||"•"));
  const t=el("div");t.append(el("div","hsent",text));if(sub)t.append(el("div","sub",sub));b.append(t)
}
function render(d){
  const vids=d.videos||[],o=d.overall||{level:"ok",ar:""},bg=d.background;
  const wait=vids.find(v=>v.state!=="running");
  heroBox(o.level,o.ar,o.sub?o.sub:bg&&vids.length?"Background work running: "+bg.label+" (for "+dur(bg.seconds)+")":((wait&&wait.next_ar)||""));
  const hb=$("health");hb.replaceChildren();
  const hl=d.health||[];hb.className=hl.length?"card":"";
  if(!hl.length)hb.append(el("div","line1","✓ Periodic check: no open problems."));
  else{hb.append(el("div","sub","Periodic check"));hl.forEach(t=>hb.append(el("div","note bad","✕ needs your action: "+t)))}
  const tasks=d.tasks||[],retryLate=tasks.some(t=>t.key==="retry_pending"&&t.state==="stale");
  $("warns").replaceChildren();
  const box=$("videos");box.replaceChildren();
  vids.forEach(v=>{
    const c=el("div","card"),h=v.history||{},r=v.reason||{};
    const ttl=el("div","title",v.title||v.video_id);ttl.title=v.video_id;c.append(ttl);
    const sub=el("div","sub",(v.attempts?"failed attempts: "+v.attempts+" · ":"")+"in the pipeline ");
    tick1(sub,v.since_start_seconds,"for ");
    c.append(sub);
    c.append(flow(v));
    if(v.steps.some(s=>["domain","match","caption"].includes(s.key)&&s.state!=="done"))c.append(el("div","sub","The three steps in the dotted box are independent: if they fail they are retried after delivery."));
    const hs=history(v);if(hs)c.append(hs);
    const wbx=waitBox(v);if(wbx)c.append(wbx);
    if(v.state!=="running"&&!(vids.length===1&&r.kind==="google_busy"))c.append(el("div","note warn","⚠ "+(r.ar||"")));
    const nb=nextBox(v);if(nb)c.append(nb);
    if(v.state==="running"&&!v.waiting_for_model&&v.live_log_seconds!=null)c.append(el("div","sub","last activity "+ago(v.live_log_seconds)));
    if(v.truth==="inferred")c.append(el("div","hint","This state is inferred from the log, not recorded by the run itself."));
    const cur=(v.steps.find(s=>s.state==="current")||{}).key;
    if(v.state==="running"&&v.attempts>0&&r.ar&&r.kind!=="running"&&!(r.kind==="google_busy"&&v.repeat&&v.repeat.count>=2)&&(!cur||cur===v.stage))c.append(el("div","hint","The previous attempt stopped because: "+r.ar.split(/[:.]/)[0]));
    const rp=v.repeat;
    if(rp&&rp.count>=2&&rp.count<(d.repeat_threshold||5))c.append(el("div","note warn","⚠ same fault: "+rp.ar+" repeated "+rp.count+" times in a row. Each attempt uses one request of today’s quota."));
    const idleRun=v.state==="waiting"&&h.last_run_seconds>600&&!(d.quota&&d.quota.blocked_until);
    if(h.last_run_seconds!=null&&!idleRun&&!v.waiting_for_model){const lv=el("div","sub","last run, ");tick1(lv,h.last_run_seconds,"age ");lv.append(document.createTextNode(" ("+(h.last_run_ar||"")+")"));c.append(lv)}
    if(v.state!=="running"&&retryLate)c.append(el("div","note warn","⚠ The retry task is stopped, so the next attempt will not happen until it runs again."));
    if(idleRun)c.append(el("div","hint","No new run for "+dur(h.last_run_seconds)+". If the computer was asleep this is normal; retries resume when it wakes."));
    if(r.raw){
      const dt=document.createElement("details");dt.className="more";dt.open=OPEN_RAW.has(v.video_id);
      dt.addEventListener("toggle",()=>{if(dt.open)OPEN_RAW.add(v.video_id);else OPEN_RAW.delete(v.video_id)});
      dt.append(el("summary",null,"Technical details (for reference)"),el("div","raw",r.raw));c.append(dt)
    }
    box.append(c)
  });
  if(!vids.length){
    const c=el("div","card");c.append(el("div","title","No video in the pipeline right now"));
    c.append(flow({state:"idle",steps:STEPS_AR.map(s=>({key:s[0],ar:s[1],state:"todo"}))}));
    c.append(el("div","sub","These are the stages every video goes through. They are grey because no video is running."));box.append(c)
  }
  const q=d.quota,qb=$("quota");qb.replaceChildren();qb.className="card";
  if(q){
    const keys=q.keys||[],open=keys.filter(k=>!k.full),shut=keys.filter(k=>k.full);
    const name=k=>String(k.label||"").split(" (")[0];
    const budget=keys[0]?keys[0].budget:0,total=keys.length*budget;
    const left=open.reduce((a,k)=>a+Math.max(0,k.budget-k.used),0);
    const none=!open.length||!!q.blocked_until,low=!none&&open.length<=2;
    const hold=shut.map(k=>k.flagged_until).filter(Boolean).sort()[0];
    if(none)qb.className="card allshut";
    const head=el("div","qhead");
    head.append(el("div","qbig"+(none||low?" w":""),String(left)),el("div",null,"of "+total+" requests left · "+open.length+" of "+keys.length+" keys available"));
    head.title="The daily limit per key ("+budget+") comes from the system settings, not from Google. A key Google blocks is marked stopped even under the limit.";
    qb.append(head);
    const grid=el("div","keys");grid.style.gridTemplateColumns="repeat("+Math.max(1,keys.length)+",minmax(0,1fr))";
    keys.forEach((k,i)=>{
      const col=el("div"),cell=el("div","cell"),fill=document.createElement("b");
      fill.style.height=(k.full?100:Math.min(100,100*k.used/(k.budget||1)))+"%";cell.append(fill);
      cell.title=Object.keys(k.models||{}).map(m=>m+": "+k.models[m]+" / "+k.budget).join(" · ")+(k.flagged_until?" · blocked by Google until "+clock(k.flagged_until):"");
      col.append(cell,el("div","klb",k.full?"off":String(i+1)));grid.append(col)
    });
    const total_bar=el("div","trk"),ti=document.createElement("i");ti.style.width=Math.max(0,Math.min(100,100*left/(total||1)))+"%";total_bar.append(ti);qb.append(total_bar);
    const kd=fold("keys",el("span",null,"Key details"),none||low||shut.length>0);qb.append(kd);
    kd.append(grid);
    kd.append(el("div","hint","The filled part of each square = used share of that key’s daily limit; an empty square = no requests used. A full square labelled “off” = the key is stopped."));
    if(none)qb.append(el("div","note warn","⚠ all keys are stopped"+(q.blocked_until?" until "+clock(q.blocked_until):(hold?" until "+clock(hold):""))+". Any new video waits for the reset."));
    else{
      if(low)qb.append(el("div","note warn","⚠ only "+(open.length===1?"one key":open.length+" keys")+" left"));
      if(shut.length)qb.append(el("div","sub","stopped"+(hold?" until "+clock(hold):"")+": "+shut.map(name).join(", ")))
    }
    if((q.models||[]).length>1)kd.append(el("div","hint","Quota is counted per model on each key ("+q.models.join(", ")+")"));
    qb.append(el("div","sub",q.shared?"estimated from the logs of both projects":"estimated from this project's log"));
    if(q.partial)qb.append(el("div","note warn","⚠ The other project's log cannot be read: the used count shown is short"));
    qb.append(el("div","sub","quota resets in "+dur(q.reset_in_seconds)+" · at "+(q.reset_at?hm(new Date(q.reset_at).getTime()):hm(Date.now()+q.reset_in_seconds*1000))))
  }else qb.append(el("div","sub","unavailable"));
  const rc=$("recent");rc.replaceChildren();
  const rec=d.recent||[];
  if(!rec.length)rc.append(el("div","sub","No finished videos yet."));
  const primary=((q&&q.models)||[])[0];
  const recentItem=x=>{
    const zero=x.ok&&!x.cards,bad=!x.ok;
    const item=el("div","item");
    item.append(el("div","it",x.title||""));
    item.append(el("div","sub",(bad?"⚠ failed":(zero?"⚠ zero cards":x.cards+" cards"))+" · "+clock(x.at)+(x.model&&x.model!==primary?" · "+x.model:"")));
    (x.warnings_info||[]).forEach(w=>{
      item.append(el("div","hint "+(w.level==="handled"?"handled":"attention"),(w.level==="handled"?"↻ handled automatically: ":"⚠ ")+w.ar));
      if(w.show_raw&&w.raw)item.append(el("div","raw",w.raw))
    });
    return item
  };
  rec.forEach(x=>rc.append(recentItem(x)));
  const TASK_ST={ok:"running well",running:"running now",stale:"overdue",never:"no run recorded yet"};
  const tb=$("tasks");tb.replaceChildren();
  if(!tasks.length)tb.append(el("div","sub","No background tasks recorded."));
  const grid2=el("div");
  tasks.forEach(t=>{
    const w=t.state==="stale",g=w?"⚠":(t.state==="never"?"⏳":"✓");
    const txt=t.state==="never"?"not recorded yet · first record within about "+dur(t.period_seconds):(TASK_ST[t.state]||t.state)+" · last run "+ago(t.age_seconds)+(t.period_seconds?" · every "+dur(t.period_seconds):"");
    const row=el("div","trow");row.append(el("div","tdot"+(w?" w":""),g),el("div",w?"tsum w":null,t.ar),el("div","sub",txt));grid2.append(row)
  });
  const badTasks=tasks.filter(t=>t.state==="stale"||t.state==="never").length;
  if(tasks.length){
    const sm=el("div","tsum"+(badTasks?" w":""));
    sm.append(el("span","tdot"+(badTasks?" w":""),badTasks?"⚠":"✓"),el("span",null,badTasks?badTasks+" of "+tasks.length+" tasks need a look":"all background tasks are running ("+tasks.length+" of "+tasks.length+")"));
    if(badTasks)tb.append(sm,grid2);
    else{const td=fold("tasks",sm);td.append(grid2);tb.append(td)}
  }
  const lostList=d.abandoned||[],AB={video:"video dropped for good",supplementary:"extra steps not completed",deliver:"Telegram delivery stopped"};
  const ab=$("abandoned");ab.replaceChildren();
  if(!lostList.length)ab.append(el("div","line1","✓ Dropped or incomplete (the system gave up): nothing."));
  else ab.append(el("div","sub","Dropped or incomplete (the system gave up)"));
  lostList.forEach(x=>{
    const c=el("div","note bad");
    c.append(el("div","title","✕ "+(x.title||x.video_id||"")));
    c.append(el("div",null,(AB[x.kind]||x.kind)+(x.note&&x.kind!=="video"?": "+x.note:"")+" · after "+x.attempts+" attempts · "+ago(x.age_seconds)));
    if(x.reason&&x.reason.ar)c.append(el("div","sub","last reason: "+x.reason.ar));
    if(x.kind==="video")c.append(el("div","hint","If you still want it, send it again from the bookmarklet."));
    ab.append(c)
  });
  const er=$("errors");er.replaceChildren();
  (d.errors||[]).forEach(e=>er.append(el("div","note warn","⚠ part of the page could not be read: "+e)));
  LAST_D=d;LAST_OK=Date.now();foot();connUpdate();
}
async function tick(){
  if(INFLIGHT)return;
  INFLIGHT=true;
  const ctl=new AbortController(),to=setTimeout(()=>ctl.abort(),8000);
  try{const r=await fetch("/status/data"+location.search,{cache:"no-store",signal:ctl.signal});if(!r.ok)throw new Error(r.status);render(await r.json())}
  catch(e){heroBox("attention","The listener is not responding. Run start_listener_silent.vbs or wait for the listener guard (every 5 minutes).")}
  finally{clearTimeout(to);INFLIGHT=false}
}
document.addEventListener("visibilitychange",()=>{if(!document.hidden)tick()});
window.addEventListener("focus",tick);
tick();
function live(){
  if(!window.EventSource)return;
  const es=new EventSource("/status/stream"+location.search);
  es.onopen=()=>{ES_STATE="open"};
  es.onmessage=e=>{ES_STATE="open";try{render(JSON.parse(e.data))}catch(err){}};
  es.onerror=()=>{ES_STATE="retry";if(es.readyState===2)setTimeout(live,5000)};
}
live();
setInterval(()=>{if(Date.now()-LAST_OK>7000)tick()},3000);
</script>
</body></html>
"""


def _adapt(page: str) -> str:
    """Life Compass's page with this project's stage names and wording. Raises ValueError when an expected piece is gone."""
    from .monitor import STEPS    # the page matches circles to v.steps by key, so it takes the keys the data uses

    pairs = [list(p) for p in STEPS]
    start, end = page.index("const FLOW="), page.index("const AT_GLYPH=")
    flow = json.dumps([[k] for k, _ in pairs])
    steps = json.dumps(pairs, ensure_ascii=False)
    page = f"{page[:start]}const FLOW={flow};\nconst STEPS_AR={steps};\n{page[end:]}"
    for old, new in (('"/status.json"', '"/status/data"+location.search'),
                     ('new EventSource("/status/stream")', 'new EventSource("/status/stream"+location.search)'),
                     ("start_listener.bat or wait for the watchdog", "start_listener_silent.vbs or wait for the listener guard"),
                     ("Periodic check (hourly)", "Periodic check"),
                     ('" · every "+dur(t.period_seconds)', '(t.period_seconds?" · every "+dur(t.period_seconds):"")'),
                     ("x.ok&&!x.principles", "x.ok&&!x.cards"),
                     ('"⚠ zero principles":x.principles+" principles"', '"⚠ zero cards":x.cards+" cards"')):
        if old not in page:
            raise ValueError(old)
        page = page.replace(old, new)
    return page


def render() -> str:
    """The page as Life Compass has it right now (read on each request, so its changes show here too); the copy above when
    that project is not there or its page no longer has the expected pieces."""
    source = os.environ.get("GEMINI_KEYS_FILE", "").strip()
    if not source:
        return PAGE
    try:
        code = ((PROJECT_ROOT / source).parent / "src" / "lifecompass" / "status.py").read_text(encoding="utf-8")
        page = next(ast.literal_eval(n.value) for n in ast.parse(code).body
                    if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "PAGE_HTML")
        return _adapt(page)
    except (OSError, SyntaxError, ValueError, StopIteration):
        return PAGE
