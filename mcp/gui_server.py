# ============================================================
# Web GUI Server — 可视化代码分析界面
# ============================================================
"""
零额外依赖的 Web GUI。
内置在 MCP Server 中，浏览器访问 http://127.0.0.1:9595 即可使用。

功能:
  - 项目目录选择
  - 后端/隐私级别切换
  - 一键分析
  - 符号表 / 调用图 / 复杂度热力图展示
  - 源码版 & 脱敏版架构图 (Mermaid 渲染)
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, FileResponse
from starlette.routing import Route
from starlette.staticfiles import StaticFiles


# ============================================================
# HTML 模板
# ============================================================

INDEX_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Code Analysis System</title>
<script src="https://cdn.jsdelivr.net/npm/mermaid@11/dist/mermaid.min.js"></script>
<style>
*{margin:0;padding:0;box-sizing:border-box}
body{font-family:Segoe UI,system-ui,sans-serif;background:#0d1117;color:#c9d1d9;display:flex;height:100vh}
.sidebar{width:340px;background:#161b22;border-right:1px solid #30363d;padding:20px;display:flex;flex-direction:column;gap:16px;overflow-y:auto}
.main{flex:1;overflow-y:auto;padding:24px}
h1{font-size:20px;color:#58a6ff;margin-bottom:8px}
h2{font-size:16px;color:#f0f6fc;margin:16px 0 8px}
label{font-size:13px;color:#8b949e;margin-bottom:2px}
input,select,button{background:#0d1117;color:#c9d1d9;border:1px solid #30363d;border-radius:6px;padding:8px 12px;font-size:14px;width:100%}
button{background:#238636;border-color:#2ea043;cursor:pointer;font-weight:600}
button:hover{background:#2ea043}
button.secondary{background:#21262d;border-color:#30363d}
.card{background:#161b22;border:1px solid #30363d;border-radius:8px;padding:16px;margin-bottom:16px}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{text-align:left;padding:6px 10px;border-bottom:1px solid #21262d}
th{color:#8b949e;font-weight:600}
.metric{display:inline-flex;align-items:center;gap:6px;background:#0d1117;border:1px solid #30363d;border-radius:6px;padding:8px 12px;margin:4px}
.metric .val{font-size:24px;font-weight:700;color:#58a6ff}
.metric .lbl{font-size:11px;color:#8b949e}
.heat{display:inline-block;width:12px;height:12px;border-radius:2px;margin-right:4px}
.hot{background:#ff7b72}.warm{background:#d29922}.cool{background:#3fb950}
.tabs{display:flex;gap:4px;margin-bottom:16px}
.tab{padding:6px 14px;cursor:pointer;border:1px solid #30363d;border-radius:6px 6px 0 0;background:#21262d;font-size:13px}
.tab.active{background:#0d1117;border-bottom-color:#0d1117;color:#58a6ff}
#status{font-size:12px;color:#8b949e;min-height:20px}
.toast{position:fixed;top:16px;right:16px;padding:12px 20px;border-radius:8px;font-size:14px;z-index:999;animation:slide .3s}
.toast.success{background:#238636;color:#fff}
.toast.error{background:#da3633;color:#fff}
.toast.info{background:#1f6feb;color:#fff}
@keyframes slide{from{transform:translateX(100px);opacity:0}to{transform:translateX(0);opacity:1}}
</style>
</head>
<body>

<div class="sidebar">
  <h1>🔍 Code Analysis</h1>

  <div>
    <label>📁 项目路径</label>
    <input id="projectPath" placeholder="C:\path\to\project" value="">
  </div>

  <div style="display:flex;gap:8px">
    <div style="flex:1">
      <label>分析后端</label>
      <select id="backend">
        <option value="treesitter">Tree-Sitter (快速)</option>
        <option value="compiler">Compiler (精确)</option>
      </select>
    </div>
    <div style="flex:1">
      <label>隐私级别</label>
      <select id="privacy">
        <option value="standard">Standard</option>
        <option value="minimal">Minimal</option>
        <option value="verbose">Verbose</option>
      </select>
    </div>
  </div>

  <div id="compilerOpts" style="display:none">
    <label>📦 Build Directory</label>
    <input id="buildDir" placeholder="build/Release">
  </div>

  <button id="btnAnalyze" onclick="runAnalysis()">▶ 开始分析</button>
  <button class="secondary" onclick="loadDemo()">📋 加载 Demo 项目</button>
  <div id="status"></div>

  <div id="metrics" style="display:none">
    <h2>📊 概览</h2>
    <div id="metricsGrid" style="display:flex;flex-wrap:wrap;gap:6px"></div>
  </div>
</div>

<div class="main" id="main">
  <div style="display:flex;align-items:center;justify-content:center;height:100%;color:#484f58;font-size:16px">
    👈 选择项目路径，点击「开始分析」
  </div>
</div>

<script>
mermaid.initialize({startOnLoad:true,theme:'dark',securityLevel:'loose'});

const SELF = this;
let currentData = null;
let currentLocal = null;
let showHashed = true;

document.getElementById('backend').onchange = function(){
  document.getElementById('compilerOpts').style.display = this.value==='compiler'?'block':'none'
};

async function runAnalysis() {
  const btn = document.getElementById('btnAnalyze');
  const status = document.getElementById('status');
  btn.disabled = true;
  btn.textContent = '...';
  status.textContent = '';

  const t0 = Date.now();
  const timer = setInterval(() => {
    const elapsed = Math.round((Date.now()-t0)/1000);
    btn.textContent = '... ' + elapsed + 's';
  }, 1000);

  const body = JSON.stringify({
    project: document.getElementById('projectPath').value,
    backend: document.getElementById('backend').value,
    privacy: document.getElementById('privacy').value,
    build_dir: document.getElementById('buildDir').value || null,
  });

  // 5 minute timeout for large projects
  const ctrl = new AbortController();
  const timeout = setTimeout(() => ctrl.abort(), 300000);

  try {
    const resp = await fetch('/api/analyze', {
      method:'POST',
      headers:{'Content-Type':'application/json'},
      body,
      signal: ctrl.signal,
    });
    clearTimeout(timeout);
    const data = await resp.json();
    if (data.error) { throw new Error(data.error); }
    currentData = data.public_ir;
    currentLocal = data.local_ir;
    renderResults(data);
    const elapsed = Math.round((Date.now()-t0)/1000);
    toast('analysis complete in ' + elapsed + 's','success');
    if(data.truncated) {
      status.textContent = 'Note: display truncated. Full IR saved to disk.';
    }
  } catch(e) {
    clearTimeout(timeout);
    if(e.name === 'AbortError') {
      toast('analysis timed out (>5min) — project may be too large','error');
    } else if(e.message === 'Failed to fetch') {
      toast('Cannot reach server — try restarting the application','error');
    } else {
      toast(e.message || 'analysis failed','error');
    }
    status.textContent = 'error: ' + (e.message || 'Failed');
  } finally {
    btn.disabled = false;
    btn.textContent = '▶ 开始分析';
  }
}

function loadDemo(){
  document.getElementById('projectPath').value = 'verify_output/src';
  document.getElementById('backend').value = 'treesitter';
}

function renderResults(data){
  const d = data.public_ir || {};
  const overview = d.overview || {};
  const symbols = d.symbols || [];
  const callGraph = d.call_graph || [];

  // Metrics
  document.getElementById('metrics').style.display = 'block';
  document.getElementById('metricsGrid').innerHTML = [
    {v:symbols.length,l:'Symbols'},
    {v:overview.function_count||0,l:'Functions'},
    {v:overview.class_count||0,l:'Classes'},
    {v:callGraph.length,l:'Call Edges'},
    {v:overview.total_loc||0,l:'LOC'},
    {v:(data.local_ir?._hash_map?Object.keys(data.local_ir._hash_map).length:0)||0,l:'Hash Map'},
  ].map(m=>`<div class="metric"><span class="val">${m.v}</span><span class="lbl">${m.lbl}</span></div>`).join('');

  // Tabs
  let html = '<div class="tabs">';
  html += '<span class="tab active" onclick="switchTab(\'symbols\')">符号表</span>';
  html += '<span class="tab" onclick="switchTab(\'calls\')">调用关系</span>';
  html += '<span class="tab" onclick="switchTab(\'arch\')">架构图</span>';
  html += '<span class="tab" onclick="switchTab(\'privacy\')">隐私验证</span>';
  html += '</div>';

  // Symbols tab
  html += '<div id="tab-symbols" class="card">';
  html += '<label style="display:flex;align-items:center;gap:8px;cursor:pointer;margin-bottom:12px">';
  html += '<input type="checkbox" onchange="showHashed=this.checked;renderResults(currentData?{public_ir:currentData,local_ir:currentLocal}:data)" '+(showHashed?'checked':'')+'>';
  html += ' 显示脱敏版本 (SHA256) / 源码版本</label>';
  html += '<table><thead><tr><th>Kind</th><th>Name</th><th>CC</th><th>LOC</th><th>Params</th></tr></thead><tbody>';
  const hm = data.local_ir?._hash_map || {};
  for (const s of symbols) {
    const cc = s.complexity?.cyclomatic || 0;
    const loc = s.complexity?.loc || 0;
    const params = (s.signature?.params||[]).map(p=>hm[p.type?.name_hash]||'?').join(',');
    const name = showHashed ? s.name_hash.substring(0,16)+'...' : (hm[s.name_hash]||s.name_hash.substring(0,12)+'...');
    const heat = cc>20?'hot':cc>10?'warm':'cool';
    html += `<tr><td>${s.kind}</td><td><span class="heat ${heat}"></span>${name}</td><td>${cc}</td><td>${loc}</td><td>${params.substring(0,50)}</td></tr>`;
  }
  html += '</tbody></table></div>';

  // Calls tab
  html += '<div id="tab-calls" class="card" style="display:none">';
  html += '<table><thead><tr><th>Caller</th><th>Callee</th><th>Type</th><th>Line</th></tr></thead><tbody>';
  for (const e of callGraph.slice(0,200)) {
    const c1 = hm[Object.entries(hm).find(([k,v])=>k===e.caller||v===e.caller)?.[0]||''] || e.caller?.substring(0,12)+'...';
    const c2 = hm[e.callee] || e.callee?.substring(0,12)+'...' || '???';
    html += `<tr><td>${c1}</td><td>${c2}</td><td>${e.call_type}</td><td>L${e.location?.line_start||'?'}</td></tr>`;
  }
  html += '</tbody></table></div>';

  // Architecture tab
  html += '<div id="tab-arch" class="card" style="display:none">';
  html += '<p style="font-size:13px;color:#8b949e;margin-bottom:12px">';
  html += showHashed ? '🔒 脱敏架构图 (可安全上传)' : '🔓 源码架构图 (仅本地)';
  html += '</p><div class="mermaid">';
  html += buildMermaidArch(symbols, callGraph, hm, showHashed);
  html += '</div></div>';

  // Privacy tab
  html += '<div id="tab-privacy" class="card" style="display:none">';
  html += '<table><thead><tr><th>检查项</th><th>状态</th></tr></thead><tbody>';
  const raw = JSON.stringify(d);
  for (const [label, kw] of [['原始类名','class '],['#include','#include'],['字符串字面量','"AAPL"'],['hash_map泄露','_hash_map']]) {
    html += `<tr><td>${label}</td><td>${raw.includes(kw)?'❌':'✅ 安全'}</td></tr>`;
  }
  html += '</tbody></table></div>';

  document.getElementById('main').innerHTML = html;
  mermaid.run();
}

function buildMermaidArch(symbols, edges, hm, hashed) {
  let out = 'graph LR\n';
  const classes = symbols.filter(s=>s.kind==='class'||s.kind==='struct');
  const funcs = symbols.filter(s=>s.kind!=='class'&&s.kind!=='struct');
  for (const c of classes) {
    const name = hashed ? 'C:'+c.id.substring(c.id.length-6) : (hm[c.name_hash]||c.id.substring(0,10));
    out += `  ${c.id}["${name}"]\n`;
  }
  const shown = new Set();
  for (const e of edges.slice(0,30)) {
    const key = e.caller+'-'+e.callee;
    if (shown.has(key)) continue; shown.add(key);
    const arrow = e.call_type==='signal_slot'?'==>':'-->';
    out += `  ${e.caller} ${arrow} ${e.callee}\n`;
  }
  return out;
}

function switchTab(name) {
  document.querySelectorAll('.tab').forEach(t=>t.classList.remove('active'));
  document.querySelectorAll('[id^="tab-"]').forEach(d=>d.style.display='none');
  event.target.classList.add('active');
  const el = document.getElementById('tab-'+name);
  if (el) { el.style.display='block'; mermaid.run(); }
}

function toast(msg,type) {
  const t = document.createElement('div');
  t.className = 'toast '+type;
  t.textContent = msg;
  document.body.appendChild(t);
  setTimeout(()=>t.remove(), 3000);
}
</script>
</body>
</html>"""


