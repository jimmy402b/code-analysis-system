# ============================================================
# MCP Server — 大模型交互接口
# ============================================================
"""
Model Context Protocol (MCP) Server。

通过标准 MCP 协议，让云端大模型能够查询本地生成的 IR，
而不直接接触原始源代码。

提供的工具 (Tools):
- query_symbol: 查询单个符号的详情
- trace_call: 追踪调用路径
- analyze_impact: 分析修改影响范围
- get_call_graph_stats: 调用图统计
- search_by_complexity: 按复杂度搜索
- get_module_deps: 模块依赖查询
- find_entry_points: 查找入口点
- get_qt_summary: Qt 项目摘要

用法:
  python -m mcp.server --ir ir_output/FinceptTerminal.ir.json
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from loguru import logger


# ============================================================
# IR Loader
# ============================================================

class IRLoader:
    """加载并索引 IR 数据"""

    def __init__(self, ir_path: Path):
        logger.info(f"Loading IR from: {ir_path}")
        with open(ir_path, "r", encoding="utf-8") as f:
            self.data = json.load(f)

        # 构建索引
        self._symbol_index: dict[str, dict] = {}
        self._name_hash_index: dict[str, list[str]] = {}
        self._file_index: dict[str, list[str]] = {}

        for sym in self.data.get("symbols", []):
            sid = sym["id"]
            self._symbol_index[sid] = sym

            nh = sym.get("name_hash", "")
            if nh:
                self._name_hash_index.setdefault(nh, []).append(sid)

            fh = sym.get("location", {}).get("file_hash", "")
            if fh:
                self._file_index.setdefault(fh, []).append(sid)

        self._call_graph = self.data.get("call_graph", [])
        self._data_flow = self.data.get("data_flow", [])
        self._control_flow = self.data.get("control_flow", [])
        self._type_graph = self.data.get("type_graph", [])
        self._module_graph = self.data.get("module_graph", [])
        self._overview = self.data.get("overview", {})
        self._qt_summary = self.data.get("qt_summary", {})

        # 构建调用图的邻接表
        self._callees: dict[str, list[str]] = {}
        self._callers: dict[str, list[str]] = {}
        for edge in self._call_graph:
            cg = edge.get("caller", "")
            cd = edge.get("callee", "")
            self._callees.setdefault(cg, []).append(cd)
            self._callers.setdefault(cd, []).append(cg)

        logger.info(f"Loaded {len(self._symbol_index)} symbols, "
                     f"{len(self._call_graph)} call edges")

    # -------------------------------------------------------
    # Tool implementations
    # -------------------------------------------------------

    def tool_query_symbol(self, symbol_id: str) -> dict[str, Any]:
        """查询单个符号"""
        sym = self._symbol_index.get(symbol_id)
        if sym is None:
            return {"error": f"Symbol not found: {symbol_id}"}

        # 附加 caller/callee 信息
        result = dict(sym)
        result["callers"] = self._callers.get(symbol_id, [])
        result["callees"] = self._callees.get(symbol_id, [])

        # 附加控制流信​​息
        for cf in self._control_flow:
            if cf.get("symbol_id") == symbol_id:
                result["control_flow"] = cf
                break

        return result

    def tool_trace_call(self, from_id: str, to_id: str,
                        max_depth: int = 20) -> dict[str, Any]:
        """追踪调用路径 (BFS)"""
        from collections import deque

        if from_id not in self._symbol_index:
            return {"error": f"Symbol not found: {from_id}"}

        queue = deque()
        queue.append((from_id, [from_id]))
        all_paths = []

        while queue:
            current, path = queue.popleft()
            if len(path) > max_depth:
                continue
            if current == to_id:
                all_paths.append(path)
                if len(all_paths) >= 5:  # 最多返回 5 条路径
                    break
                continue
            for callee in self._callees.get(current, []):
                if callee not in path:
                    queue.append((callee, path + [callee]))

        return {
            "from": from_id,
            "to": to_id,
            "paths_found": len(all_paths),
            "paths": all_paths,
        }

    def tool_analyze_impact(self, symbol_id: str, depth: int = 3) -> dict[str, Any]:
        """分析修改影响"""
        from collections import deque

        affected: set[str] = set()
        queue = deque()
        queue.append((symbol_id, 0))
        visited = {symbol_id}

        while queue:
            current, d = queue.popleft()
            if d >= depth:
                continue
            for caller in self._callers.get(current, []):
                if caller not in visited:
                    visited.add(caller)
                    affected.add(caller)
                    queue.append((caller, d + 1))

        # 按影响深度分组
        by_depth: dict[int, list[str]] = {}
        for sym_id in affected:
            # 计算到被影响符号的最短距离
            dist = self._shortest_caller_distance(symbol_id, sym_id)
            by_depth.setdefault(dist, []).append(sym_id)

        return {
            "symbol_id": symbol_id,
            "direct_callers": self._callers.get(symbol_id, []),
            "total_affected": len(affected),
            "by_distance": {str(k): v for k, v in sorted(by_depth.items())},
            "max_distance": max(by_depth.keys()) if by_depth else 0,
        }

    def tool_get_call_graph_stats(self) -> dict[str, Any]:
        """调用图统计"""
        return {
            "total_symbols": len(self._symbol_index),
            "total_edges": len(self._call_graph),
            "avg_callees_per_function": (
                sum(len(v) for v in self._callees.values()) / max(len(self._callees), 1)
            ),
            "max_callees": max(
                (len(v) for v in self._callees.values()), default=0
            ),
            "max_callers": max(
                (len(v) for v in self._callers.values()), default=0
            ),
            "symbols_with_no_callers": sum(
                1 for s in self._symbol_index
                if s not in self._callers or len(self._callers[s]) == 0
            ),
            "overview": self._overview,
        }

    def tool_search_by_complexity(self, min_cc: int = 0, max_cc: int = 100,
                                   top_n: int = 20) -> dict[str, Any]:
        """按圈复杂度搜索函数"""
        results = []
        for sid, sym in self._symbol_index.items():
            cc = sym.get("complexity", {}).get("cyclomatic", 0)
            if min_cc <= cc <= max_cc:
                results.append({
                    "symbol_id": sid,
                    "kind": sym.get("kind", ""),
                    "cyclomatic": cc,
                    "loc": sym.get("complexity", {}).get("loc", 0),
                    "line_start": sym.get("location", {}).get("line_start", 0),
                })

        results.sort(key=lambda x: x["cyclomatic"], reverse=True)
        return {"results": results[:top_n], "total_matching": len(results)}

    def tool_get_module_deps(self, file_hash: str | None = None) -> dict[str, Any]:
        """获取模块依赖"""
        if file_hash:
            deps = [d for d in self._module_graph
                    if d.get("source_file_hash") == file_hash]
        else:
            deps = self._module_graph

        return {
            "total_dependencies": len(deps),
            "dependencies": deps[:100],  # 限制数量
        }

    def tool_find_entry_points(self) -> dict[str, Any]:
        """查找程序入口点 (main 函数、顶层信号槽等)"""
        entry_points = []

        for sid, sym in self._symbol_index.items():
            # 查找 main 函数
            if sym.get("kind") == "function":
                # main 函数的特征: 无 caller 或被系统调用
                callers = self._callers.get(sid, [])
                if len(callers) == 0 and sym.get("complexity", {}).get("loc", 0) > 1:
                    entry_points.append({
                        "symbol_id": sid,
                        "kind": sym.get("kind", ""),
                        "reason": "no_callers",
                        "loc": sym.get("complexity", {}).get("loc", 0),
                    })

            # 查找 Qt signal
            if sym.get("kind") == "signal":
                callers = self._callers.get(sid, [])
                entry_points.append({
                    "symbol_id": sid,
                    "kind": "signal",
                    "reason": "qt_signal",
                    "callers_count": len(callers),
                })

        return {"entry_points": entry_points}

    def tool_get_qt_summary(self) -> dict[str, Any]:
        """Qt 项目摘要"""
        if not self._qt_summary:
            return {"is_qt_project": False}

        return {
            **self._qt_summary,
            "signal_slot_count": sum(
                1 for e in self._call_graph
                if e.get("call_type") == "signal_slot"
            ),
            "qobject_classes": [
                sid for sid, sym in self._symbol_index.items()
                if sym.get("qt_meta", {}).get("has_qobject_macro")
            ],
        }

    def _shortest_caller_distance(self, from_id: str, to_id: str) -> int:
        """计算调用距离"""
        from collections import deque

        q = deque()
        q.append((from_id, 0))
        visited = {from_id}

        while q:
            current, dist = q.popleft()
            if current == to_id:
                return dist
            for callee in self._callees.get(current, []):
                if callee not in visited:
                    visited.add(callee)
                    q.append((callee, dist + 1))
        return -1


# ============================================================
# MCP Server
# ============================================================

class IRMCPServer:
    """MCP 协议服务器"""

    def __init__(self, ir_path: Path, host: str = "127.0.0.1", port: int = 9595):
        self.ir_loader = IRLoader(ir_path)
        self.host = host
        self.port = port

        # 工具注册表
        self.tools = {
            "query_symbol": {
                "description": "查询单个符号的详细信息，包括签名、调用者和被调用者",
                "handler": self.ir_loader.tool_query_symbol,
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "symbol_id": {
                            "type": "string",
                            "description": "符号的唯一 ID (例如 sym_0001)",
                        },
                    },
                    "required": ["symbol_id"],
                },
            },
            "trace_call": {
                "description": "追踪从 A 符号到 B 符号的调用路径",
                "handler": self.ir_loader.tool_trace_call,
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "from_id": {"type": "string"},
                        "to_id": {"type": "string"},
                        "max_depth": {"type": "integer", "default": 20},
                    },
                    "required": ["from_id", "to_id"],
                },
            },
            "analyze_impact": {
                "description": "分析修改某个符号的影响范围（谁调用了它以及传递影响）",
                "handler": self.ir_loader.tool_analyze_impact,
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "symbol_id": {"type": "string"},
                        "depth": {"type": "integer", "default": 3},
                    },
                    "required": ["symbol_id"],
                },
            },
            "get_call_graph_stats": {
                "description": "获取整个项目的调用图统计信息",
                "handler": self.ir_loader.tool_get_call_graph_stats,
                "inputSchema": {"type": "object", "properties": {}},
            },
            "search_by_complexity": {
                "description": "按圈复杂度搜索函数，用于发现复杂代码",
                "handler": self.ir_loader.tool_search_by_complexity,
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "min_cc": {"type": "integer", "default": 0},
                        "max_cc": {"type": "integer", "default": 100},
                        "top_n": {"type": "integer", "default": 20},
                    },
                },
            },
            "get_module_deps": {
                "description": "获取模块/文件间的依赖关系",
                "handler": self.ir_loader.tool_get_module_deps,
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "file_hash": {"type": "string"},
                    },
                },
            },
            "find_entry_points": {
                "description": "查找程序的入口点（main 函数、顶层信号等）",
                "handler": self.ir_loader.tool_find_entry_points,
                "inputSchema": {"type": "object", "properties": {}},
            },
            "get_qt_summary": {
                "description": "获取 Qt 项目的摘要信息（信号/槽、QObject 类等）",
                "handler": self.ir_loader.tool_get_qt_summary,
                "inputSchema": {"type": "object", "properties": {}},
            },
        }

    # -------------------------------------------------------
    # MCP Protocol handlers
    # -------------------------------------------------------

    async def handle_request(self, method: str, params: dict) -> dict:
        """处理 MCP 请求"""
        if method == "tools/list":
            return {
                "tools": [
                    {
                        "name": name,
                        "description": info["description"],
                        "inputSchema": info["inputSchema"],
                    }
                    for name, info in self.tools.items()
                ]
            }

        elif method == "tools/call":
            tool_name = params.get("name", "")
            arguments = params.get("arguments", {})

            if tool_name not in self.tools:
                return {
                    "content": [{"type": "text", "text": f"Unknown tool: {tool_name}"}],
                    "isError": True,
                }

            handler = self.tools[tool_name]["handler"]
            try:
                result = handler(**arguments)
                return {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(result, indent=2, ensure_ascii=False),
                        }
                    ],
                }
            except Exception as e:
                logger.error(f"Tool {tool_name} failed: {e}")
                return {
                    "content": [{"type": "text", "text": f"Error: {e}"}],
                    "isError": True,
                }

        return {"error": f"Unknown method: {method}"}

    # -------------------------------------------------------
    # HTTP Server (starlette)
    # -------------------------------------------------------

    def start(self):
        """启动 HTTP MCP Server"""
        import asyncio

        try:
            from starlette.applications import Starlette
            from starlette.requests import Request
            from starlette.responses import JSONResponse
            from starlette.routing import Route
            import uvicorn
        except ImportError:
            logger.error(
                "starlette and uvicorn required for MCP server. "
                "Run: pip install starlette uvicorn"
            )
            return

        async def handle_mcp(request: Request):
            body = await request.json()
            method = body.get("method", "")
            params = body.get("params", {})
            result = await self.handle_request(method, params)
            content = json.dumps(result, ensure_ascii=False).encode("utf-8")
            return JSONResponse(result)

        async def handle_sse(request: Request):
            # SSE endpoint for MCP streaming
            from starlette.responses import StreamingResponse
            import asyncio

            async def event_stream():
                # 发送初始端点信息
                yield f"event: endpoint\ndata: /mcp\n\n"
                await asyncio.sleep(0.1)

            return StreamingResponse(
                event_stream(),
                media_type="text/event-stream",
            )

        app = Starlette(routes=[
            Route("/mcp", handle_mcp, methods=["POST"]),
            Route("/sse", handle_sse, methods=["GET"]),
        ])

        logger.info(f"MCP Server starting on http://{self.host}:{self.port}")
        logger.info(f"Endpoints: POST /mcp, GET /sse")
        uvicorn.run(app, host=self.host, port=self.port, log_level="info")


# ============================================================
# CLI Entry
# ============================================================

if __name__ == "__main__":
    import sys
    import click

    @click.command()
    @click.option("--ir", required=True, type=click.Path(exists=True),
                  help="Path to the IR JSON file")
    @click.option("--host", default="127.0.0.1", help="Server host")
    @click.option("--port", default=9595, help="Server port")
    @click.option("--verbose", is_flag=True, default=False)
    def main(ir: str, host: str, port: int, verbose: bool):
        logger.remove()
        logger.add(sys.stderr, level="DEBUG" if verbose else "INFO")

        server = IRMCPServer(Path(ir), host=host, port=port)
        server.start()

    main()
