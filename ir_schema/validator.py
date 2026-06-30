# ============================================================
# IR Schema — 校验器
# ============================================================

from __future__ import annotations

from typing import Any

from .models import ProjectIR


class IRValidator:
    """IR 完整性校验器"""

    @staticmethod
    def validate(ir: ProjectIR) -> tuple[bool, list[str]]:
        """校验 IR 的完整性，返回 (是否通过, 错误列表)"""
        errors: list[str] = []

        # 1. 检查符号 ID 唯一性
        symbol_ids = {s.id for s in ir.symbols}
        if len(symbol_ids) != len(ir.symbols):
            errors.append("Duplicate symbol IDs detected")

        # 2. 检查调用图中的符号引用
        for edge in ir.call_graph:
            if edge.caller not in symbol_ids:
                errors.append(f"Call graph references unknown caller: {edge.caller}")
            # callee 可能是哈希（跨模块调用），检查是否为已知 ID
            if edge.callee not in symbol_ids:
                errors.append(f"Call graph references unknown callee: {edge.callee}")

        # 3. 检查数据流引用
        for df in ir.data_flow:
            if df.defined_at.file_hash == "":
                errors.append(f"Data flow edge {df.var_hash} has no defined_at location")

        # 4. 检查控制流引用
        cf_symbol_ids = {cf.symbol_id for cf in ir.control_flow}
        for cf_id in cf_symbol_ids:
            if cf_id not in symbol_ids:
                errors.append(f"Control flow references unknown symbol: {cf_id}")

        # 5. 检查去标识化是否彻底
        for sym in ir.symbols:
            if sym.name_hash == "":
                errors.append(f"Symbol {sym.id} has empty name_hash")
            if len(sym.name_hash) != 64:  # SHA256 长度
                errors.append(
                    f"Symbol {sym.id} name_hash is not SHA256 (len={len(sym.name_hash)})"
                )

        # 6. 检查关键统计是否一致
        func_count = sum(
            1 for s in ir.symbols
            if s.kind.value in ("function", "method", "constructor", "destructor",
                              "signal", "slot")
        )
        if func_count != ir.overview.function_count:
            errors.append(
                f"Function count mismatch: overview={ir.overview.function_count}, "
                f"actual={func_count}"
            )

        return (len(errors) == 0, errors)

    @staticmethod
    def get_stats(ir: ProjectIR) -> dict[str, Any]:
        """获取 IR 的统计摘要"""
        return {
            "total_symbols": len(ir.symbols),
            "total_call_edges": len(ir.call_graph),
            "total_data_flow_edges": len(ir.data_flow),
            "total_control_flow_entries": len(ir.control_flow),
            "total_type_edges": len(ir.type_graph),
            "total_module_deps": len(ir.module_graph),
            "by_kind": _count_by_kind(ir),
            "call_types": _count_call_types(ir),
        }


def _count_by_kind(ir: ProjectIR) -> dict[str, int]:
    from collections import Counter
    return dict(Counter(s.kind.value for s in ir.symbols))


def _count_call_types(ir: ProjectIR) -> dict[str, int]:
    from collections import Counter
    return dict(Counter(e.call_type.value for e in ir.call_graph))
