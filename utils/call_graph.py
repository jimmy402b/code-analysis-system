# ============================================================
# 调用图分析工具
# ============================================================
"""
调用图查询与分析算法。

- 调用链追踪 (DFS/BFS)
- 循环依赖检测
- 热点函数识别
- 影响范围分析
"""

from __future__ import annotations

from collections import defaultdict, deque
from typing import Any


class CallGraphAnalyzer:
    """调用图分析器"""

    def __init__(self, call_edges: list[dict], symbols: list[dict]):
        self.call_edges = call_edges
        self.symbols = symbols

        # 构建邻接表
        self._callers: dict[str, list[str]] = defaultdict(list)  # callee → [caller, ...]
        self._callees: dict[str, list[str]] = defaultdict(list)  # caller → [callee, ...]
        self._symbol_by_id: dict[str, dict] = {}

        for sym in symbols:
            self._symbol_by_id[sym["id"]] = sym

        for edge in call_edges:
            caller = edge["caller"]
            callee = edge["callee"]
            self._callees[caller].append(callee)
            self._callers[callee].append(caller)

    # -------------------------------------------------------
    # 查询 API
    # -------------------------------------------------------

    def get_callees(self, symbol_id: str) -> list[str]:
        """获取某个符号调用了哪些符号"""
        return self._callees.get(symbol_id, [])

    def get_callers(self, symbol_id: str) -> list[str]:
        """获取哪些符号调用了某个符号"""
        return self._callers.get(symbol_id, [])

    def trace_call_chain(self, from_id: str, to_id: str,
                         max_depth: int = 20) -> list[list[str]] | None:
        """查找从 from 到 to 的所有调用路径 (BFS)"""
        if from_id not in self._symbol_by_id:
            return None

        queue = deque()
        queue.append((from_id, [from_id]))
        all_paths = []

        while queue:
            current, path = queue.popleft()
            if len(path) > max_depth:
                continue
            if current == to_id:
                all_paths.append(path)
                continue

            for callee in self._callees.get(current, []):
                if callee not in path:
                    queue.append((callee, path + [callee]))

        return all_paths if all_paths else None

    def analyze_impact(self, symbol_id: str, depth: int = 3) -> dict[str, Any]:
        """分析修改某个符号的影响范围"""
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

        return {
            "symbol_id": symbol_id,
            "direct_callers": self.get_callers(symbol_id),
            "affected_symbols": list(affected),
            "impact_depth": depth,
            "total_affected": len(affected),
        }

    def find_hotspots(self, top_n: int = 20) -> list[dict[str, Any]]:
        """找出被调用最多的热点函数"""
        call_counts = {sym_id: len(callers) for sym_id, callers in self._callers.items()}
        sorted_hot = sorted(call_counts.items(), key=lambda x: x[1], reverse=True)

        results = []
        for sym_id, count in sorted_hot[:top_n]:
            sym = self._symbol_by_id.get(sym_id, {})
            results.append({
                "symbol_id": sym_id,
                "caller_count": count,
                "kind": sym.get("kind", "unknown"),
                "name_hash": sym.get("name_hash", ""),
            })
        return results

    def detect_cycles(self) -> list[list[str]]:
        """检测调用图中的循环依赖"""
        cycles = []
        visited = set()
        rec_stack = set()
        path = []

        def dfs(node):
            visited.add(node)
            rec_stack.add(node)
            path.append(node)

            for callee in self._callees.get(node, []):
                if callee not in visited:
                    dfs(callee)
                elif callee in rec_stack:
                    # 找到环
                    cycle_start = path.index(callee)
                    cycles.append(list(path[cycle_start:]))

            path.pop()
            rec_stack.discard(node)

        for sym_id in self._symbol_by_id:
            if sym_id not in visited:
                dfs(sym_id)

        return cycles

    def get_call_graph_stats(self) -> dict[str, Any]:
        """获取调用图的整体统计"""
        all_callee_ids = set()
        for callees in self._callees.values():
            all_callee_ids.update(callees)

        return {
            "total_edges": len(self.call_edges),
            "total_symbols": len(self._symbol_by_id),
            "symbols_with_callers": len(self._callers),
            "symbols_with_callees": len(self._callees),
            "max_callers": max((len(v) for v in self._callers.values()), default=0),
            "max_callees": max((len(v) for v in self._callees.values()), default=0),
            "has_cycles": len(self.detect_cycles()) > 0,
            "hotspots": self.find_hotspots(10),
        }

    def export_graph(self, format: str = "mermaid") -> str:
        """导出调用图为 Mermaid 格式 (用于可视化)"""
        if format == "mermaid":
            lines = ["graph TD"]
            edge_set = set()
            for edge in self.call_edges:
                caller = edge["caller"][:8]
                callee = edge["callee"][:8]
                key = (caller, callee)
                if key not in edge_set:
                    edge_set.add(key)
                    call_type = edge.get("call_type", "static_call")
                    if call_type == "signal_slot":
                        lines.append(f"    {caller} -.-> {callee}")
                    else:
                        lines.append(f"    {caller} --> {callee}")
            return "\n".join(lines)

        return ""
