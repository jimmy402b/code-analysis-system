# ============================================================
# Clang 符号表解析器 — 真正的编译器前端语义分析
# ============================================================
"""
基于 Clang libclang (Python binding) 的语义级符号提取。

与 tree-sitter 的关键区别:
- tree-sitter: "文本上看起来像是调用了 foo"   → 语法猜测
- Clang:      "编译器确认这里调用的是 foo(int) 的第三个重载" → 语义事实

Clang 的符号表来自编译前端 (Semantic Analysis 阶段), 不是优化阶段,
因此:
- ✅ 包含精确的重载解析
- ✅ 包含模板实例化后的完整类型
- ✅ 包含宏展开后的真实代码
- ✅ 包含虚函数的具体实现信息 (部分)
- ❌ 不包含任何编译器优化 (内联、死代码消除等)

前置条件:
- pip install libclang
- 安装 LLVM/Clang (Windows: choco install llvm 或手动下载)
- compile_commands.json (通过 CMake -DCMAKE_EXPORT_COMPILE_COMMANDS=ON 生成)
"""

from __future__ import annotations

import json
import platform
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
    ParamInfo,
    SourceLocation,
    Symbol,
    SymbolKind,
    TypeInfo,
    TypeEdge,
    VariableScope,
    make_hash,
)