# ============================================================
# API handlers
# ============================================================

async def serve_index(request: Request) -> HTMLResponse:
    return HTMLResponse(INDEX_HTML)


async def api_analyze(request: Request) -> JSONResponse:
    """接收分析请求，运行 ir_generator，返回结果"""
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid JSON"}, status_code=400)

    project = body.get("project", "")
    backend = body.get("backend", "treesitter")
    privacy = body.get("privacy", "standard")
    build_dir = body.get("build_dir", "")

    if not project or not Path(project).exists():
        return JSONResponse({"error": f"Project not found: {project}"}, status_code=400)

    # 临时输出目录
    out_dir = Path(tempfile.mkdtemp(prefix="code_analysis_"))
    public_path = out_dir / "ir.json"
    local_path = out_dir / "ir.local.json"

    # 解析路径 (GUI 传入的可能是相对路径)
    project_abs = str(Path(project).resolve())

    # 直接调用 ir_generator (进程中运行，兼容 PyInstaller 打包)
    import importlib.util, importlib.machinery
    ir_mod = Path(__file__).resolve().parent.parent / "ir_generator.py"
    if not ir_mod.exists():
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            ir_mod = Path(meipass) / "ir_generator.py"

    # 直接调用 ir_generator (进程中运行，兼容 PyInstaller 打包)
    loader = importlib.machinery.SourceFileLoader("ir_generator", str(ir_mod))
    spec = importlib.util.spec_from_loader("ir_generator", loader)
    ir_gen = importlib.util.module_from_spec(spec)
    loader.exec_module(ir_gen)

    # 模拟命令行参数
    saved_argv = sys.argv
    try:
        sys.argv = [
            "ir_generator",
            "--project", project_abs,
            "--language", "cpp",
            "--output", str(public_path),
            "--privacy-level", privacy,
            "--backend", backend,
        ]
        if backend == "compiler" and build_dir:
            sys.argv.extend(["--build-dir", str(Path(build_dir).resolve())])

        ir_gen.main()
    except SystemExit:
        pass  # click 调用 sys.exit
    finally:
        sys.argv = saved_argv

    # 读取结果
    public_ir = {}
    local_ir = {}
    if public_path.exists():
        with open(public_path, "r", encoding="utf-8") as f:
            try: public_ir = json.load(f)
            except: pass
    if local_path.exists():
        with open(local_path, "r", encoding="utf-8") as f:
            try: local_ir = json.load(f)
            except: pass

    # 截断大 IR 以防止浏览器 OOM (完整 IR 保留在磁盘)
    MAX_SYMBOLS = 5000
    MAX_EDGES = 10000
    truncated = False

    public_display = dict(public_ir)
    if len(public_display.get("symbols", [])) > MAX_SYMBOLS:
        public_display["symbols"] = public_display["symbols"][:MAX_SYMBOLS]
        truncated = True
    if len(public_display.get("call_graph", [])) > MAX_EDGES:
        public_display["call_graph"] = public_display["call_graph"][:MAX_EDGES]
        truncated = True

    local_display = dict(local_ir)
    if len(local_display.get("symbols", [])) > MAX_SYMBOLS:
        local_display["symbols"] = local_display["symbols"][:MAX_SYMBOLS]

    return JSONResponse({
        "success": True,
        "public_ir": public_display,
        "local_ir": local_display,
        "truncated": truncated,
        "note": f"Display truncated to {MAX_SYMBOLS} symbols/{MAX_EDGES} edges. Full IR on disk." if truncated else "",
    })


# ============================================================
# Server launcher
# ============================================================

def create_gui_app() -> Starlette:
    """创建带 GUI 的 Starlette 应用"""
    return Starlette(routes=[
        Route("/", serve_index, methods=["GET"]),
        Route("/api/analyze", api_analyze, methods=["POST"]),
    ])


def start_gui(host: str = "127.0.0.1", port: int = 9595):
    """启动 GUI 服务器"""
    import uvicorn
    import webbrowser
    import threading

    app = create_gui_app()
    url = f"http://{host}:{port}"
    print(f"\n  Code Analysis GUI: {url}")
    print(f"  Press Ctrl+C to stop\n")

    # 自动打开浏览器 (延迟1秒确保服务器就绪)
    def _open():
        import time
        time.sleep(1)
        webbrowser.open(url)
    threading.Thread(target=_open, daemon=True).start()

    uvicorn.run(app, host=host, port=port, log_level="warning")


if __name__ == "__main__":
    import sys
    host = sys.argv[1] if len(sys.argv) > 1 else "127.0.0.1"
    port = int(sys.argv[2]) if len(sys.argv) > 2 else 9595
    start_gui(host, port)
