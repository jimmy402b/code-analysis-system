# ============================================================
# C++/Qt 解析器
# ============================================================
"""
基于 tree-sitter 的 C++/Qt 项目解析器。

职责:
1. 解析 C/C++ 源码文件 → AST
2. 提取符号 (函数/类/变量)
3. 提取调用关系 (调用图)
4. 提取数据流 (define-use chain)
5. 识别 Qt 特有模式 (SIGNAL/SLOT, Q_OBJECT, Q_PROPERTY)
6. 计算复杂度指标
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Optional

from loguru import logger

from ir_schema.models import (
    AccessLevel,
    CallEdge,
    CallType,
    ComplexityMetrics,
    ControlFlowSummary,
    DataFlowEdge,
    FunctionSignature,
    ModuleDep,
    ParamInfo,
    ProjectOverview,
    QtMetaInfo,
    QtProjectSummary,
    QtPropertyInfo,
    SourceLocation,
    Symbol,
    SymbolKind,
    TypeEdge,
    TypeInfo,
    VariableScope,
    make_hash,
)

from .treesitter_base import ParseResult, TreeSitterBase
from .qt_patterns import (
    QT_MACROS,
    extract_qt_connect_from_ast,
    is_qt_include,
    is_qt_macro,
)


class CppQtParser(TreeSitterBase):
    """C++/Qt 项目解析器"""

    _language_name = "cpp"

    def __init__(self, include_patterns: list[str] | None = None,
                 exclude_patterns: list[str] | None = None):
        super().__init__()
        self.include_patterns = include_patterns or ["*.cpp", "*.cc", "*.cxx", "*.h", "*.hpp", "*.hxx"]
        self.exclude_patterns = exclude_patterns or [
            "moc_*.cpp", "ui_*.h", "qrc_*.cpp", "*.moc",
            "*_autogen/*", "build/*", "cmake-build-*/*",
            "3rdparty/*", "third_party/*", "vendor/*",
        ]
        # 解析状态
        self._symbols: dict[str, Symbol] = {}
        self._call_edges: list[CallEdge] = []
        self._data_flows: list[DataFlowEdge] = []
        self._type_edges: list[TypeEdge] = []
        self._module_deps: list[ModuleDep] = []
        self._control_flows: list[ControlFlowSummary] = []
        self._hash_map: dict[str, str] = {}
        # ID 计数器
        self._sym_counter = 0
        self._qt_connect_count = 0

    # -----------------------------------------------------------
    # Language setup
    # -----------------------------------------------------------

    def _ensure_language(self):
        if self._parser is not None:
            return

        try:
            import tree_sitter_cpp as tscpp
            from tree_sitter import Language, Parser

            self._lang_module = tscpp
            self._language = Language(tscpp.language())
            self._parser = Parser(self._language)
            logger.info("tree-sitter-cpp loaded successfully")
        except ImportError:
            logger.error(
                "tree-sitter-cpp not installed. "
                "Run: pip install tree-sitter-cpp"
            )
            raise

    # -----------------------------------------------------------
    # Main entry point
    # -----------------------------------------------------------

    def parse_project(self, project_path: Path,
                      file_list: list[Path] | None = None) -> tuple:
        """
        解析整个项目，返回所有 IR 组件。

        如果提供 file_list, 则只解析列表中的文件 (由 HeaderResolver 预筛选)。
        否则自动遍历 project_path 收集文件 (向后兼容)。
        """
        logger.info(f"Parsing project: {project_path}")

        # 重置状态
        self._reset_state()

        # 1. 收集所有需要解析的文件
        if file_list is not None:
            # 使用预筛选的文件列表 (HeaderResolver 已区分项目/外部)
            cpp_files = [f for f in file_list
                        if f.suffix in (".cpp", ".cc", ".cxx", ".h", ".hpp", ".hxx")]
            logger.info(f"Using {len(cpp_files)} pre-resolved files "
                       f"({len([f for f in cpp_files if f.suffix in ('.cpp','.cc','.cxx')])} sources, "
                       f"{len([f for f in cpp_files if f.suffix in ('.h','.hpp','.hxx')])} headers)")
        else:
            cpp_files = self._collect_files(project_path)
            logger.info(f"Found {len(cpp_files)} C++ files to parse")

        # 2. 逐文件解析，提取符号和调用
        from tqdm import tqdm
        for file_path in tqdm(cpp_files, desc="Parsing files"):
            result = self.parse_file(file_path)
            if result.success and result.ast_root is not None:
                self._extract_from_ast(result)
            # 记录模块依赖（#include 关系）
            self._extract_includes(file_path)

        # 3. 跨文件分析
        self._resolve_cross_file_references()

        # 4. 构建 Qt 摘要
        qt_summary = self._build_qt_summary()

        # 5. 构建项目概览
        overview = self._build_overview()

        logger.info(
            f"Extracted {len(self._symbols)} symbols, "
            f"{len(self._call_edges)} call edges, "
            f"{len(self._data_flows)} data flow edges, "
            f"{len(self._module_deps)} module deps"
        )

        return (
            list(self._symbols.values()),
            self._call_edges,
            self._data_flows,
            self._control_flows,
            self._type_edges,
            self._module_deps,
            overview,
            qt_summary,
            self._hash_map,
        )

    # -----------------------------------------------------------
    # File collection
    # -----------------------------------------------------------

    def _collect_files(self, project_path: Path) -> list[Path]:
        """收集需要解析的 C++ 文件"""
        from fnmatch import fnmatch

        files: list[Path] = []
        for ext in [".cpp", ".cc", ".cxx", ".h", ".hpp", ".hxx"]:
            for f in project_path.rglob(f"*{ext}"):
                rel_path = str(f.relative_to(project_path))
                # 检查排除模式
                if any(fnmatch(rel_path, pat) for pat in self.exclude_patterns):
                    continue
                if f.stat().st_size > 1_048_576:  # 跳过 >1MB 的文件
                    continue
                files.append(f)

        return sorted(files)

    # -----------------------------------------------------------
    # AST extraction
    # -----------------------------------------------------------

    def _extract_from_ast(self, result: ParseResult) -> None:
        """从单个文件的 AST 中提取所有信息"""
        root = result.ast_root
        source = result.source_bytes
        file_hash = make_hash(str(result.file_path))

        # 提取类声明 (包括 QObject 派生类)
        classes = self._find_all_of_type(root, ["class_specifier", "struct_specifier"])
        for cls_node in classes:
            self._extract_class(cls_node, source, file_hash, result.file_path)

        # 提取命名空间外的函数
        functions = self._find_all_of_type(root, "function_definition")
        for func_node in functions:
            # 跳过类内部的函数（已在 _extract_class 中处理）
            if not self._is_inside_class(func_node, root):
                self._extract_function(func_node, source, file_hash, result.file_path)

        # 提取全局变量
        globals_decl = self._find_all_of_type(root, "declaration")
        for decl_node in globals_decl:
            self._extract_global_variable(decl_node, source, file_hash, result.file_path)

        # 提取 connect() 调用构建信号-槽调用图
        connect_calls = self._find_all_of_type(root, "call_expression")
        for call_node in connect_calls:
            self._extract_qt_connect(call_node, source, file_hash, result.file_path)

        # 提取控制流 (每个函数)
        for func_node in functions:
            self._extract_control_flow(func_node, file_hash)

    # -----------------------------------------------------------
    # Symbol extraction helpers
    # -----------------------------------------------------------

    def _extract_class(self, node: Any, source: bytes, file_hash: str, file_path: Path) -> None:
        """从类声明节点提取符号"""
        # 类名
        name_node = self._find_child(node, "type_identifier") or \
                    self._find_child(node, "identifier")
        if name_node is None:
            return

        class_name = self._text(name_node, source)
        name_hash = make_hash(class_name)
        self._hash_map[name_hash] = class_name

        sym = self._make_symbol(
            name=class_name,
            name_hash=name_hash,
            kind=SymbolKind.CLASS if node.type == "class_specifier" else SymbolKind.STRUCT,
            node=node,
            file_hash=file_hash,
        )

        # 提取基类
        base_classes = self._find_all_of_type(node, "base_class_clause")
        for bc in base_classes:
            bc_name = self._text(bc, source)
            bc_hash = make_hash(bc_name)
            sym.base_classes.append(bc_hash)
            self._hash_map[bc_hash] = bc_name
            # 类型边: 继承关系
            self._type_edges.append(TypeEdge(
                source_type_hash=name_hash,
                target_type_hash=bc_hash,
                relation="inherits",
            ))

        # 检测 Qt 相关
        if self._has_qt_macro(node, source):
            sym.qt_meta = self._extract_qt_meta(node, source, class_name)
            sym.kind = SymbolKind.CLASS  # Qt 类保持为 CLASS

        # 提取类成员
        body = self._find_child(node, "field_declaration_list")
        if body:
            # 成员函数
            for func_node in self._find_all_of_type(body, "function_definition"):
                self._extract_function(
                    func_node, source, file_hash, file_path,
                    parent_class_hash=name_hash, parent_class_name=class_name,
                )

            # 字段
            for field_decl in self._find_all_of_type(body, "field_declaration"):
                self._extract_field(field_decl, source, file_hash, name_hash)

            # access_specifier 之后的 signal/slot 标记
            self._scan_qt_access_labels(body, source, sym)

        # 检查是否是 QWidget 派生类
        for bc_hash in sym.base_classes:
            if bc_hash in self._hash_map:
                bc_name = self._hash_map[bc_hash]
                if bc_name in ("QWidget", "QMainWindow", "QDialog", "QFrame",
                              "QObject", "QAbstractItemModel", "QAbstractListModel"):
                    if sym.qt_meta is None:
                        sym.qt_meta = QtMetaInfo()
                    sym.qt_meta.has_qobject_macro = True
                    if bc_name != "QObject":
                        sym.qt_meta.is_widget = True

        self._symbols[sym.id] = sym

    def _extract_function(self, node: Any, source: bytes, file_hash: str,
                          file_path: Path, parent_class_hash: str | None = None,
                          parent_class_name: str | None = None) -> Symbol | None:
        """从函数定义节点提取符号"""
        # 函数名
        declarator = self._find_child(node, "function_declarator")
        if declarator is None:
            declarator = self._find_child(node, "declarator")

        name_node = None
        if declarator:
            # 函数名可能是: identifier / field_identifier / qualified_identifier
            name_node = (
                self._find_child(declarator, "identifier") or
                self._find_child(declarator, "field_identifier")
            )
            if name_node is None:
                qual_id = self._find_child(declarator, "qualified_identifier")
                if qual_id:
                    name_node = (
                        self._find_child(qual_id, "identifier") or
                        self._find_child(qual_id, "field_identifier")
                    )
            # 析构函数: ~ClassName
            if name_node is None:
                dtor = self._find_child(declarator, "destructor_name")
                if dtor:
                    name_node = dtor

        if name_node is None:
            return None

        func_name = self._text(name_node, source)
        name_hash = make_hash(func_name)
        self._hash_map[name_hash] = func_name

        # 判断符号类型
        kind = SymbolKind.FUNCTION
        if parent_class_hash:
            if func_name.startswith("~"):
                kind = SymbolKind.DESTRUCTOR
            elif func_name == parent_class_name:
                kind = SymbolKind.CONSTRUCTOR
            else:
                kind = SymbolKind.METHOD

        # 构建签名
        signature = self._extract_signature(declarator or node, source)

        # 检查 Qt signal/slot
        if self._is_qt_signal_or_slot(node, source):
            if signature:
                if self._node_text_contains(node, source, "signals"):
                    signature.is_signal = True
                    kind = SymbolKind.SIGNAL
                else:
                    signature.is_slot = True
                    kind = SymbolKind.SLOT

        # 检查虚函数
        if self._is_virtual(node, source) and signature:
            signature.is_virtual = True

        # 复杂度
        complexity = self._compute_complexity(node, source)

        sym = self._make_symbol(
            name=func_name,
            name_hash=name_hash,
            kind=kind,
            node=node,
            file_hash=file_hash,
            signature=signature,
            complexity=complexity,
            parent_class_hash=parent_class_hash,
        )

        # 提取函数体中的调用
        body = self._find_child(node, "compound_statement") or \
               self._find_child(node, "function_body")
        if body:
            self._extract_calls_from_body(body, source, sym.id, file_hash)

        # 提取函数中的变量和数据流
        self._extract_function_data_flow(node, source, file_hash, sym.id)

        self._symbols[sym.id] = sym
        return sym

    def _extract_field(self, node: Any, source: bytes, file_hash: str,
                       parent_class_hash: str) -> None:
        """提取类成员字段"""
        declarator = self._find_child(node, "field_declarator") or \
                     self._find_child(node, "declarator")
        if declarator is None:
            return

        name_nodes = self._find_all_of_type(declarator, "identifier")
        type_node = self._find_child(node, "type_descriptor") or \
                    self._find_child(node, "type_identifier") or \
                    self._find_child(node, "primitive_type")

        type_str = self._text(type_node, source) if type_node else "unknown"

        for name_node in name_nodes:
            field_name = self._text(name_node, source)
            name_hash = make_hash(field_name)
            self._hash_map[name_hash] = field_name

            sym = self._make_symbol(
                name=field_name,
                name_hash=name_hash,
                kind=SymbolKind.FIELD,
                node=node,
                file_hash=file_hash,
                parent_class_hash=parent_class_hash,
            )
            self._symbols[sym.id] = sym

            # 类型边: 包含关系
            type_hash = make_hash(type_str)
            self._hash_map[type_hash] = type_str
            self._type_edges.append(TypeEdge(
                source_type_hash=parent_class_hash,
                target_type_hash=type_hash,
                relation="has_field",
            ))

    def _extract_global_variable(self, node: Any, source: bytes,
                                  file_hash: str, file_path: Path) -> None:
        """提取全局变量"""
        declarator = self._find_child(node, "declarator")
        if declarator is None:
            return

        name_node = self._find_child(declarator, "identifier") or \
                     self._find_child(declarator, "field_identifier")
        if name_node is None:
            return

        var_name = self._text(name_node, source)
        name_hash = make_hash(var_name)
        self._hash_map[name_hash] = var_name

        sym = self._make_symbol(
            name=var_name,
            name_hash=name_hash,
            kind=SymbolKind.VARIABLE,
            node=node,
            file_hash=file_hash,
        )
        self._symbols[sym.id] = sym

    # -----------------------------------------------------------
    # Call extraction
    # -----------------------------------------------------------

    def _extract_calls_from_body(self, body_node: Any, source: bytes,
                                  caller_id: str, file_hash: str) -> None:
        """从函数体中提取所有调用"""
        call_exprs = self._find_all_of_type(body_node, "call_expression")

        for call_node in call_exprs:
            func_node = self._find_child(call_node, "identifier") or \
                        self._find_child(call_node, "field_identifier") or \
                        self._find_child(call_node, "qualified_identifier") or \
                        self._find_child(call_node, "field_expression")

            if func_node is None:
                continue

            callee_name = self._text(func_node, source)
            # 跳过常见非函数调用
            if callee_name in ("if", "while", "for", "switch", "return", "sizeof",
                              "new", "delete", "static_cast", "dynamic_cast",
                              "reinterpret_cast", "const_cast"):
                continue

            callee_hash = make_hash(callee_name)
            self._hash_map[callee_hash] = callee_name

            call_type = CallType.STATIC
            # 检查是否是虚函数调用 (通过指针/引用调用)
            if "->" in self._text(call_node, source) or \
               self._node_text_contains(call_node, source, "."):
                # 通过对象调用，可能是虚函数
                call_type = CallType.VIRTUAL  # 保守标记

            self._call_edges.append(CallEdge(
                caller=caller_id,
                callee=callee_hash,  # 注意: callee 可能是哈希而非 symbol ID
                call_type=call_type,
                location=SourceLocation(
                    file_hash=file_hash,
                    line_start=call_node.start_point[0] + 1,
                    line_end=call_node.end_point[0] + 1,
                ),
            ))

    def _extract_qt_connect(self, node: Any, source: bytes,
                             file_hash: str, file_path: Path) -> None:
        """提取 Qt connect() 调用并构建信号-槽调用边"""
        text = self._text(node, source) if hasattr(node, "text") else ""
        text = text[:200] if len(text) > 200 else text

        if "connect" not in text and "disconnect" not in text:
            return
        if "SIGNAL" not in text and "SLOT" not in text and "::" not in text:
            return

        # 解析 connect 调用
        from .qt_patterns import extract_qt_connect_from_ast
        conn = extract_qt_connect_from_ast(node, source)
        if conn is None or (not conn.signal and not conn.slot):
            return

        signal_hash = make_hash(conn.signal)
        slot_hash = make_hash(conn.slot)
        if conn.signal:
            self._hash_map[signal_hash] = conn.signal
        if conn.slot:
            self._hash_map[slot_hash] = conn.slot

        # 构建信号-槽调用边
        sender_hash = make_hash(conn.sender) if conn.sender else signal_hash
        receiver_hash = make_hash(conn.receiver) if conn.receiver else slot_hash

        self._call_edges.append(CallEdge(
            caller=f"qt_signal:{sender_hash}",
            callee=f"qt_slot:{receiver_hash}",
            call_type=CallType.SIGNAL_SLOT,
            is_qt_connect=True,
            connection_type=conn.connection_type,
            location=SourceLocation(
                file_hash=file_hash,
                line_start=node.start_point[0] + 1,
                line_end=node.end_point[0] + 1,
            ),
        ))
        self._qt_connect_count += 1

    # -----------------------------------------------------------
    # Data Flow extraction
    # -----------------------------------------------------------

    def _extract_function_data_flow(self, func_node: Any, source: bytes,
                                     file_hash: str, func_id: str) -> None:
        """提取函数内变量的 define-use 链"""
        # 查找所有变量声明
        declarations = self._find_all_of_type(func_node, "declaration")
        for decl in declarations:
            declarator = self._find_child(decl, "declarator") or \
                         self._find_child(decl, "init_declarator")
            if declarator is None:
                continue

            name_node = self._find_child(declarator, "identifier")
            if name_node is None:
                continue

            var_name = self._text(name_node, source)
            var_hash = make_hash(var_name)

            # 查找同一函数内对该变量的所有引用
            body = self._find_child(func_node, "compound_statement")
            if body is None:
                continue

            uses = self._find_all_identifiers_with_name(body, var_name, source)

            if uses:
                self._data_flows.append(DataFlowEdge(
                    var_hash=var_hash,
                    type=TypeInfo(name_hash=make_hash("auto")),
                    scope=VariableScope.LOCAL,
                    defined_at=SourceLocation(
                        file_hash=file_hash,
                        line_start=decl.start_point[0] + 1,
                        line_end=decl.end_point[0] + 1,
                    ),
                    used_at=[
                        SourceLocation(
                            file_hash=file_hash,
                            line_start=u.start_point[0] + 1,
                            line_end=u.end_point[0] + 1,
                        )
                        for u in uses[1:]  # 第一个是定义
                    ],
                ))

    # -----------------------------------------------------------
    # Control Flow extraction
    # -----------------------------------------------------------

    def _extract_control_flow(self, func_node: Any, file_hash: str) -> None:
        """提取函数的控制流摘要"""
        # 找到对应的 symbol
        declarator = self._find_child(func_node, "function_declarator") or \
                     self._find_child(func_node, "declarator")
        if declarator is None:
            return

        name_node = self._find_child(declarator, "identifier")
        if name_node is None:
            return

        func_name = self._text(name_node, b"")  # 不关心具体内容，只用哈希
        name_hash = make_hash(func_name)

        # 查找对应的 symbol ID
        sym_id = None
        for sym in self._symbols.values():
            if sym.name_hash == name_hash and sym.location.file_hash == file_hash:
                sym_id = sym.id
                break

        if sym_id is None:
            return

        body = self._find_child(func_node, "compound_statement")
        if body is None:
            return

        # 计数
        branches = self._find_all_of_type(body, "if_statement")
        loops = self._find_all_of_type(body, "for_statement") + \
                self._find_all_of_type(body, "while_statement") + \
                self._find_all_of_type(body, "do_statement")
        switches = self._find_all_of_type(body, "switch_statement")

        # 估计基本块数 (简化: 1 + 分支数 + 循环数)
        bb_count = 1 + len(branches) + len(loops) * 2 + len(switches)

        cf = ControlFlowSummary(
            symbol_id=sym_id,
            basic_block_count=bb_count,
            edge_count=bb_count * 2 - 1,  # 粗略估计
            branch_points=len(branches) + len(switches),
            loop_count=len(loops),
            branches=[],
        )
        self._control_flows.append(cf)

    # -----------------------------------------------------------
    # Include extraction (module deps)
    # -----------------------------------------------------------

    def _extract_includes(self, file_path: Path) -> None:
        """提取 #include 依赖"""
        file_hash = make_hash(str(file_path))
        try:
            content = file_path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            return

        for line in content.split("\n"):
            line = line.strip()
            if line.startswith("#include"):
                # 提取 include 路径
                match = re.search(r'[<"]([^>"]+)[>"]', line)
                if match:
                    include_path = match.group(1)
                    include_hash = make_hash(include_path)
                    self._hash_map[include_hash] = include_path

                    self._module_deps.append(ModuleDep(
                        source_file_hash=file_hash,
                        target_file_hash=include_hash,
                        dep_type="include",
                        is_qt=is_qt_include(include_path),
                    ))

    # -----------------------------------------------------------
    # Cross-file resolution
    # -----------------------------------------------------------

    def _resolve_cross_file_references(self) -> None:
        """跨文件符号解析: 尝试将调用图中的哈希匹配到已知符号"""
        # 构建 name_hash → symbol_id 映射
        hash_to_id: dict[str, list[str]] = {}
        for sym in self._symbols.values():
            if sym.name_hash not in hash_to_id:
                hash_to_id[sym.name_hash] = []
            hash_to_id[sym.name_hash].append(sym.id)

        # 更新调用边: 将 callee 哈希替换为具体的 symbol ID
        for edge in self._call_edges:
            if edge.callee.startswith("sym_"):
                continue  # 已解析
            if edge.callee in hash_to_id:
                # 如果有多个同名符号，选择第一个（可能需要更精确的重载解析）
                edge.callee = hash_to_id[edge.callee][0]

    # -----------------------------------------------------------
    # Summary building
    # -----------------------------------------------------------

    def _build_overview(self) -> ProjectOverview:
        symbols = list(self._symbols.values())
        func_symbols = [
            s for s in symbols
            if s.kind in (SymbolKind.FUNCTION, SymbolKind.METHOD,
                         SymbolKind.CONSTRUCTOR, SymbolKind.DESTRUCTOR,
                         SymbolKind.SIGNAL, SymbolKind.SLOT)
        ]
        class_symbols = [s for s in symbols if s.kind in (SymbolKind.CLASS, SymbolKind.STRUCT)]

        # 复杂度分布
        cc_dist: dict[str, int] = {"1-5": 0, "6-10": 0, "11-20": 0, "21-50": 0, "51+": 0}
        for s in func_symbols:
            if s.complexity:
                cc = s.complexity.cyclomatic
                if cc <= 5:
                    cc_dist["1-5"] += 1
                elif cc <= 10:
                    cc_dist["6-10"] += 1
                elif cc <= 20:
                    cc_dist["11-20"] += 1
                elif cc <= 50:
                    cc_dist["21-50"] += 1
                else:
                    cc_dist["51+"] += 1

        total_loc = sum(s.complexity.loc for s in func_symbols if s.complexity)

        return ProjectOverview(
            language="cpp",
            framework="qt" if self._qt_connect_count > 0 else None,
            file_count=len(set(s.location.file_hash for s in symbols)),
            total_loc=total_loc,
            symbol_count=len(symbols),
            function_count=len(func_symbols),
            class_count=len(class_symbols),
            complexity_distribution=cc_dist,
            qt_signal_count=sum(1 for s in symbols if s.kind == SymbolKind.SIGNAL),
            qt_slot_count=sum(1 for s in symbols if s.kind == SymbolKind.SLOT),
            qobject_class_count=sum(1 for s in symbols
                                   if s.qt_meta and s.qt_meta.has_qobject_macro),
            ui_file_count=0,
            qml_file_count=0,
        )

    def _build_qt_summary(self) -> QtProjectSummary | None:
        if self._qt_connect_count == 0:
            # 再检查是否有任何 Qt 相关符号
            has_qt = any(
                s.qt_meta is not None or
                (s.signature and (s.signature.is_signal or s.signature.is_slot))
                for s in self._symbols.values()
            )
            if not has_qt:
                return None

        qobject_count = sum(1 for s in self._symbols.values()
                          if s.qt_meta and s.qt_meta.has_qobject_macro)

        return QtProjectSummary(
            is_qt_project=True,
            qt_major_version=None,  # 需要从 .pro/CMakeLists.txt 分析
            used_modules=self._detect_qt_modules(),
            total_connections=self._qt_connect_count,
            qobject_classes=qobject_count,
            ui_files=0,
            qml_files=0,
        )

    def _detect_qt_modules(self) -> list[str]:
        """检测项目使用的 Qt 模块"""
        modules: set[str] = set()
        for dep in self._module_deps:
            if dep.is_qt:
                target = self._hash_map.get(dep.target_file_hash, "")
                # 从 include 路径推断模块: <QWidget> → QtWidgets
                if target.startswith("Q"):
                    for mod in ["Widgets", "Core", "Gui", "Network", "Sql",
                               "Xml", "OpenGL", "Multimedia", "WebKit",
                               "Quick", "Qml", "Charts", "SerialPort",
                               "Bluetooth", "PrintSupport", "Concurrent"]:
                        if target.startswith(f"Q{mod[0]}") and mod.lower() in target.lower():
                            modules.add(f"Qt{mod}")
                            break
                    else:
                        modules.add("QtCore")  # 默认
        return sorted(modules) if modules else ["QtCore", "QtGui", "QtWidgets"]

    # -----------------------------------------------------------
    # Helpers
    # -----------------------------------------------------------

    def _reset_state(self):
        self._symbols.clear()
        self._call_edges.clear()
        self._data_flows.clear()
        self._type_edges.clear()
        self._module_deps.clear()
        self._control_flows.clear()
        self._hash_map.clear()
        self._sym_counter = 0
        self._qt_connect_count = 0

    def _next_sym_id(self) -> str:
        self._sym_counter += 1
        return f"sym_{self._sym_counter:04d}"

    def _make_symbol(self, name: str, name_hash: str, kind: SymbolKind,
                     node: Any, file_hash: str,
                     signature: FunctionSignature | None = None,
                     complexity: ComplexityMetrics | None = None,
                     parent_class_hash: str | None = None) -> Symbol:
        return Symbol(
            id=self._next_sym_id(),
            kind=kind,
            name_hash=name_hash,
            location=SourceLocation(
                file_hash=file_hash,
                line_start=node.start_point[0] + 1,
                line_end=node.end_point[0] + 1,
                column_start=node.start_point[1],
                column_end=node.end_point[1],
            ),
            signature=signature,
            complexity=complexity,
            parent_class_hash=parent_class_hash,
        )

    def _extract_signature(self, declarator: Any, source: bytes) -> FunctionSignature | None:
        """提取函数签名"""
        params_node = self._find_child(declarator, "parameter_list")
        if params_node is None:
            return FunctionSignature()

        params = []
        param_decls = self._find_all_of_type(params_node, "parameter_declaration")
        for i, pd in enumerate(param_decls):
            name_node = self._find_child(pd, "identifier")
            type_node = self._find_child(pd, "type_descriptor") or \
                        self._find_child(pd, "type_identifier") or \
                        self._find_child(pd, "primitive_type")

            param_name = self._text(name_node, source) if name_node else f"param_{i}"
            type_str = self._text(type_node, source) if type_node else "auto"

            name_hash = make_hash(param_name)
            type_hash = make_hash(type_str)
            self._hash_map[name_hash] = param_name
            self._hash_map[type_hash] = type_str

            params.append(ParamInfo(
                name_hash=name_hash,
                type=TypeInfo(
                    name_hash=type_hash,
                    base_type=type_str,
                    is_pointer="*" in self._text(pd, source),
                    is_reference="&" in self._text(pd, source),
                    is_const="const" in self._text(pd, source).lower(),
                    is_qt_type=type_str.startswith("Q"),
                ),
                has_default="=" in self._text(pd, source),
                index=i,
            ))

        return FunctionSignature(params=params)

    def _compute_complexity(self, node: Any, source: bytes) -> ComplexityMetrics:
        """计算圈复杂度和其他指标"""
        text = self._text(node, source) if source else ""

        # 圈复杂度: 1 (基础) + 每个分支点
        cc = 1
        branch_types = ["if_statement", "for_statement", "while_statement",
                       "do_statement", "case_statement", "conditional_expression",
                       "&&", "||"]
        for bt in branch_types:
            cc += len(self._find_all_of_type(node, bt))

        # 代码行数
        lines = text.split("\n")
        loc = sum(1 for l in lines if l.strip() and not l.strip().startswith("//")
                 and not l.strip().startswith("/*") and not l.strip().startswith("*"))

        # 参数数量（从签名中估算）
        params = self._find_child(node, "parameter_list")
        param_count = len(self._find_all_of_type(params, "parameter_declaration")) if params else 0

        # 嵌套深度
        nesting = self._max_nesting_depth(node)

        return ComplexityMetrics(
            cyclomatic=cc,
            cognitive=0,  # 认知复杂度需要更复杂的分析
            loc=loc,
            param_count=param_count,
            nesting_depth=nesting,
        )

    def _max_nesting_depth(self, node: Any) -> int:
        """计算最大嵌套深度"""
        if node is None:
            return 0
        depth = 1 if node.type == "compound_statement" else 0
        max_child_depth = 0
        for child in node.children:
            max_child_depth = max(max_child_depth, self._max_nesting_depth(child))
        return depth + max_child_depth

    def _extract_qt_meta(self, class_node: Any, source: bytes,
                         class_name: str) -> QtMetaInfo:
        """提取 Qt 元对象信息"""
        meta = QtMetaInfo(has_qobject_macro=True)

        # 扫描类体中的 signals/slots
        body = self._find_child(class_node, "field_declaration_list")
        if body is None:
            return meta

        current_section = None  # "signals" / "slots"
        for child in body.children:
            if child.type == "access_specifier":
                label = self._text(child, source)
                if "signal" in label.lower():
                    current_section = "signals"
                elif "slot" in label.lower():
                    current_section = "slots"
                else:
                    current_section = None

            elif child.type == "function_definition" and current_section:
                declarator = self._find_child(child, "function_declarator")
                if declarator:
                    name_node = self._find_child(declarator, "identifier")
                    if name_node:
                        name = self._text(name_node, source)
                        name_hash = make_hash(name)
                        if current_section == "signals":
                            meta.signals.append(name_hash)
                        else:
                            meta.slots.append(name_hash)
                        self._hash_map[name_hash] = name

        # 提取 Q_PROPERTY
        prop_calls = self._find_all_of_type(body, "call_expression")
        for pc in prop_calls:
            func = self._find_child(pc, "identifier")
            if func and self._text(func, source) == "Q_PROPERTY":
                prop_info = self._extract_q_property(pc, source)
                if prop_info:
                    meta.properties.append(prop_info)

        return meta

    def _extract_q_property(self, node: Any, source: bytes) -> QtPropertyInfo | None:
        """提取单个 Q_PROPERTY 定义"""
        text = self._text(node, source)
        import re

        type_match = re.search(r'Q_PROPERTY\s*\(\s*(\w+(?:<[^>]+>)?)\s+(\w+)', text)
        if not type_match:
            return None

        type_name = type_match.group(1)
        prop_name = type_match.group(2)

        read_match = re.search(r'READ\s+(\w+)', text)
        write_match = re.search(r'WRITE\s+(\w+)', text)
        notify_match = re.search(r'NOTIFY\s+(\w+)', text)

        return QtPropertyInfo(
            name_hash=make_hash(prop_name),
            type=TypeInfo(name_hash=make_hash(type_name), base_type=type_name),
            read_func_hash=make_hash(read_match.group(1)) if read_match else None,
            write_func_hash=make_hash(write_match.group(1)) if write_match else None,
            notify_signal_hash=make_hash(notify_match.group(1)) if notify_match else None,
        )

    def _has_qt_macro(self, class_node: Any, source: bytes) -> bool:
        """检查类是否包含 Q_OBJECT 等 Qt 宏"""
        text = self._text(class_node, source)
        return any(macro in text for macro in ["Q_OBJECT", "Q_GADGET", "Q_NAMESPACE"])

    def _is_virtual(self, node: Any, source: bytes) -> bool:
        """检查函数是否是虚函数"""
        # 检查函数前是否有 virtual 关键字
        text_before = self._text(node, source)[:50]  # 前 50 个字符
        return "virtual" in text_before

    def _is_qt_signal_or_slot(self, node: Any, source: bytes) -> bool:
        """检查函数是否在 signals: 或 slots: 区域内定义"""
        parent = node.parent
        if parent is None:
            return False
        # 检查前面的兄弟节点中的 access_specifier
        saw_signal_slot = False
        for sibling in parent.children:
            if sibling == node:
                break
            if sibling.type == "access_specifier":
                label = self._text(sibling, source).lower()
                if "signal" in label or "slot" in label:
                    saw_signal_slot = True
        return saw_signal_slot

    def _is_inside_class(self, func_node: Any, root: Any) -> bool:
        """检查函数是否在类内部定义"""
        parent = func_node.parent
        while parent is not None:
            if parent.type in ("class_specifier", "struct_specifier"):
                return True
            if parent == root:
                break
            parent = parent.parent
        return False

    def _text(self, node: Any, source: bytes) -> str:
        """安全地从节点提取文本"""
        if node is None:
            return ""
        if hasattr(node, "text"):
            try:
                return node.text.decode("utf-8", errors="replace")
            except Exception:
                pass
        try:
            return source[node.start_byte:node.end_byte].decode("utf-8", errors="replace")
        except Exception:
            return ""

    def _node_text_contains(self, node: Any, source: bytes, substr: str) -> bool:
        return substr in self._text(node, source)

    def _find_child(self, node: Any, child_type: str) -> Any | None:
        """查找第一个指定类型的子节点"""
        if node is None:
            return None
        for child in node.children:
            if child.type == child_type:
                return child
        return None

    def _find_all_of_type(self, node: Any, kind: str) -> list[Any]:
        """递归查找所有指定类型的节点"""
        if node is None:
            return []
        results: list[Any] = []
        if isinstance(kind, list):
            kind_set = set(kind)
            if node.type in kind_set:
                results.append(node)
        else:
            if node.type == kind:
                results.append(node)
        for child in node.children:
            results.extend(self._find_all_of_type(child, kind))
        return results

    def _find_all_identifiers_with_name(self, node: Any, name: str,
                                         source: bytes) -> list[Any]:
        """查找所有引用指定变量名的 identifier 节点"""
        results: list[Any] = []
        for child in self._find_all_of_type(node, "identifier"):
            if self._text(child, source) == name:
                results.append(child)
        return results

    def _scan_qt_access_labels(self, body: Any, source: bytes, sym: Symbol) -> None:
        """扫描 Qt access_specifier 标签 (signals:/slots:)"""
        for child in body.children:
            if child.type == "access_specifier":
                label = self._text(child, source)
                if "signal" in label.lower():
                    if sym.qt_meta is None:
                        sym.qt_meta = QtMetaInfo(has_qobject_macro=True)
                elif "slot" in label.lower():
                    if sym.qt_meta is None:
                        sym.qt_meta = QtMetaInfo(has_qobject_macro=True)