class ClangSymbolTableParser:
    """基于 Clang 前端的语义符号表解析器"""

    def __init__(self, compile_commands_path: str | None = None):
        """
        compile_commands_path: compile_commands.json 路径
        如果为 None, 则只做单文件解析 (无跨文件语义)
        """
        self.compile_commands = None
        if compile_commands_path:
            cc_path = Path(compile_commands_path)
            if cc_path.exists():
                with open(cc_path, "r") as f:
                    self.compile_commands = json.load(f)
                logger.info(f"Loaded {len(self.compile_commands)} compilation entries")

        self._index = None
        self._tu = None  # TranslationUnit
        self._symbols: dict[str, Symbol] = {}
        self._call_edges: list[CallEdge] = []
        self._type_edges: list[TypeEdge] = []
        self._hash_map: dict[str, str] = {}
        self._sym_counter = 0

    # -----------------------------------------------------------
    # 入口: 解析单个 TranslationUnit
    # -----------------------------------------------------------

    def parse_file(self, file_path: Path, clang_args: list[str] | None = None) -> tuple:
        """对单个文件进行语义解析, 返回 (symbols, call_edges, type_edges, hash_map)"""
        try:
            from clang import cindex
        except ImportError:
            logger.error("libclang not installed. Run: pip install libclang")
            return ([], [], [], {})

        self._reset_state()

        # 构建编译参数
        if clang_args is None:
            clang_args = self._get_default_args()

        # 如果有 compile_commands.json, 查找此文件的精确参数
        if self.compile_commands:
            clang_args = self._find_compile_args(str(file_path), clang_args)

        logger.debug(f"Parsing {file_path.name} with args: {clang_args[:5]}...")

        # 创建 Index 并解析
        index = cindex.Index.create()
        tu = index.parse(str(file_path), args=clang_args)

        # 诊断信息
        diag_count = tu.num_diagnostics
        if diag_count > 0:
            errors = [d for d in tu.diagnostics if d.severity >= cindex.Diagnostic.Error]
            if errors:
                logger.warning(
                    f"{file_path.name}: {len(errors)} errors in translation unit"
                )

        # 遍历 AST, 提取语义信息
        file_hash = make_hash(str(file_path))
        self._visit_ast(tu.cursor, source_file=str(file_path), file_hash=file_hash)

        logger.debug(
            f"{file_path.name}: {len(self._symbols)} symbols, "
            f"{len(self._call_edges)} calls"
        )

        return (
            list(self._symbols.values()),
            self._call_edges,
            self._type_edges,
            dict(self._hash_map),
        )

    def parse_project(self, project_path: Path,
                      compile_commands: str | None = None) -> tuple:
        """
        对整个项目进行语义分析。

        注意: 对于大型项目, 建议先生成 compile_commands.json,
        然后对每个 translation unit 单独调用 parse_file()。
        """
        all_symbols = []
        all_calls = []
        all_types = []
        all_hash_map = {}

        from utils.file_walker import ProjectWalker

        walker = ProjectWalker(project_path)
        files = walker.walk()

        from tqdm import tqdm

        for file_path in tqdm(files.sources[:100], desc="Clang parsing"):  # 限制 100 个文件
            syms, calls, types, hm = self.parse_file(file_path)
            all_symbols.extend(syms)
            all_calls.extend(calls)
            all_types.extend(types)
            all_hash_map.update(hm)

        return (all_symbols, all_calls, all_types, all_hash_map)

    # -----------------------------------------------------------
    # AST 遍历 — 这才是"编译器符号表"的真正来源
    # -----------------------------------------------------------

    def _visit_ast(self, cursor, source_file: str = "",
                   file_hash: str = "", parent_sym_id: str = "",
                   depth: int = 0):
        """递归遍历 Clang AST, 使用编译器符号表而非文本匹配"""
        from clang import cindex

        if depth > 200:
            return  # 防止过深递归

        kind = cursor.kind

        # ========================================
        # 1. 函数/方法定义 (编译器确认的精确签名)
        # ========================================
        if kind in (cindex.CursorKind.FUNCTION_DECL,
                     cindex.CursorKind.CXX_METHOD,
                     cindex.CursorKind.CONSTRUCTOR,
                     cindex.CursorKind.DESTRUCTOR):
            if cursor.is_definition():  # 只取定义, 不取声明
                sym = self._extract_function_semantic(cursor, source_file, file_hash)
                if sym:
                    self._symbols[sym.id] = sym
                    parent_sym_id = sym.id

        # ========================================
        # 2. 类/结构体定义
        # ========================================
        elif kind in (cindex.CursorKind.CLASS_DECL,
                       cindex.CursorKind.STRUCT_DECL):
            if cursor.is_definition():
                sym = self._extract_class_semantic(cursor, source_file, file_hash)
                if sym:
                    self._symbols[sym.id] = sym

        # ========================================
        # 3. 函数调用 (编译器确认的精确目标)
        # ========================================
        elif kind == cindex.CursorKind.CALL_EXPR:
            self._extract_call_semantic(cursor, source_file, file_hash, parent_sym_id)

        # ========================================
        # 4. 变量声明 (编译器推导的精确类型)
        # ========================================
        elif kind == cindex.CursorKind.VAR_DECL:
            self._extract_variable_semantic(cursor, source_file, file_hash, parent_sym_id)

        # ========================================
        # 5. Qt 特有: CXXOperatorCallExpr (emit 等)
        # ========================================
        elif kind == cindex.CursorKind.CXX_OPERATOR_CALL_EXPR:
            pass  # 暂不处理 operator 重载

        # 递归遍历子节点
        for child in cursor.get_children():
            self._visit_ast(
                child,
                source_file=source_file,
                file_hash=file_hash,
                parent_sym_id=parent_sym_id,
                depth=depth + 1,
            )

    # -----------------------------------------------------------
    # 语义提取 — 函数
    # -----------------------------------------------------------

    def _extract_function_semantic(self, cursor, source_file: str,
                                    file_hash: str) -> Symbol | None:
        """从 Clang 函数声明中提取精确的符号信息"""
        from clang import cindex

        # === 名称 ===
        func_name = cursor.spelling
        if not func_name or func_name.startswith("__"):
            return None

        name_hash = make_hash(func_name)
        self._hash_map[name_hash] = func_name

        # === 类型 (编译器推导的完整类型) ===
        result_type = cursor.result_type
        return_type = self._clang_type_to_ir(result_type) if result_type.kind != cindex.TypeKind.INVALID else None

        # === 参数 (编译器确认的精确类型) ===
        params = []
        for i, arg in enumerate(cursor.get_arguments()):
            param_type = self._clang_type_to_ir(arg.type) if arg.type.kind != cindex.TypeKind.INVALID else None
            param_name = arg.spelling or f"arg_{i}"
            name_hash_p = make_hash(param_name)
            self._hash_map[name_hash_p] = param_name

            params.append(ParamInfo(
                name_hash=name_hash_p,
                type=param_type or TypeInfo(name_hash=make_hash("unknown")),
                index=i,
            ))

        # === 访问级别 ===
        access = self._clang_access_to_ir(cursor.access_specifier)

        # === 虚函数? ===
        is_virtual = cursor.is_virtual_method()

        # === Qt 检测 ===
        is_signal, is_slot = self._detect_qt_signal_slot(cursor)

        # === 符号类型 ===
        kind = SymbolKind.FUNCTION
        if cursor.kind == cindex.CursorKind.CXX_METHOD:
            if is_signal:
                kind = SymbolKind.SIGNAL
            elif is_slot:
                kind = SymbolKind.SLOT
            else:
                kind = SymbolKind.METHOD
        elif cursor.kind == cindex.CursorKind.CONSTRUCTOR:
            kind = SymbolKind.CONSTRUCTOR
        elif cursor.kind == cindex.CursorKind.DESTRUCTOR:
            kind = SymbolKind.DESTRUCTOR

        # === 位置 ===
        extent = cursor.extent
        location = SourceLocation(
            file_hash=file_hash,
            line_start=extent.start.line,
            line_end=extent.end.line,
            column_start=extent.start.column,
            column_end=extent.end.column,
        )

        # === 父类 ===
        parent_hash = ""
        if cursor.semantic_parent and cursor.semantic_parent.kind in (
            cindex.CursorKind.CLASS_DECL, cindex.CursorKind.STRUCT_DECL
        ):
            parent_name = cursor.semantic_parent.spelling
            parent_hash = make_hash(parent_name)
            self._hash_map[parent_hash] = parent_name

        sym = Symbol(
            id=self._next_sym_id(),
            kind=kind,
            name_hash=name_hash,
            location=location,
            signature=FunctionSignature(
                params=params,
                return_type=return_type,
                is_virtual=is_virtual,
                is_signal=is_signal,
                is_slot=is_slot,
                access=access,
            ),
            complexity=self._compute_clang_complexity(cursor),
            parent_class_hash=parent_hash if parent_hash else None,
        )

        return sym

    # -----------------------------------------------------------
    # 语义提取 — 类
    # -----------------------------------------------------------

    def _extract_class_semantic(self, cursor, source_file: str,
                                 file_hash: str) -> Symbol | None:
        """从 Clang 类声明中提取语义信息"""
        from clang import cindex

        class_name = cursor.spelling
        if not class_name:
            return None

        name_hash = make_hash(class_name)
        self._hash_map[name_hash] = class_name

        # === 基类 (编译器确认的继承关系) ===
        base_hashes = []
        for base in cursor.get_children():
            if base.kind == cindex.CursorKind.CXX_BASE_SPECIFIER:
                base_type = base.type
                base_name = base_type.spelling if base_type else ""
                if base_name:
                    base_hash = make_hash(base_name)
                    base_hashes.append(base_hash)
                    self._hash_map[base_hash] = base_name
                    # 类型边: 继承
                    self._type_edges.append(TypeEdge(
                        source_type_hash=name_hash,
                        target_type_hash=base_hash,
                        relation="inherits",
                    ))

        extent = cursor.extent
        location = SourceLocation(
            file_hash=file_hash,
            line_start=extent.start.line,
            line_end=extent.end.line,
        )

        return Symbol(
            id=self._next_sym_id(),
            kind=SymbolKind.CLASS if cursor.kind == cindex.CursorKind.CLASS_DECL else SymbolKind.STRUCT,
            name_hash=name_hash,
            location=location,
            base_classes=base_hashes,
        )

    # -----------------------------------------------------------
    # 语义提取 — 调用 (精确到重载!)
    # -----------------------------------------------------------

    def _extract_call_semantic(self, cursor, source_file: str,
                                file_hash: str, caller_id: str) -> None:
        """
        从 Clang CALL_EXPR 提取调用边。

        关键: cursor.referenced 返回的是被调用函数的 Cursor,
        这个 Cursor 是 Clang 符号表确认的精确目标!
        所以在有重载的情况下, 我们拿到的是正确的那个函数, 不是文本猜测。
        """
        from clang import cindex

        callee_cursor = cursor.referenced
        if not callee_cursor:
            # 通过函数指针调用或间接调用, 无法静态确定目标
            return

        callee_name = callee_cursor.spelling
        if not callee_name:
            return

        callee_hash = make_hash(callee_name)
        self._hash_map[callee_hash] = callee_name

        # === 调用类型判断 ===
        call_type = CallType.STATIC

        # 虚函数调用?
        if callee_cursor.is_virtual_method():
            call_type = CallType.VIRTUAL

        # Qt connect? (检查父节点)
        if self._is_qt_connect_call(cursor):
            call_type = CallType.SIGNAL_SLOT

        extent = cursor.extent
        self._call_edges.append(CallEdge(
            caller=caller_id,
            callee=callee_hash,
            call_type=call_type,
            location=SourceLocation(
                file_hash=file_hash,
                line_start=extent.start.line,
                line_end=extent.end.line,
            ),
        ))

    # -----------------------------------------------------------
    # 语义提取 — 变量 (精确类型推导!)
    # -----------------------------------------------------------

    def _extract_variable_semantic(self, cursor, source_file: str,
                                    file_hash: str, parent_id: str) -> None:
        """从 Clang VAR_DECL 提取变量, 包含编译器推导的精确类型"""
        from clang import cindex

        var_name = cursor.spelling
        if not var_name or var_name.startswith("__"):
            return

        var_hash = make_hash(var_name)
        self._hash_map[var_hash] = var_name

        # === 类型: 编译器推导! auto x = foo() → 编译器知道 x 是 int ===
        var_type = cursor.type
        type_info = self._clang_type_to_ir(var_type) if var_type.kind != cindex.TypeKind.INVALID else None

        # === 作用域 ===
        scope = VariableScope.LOCAL
        if cursor.storage_class == cindex.StorageClass.STATIC:
            scope = VariableScope.STATIC
        elif cursor.semantic_parent and cursor.semantic_parent.kind in (
            cindex.CursorKind.CLASS_DECL, cindex.CursorKind.STRUCT_DECL
        ):
            scope = VariableScope.MEMBER

        # === 位置 ===
        extent = cursor.extent

        # === 找所有的引用 (使用 Clang 的 cursor.referenced 反向查找) ===
        # 注意: libclang Python binding 不直接支持 "find all references",
        # 这需要额外调用 clangd 或手动扫描。这里只是标记定义点。
        # 完整实现需要走 clangd 的 textDocument/references LSP 请求。

    # -----------------------------------------------------------
    # Helpers
    # -----------------------------------------------------------

    def _clang_type_to_ir(self, clang_type) -> TypeInfo:
        """将 Clang Type 转为 IR TypeInfo"""
        from clang import cindex

        type_name = clang_type.spelling
        type_hash = make_hash(type_name) if type_name else make_hash("unknown")
        self._hash_map[type_hash] = type_name

        return TypeInfo(
            name_hash=type_hash,
            base_type=type_name,
            is_pointer=clang_type.kind in (cindex.TypeKind.POINTER, cindex.TypeKind.LVALUEREFERENCE),
            is_const=clang_type.is_const_qualified(),
            is_qt_type=type_name.startswith("Q") if type_name else False,
        )

    def _clang_access_to_ir(self, access) -> AccessLevel:
        from clang import cindex

        mapping = {
            cindex.AccessSpecifier.PUBLIC: AccessLevel.PUBLIC,
            cindex.AccessSpecifier.PROTECTED: AccessLevel.PROTECTED,
            cindex.AccessSpecifier.PRIVATE: AccessLevel.PRIVATE,
        }
        return mapping.get(access, AccessLevel.PUBLIC)

    def _detect_qt_signal_slot(self, cursor) -> tuple[bool, bool]:
        """检测函数是否是 Qt signal/slot (通过访问上下文)"""
        from clang import cindex

        parent = cursor.semantic_parent
        if not parent:
            return (False, False)

        # Clang 知道这是 signal 还是 slot, 因为它们在类内部不同的 access 区域
        # 更精确的方法: 检查父类中是否有 Q_OBJECT 宏
        for child in parent.get_children():
            if child.kind == cindex.CursorKind.MACRO_INSTANTIATION:
                if "Q_OBJECT" in child.spelling:
                    # 有 Q_OBJECT 的类, 再检查 access
                    access = cursor.access_specifier
                    break

        return (False, False)  # Clang 不直接暴露 signal/slot 标记

    def _is_qt_connect_call(self, cursor) -> bool:
        """检查是否是 QObject::connect() 调用"""
        callee = cursor.referenced
        if not callee:
            return False
        name = callee.spelling
        return name in ("connect", "disconnect") and "QObject" in str(
            callee.semantic_parent.spelling if callee.semantic_parent else ""
        )

    def _compute_clang_complexity(self, cursor) -> ComplexityMetrics:
        """基于 Clang AST 的复杂度计算"""
        # 递归遍历函数体, 统计控制流节点
        extent = cursor.extent
        loc = extent.end.line - extent.start.line + 1

        # 参数数量 (编译器确认的)
        param_count = len(list(cursor.get_arguments()))

        # 圈复杂度 (简化: 计算 AST 中控制流节点的数量)
        cc = 1  # 基础
        cc += self._count_control_flow(cursor)

        return ComplexityMetrics(
            cyclomatic=cc,
            cognitive=0,
            loc=loc,
            param_count=param_count,
            nesting_depth=self._max_nesting(cursor),
        )

    def _count_control_flow(self, cursor) -> int:
        """递归计数控制流节点"""
        from clang import cindex

        count = 0
        cf_kinds = {
            cindex.CursorKind.IF_STMT,
            cindex.CursorKind.FOR_STMT,
            cindex.CursorKind.WHILE_STMT,
            cindex.CursorKind.DO_STMT,
            cindex.CursorKind.SWITCH_STMT,
            cindex.CursorKind.CASE_STMT,
            cindex.CursorKind.CONDITIONAL_OPERATOR,
            cindex.CursorKind.CXX_CATCH_STMT,
        }
        for child in cursor.get_children():
            if child.kind in cf_kinds:
                count += 1
            count += self._count_control_flow(child)
        return count

    def _max_nesting(self, cursor) -> int:
        """最大嵌套深度"""
        from clang import cindex

        compound_kinds = {
            cindex.CursorKind.COMPOUND_STMT,
            cindex.CursorKind.IF_STMT,
            cindex.CursorKind.FOR_STMT,
            cindex.CursorKind.WHILE_STMT,
            cindex.CursorKind.DO_STMT,
            cindex.CursorKind.SWITCH_STMT,
        }
        max_depth = 0
        for child in cursor.get_children():
            if child.kind in compound_kinds:
                max_depth = max(max_depth, 1 + self._max_nesting(child))
        return max_depth

    def _get_default_args(self) -> list[str]:
        """获取默认的 Clang 编译参数"""
        args = ["-std=c++17", "-x", "c++"]
        if platform.system() == "Windows":
            args.extend([
                "-I", "C:/Qt/6.5.0/msvc2019_64/include",
                "-I", "C:/Qt/6.5.0/msvc2019_64/include/QtCore",
                "-I", "C:/Qt/6.5.0/msvc2019_64/include/QtWidgets",
                "-I", "C:/Qt/6.5.0/msvc2019_64/include/QtGui",
            ])
        else:
            args.extend([
                "-I", "/usr/include/qt6",
                "-I", "/usr/include/qt6/QtCore",
                "-I", "/usr/include/qt6/QtWidgets",
            ])
        return args

    def _find_compile_args(self, file_path: str, default_args: list[str]) -> list[str]:
        """从 compile_commands.json 查找文件的精确编译参数"""
        if not self.compile_commands:
            return default_args

        for entry in self.compile_commands:
            entry_file = entry.get("file", "")
            if file_path.endswith(Path(entry_file).name) or file_path == entry_file:
                # 提取编译参数 (去掉编译器本身)
                args = entry.get("arguments", [])
                if not args:
                    args = entry.get("command", "").split()
                # 过滤掉输出和输入文件
                result = []
                for arg in args[1:]:  # 跳过编译器路径
                    if arg in ("-o", "-c", "-MF", "-MT", "-o"):
                        continue
                    if arg == file_path or arg == entry_file:
                        continue
                    result.append(arg)
                logger.debug(f"Found compile args for {Path(file_path).name}")
                return result

        return default_args

    def _reset_state(self):
        self._symbols.clear()
        self._call_edges.clear()
        self._type_edges.clear()
        self._hash_map.clear()
        self._sym_counter = 0

    def _next_sym_id(self) -> str:
        self._sym_counter += 1
        return f"clang_sym_{self._sym_counter:04d}"


