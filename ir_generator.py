# ============================================================
# IR 生成器 — 主入口
# ============================================================
"""
代码分析流水线的主入口。

支持三种分析后端 (--backend):
  treesitter (默认): 零依赖, 语法级解析, 任何项目立即可用
  clang:             LibClang 语义解析, 需要 compile_commands.json
  compiler:          MSVC/MinGW 编译器符号表, 需要已编译的 .obj/.o 文件
                     这是精度最高的后端 —— 它读取编译器内部的符号表,
                     即编译器用来生成机器码的同一份数据。

流程:
  1. 遍历项目文件 / 扫描构建产物
  2. 调用解析器提取符号和关系
  3. 可选: 本地 LLM 生成语义摘要
  4. 去标识化处理
  5. 构建完整 IR
  6. 校验 IR 完整性
  7. 输出 JSON

用法:
  # 零依赖快速分析 (tree-sitter)
  python ir_generator.py --project ./src --language cpp --output ir.json

  # 编译器符号表分析 (必须已有 MSVC 或 MinGW 编译产物)
  python ir_generator.py --project ./src --language cpp --backend compiler \
      --build-dir ./build/Release --output ir.json
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import click
from loguru import logger

from deidentifier import Deidentifier, PrivacyLevel
from ir_schema import IRValidator, ProjectIR, make_hash
from parsers import CppQtParser
from utils import FileCategory, ProjectWalker


# ============================================================
# Configuration
# ============================================================

@click.command()
@click.option("--project", required=True, type=click.Path(exists=True),
              help="Path to the project to analyze")
@click.option("--language", default="cpp", type=click.Choice(["cpp", "python", "javascript"]),
              help="Project language")
@click.option("--output", default="./ir_output/project.ir.json",
              help="Output path for the IR JSON file")
@click.option("--privacy-level", default="standard",
              type=click.Choice(["minimal", "standard", "verbose"]),
              help="Privacy protection level")
@click.option("--summary", is_flag=True, default=False,
              help="Enable local LLM semantic summarization")
@click.option("--backend", default="treesitter",
              type=click.Choice(["treesitter", "clang", "compiler"]),
              help="Analysis backend: treesitter (fast, zero-dep), "
                   "clang (semantic), compiler (MSVC/MinGW symbol table)")
@click.option("--build-dir", default=None, type=click.Path(exists=True),
              help="Build directory (required for --backend compiler)")
@click.option("--compile-commands", default=None, type=click.Path(exists=True),
              help="compile_commands.json path (for --backend clang)")
@click.option("--config", default=None, type=click.Path(exists=True),
              help="Path to config YAML file")
@click.option("--verbose", is_flag=True, default=False,
              help="Enable verbose logging")
def main(project: str, language: str, output: str, privacy_level: str,
         summary: bool, backend: str, build_dir: str, compile_commands: str,
         config: str, verbose: bool):
    """生成本地化代码分析的中间表示 (IR)"""

    # 日志设置
    logger.remove()
    log_level = "DEBUG" if verbose else "INFO"
    logger.add(sys.stderr, level=log_level)

    logger.info(f"=== Code Analysis IR Generator ===")
    logger.info(f"Project: {project}")
    logger.info(f"Language: {language}")
    logger.info(f"Privacy Level: {privacy_level}")

    project_path = Path(project).resolve()
    output_path = Path(output).resolve()

    # 确保输出目录存在
    output_path.parent.mkdir(parents=True, exist_ok=True)

    # -----------------------------------------------------------
    # Phase 1: 文件遍历 + 头文件解析
    # -----------------------------------------------------------
    logger.info("Phase 1/5: Collecting project files + resolving headers...")

    # 使用 HeaderResolver 精确区分项目代码 vs 外部依赖
    from utils.header_resolver import resolve_project_files, HeaderResolver

    all_files = resolve_project_files(project_path)

    # 按类型分类
    sources = [f for f in all_files if f.suffix in (".cpp", ".cc", ".cxx")]
    headers = [f for f in all_files if f.suffix in (".h", ".hpp", ".hxx", ".hh")]
    # UI/QML 文件另外收集
    ui_files = list(project_path.rglob("*.ui"))
    qml_files = list(project_path.rglob("*.qml"))

    logger.info(
        f"  Sources: {len(sources)}, "
        f"Headers (project-local): {len(headers)}, "
        f"Total: {len(all_files)}"
    )

    # 对外部引用的头文件做统计
    resolver = HeaderResolver(project_path)
    classification = resolver.classify_includes(sources)
    logger.info(
        f"  External refs: {len(classification['external'])} "
        f"(stdlib, Qt, Boost, etc. — excluded from analysis)"
    )

    if len(sources) == 0:
        logger.error("No source files found! Check project path.")
        sys.exit(1)

    # -----------------------------------------------------------
    # Phase 2: 解析 (多后端路由)
    # -----------------------------------------------------------
    logger.info(f"Phase 2/5: Parsing source files (backend: {backend})...")

    hash_map: dict[str, str] = {}
    qt_summary = None

    if backend == "treesitter":
        if language == "cpp":
            parser = CppQtParser()
        else:
            logger.error(f"Unsupported language for tree-sitter: {language}")
            sys.exit(1)

        (
            symbols, call_edges, data_flows, control_flows,
            type_edges, module_deps, overview, qt_summary, hash_map,
        ) = parser.parse_project(project_path, file_list=all_files)

    elif backend == "clang":
        from parsers.clang_symbol_table import ClangSymbolTableParser
        clang_parser = ClangSymbolTableParser(compile_commands)
        symbols, call_edges, type_edges, hash_map = clang_parser.parse_project(
            project_path, compile_commands
        )
        data_flows, control_flows, module_deps = [], [], []
        overview = ProjectOverview(
            language=language,
            symbol_count=len(symbols),
            function_count=sum(1 for s in symbols if s.kind in
                (SymbolKind.FUNCTION, SymbolKind.METHOD, SymbolKind.CONSTRUCTOR,
                 SymbolKind.DESTRUCTOR, SymbolKind.SIGNAL, SymbolKind.SLOT)),
            class_count=sum(1 for s in symbols
                          if s.kind in (SymbolKind.CLASS, SymbolKind.STRUCT)),
        )

    elif backend == "compiler":
        if not build_dir:
            logger.error("--build-dir required for --backend compiler")
            sys.exit(1)
        from parsers.compiler_sym_extractor import CompilerSymbolExtractor
        comp_extractor = CompilerSymbolExtractor()
        symbols, call_edges, hash_map = comp_extractor.extract_from_build_dir(
            Path(build_dir), project_path
        )
        data_flows, control_flows, type_edges, module_deps = [], [], [], []
        overview = ProjectOverview(
            language=language,
            symbol_count=len(symbols),
            function_count=sum(1 for s in symbols if s.kind == SymbolKind.FUNCTION),
            class_count=sum(1 for s in symbols if s.kind == SymbolKind.CLASS),
        )

    logger.info(f"  Extracted {len(symbols)} symbols")

    # -----------------------------------------------------------
    # Phase 3: 语义摘要 (可选)
    # -----------------------------------------------------------
    if summary:
        logger.info("Phase 3/5: Generating semantic summaries (local LLM)...")
        try:
            from llm_local.summarizer import LocalSummarizer
            summarizer = LocalSummarizer()
            symbols = summarizer.summarize_symbols(symbols, project_path, hash_map)
            logger.info(f"  Generated summaries for {len(symbols)} symbols")
        except ImportError as e:
            logger.warning(f"Local LLM not available: {e}. Skipping summarization.")
        except Exception as e:
            logger.error(f"Summarization failed: {e}. Continuing without summaries.")

    # -----------------------------------------------------------
    # Phase 4: 去标识化
    # -----------------------------------------------------------
    logger.info("Phase 4/5: Deidentifying IR...")

    deidentifier = Deidentifier(
        level=PrivacyLevel(privacy_level),
    )

    # 将 Pydantic 模型转为 dict 进行处理
    # 保留一份带 hash_map 的本地副本
    local_ir = {
        "schema_version": "1.0.0",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "project_name_hash": make_hash(project_path.name),
        "overview": overview.model_dump() if hasattr(overview, 'model_dump')
                   else overview.__dict__ if hasattr(overview, '__dict__') else {},
        "symbols": [_sym_to_dict(s) for s in symbols],
        "call_graph": [_edge_to_dict(e) for e in call_edges],
        "data_flow": [_flow_to_dict(f) for f in data_flows],
        "control_flow": [_cf_to_dict(c) for c in control_flows],
        "type_graph": [_te_to_dict(t) for t in type_edges],
        "module_graph": [_md_to_dict(m) for m in module_deps],
        "qt_summary": qt_summary.model_dump() if qt_summary and hasattr(qt_summary, 'model_dump') else None,
        "_hash_map": hash_map,
    }

    # 保存本地完整副本（含 hash_map）
    local_path = output_path.with_suffix(".local.json")
    with open(local_path, "w", encoding="utf-8") as f:
        json.dump(local_ir, f, indent=2, ensure_ascii=False)
    logger.info(f"  Local IR (with hash_map) saved to: {local_path}")

    # 去标识化 → 可上传的 IR
    public_ir = deidentifier.deidentify_ir(local_ir)

    # -----------------------------------------------------------
    # Phase 5: 校验与输出
    # -----------------------------------------------------------
    logger.info("Phase 5/5: Validating and writing output...")

    # 校验 IR 完整性
    try:
        ir_model = ProjectIR(**{
            k: v for k, v in public_ir.items()
            if k not in ("schema_version", "generated_at")
        })
        is_valid, errors = IRValidator.validate(ir_model)
        if not is_valid:
            logger.warning(f"IR validation found {len(errors)} issues:")
            for err in errors[:10]:  # 只显示前 10 条
                logger.warning(f"  - {err}")
    except Exception as e:
        logger.error(f"IR validation failed: {e}")

    # 写入可上传的 IR
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(public_ir, f, indent=2, ensure_ascii=False)

    # 统计
    file_size = output_path.stat().st_size
    logger.info(f"  Public IR saved to: {output_path}")
    logger.info(f"  File size: {file_size / 1024:.1f} KB")

    # 最终统计报告
    _print_report(overview, len(symbols), len(call_edges), file_size, qt_summary)

    logger.info("=== Done ===")
    return 0


# ============================================================
# Helpers: Model → dict
# ============================================================

def _sym_to_dict(sym) -> dict:
    """将 Symbol 模型转为可序列化字典（保留 hash_map 中原始名称的引用）"""
    d = {}
    d["id"] = sym.id
    d["kind"] = sym.kind.value if hasattr(sym.kind, 'value') else str(sym.kind)
    d["name_hash"] = sym.name_hash
    d["location"] = {
        "file_hash": sym.location.file_hash,
        "line_start": sym.location.line_start,
        "line_end": sym.location.line_end,
    }
    if sym.signature:
        sig = sym.signature
        d["signature"] = {
            "params": [
                {
                    "name_hash": p.name_hash,
                    "type": {
                        "name_hash": p.type.name_hash,
                        "base_type": p.type.base_type,
                    } if p.type else {},
                    "index": p.index,
                }
                for p in sig.params
            ],
            "is_virtual": sig.is_virtual,
            "is_signal": sig.is_signal,
            "is_slot": sig.is_slot,
            "access": sig.access.value if hasattr(sig.access, 'value') else str(sig.access),
        }
    if sym.complexity:
        d["complexity"] = {
            "cyclomatic": sym.complexity.cyclomatic,
            "cognitive": sym.complexity.cognitive,
            "loc": sym.complexity.loc,
            "param_count": sym.complexity.param_count,
            "nesting_depth": sym.complexity.nesting_depth,
        }
    if sym.qt_meta:
        d["qt_meta"] = {
            "has_qobject_macro": sym.qt_meta.has_qobject_macro,
            "signals": sym.qt_meta.signals,
            "slots": sym.qt_meta.slots,
        }
    if sym.summary:
        d["summary"] = sym.summary
    return d


def _edge_to_dict(edge) -> dict:
    return {
        "caller": edge.caller,
        "callee": edge.callee,
        "call_type": edge.call_type.value if hasattr(edge.call_type, 'value') else str(edge.call_type),
        "location": {
            "file_hash": edge.location.file_hash,
            "line_start": edge.location.line_start,
            "line_end": edge.location.line_end,
        },
        "is_qt_connect": edge.is_qt_connect,
    }


def _flow_to_dict(flow) -> dict:
    return {
        "var_hash": flow.var_hash,
        "type": flow.type.name_hash if flow.type else "",
        "scope": flow.scope.value if hasattr(flow.scope, 'value') else str(flow.scope),
        "defined_at": {
            "file_hash": flow.defined_at.file_hash,
            "line_start": flow.defined_at.line_start,
            "line_end": flow.defined_at.line_end,
        },
        "used_at": [
            {"file_hash": u.file_hash, "line_start": u.line_start, "line_end": u.line_end}
            for u in flow.used_at
        ],
        "is_escaped": flow.is_escaped,
    }


def _cf_to_dict(cf) -> dict:
    return {
        "symbol_id": cf.symbol_id,
        "basic_block_count": cf.basic_block_count,
        "branch_points": cf.branch_points,
        "loop_count": cf.loop_count,
    }


def _te_to_dict(te) -> dict:
    return {
        "source_type_hash": te.source_type_hash,
        "target_type_hash": te.target_type_hash,
        "relation": te.relation,
    }


def _md_to_dict(md) -> dict:
    return {
        "source_file_hash": md.source_file_hash,
        "target_file_hash": md.target_file_hash,
        "dep_type": md.dep_type,
        "is_qt": md.is_qt,
    }


# ============================================================
# Report
# ============================================================

def _print_report(overview, symbol_count, edge_count, file_size, qt_summary) -> None:
    """打印最终统计报告"""
    from rich.console import Console
    from rich.table import Table

    console = Console()
    table = Table(title="IR Generation Report")
    table.add_column("Metric", style="cyan")
    table.add_column("Value", style="green")

    table.add_row("Total Symbols", str(symbol_count))
    table.add_row("Functions", str(overview.function_count if hasattr(overview, 'function_count') else "N/A"))
    table.add_row("Classes", str(overview.class_count if hasattr(overview, 'class_count') else "N/A"))
    table.add_row("Call Edges", str(edge_count))
    table.add_row("IR File Size", f"{file_size / 1024:.1f} KB")

    if qt_summary is not None:
        table.add_row("Qt Signals", str(qt_summary.total_connections if hasattr(qt_summary, 'total_connections') else "N/A"))
        table.add_row("QObject Classes", str(qt_summary.qobject_classes if hasattr(qt_summary, 'qobject_classes') else "N/A"))

    console.print(table)


if __name__ == "__main__":
    main()
