# ============================================================
# IR Explorer — 已有 IR 文件的可视化浏览器
# ============================================================
"""
加载已生成的 IR JSON 文件，提供交互式可视化浏览。

用法:
  code-analysis explore --ir ir_output/project.ir.json
  code-analysis explore --ir ir_output/project.ir.json --local ir_output/project.ir.local.json

然后浏览器打开 http://127.0.0.1:9696
"""

from __future__ import annotations

import json
from pathlib import Path

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route


# ============================================================
# HTML (single-page app)
# ============================================================

EXPLORER_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1.0">
<title>IR Explorer</title>
<script src="https://cdn.jsdelivr.net/npm/mermaid@11/dist/mermaid.min.js"></script>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4"></script>
<style>
:root{--bg:#0d1117;--card:#161b22;--border:#30363d;--text:#c9d1d9;--muted:#8b949e;--accent:#58a6ff;--green:#3fb950;--orange:#d29922;--red:#ff7b72}
*{margin:0;padding:0;box-sizing:border-box}
body{font-family:Segoe UI,system-ui,sans-serif;background:var(--bg);color:var(--text);display:flex;height:100vh}
nav{width:240px;background:var(--card);border-right:1px solid var(--border);padding:16px 0;display:flex;flex-direction:column;flex-shrink:0}
nav a{color:var(--muted);text-decoration:none;padding:8px 20px;font-size:14px;display:flex;align-items:center;gap:8px;transition:.15s}
nav a:hover,nav a.active{color:var(--text);background:rgba(88,166,255,.08);border-left:2px solid var(--accent)}
main{flex:1;overflow-y:auto;padding:24px 32px}
h2{font-size:20px;margin-bottom:16px;color:var(--accent)}
h3{font-size:15px;margin:20px 0 8px}
.card{background:var(--card);border:1px solid var(--border);border-radius:8px;padding:16px;margin-bottom:16px}
.row{display:flex;gap:12px;flex-wrap:wrap}
.kpi{flex:1;min-width:100px;text-align:center;padding:14px 8px;border-radius:8px;background:var(--bg);border:1px solid var(--border)}
.kpi .v{font-size:28px;font-weight:700;color:var(--accent)}
.kpi .l{font-size:11px;color:var(--muted);margin-top:4px}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{text-align:left;padding:6px 10px;border-bottom:1px solid var(--border)}
th{color:var(--muted);font-weight:600;position:sticky;top:0;background:var(--card)}
tr:hover{background:rgba(88,166,255,.04)}
.bar{display:inline-block;height:14px;border-radius:2px;background:var(--accent);min-width:1px;vertical-align:middle}
.bar.hot{background:var(--red)}.bar.warm{background:var(--orange)}.bar.cool{background:var(--green)}
input[type=text],input[type=number]{background:var(--bg);color:var(--text);border:1px solid var(--border);border-radius:4px;padding:4px 8px;font-size:13px;width:100%}
.tag{display:inline-block;padding:1px 6px;border-radius:3px;font-size:11px;margin:1px}
.tag.signal{background:#da3633;color:#fff}.tag.slot{background:#1f6feb;color:#fff}.tag.virtual{background:#8957e5;color:#fff}.tag.qt{background:#d29922;color:#000}
.panel{display:none}.panel.active{display:block}
#mermaid{overflow-x:auto}
</style>
</head>
<body>

<nav>
  <div style="padding:8px 20px 20px;font-size:16px;font-weight:700">IR Explorer</div>
  <a href="#" class="active" data-panel="dashboard" onclick="showPanel('dashboard',this)">Overview</a>
  <a href="#" data-panel="symbols" onclick="showPanel('symbols',this)">Symbols</a>
  <a href="#" data-panel="calls" onclick="showPanel('calls',this)">Call Graph</a>
  <a href="#" data-panel="modules" onclick="showPanel('modules',this)">Modules</a>
  <a href="#" data-panel="complexity" onclick="showPanel('complexity',this)">Complexity</a>
  <a href="#" data-panel="privacy" onclick="showPanel('privacy',this)">Privacy</a>
</nav>

<main>
<div id="loading" style="display:flex;align-items:center;justify-content:center;height:80vh;color:var(--muted)">Loading IR data...</div>

<div id="dashboard" class="panel">
  <h2>Project Overview</h2>
  <div class="row" id="kpis"></div>
  <div class="row" style="margin-top:16px">
    <div class="card" style="flex:1"><h3>Complexity Distribution</h3><canvas id="ccChart" height="200"></canvas></div>
    <div class="card" style="flex:1"><h3>Symbols by Kind</h3><canvas id="kindChart" height="200"></canvas></div>
  </div>
</div>

<div id="symbols" class="panel">
  <h2>Symbol Table</h2>
  <div class="row" style="margin-bottom:12px;gap:8px">
    <input type="text" id="symSearch" placeholder="Filter..." oninput="renderSymbols()" style="flex:2">
    <select id="symKind" onchange="renderSymbols()" style="flex:1;background:var(--bg);color:var(--text);border:1px solid var(--border);border-radius:4px;padding:4px 8px">
      <option value="">All</option>
    </select>
    <select id="symSort" onchange="renderSymbols()" style="flex:1;background:var(--bg);color:var(--text);border:1px solid var(--border);border-radius:4px;padding:4px 8px">
      <option value="cc">By Complexity</option><option value="name">By Name</option><option value="kind">By Kind</option>
    </select>
  </div>
  <div class="card" style="max-height:500px;overflow-y:auto"><table><thead><tr><th>#</th><th>Kind</th><th>Name</th><th>CC</th><th>LOC</th><th>Params</th><th>Tags</th></tr></thead><tbody id="symBody"></tbody></table></div>
</div>

<div id="calls" class="panel">
  <h2>Call Graph</h2>
  <div class="row" style="margin-bottom:8px">
    <input type="text" id="callFilter" placeholder="Filter by function name..." oninput="renderCallMermaid()" style="flex:2">
    <span style="font-size:12px;color:var(--muted);align-self:center">Showing top 50 edges</span>
  </div>
  <div class="card" id="mermaid"></div>
  <div class="card" style="max-height:300px;overflow-y:auto"><table><thead><tr><th>#</th><th>Caller</th><th>Callee</th><th>Type</th><th>Line</th></tr></thead><tbody id="callBody"></tbody></table></div>
</div>

<div id="modules" class="panel">
  <h2>Module Dependencies</h2>
  <div class="card" id="moduleMermaid"></div>
  <div class="card" style="max-height:300px;overflow-y:auto"><table><thead><tr><th>Source</th><th>Target</th><th>Type</th><th>Qt</th></tr></thead><tbody id="modBody"></tbody></table></div>
</div>

<div id="complexity" class="panel">
  <h2>Complexity Hotspots</h2>
  <div class="card" style="max-height:500px;overflow-y:auto"><table><thead><tr><th>#</th><th>Function</th><th>CC</th><th>LOC</th><th>Nesting</th><th>Risk</th></tr></thead><tbody id="hotBody"></tbody></table></div>
</div>

<div id="privacy" class="panel">
  <h2>Privacy Audit</h2>
  <div class="card"><table><thead><tr><th>Check</th><th>Result</th></tr></thead><tbody id="privBody"></tbody></table></div>
</div>
</main>

<script>
let DATA = null;
let HM = {};

async function init(){
  try{const r=await fetch('/api/ir');DATA=await r.json();HM=DATA._hashmap||{}}
  catch(e){document.getElementById('loading').textContent='Failed to load IR: '+e.message;return}
  document.getElementById('loading').style.display='none';
  showPanel('dashboard',document.querySelector('nav a[data-panel="dashboard"]'));
}

function showPanel(name,el){
  document.querySelectorAll('.panel').forEach(p=>p.classList.remove('active'));
  document.querySelectorAll('nav a').forEach(a=>a.classList.remove('active'));
  document.getElementById(name).classList.add('active');
  el.classList.add('active');
  if(name==='dashboard') renderDashboard();
  if(name==='symbols') renderSymbols();
  if(name==='calls'){renderCallMermaid();renderCallTable()}
  if(name==='modules'){renderModuleMermaid();renderModuleTable()}
  if(name==='complexity') renderHotspots();
  if(name==='privacy') renderPrivacy();
}

function renderDashboard(){
  const d=DATA,ov=d.overview||{},qt=d.qt_summary||{};
  const kpis=[
    {v:ov.symbol_count||d.symbols?.length||0,l:'Symbols'},
    {v:ov.function_count||0,l:'Functions'},
    {v:ov.class_count||0,l:'Classes'},
    {v:d.call_graph?.length||0,l:'Call Edges'},
    {v:d.module_graph?.length||0,l:'Module Deps'},
    {v:ov.total_loc||0,l:'Lines of Code'},
    {v:qt.total_connections||0,l:'Qt Signals/Slots'},
    {v:ov.file_count||0,l:'Files'},
  ];
  document.getElementById('kpis').innerHTML=kpis.map(k=>`<div class="kpi"><div class="v">${k.v}</div><div class="l">${k.l}</div></div>`).join('');

  // Complexity chart
  const dist=ov.complexity_distribution||{};
  new Chart(document.getElementById('ccChart'),{type:'bar',data:{labels:Object.keys(dist),datasets:[{data:Object.values(dist),backgroundColor:'#58a6ff',borderRadius:2}]},options:{responsive:true,plugins:{legend:{display:false}},scales:{y:{grid:{color:'#21262d'},ticks:{color:'#8b949e'}},x:{ticks:{color:'#8b949e'}}}}});

  // Kind chart
  const kinds={};
  (d.symbols||[]).forEach(s=>{const k=s.kind;kinds[k]=(kinds[k]||0)+1});
  const colors={'function':'#58a6ff','method':'#3fb950','class':'#d29922','struct':'#d29922','signal':'#ff7b72','slot':'#8957e5','constructor':'#3fb950','destructor':'#ff7b72','variable':'#8b949e'};
  new Chart(document.getElementById('kindChart'),{type:'doughnut',data:{labels:Object.keys(kinds),datasets:[{data:Object.values(kinds),backgroundColor:Object.keys(kinds).map(k=>colors[k]||'#484f58')}]},options:{plugins:{legend:{labels:{color:'#c9d1d9',font:{size:11}}}}}});
}

function renderSymbols(){
  const q=document.getElementById('symSearch').value.toLowerCase();
  const kind=document.getElementById('symKind').value;
  const sort=document.getElementById('symSort').value;
  let syms=(DATA.symbols||[]).filter(s=>{
    if(kind&&s.kind!==kind)return false;
    if(q){
      const n=(HM[s.name_hash]||s.name_hash||'').toLowerCase();
      if(!n.includes(q))return false;
    }
    return true;
  });
  if(sort==='cc')syms.sort((a,b)=>(b.complexity?.cyclomatic||0)-(a.complexity?.cyclomatic||0));
  else if(sort==='name')syms.sort((a,b)=>(HM[a.name_hash]||'').localeCompare(HM[b.name_hash]||''));
  else syms.sort((a,b)=>a.kind.localeCompare(b.kind));

  // Populate kind filter
  const kinds=[...new Set((DATA.symbols||[]).map(s=>s.kind))];
  document.getElementById('symKind').innerHTML='<option value="">All</option>'+kinds.map(k=>`<option>${k}</option>`).join('');

  document.getElementById('symBody').innerHTML=syms.slice(0,200).map((s,i)=>{
    const cc=s.complexity?.cyclomatic||0;
    const loc=s.complexity?.loc||0;
    const n=HM[s.name_hash]||s.name_hash?.substring(0,14)+'...'||'???';
    const params=(s.signature?.params||[]).map(p=>HM[p.type?.name_hash]||p.type?.base_type||'?').join(',');
    let tags=[];
    if(s.signature?.is_signal)tags.push('<span class="tag signal">signal</span>');
    if(s.signature?.is_slot)tags.push('<span class="tag slot">slot</span>');
    if(s.signature?.is_virtual)tags.push('<span class="tag virtual">virtual</span>');
    if(s.qt_meta?.has_qobject_macro)tags.push('<span class="tag qt">Q_OBJECT</span>');
    const cls=cc>20?'hot':cc>10?'warm':'cool';
    return `<tr><td>${i+1}</td><td>${s.kind}</td><td>${n}</td><td><span class="bar ${cls}" style="width:${Math.min(cc*3,150)}px"></span>${cc}</td><td>${loc}</td><td style="font-size:11px;color:var(--muted);max-width:200px;overflow:hidden">${params.substring(0,60)}</td><td>${tags.join('')}</td></tr>`;
  }).join('');
}

function renderCallTable(){
  const q=document.getElementById('callFilter')?.value?.toLowerCase()||'';
  const edges=(DATA.call_graph||[]).filter(e=>{
    if(!q)return true;
    const c1=HM[e.caller]||'';const c2=HM[e.callee]||'';
    return c1.toLowerCase().includes(q)||c2.toLowerCase().includes(q);
  });
  document.getElementById('callBody').innerHTML=edges.slice(0,200).map((e,i)=>{
    const c1=HM[e.caller]||e.caller?.substring(0,14)+'...';
    const c2=HM[e.callee]||e.callee?.substring(0,14)+'...';
    return `<tr><td>${i+1}</td><td>${c1}</td><td>${c2}</td><td>${e.call_type}</td><td>L${e.location?.line_start||'?'}</td></tr>`;
  }).join('');
}

function renderCallMermaid(){
  const q=document.getElementById('callFilter')?.value?.toLowerCase()||'';
  const edges=(DATA.call_graph||[]).filter(e=>{
    if(!q)return true;
    const c1=HM[e.caller]||'';const c2=HM[e.callee]||'';
    return c1.toLowerCase().includes(q)||c2.toLowerCase().includes(q);
  }).slice(0,50);
  let mm='graph LR\n';
  const ids=new Set();
  for(const e of edges){
    const a=e.caller.replace(/[^a-zA-Z0-9]/g,'_');
    const b=e.callee.replace(/[^a-zA-Z0-9]/g,'_');
    const arrow=e.call_type==='signal_slot'?'==>':'-->';
    mm+=`  ${a}["${(HM[e.caller]||a).substring(0,20)}"] ${arrow} ${b}["${(HM[e.callee]||b).substring(0,20)}"]\n`;
    ids.add(a);ids.add(b);
  }
  document.getElementById('mermaid').innerHTML=`<div class="mermaid">${mm}</div>`;
  mermaid.run();
}

function renderModuleTable(){
  const deps=DATA.module_graph||[];
  document.getElementById('modBody').innerHTML=deps.slice(0,200).map(d=>{
    const s=HM[d.source_file_hash]||d.source_file_hash?.substring(0,16)+'...';
    const t=HM[d.target_file_hash]||d.target_file_hash?.substring(0,16)+'...';
    return `<tr><td>${s}</td><td>${t}</td><td>${d.dep_type}</td><td>${d.is_qt?'Yes':''}</td></tr>`;
  }).join('');
}

function renderModuleMermaid(){
  const deps=(DATA.module_graph||[]).slice(0,30);
  let mm='graph LR\n';
  for(const d of deps){
    const s=d.source_file_hash?.substring(0,10)||'?';
    const t=d.target_file_hash?.substring(0,10)||'?';
    mm+=`  ${s}["${s}"] --> ${t}["${t}"]\n`;
  }
  document.getElementById('moduleMermaid').innerHTML=`<div class="mermaid">${mm}</div>`;
  mermaid.run();
}

function renderHotspots(){
  const funcs=(DATA.symbols||[]).filter(s=>s.kind==='function'||s.kind==='method'||s.kind==='signal'||s.kind==='slot');
  funcs.sort((a,b)=>(b.complexity?.cyclomatic||0)-(a.complexity?.cyclomatic||0));
  document.getElementById('hotBody').innerHTML=funcs.slice(0,100).map((f,i)=>{
    const cc=f.complexity?.cyclomatic||0;
    const loc=f.complexity?.loc||0;
    const nesting=f.complexity?.nesting_depth||0;
    const n=HM[f.name_hash]||f.name_hash?.substring(0,16)+'...'||'???';
    const risk=cc>50?'CRITICAL':cc>20?'HIGH':cc>10?'MEDIUM':'LOW';
    const color={'CRITICAL':'#ff7b72','HIGH':'#d29922','MEDIUM':'#58a6ff','LOW':'#3fb950'}[risk];
    return `<tr><td>${i+1}</td><td>${n}</td><td><b style="color:${color}">${cc}</b></td><td>${loc}</td><td>${nesting}</td><td style="color:${color};font-weight:600">${risk}</td></tr>`;
  }).join('');
}

function renderPrivacy(){
  const raw=JSON.stringify(DATA);
  const checks=[
    ['Raw C++ code (#include)','#include'],
    ['Raw class names','class '],
    ['String literals (code data)','"'],
    ['hash_map leak','_hashmap'],
    ['All names are SHA256',''],
  ];
  document.getElementById('privBody').innerHTML=checks.map(c=>{
    if(c[0]==='All names are SHA256'){
      const syms=DATA.symbols||[];
      const allHashed=syms.every(s=>s.name_hash?.length===64);
      return `<tr><td>${c[0]}</td><td style="color:${allHashed?'var(--green)':'var(--red)'}">${allHashed?'PASS: all '+syms.length+' names are SHA256':'FAIL'}</td></tr>`;
    }
    const found=raw.includes(c[1]);
    return `<tr><td>${c[0]}</td><td style="color:${found?'var(--red)':'var(--green)'}">${found?'FAIL: found in IR':'PASS: absent'}</td></tr>`;
  }).join('');
}

mermaid.initialize({startOnLoad:false,theme:'dark',securityLevel:'loose'});
init();
</script>
</body>
</html>"""


# ============================================================
# Server
# ============================================================

_IR_DATA: dict = {}
_HASHMAP: dict = {}


async def api_ir(request: Request) -> JSONResponse:
    """返回已加载的 IR 数据（含 hashmap 用于显示原名）"""
    return JSONResponse(_IR_DATA)


def load_ir(public_path: Path, local_path: Path | None = None):
    """加载 IR 文件到内存"""
    global _IR_DATA, _HASHMAP

    with open(public_path, "r", encoding="utf-8") as f:
        _IR_DATA = json.load(f)

    # 尝试加载本地 IR 获取 hashmap
    _HASHMAP = {}
    if local_path and local_path.exists():
        with open(local_path, "r", encoding="utf-8") as f:
            local = json.load(f)
            _HASHMAP = local.get("_hash_map", {})

    # 将 hashmap 注入到返回数据中（仅用于前端显示,不会写入文件）
    _IR_DATA["_hashmap"] = _HASHMAP

    sym_count = len(_IR_DATA.get("symbols", []))
    edge_count = len(_IR_DATA.get("call_graph", []))
    print(f"  Loaded: {sym_count} symbols, {edge_count} call edges, "
          f"{len(_HASHMAP)} hash mappings")


def create_app() -> Starlette:
    return Starlette(routes=[
        Route("/", lambda _: HTMLResponse(EXPLORER_HTML), methods=["GET"]),
        Route("/api/ir", api_ir, methods=["GET"]),
    ])


def start_explorer(ir_path: str, local_path: str | None = None,
                   host: str = "127.0.0.1", port: int = 9696):
    """启动 IR Explorer 服务器"""
    import uvicorn
    import webbrowser
    import threading

    load_ir(Path(ir_path), Path(local_path) if local_path else None)

    url = f"http://{host}:{port}"
    print(f"\n  IR Explorer: {url}")
    print(f"  Press Ctrl+C to stop\n")

    def _open():
        import time; time.sleep(1)
        webbrowser.open(url)
    threading.Thread(target=_open, daemon=True).start()

    app = create_app()
    uvicorn.run(app, host=host, port=port, log_level="warning")


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 2:
        print("Usage: python ir_explorer.py <ir.json> [local_ir.json]")
        sys.exit(1)
    ir = sys.argv[1]
    local = sys.argv[2] if len(sys.argv) > 2 else None
    start_explorer(ir, local)
