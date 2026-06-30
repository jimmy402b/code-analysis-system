# ============================================================
# 数据流 / Define-Use Chain 分析
# ============================================================
"""
变量生命周期分析工具。

- define-use chain: 变量在哪里定义，在哪里被使用
- escape analysis: 变量是否逃逸出作用域 (被 lambda/闭包捕获)
- taint source tracking: 追踪外部输入
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any


class DataFlowAnalyzer:
    """数据流分析器"""

    def __init__(self, data_flow_edges: list[dict], symbols: list[dict]):
        self.data_flow = data_flow_edges
        self.symbols = symbols

        # 构建变量→定义/使用的索引
        self._def_sites: dict[str, dict] = {}
        self._use_sites: dict[str, list[dict]] = defaultdict(list)

        for edge in data_flow:
            var_hash = edge.get("var_hash", "")
            if "defined_at" in edge:
                self._def_sites[var_hash] = edge
            if "used_at" in edge:
                for use in edge.get("used_at", []):
                    self._use_sites[var_hash].append(use)

    def get_define_use_chain(self, var_hash: str) -> dict[str, Any] | None:
        """获取变量的 define-use 链"""
        if var_hash not in self._def_sites:
            return None

        def_site = self._def_sites[var_hash]
        return {
            "variable": var_hash,
            "type": def_site.get("type", "unknown"),
            "scope": def_site.get("scope", "local"),
            "defined_at": def_site.get("defined_at"),
            "used_at": self._use_sites.get(var_hash, []),
            "use_count": len(self._use_sites.get(var_hash, [])),
            "is_escaped": def_site.get("is_escaped", False),
        }

    def find_unused_variables(self) -> list[dict]:
        """查找定义了但从未使用过的变量"""
        unused = []
        for var_hash, def_site in self._def_sites.items():
            if var_hash not in self._use_sites or len(self._use_sites[var_hash]) == 0:
                unused.append({
                    "var_hash": var_hash,
                    "type": def_site.get("type", "unknown"),
                    "defined_at": def_site.get("defined_at"),
                    "scope": def_site.get("scope", "local"),
                })
        return unused

    def find_escaped_variables(self) -> list[dict]:
        """查找逃逸出作用域的变量"""
        escaped = []
        for var_hash, def_site in self._def_sites.items():
            if def_site.get("is_escaped", False):
                escaped.append({
                    "var_hash": var_hash,
                    "type": def_site.get("type", "unknown"),
                    "defined_at": def_site.get("defined_at"),
                    "use_sites": self._use_sites.get(var_hash, []),
                })
        return escaped

    def get_variables_in_file(self, file_hash: str) -> list[dict]:
        """获取某个文件中定义的所有变量"""
        vars_in_file = []
        for var_hash, def_site in self._def_sites.items():
            loc = def_site.get("defined_at", {})
            if loc.get("file_hash") == file_hash:
                vars_in_file.append({
                    "var_hash": var_hash,
                    "type": def_site.get("type", "unknown"),
                    "line": loc.get("line_start"),
                })
        return vars_in_file

    def get_stats(self) -> dict[str, Any]:
        """数据流统计"""
        return {
            "total_variables": len(self._def_sites),
            "unused_variables": len(self.find_unused_variables()),
            "escaped_variables": len(self.find_escaped_variables()),
            "avg_uses_per_variable": (
                sum(len(v) for v in self._use_sites.values()) / max(len(self._def_sites), 1)
            ),
            "max_uses": max(
                (len(v) for v in self._use_sites.values()), default=0
            ),
        }
