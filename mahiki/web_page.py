"""The one page the local UI serves. Self-contained: no external files, no CDN, no framework.

All text from the model or memory is written with textContent, never as HTML.
"""

PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="dark">
<title>Mahiki</title>
<style>
:root{--bg:#0d1117;--card:#161b22;--line:#30363d;--tx:#e6edf3;--mute:#8b949e;--blue:#79c0ff;--green:#56d364;--orange:#ffa657;--red:#ff7b72;--purple:#d2a8ff}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--tx);font:16px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
header{padding:14px 16px;border-bottom:1px solid var(--line)}
h1{margin:0;font-size:20px;color:var(--blue)}
main{display:grid;gap:14px;padding:14px;max-width:1100px;margin:0 auto;grid-template-columns:1fr}
@media (min-width:820px){main{grid-template-columns:1.6fr 1fr}}
section{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px;min-width:0}
h2{font-size:15px;margin:0 0 10px;color:var(--purple)}
.log{max-height:52vh;min-height:160px;overflow:auto;display:flex;flex-direction:column;gap:8px;margin-bottom:10px}
.msg{padding:10px 12px;border-radius:10px;white-space:pre-wrap;word-break:break-word}
.you{background:#1f2937;align-self:flex-end;max-width:90%}
.mahiki{background:#102a1b;border:1px solid #1f4d33;max-width:95%}
.meta{font-size:13px;color:var(--mute);margin-top:4px}
form{display:flex;gap:8px}
textarea{flex:1;min-height:48px;background:#0d1117;color:var(--tx);border:1px solid var(--line);border-radius:10px;padding:10px;font:inherit;resize:vertical}
button{min-height:44px;min-width:44px;padding:0 14px;border-radius:10px;border:1px solid var(--line);background:#21262d;color:var(--tx);font:600 15px system-ui;cursor:pointer}
button.primary{background:var(--blue);color:#06131f;border-color:var(--blue)}
button.danger{color:var(--red)}
button.ok{color:var(--green)}
ol.plan,ul.list{list-style:none;padding:0;margin:0}
ol.plan li,ul.list li{padding:8px 0;border-bottom:1px solid var(--line);display:flex;justify-content:space-between;gap:10px;align-items:center}
ol.plan li:last-child,ul.list li:last-child{border-bottom:0}
.tag{font-size:12px;font-weight:700;padding:2px 8px;border-radius:999px;border:1px solid var(--line);color:var(--mute);white-space:nowrap}
.tag.done{color:var(--green);border-color:#1f4d33}.tag.failed{color:var(--red);border-color:#6a2a30}.tag.running{color:var(--orange);border-color:#5a4118}
.action{font:13px ui-monospace,Menlo,Consolas,monospace;background:#0d1117;border:1px solid var(--line);border-radius:8px;padding:8px;white-space:pre-wrap;word-break:break-all;margin:6px 0;color:var(--orange)}
.warn{color:var(--orange);font-size:14px}
.empty{color:var(--mute);font-size:14px}
.row{display:flex;gap:8px;flex-wrap:wrap}
@media (prefers-reduced-motion:reduce){*{transition:none!important;animation:none!important}}
</style>
</head>
<body>
<header><h1>Mahiki</h1></header>
<main>
  <section aria-labelledby="chat-h">
    <h2 id="chat-h">Chat</h2>
    <div class="log" id="log" aria-live="polite"><div class="empty" id="empty">Say something. Start with "remember ..." to save a fact.</div></div>
    <form id="chat">
      <textarea id="msg" rows="2" placeholder="Message Mahiki" aria-label="Message"></textarea>
      <button class="primary" type="submit">Send</button>
    </form>
  </section>

  <div style="display:grid;gap:14px;min-width:0">
    <section aria-labelledby="plan-h">
      <h2 id="plan-h">Plan</h2>
      <ol class="plan" id="plan"><li class="empty">No task yet.</li></ol>
    </section>

    <section aria-labelledby="appr-h">
      <h2 id="appr-h">Approvals (tier 3)</h2>
      <div id="approvals"><div class="empty">Nothing waiting.</div></div>
    </section>

    <section aria-labelledby="mem-h">
      <h2 id="mem-h">Memory</h2>
      <ul class="list" id="memory"><li class="empty">Loading...</li></ul>
    </section>
  </div>
</main>
<script>
(function(){
  var H = {"Content-Type":"application/json","X-Requested-With":"mahiki"};
  function el(tag, cls, text){ var n=document.createElement(tag); if(cls) n.className=cls; if(text!==undefined) n.textContent=text; return n; }
  function api(path, body){
    var opts = body===undefined ? {headers:{"X-Requested-With":"mahiki"}} : {method:"POST", headers:H, body:JSON.stringify(body)};
    return fetch(path, opts).then(function(r){ return r.json().then(function(j){ return {ok:r.ok, data:j}; }); });
  }
  function addMsg(who, text, meta){
    var empty=document.getElementById("empty"); if(empty) empty.remove();
    var log=document.getElementById("log");
    var m=el("div","msg "+(who==="you"?"you":"mahiki"), text);
    log.appendChild(m);
    if(meta) m.appendChild(el("div","meta", meta));
    log.scrollTop=log.scrollHeight;
  }
  function renderPlan(steps){
    var ol=document.getElementById("plan"); ol.textContent="";
    if(!steps||!steps.length){ ol.appendChild(el("li","empty","No task yet.")); return; }
    steps.forEach(function(s){
      var li=el("li"); li.appendChild(el("span","",s.title)); li.appendChild(el("span","tag "+s.state,s.state)); ol.appendChild(li);
    });
  }
  function loadMemory(){
    api("/api/memory").then(function(r){
      var ul=document.getElementById("memory"); ul.textContent="";
      if(!r.data.facts.length){ ul.appendChild(el("li","empty","No saved facts. Try: remember my exam is on March 3")); return; }
      r.data.facts.forEach(function(f){
        var li=el("li"); var t=el("span","",f.text+"  (#"+f.id+", "+f.source+")"); li.appendChild(t);
        var b=el("button","danger","Forget"); b.setAttribute("aria-label","Forget fact "+f.id);
        b.onclick=function(){ api("/api/memory/forget",{id:f.id}).then(loadMemory); };
        li.appendChild(b); ul.appendChild(li);
      });
    });
  }
  function loadApprovals(){
    api("/api/approvals").then(function(r){
      var box=document.getElementById("approvals"); box.textContent="";
      if(!r.data.pending.length){ box.appendChild(el("div","empty","Nothing waiting.")); return; }
      r.data.pending.forEach(function(p){
        var card=el("div"); card.appendChild(el("div","warn","Mahiki wants to run a tier "+p.tier+" action. It is denied until you approve it."));
        card.appendChild(el("div","action", p.action));
        var row=el("div","row");
        var ok=el("button","ok","Approve"); ok.onclick=function(){ api("/api/approvals/"+p.id,{decision:"approve"}).then(loadApprovals); };
        var no=el("button","danger","Deny"); no.onclick=function(){ api("/api/approvals/"+p.id,{decision:"deny"}).then(loadApprovals); };
        row.appendChild(ok); row.appendChild(no); card.appendChild(row); box.appendChild(card);
      });
    });
  }
  document.getElementById("chat").addEventListener("submit", function(e){
    e.preventDefault();
    var box=document.getElementById("msg"); var text=box.value.trim(); if(!text) return;
    box.value=""; addMsg("you", text);
    api("/api/chat", {message:text}).then(function(r){
      var d=r.data;
      addMsg("mahiki", d.text || d.error || "No reply.", d.checks && d.checks.length ? d.checks.join("\\n") : null);
      if(d.plan) renderPlan(d.plan.map(function(line){
        var m=line.match(/^\\[(\\w+)\\] (.*)$/); return m?{state:m[1],title:m[2]}:{state:"",title:line};
      }));
      loadMemory(); loadApprovals();
    });
  });
  document.getElementById("msg").addEventListener("keydown", function(e){
    if(e.key==="Enter" && !e.shiftKey){ e.preventDefault(); document.getElementById("chat").requestSubmit(); }
  });
  loadMemory(); loadApprovals();
})();
</script>
</body>
</html>
"""