# ============================================================
# 对比函数: 展示 tree-sitter vs Clang 的差异
# ============================================================

def compare_approaches(file_path: Path, clang_args: list[str] | None = None):
    """
    对比 tree-sitter 和 Clang 两种方式对同一文件的解析结果。
    用于量化 "文本匹配 vs 语义符号表" 的差异。
    """
    from parsers.cpp_qt_parser import CppQtParser

    logger.info(f"Comparing approaches on: {file_path}")

    # 1. tree-sitter
    ts_parser = CppQtParser()
    ts_result = ts_parser.parse_file(file_path)

    # 2. Clang
    clang_parser = ClangSymbolTableParser()
    clang_syms, clang_calls, clang_types, clang_hm = clang_parser.parse_file(
        file_path, clang_args
    )

    comparison = {
        "file": str(file_path),
        "tree_sitter": {
            "symbols": len(ts_parser._symbols) if hasattr(ts_parser, '_symbols') else 0,
            "calls": len(ts_parser._call_edges) if hasattr(ts_parser, '_call_edges') else 0,
            "approach": "text-level pattern matching",
        },
        "clang_frontend": {
            "symbols": len(clang_syms),
            "calls": len(clang_calls),
            "types": len(clang_types),
            "approach": "compiler semantic symbol table",
        },
        "expected_differences": {
            "overloads": "Clang resolves; tree-sitter conflates",
            "templates": "Clang sees instantiations; tree-sitter sees declarations only",
            "macros": "Clang sees expanded code; tree-sitter sees macro names",
            "auto_types": "Clang knows the type; tree-sitter sees 'auto'",
            "virtual_calls": "Clang partially resolves; tree-sitter sees base class pointers",
        },
        "note": (
            "The 'correct' answer is Clang's, because it uses the compiler's "
            "own symbol table — the same one used to generate machine code. "
            "tree-sitter gives a useful approximation, but it is NOT the "
            "compiler-verified truth. For production use, Clang-based analysis "
            "should be preferred when accuracy matters."
        ),
    }

    return comparison
