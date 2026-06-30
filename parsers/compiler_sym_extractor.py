# ============================================================
# 编译器符号表提取器 — MSVC / MinGW
# ============================================================
"""
从编译产物的符号表中提取"编译器确认的真理"。

原理:
  当你用 MSVC 或 MinGW 编译 C++ 源码时，编译器内部构建了
  完整的符号表。这个符号表被写入 .obj/.o 文件的 COFF 符号表段。
  我们不需要解析源码——只需要读取编译器产出的符号表，
  就能获得:
    - 每一个函数的精确签名（包括重载）
    - 每一个外部调用引用
    - 每一个变量的类型和存储类别

这就是"编译器确认的真理"——它和生成机器码用的是同一份数据。

支持的编译器:
  - MSVC: dumpbin /SYMBOLS → 解析 COFF 符号表
  - MinGW: objdump -t / nm -C → 解析符号表
  - 自动检测可用工具链

MSVC 符号表格式 (dumpbin /SYMBOLS 输出):
  COFF SYMBOL TABLE
  000 00000000 SECT1  notype       External     | ?func_name@@YAXH@Z
  001 00000000 UNDEF  notype       External     | ?printf@@YA...

  解析规则:
  - SECTn = 定义在此 .obj 中 (defined symbol)
  - UNDEF  = 外部引用 (call target, 需要链接器解析)
  - StorageClass: External(2) / Static(3)
  - 名称: MSVC 修饰名 (decorated name), 需 undname 解修饰

MinGW 符号表格式 (nm/objdump 输出):
  0000000000000000 T func_name(int)
           U printf
  T = text section (defined)
  U = undefined (external reference)
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from loguru import logger

from ir_schema.models import (
    AccessLevel,
    CallEdge,
    CallType,
    ComplexityMetrics,
    FunctionSignature,
    ParamInfo,
    SourceLocation,
    Symbol,
    SymbolKind,
    TypeInfo,
    make_hash,
)


# ============================================================
# 数据结构
# ============================================================

@dataclass
class CompilerSymbol:
    """编译器符号表中的一条记录"""
    name: str                  # 原始名称 (可能被 MSVC/Itanium ABI 修饰)
    demangled: str             # 解修饰后的可读名称
    kind: str                  # "function" | "data" | "unknown"
    is_defined: bool           # True = 在此文件中定义, False = 外部引用
    section: str               # "text" | "data" | "bss" | "undef"
    storage_class: str         # "external" | "static"
    # 从解修饰名称中提取的签名信息
    signature: Optional[FunctionSignature] = None
    parent_class: str = ""     # 所属类名（如有）
    namespace: str = ""        # 命名空间
    is_qt_signal: bool = False
    is_qt_slot: bool = False

    def __hash__(self):
        return hash(self.demangled)

    def __eq__(self, other):
        return self.demangled == other.demangled


@dataclass
class ObjectFileReport:
    """单个 .obj/.o 文件的符号表报告"""
    file_path: Path
    compiler: str  # "msvc" | "mingw"
    defined_symbols: list[CompilerSymbol] = field(default_factory=list)
    undefined_symbols: list[CompilerSymbol] = field(default_factory=list)
    raw_output: str = ""


# ============================================================
# 抽象基类
# ============================================================

class CompilerBackend(ABC):
    """编译器后端抽象基类"""

    @abstractmethod
    def is_available(self) -> bool:
        """检查此编译器工具链是否可用"""
        ...

    @abstractmethod
    def extract_symbols(self, obj_file: Path) -> ObjectFileReport:
        """从单个 .obj/.o 文件提取符号表"""
        ...

    @abstractmethod
    def demangle(self, name: str) -> str:
        """解修饰一个 C++ 名称"""
        ...

    @abstractmethod
    def parse_signature(self, demangled: str) -> FunctionSignature | None:
        """从解修饰名称中提取函数签名"""
        ...


# ============================================================
# MSVC 后端
# ============================================================

class MSVCBackend(CompilerBackend):
    """使用 dumpbin.exe 从 MSVC .obj 文件提取 COFF 符号表"""

    def __init__(self):
        self._dumpbin_path: Optional[Path] = None
        self._undname_path: Optional[Path] = None
        self._find_tools()

    def _find_tools(self):
        """自动查找 MSVC 工具链"""
        # 1. 检查 PATH 环境变量
        dumpbin = shutil.which("dumpbin")
        if dumpbin:
            self._dumpbin_path = Path(dumpbin)
            undname = shutil.which("undname")
            if undname:
                self._undname_path = Path(undname)
            return

        # 2. 扫描常见 VS 安装路径 (包括 VS2026=版本18)
        candidates = []
        # Program Files (x86) — VS BuildTools 通常在这里
        for base_name in [
            "C:/Program Files (x86)/Microsoft Visual Studio",
            "C:/Program Files/Microsoft Visual Studio",
        ]:
            base = Path(base_name)
            if not base.exists():
                continue
            # 遍历版本目录 (如 "18"=VS2026, "17"=VS2022, "16"=2019, "15"=2017)
            for vs_ver_dir in base.iterdir():
                if not vs_ver_dir.is_dir():
                    continue
                for edition in ["BuildTools", "Community", "Professional", "Enterprise"]:
                    vc = vs_ver_dir / edition / "VC" / "Tools" / "MSVC"
                    if vc.exists():
                        for msvc_ver in sorted(vc.iterdir(), reverse=True):
                            bin_dir = msvc_ver / "bin" / "Hostx64" / "x64"
                            if bin_dir.exists():
                                candidates.append(bin_dir)

        # 3. vswhere (VS 2017+)
        try:
            result = subprocess.run(
                ["vswhere", "-latest", "-products", "*",
                 "-requires", "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
                 "-property", "installationPath"],
                capture_output=True, text=True, timeout=10
            )
            if result.returncode == 0 and result.stdout.strip():
                vs_path = Path(result.stdout.strip())
                for vc in vs_path.rglob("dumpbin.exe"):
                    if "Hostx64" in str(vc):
                        candidates.append(vc.parent)
        except Exception:
            pass

        for bin_dir in candidates:
            d = bin_dir / "dumpbin.exe"
            if d.exists():
                self._dumpbin_path = d
                u = bin_dir / "undname.exe"
                if u.exists():
                    self._undname_path = u
                return

    def is_available(self) -> bool:
        return self._dumpbin_path is not None

    def extract_symbols(self, obj_file: Path) -> ObjectFileReport:
        if not self._dumpbin_path:
            return ObjectFileReport(
                file_path=obj_file, compiler="msvc",
                raw_output="ERROR: dumpbin not found"
            )

        try:
            result = subprocess.run(
                [str(self._dumpbin_path), "/SYMBOLS", str(obj_file)],
                capture_output=True, text=True, timeout=30, encoding="utf-8",
                errors="replace",
            )
            raw = result.stdout
        except Exception as e:
            return ObjectFileReport(
                file_path=obj_file, compiler="msvc",
                raw_output=f"ERROR: {e}"
            )

        report = ObjectFileReport(
            file_path=obj_file, compiler="msvc", raw_output=raw,
        )

        # 解析 dumpbin /SYMBOLS 输出
        # 格式: XXX XXXXXXXX SECTx  notype [Static | External] | name
        symbol_pattern = re.compile(
            r'^\s*[\dA-F]+\s+[\dA-F]+\s+(SECT\w+|UNDEF)\s+\w+\s+(\w+)\s+\|\s+(.+)$',
            re.MULTILINE,
        )

        for match in symbol_pattern.finditer(raw):
            section = match.group(1)
            storage = match.group(2)
            name = match.group(3).strip()

            # 跳过内部符号
            if name.startswith("__") or name.startswith("??_") and "RTTI" in name:
                continue

            demangled = self.demangle(name)
            if not demangled or demangled.startswith("`"):
                continue

            kind = "function" if "(" in demangled else "data"
            is_defined = section != "UNDEF"

            sym = CompilerSymbol(
                name=name,
                demangled=demangled,
                kind=kind,
                is_defined=is_defined,
                section="text" if "SECT" in section else "undef",
                storage_class="static" if storage == "Static" else "external",
            )

            # 提取签名
            if kind == "function":
                sym.signature = self.parse_signature(demangled)
                # Qt 检测
                sym.parent_class, sym.is_qt_signal, sym.is_qt_slot = \
                    self._extract_class_and_qt(demangled)

            if is_defined:
                report.defined_symbols.append(sym)
            else:
                report.undefined_symbols.append(sym)

        return report

    def demangle(self, name: str) -> str:
        """解修饰 MSVC 修饰名"""
        # 如果不是修饰名 (以 ? 开头), 可能是 C 符号
        if not name.startswith("?"):
            return name

        # 方法 1: undname.exe
        if self._undname_path:
            try:
                result = subprocess.run(
                    [str(self._undname_path), name],
                    capture_output=True, text=True, timeout=5,
                )
                # undname 输出: "Undecoration of :- "?name@..."\nis :- "decoded""
                match = re.search(r'is\s*:-\s*"([^"]+)"', result.stdout)
                if match:
                    return match.group(1)
            except Exception:
                pass

        # 方法 2: 用 clang 的 __cxa_demangle (通过 ctypes)
        try:
            import ctypes
            msvcrt = ctypes.cdll.msvcrt
            # 注意: 实际使用需要更复杂的调用
        except Exception:
            pass

        # 方法 3: 手动解析常见 MSVC 修饰模式
        return self._manual_msvc_demangle(name)

    def _manual_msvc_demangle(self, name: str) -> str:
        """手动解析 MSVC 修饰名（简化版，覆盖常见模式）"""
        if not name.startswith("?"):
            return name

        # ? 开头 → MSVC C++ 修饰名
        # 格式: ?name@class@@scope1@scope2@@parameters@Z
        # 示例: ?foo@AlgoEngine@@QEAA?AW4ResultType@@XZ
        #       → AlgoEngine::foo(void) const

        # 简化的手动解析:
        # 1. 去掉前缀 ? 和后缀 @Z
        inner = name[1:]
        if inner.endswith("@Z") or inner.endswith("@YA") or \
           inner.endswith("@YAX") or inner.endswith("@QEAA") or \
           inner.endswith("@QEAAX"):
            inner = inner.rsplit("@", 1)[0]

        # 2. 按 @@ 分割 → 函数名和类名
        parts = inner.split("@@")
        if len(parts) >= 2:
            func_name = parts[0]
            # 剩余是类名和签名
            remaining = "@@".join(parts[1:])
            # 去除参数编码
            class_path = re.sub(r'@[A-Z].*$', '', remaining)
            class_parts = class_path.split("@")
            class_name = "::".join(reversed(class_parts))
            return f"{class_name}::{func_name}()"

        return name  # 无法解析, 返回原名

    def parse_signature(self, demangled: str) -> FunctionSignature | None:
        """从解修饰名称中解析函数签名"""
        # demangled 格式: "ClassName::method(int, double) const"
        # 或 "free_function(char const *, int)"

        # 提取参数列表
        param_match = re.search(r'\(([^)]*)\)', demangled)
        if not param_match:
            return None

        params_str = param_match.group(1).strip()
        params = []

        if params_str and params_str != "void":
            for i, param in enumerate(params_str.split(",")):
                param = param.strip()
                # 简化的类型解析
                param_hash = make_hash(param)
                type_name = param.split()[-1] if param else "unknown"
                params.append(ParamInfo(
                    name_hash=param_hash,
                    type=TypeInfo(
                        name_hash=make_hash(type_name),
                        base_type=type_name,
                        is_const="const" in param,
                        is_pointer="*" in param,
                        is_reference="&" in param and "&&" not in param,
                    ),
                    index=i,
                ))

        # 返回类型
        is_const = " const" in demangled and demangled.endswith("const")
        prefix = demangled.split("(")[0]

        return FunctionSignature(
            params=params,
            return_type=TypeInfo(name_hash=make_hash("auto"), base_type="auto"),
            is_const=is_const,
            access=AccessLevel.PUBLIC,
        )

    def _extract_class_and_qt(self, demangled: str) -> tuple[str, bool, bool]:
        """从解修饰名称中提取类名和 Qt 标记"""
        class_name = ""
        is_signal = False
        is_slot = False

        if "::" in demangled:
            class_name = demangled.split("::")[0]

        # Qt 检测: signals/slots 通常在类内部定义
        # 通过函数名推测：带 onXxx 模式的可能是 slot
        func_name = demangled.split("::")[-1] if "::" in demangled else demangled
        if func_name.startswith("on") and func_name[2].isupper():
            is_slot = True

        return class_name, is_signal, is_slot


# ============================================================
# MinGW (GCC) 后端
# ============================================================

class MinGWBackend(CompilerBackend):
    """使用 objdump/nm 从 MinGW .o 文件提取符号表"""

    def __init__(self):
        self._objdump_path: Optional[Path] = None
        self._nm_path: Optional[Path] = None
        self._cxxfilt_path: Optional[Path] = None
        self._find_tools()

    def _find_tools(self):
        """自动查找 MinGW 工具链"""
        # 1. 先检查 PATH（MinGW 可能在 PATH 中）
        for tool in ["objdump", "nm", "c++filt"]:
            path = shutil.which(tool)
            if path:
                setattr(self, f"_{tool}path", Path(path))

        if not self._objdump_path:
            # 2. 扫描已知安装路径
            candidates = [
                Path("C:/msys64/mingw64/bin"),
                Path("C:/msys64/ucrt64/bin"),
                Path("C:/msys64/clang64/bin"),
                Path("C:/mingw64/bin"),
                Path("C:/MinGW/bin"),
            ]

            # 3. 扫描 CLion 捆绑的 MinGW (CLion 2018+ 都捆绑 MinGW)
            jetbrains_base = Path("C:/Program Files/JetBrains")
            if jetbrains_base.exists():
                for clion_dir in sorted(jetbrains_base.iterdir(), reverse=True):
                    if clion_dir.name.startswith("CLion"):
                        mingw_bin = clion_dir / "bin" / "mingw" / "bin"
                        if mingw_bin.exists():
                            candidates.append(mingw_bin)
                            break

            # 4. 扫描 AppData 中的 Toolbox 安装
            import os
            local = Path(os.environ.get("LOCALAPPDATA", "C:/Users"))
            toolbox_jetbrains = local / "Programs" / "JetBrains"
            if toolbox_jetbrains.exists():
                for clion_dir in sorted(toolbox_jetbrains.iterdir(), reverse=True):
                    if clion_dir.name.startswith("CLion"):
                        mingw_bin = clion_dir / "bin" / "mingw" / "bin"
                        if mingw_bin.exists():
                            candidates.append(mingw_bin)
                            break

            for bin_dir in candidates:
                d = bin_dir / "objdump.exe"
                if d.exists():
                    self._objdump_path = d
                    self._nm_path = bin_dir / "nm.exe"
                    self._cxxfilt_path = bin_dir / "c++filt.exe"
                    break

    def is_available(self) -> bool:
        return self._objdump_path is not None or self._nm_path is not None

    def extract_symbols(self, obj_file: Path) -> ObjectFileReport:
        """
        从 MinGW .o 文件提取符号表。

        MinGW 在 Windows 上生成 COFF 格式的 .o 文件。
        不能直接使用 nm -C (COFF 不支持 demangle)，
        需要使用 nm -g 获取外部符号, 然后手动 c++filt 解修饰。
        """
        if not self._nm_path and not self._objdump_path:
            return ObjectFileReport(
                file_path=obj_file, compiler="mingw",
                raw_output="ERROR: objdump/nm not found"
            )

        # 使用 nm -g 获取外部符号 (BSD 格式: address class name)
        nm_tool = self._nm_path or self._objdump_path
        try:
            # 尝试 nm -g 获取外部符号
            result = subprocess.run(
                [str(nm_tool), "-g", str(obj_file)],
                capture_output=True, text=True, timeout=30, encoding="utf-8",
                errors="replace",
            )
            raw = result.stdout
        except Exception as e:
            return ObjectFileReport(
                file_path=obj_file, compiler="mingw",
                raw_output=f"ERROR: {e}"
            )

        report = ObjectFileReport(
            file_path=obj_file, compiler="mingw", raw_output=raw,
        )

        # 解析 BSD 格式符号表:
        #   0000000000000000 T mangled_name       → defined function
        #                    U mangled_name       → undefined reference
        # 注意: undefined 符号的 address 栏是 16 个空格, 不是 0
        bsd_pattern = re.compile(
            r'^\s*([\dA-Fa-f]{16}|[ ]{16})\s+([A-Za-z?])\s+(.+)$',
            re.MULTILINE,
        )

        for match in bsd_pattern.finditer(raw):
            addr_str = match.group(1).strip()
            stype = match.group(2)
            name = match.group(3).strip()

            # 跳过段符号 (section symbols)
            if name.startswith("."):
                continue

            # 解修饰
            demangled = self._demangle_name(name)

            # stype: T/t = text, D/d = data, B/b = bss, U/u = undefined
            is_defined = stype.isupper() and stype not in ('U',)
            section = {
                'T': 'text', 't': 'text',
                'D': 'data', 'd': 'data',
                'B': 'bss',  'b': 'bss',
                'U': 'undef', 'u': 'undef',
                'R': 'rodata', 'r': 'rodata',
            }.get(stype.upper(), 'other')

            kind = "function" if stype.lower() == 't' else "data"
            # U 类型也可能是函数引用
            if stype.upper() == 'U' and '(' in demangled:
                kind = "function"

            # 过滤: 跳过低信息量符号
            if self._should_skip_symbol(demangled):
                continue

            sym = CompilerSymbol(
                name=name,
                demangled=demangled,
                kind=kind,
                is_defined=(section != "undef"),
                section=section,
                storage_class="external" if is_defined else "external_ref",
            )

            if kind == "function":
                sym.signature = self.parse_signature(demangled)
                sym.parent_class, sym.is_qt_signal, sym.is_qt_slot = \
                    self._extract_class_and_qt(demangled)

            if section != "undef":
                report.defined_symbols.append(sym)
            else:
                report.undefined_symbols.append(sym)

        return report

    def _demangle_name(self, name: str) -> str:
        """使用 c++filt 解修饰 C++ 名称"""
        # 如果不像是修饰名 (不以 _Z 开头), 直接返回
        if not name.startswith("_Z") and not name.startswith("?"):
            return name

        if self._cxxfilt_path and self._cxxfilt_path.exists():
            try:
                result = subprocess.run(
                    [str(self._cxxfilt_path), name],
                    capture_output=True, text=True, timeout=5,
                )
                demangled = result.stdout.strip()
                if demangled and demangled != name:
                    return demangled
            except Exception:
                pass

        # 回退: 尝试 PATH 中的 c++filt
        cxxfilt = shutil.which("c++filt")
        if cxxfilt:
            try:
                result = subprocess.run(
                    [cxxfilt, name],
                    capture_output=True, text=True, timeout=5,
                )
                demangled = result.stdout.strip()
                if demangled:
                    return demangled
            except Exception:
                pass

        return name

    def _should_skip_symbol(self, demangled: str) -> bool:
        """过滤编译器生成的内部符号"""
        skip_prefixes = (
            "__gnu", "__cxx", "__gxx", "__clang",
            "vtable for __", "VTT for __",
            "typeinfo for __", "typeinfo name for __",
            "guard variable for",
            "__tcf_",  # thread cleanup function
            "_GLOBAL__sub_I_",  # global initializer
            "__static_initialization",
            "virtual thunk",
            "non-virtual thunk",
            "covariant return",
        )
        for prefix in skip_prefixes:
            if demangled.startswith(prefix):
                return True
        return False

    def demangle(self, name: str) -> str:
        """解修饰 Itanium C++ ABI 名称"""
        # nm -C 已经解修饰了
        # 如果手动调用, 用 c++filt
        if self._cxxfilt_path:
            try:
                result = subprocess.run(
                    [str(self._cxxfilt_path), name],
                    capture_output=True, text=True, timeout=5,
                )
                return result.stdout.strip()
            except Exception:
                pass
        return name

    def parse_signature(self, demangled: str) -> FunctionSignature | None:
        """从解修饰名称中解析函数签名"""
        # 与 MSVC 后端相同的解析逻辑
        param_match = re.search(r'\(([^)]*)\)', demangled)
        if not param_match:
            return None

        params_str = param_match.group(1).strip()
        params = []

        if params_str and params_str != "void":
            for i, param in enumerate(params_str.split(",")):
                param = param.strip()
                param_hash = make_hash(param)
                type_name = param.split()[-1] if param else "unknown"
                params.append(ParamInfo(
                    name_hash=param_hash,
                    type=TypeInfo(
                        name_hash=make_hash(type_name),
                        base_type=type_name,
                        is_const="const" in param,
                        is_pointer="*" in param,
                        is_reference="&" in param and "&&" not in param,
                    ),
                    index=i,
                ))

        is_const = " const" in demangled and demangled.endswith("const")

        return FunctionSignature(
            params=params,
            return_type=TypeInfo(name_hash=make_hash("auto"), base_type="auto"),
            is_const=is_const,
            access=AccessLevel.PUBLIC,
        )

    def _extract_class_and_qt(self, demangled: str) -> tuple[str, bool, bool]:
        class_name = ""
        if "::" in demangled:
            class_name = demangled.split("::")[0]
        func_name = demangled.split("::")[-1] if "::" in demangled else demangled
        is_slot = func_name.startswith("on") and len(func_name) > 2 and func_name[2].isupper()
        return class_name, False, is_slot


# ============================================================
# 编译器符号提取器 — 主类
# ============================================================

class CompilerSymbolExtractor:
    """
    编译器符号提取器 — 自动选择可用工具链。

    用法:
        extractor = CompilerSymbolExtractor()
        extractor.detect_compilers()

        # 对整个项目
        ir_components = extractor.extract_from_build_dir(
            Path("path/to/build"),
            project_path=Path("path/to/source"),
        )
    """

    def __init__(self):
        self.backends: list[CompilerBackend] = []
        self._symbols: dict[str, Symbol] = {}
        self._call_edges: list[CallEdge] = []
        self._hash_map: dict[str, str] = {}
        self._sym_counter = 0

    def detect_compilers(self) -> list[str]:
        """检测可用的编译器后端"""
        available = []

        msvc = MSVCBackend()
        if msvc.is_available():
            self.backends.append(msvc)
            available.append("msvc")
            logger.info(f"MSVC detected: dumpbin @ {msvc._dumpbin_path}")

        mingw = MinGWBackend()
        if mingw.is_available():
            self.backends.append(mingw)
            available.append("mingw")
            logger.info(f"MinGW detected: objdump/nm available")

        if not available:
            logger.warning("No compiler toolchain detected. "
                          "Install MSVC Build Tools or MinGW.")

        return available

    # -------------------------------------------------------
    # 编译器来源识别
    # -------------------------------------------------------

    @staticmethod
    def detect_object_origin(obj_file: Path) -> str:
        """
        识别 .o/.obj 文件是由哪个编译器生成的。

        策略 (按可靠性排序):
          1. 符号修饰约定: MSVC = ?name@@ (MSVC mangling)
                            MinGW = _Zname (Itanium ABI mangling)
          2. COFF 节名: MSVC 有 .debug$S, .drectve
                         MinGW 有 .debug_info, .eh_frame
          3. 文件扩展名: .obj 倾向 MSVC, .o 倾向 MinGW (不可靠)

        Returns:
          "msvc" | "mingw" | "unknown"
        """
        # 先用 nm 检查符号修饰约定 (最可靠)
        try:
            nm_path = shutil.which("nm")
            if nm_path is None:
                # 尝试 MinGW 路径
                for candidate in [
                    Path("C:/Program Files/JetBrains/CLion 2026.1/bin/mingw/bin/nm.exe"),
                    Path("C:/msys64/mingw64/bin/nm.exe"),
                    Path("C:/mingw64/bin/nm.exe"),
                ]:
                    if candidate.exists():
                        nm_path = str(candidate)
                        break

            if nm_path:
                result = subprocess.run(
                    [nm_path, str(obj_file)],
                    capture_output=True, text=True, timeout=10,
                    encoding="utf-8", errors="replace",
                )
                output = result.stdout

                # 检查前 30 个符号的修饰风格
                mangled_symbols = []
                for line in output.split("\n"):
                    parts = line.strip().split()
                    if len(parts) >= 2:
                        name = parts[-1] if len(parts) == 3 else parts[0]
                        if name.startswith("?") or name.startswith("_Z"):
                            mangled_symbols.append(name)

                if mangled_symbols:
                    msvc_style = sum(1 for m in mangled_symbols if m.startswith("?"))
                    itanium_style = sum(1 for m in mangled_symbols if m.startswith("_Z"))

                    if msvc_style > itanium_style * 2:
                        return "msvc"
                    elif itanium_style > msvc_style * 2:
                        return "mingw"
                    elif msvc_style > 0:
                        return "msvc"
                    elif itanium_style > 0:
                        return "mingw"

        except Exception:
            pass

        # 回退: 扩展名猜测
        if obj_file.suffix == ".obj":
            return "msvc"
        elif obj_file.suffix == ".o":
            return "mingw"

        return "unknown"

    @staticmethod
    def _backend_for_origin(origin: str, backends: list) -> CompilerBackend | None:
        """根据编译器来源找到对应后端"""
        for backend in backends:
            if origin == "msvc" and isinstance(backend, MSVCBackend):
                return backend
            elif origin == "mingw" and isinstance(backend, MinGWBackend):
                return backend
        return None

    # -------------------------------------------------------
    # 主流程
    # -------------------------------------------------------

    def extract_from_build_dir(
        self,
        build_dir: Path,
        project_path: Path | None = None,
    ) -> tuple[list[Symbol], list[CallEdge], dict[str, str]]:
        """
        从构建目录中扫描所有 .obj/.o 文件并提取符号表。

        每个文件先识别编译器来源 (MSVC/MinGW), 然后路由到专属后端,
        确保 MSVC 和 MinGW 的编译产物不会混杂处理。

        Returns:
            (symbols, call_edges, hash_map) — 与 tree-sitter 解析器相同的接口
        """
        self._reset_state()
        self.detect_compilers()

        if not self.backends:
            logger.error("No compiler backend available")
            return ([], [], {})

        # 收集所有目标文件
        obj_files = list(build_dir.rglob("*.obj")) + list(build_dir.rglob("*.o"))
        logger.info(f"Found {len(obj_files)} object files")

        if not obj_files:
            logger.error(f"No .obj/.o files found in {build_dir}")
            return ([], [], {})

        # 逐文件: 识别来源 → 路由到专属后端
        from tqdm import tqdm
        from collections import defaultdict

        all_defined: dict[str, list[CompilerSymbol]] = defaultdict(list)
        all_undefined: dict[str, list[CompilerSymbol]] = defaultdict(list)
        stats: dict[str, int] = defaultdict(int)  # 统计各编译器处理的文件数

        for obj_file in tqdm(obj_files, desc="Extracting compiler symbols"):
            # === 关键: 识别编译器来源, 只路由到专属后端 ===
            origin = self.detect_object_origin(obj_file)
            backend = self._backend_for_origin(origin, self.backends)

            if backend is None:
                logger.warning(
                    f"No backend for {origin} file: {obj_file.name}"
                )
                continue

            report = backend.extract_symbols(obj_file)
            if report:
                # 标记编译器来源
                report.compiler = origin
                stats[origin] += 1

                rel_path = str(obj_file.relative_to(build_dir))
                for sym in report.defined_symbols:
                    all_defined[rel_path].append(sym)
                for sym in report.undefined_symbols:
                    all_undefined[rel_path].append(sym)

        # 统计
        logger.info(
            f"Compiler routing: "
            + ", ".join(f"{comp}={count}" for comp, count in stats.items())
        )

        # 构建 IR
        self._build_ir_from_symbols(all_defined, all_undefined, build_dir)

        logger.info(
            f"Compiler symbol extraction complete: "
            f"{len(self._symbols)} symbols, "
            f"{len(self._call_edges)} call edges"
        )

        return (
            list(self._symbols.values()),
            self._call_edges,
            dict(self._hash_map),
        )

    def _build_ir_from_symbols(
        self,
        defined: dict[str, list[CompilerSymbol]],
        undefined: dict[str, list[CompilerSymbol]],
        build_dir: Path,
    ):
        """从编译器符号表构建 IR"""
        from collections import defaultdict

        # 去重: 同一个 demangled name 可能出现在多个 .obj 中（模板实例化）
        seen_demangled: dict[str, str] = {}  # demangled → symbol_id

        # === 1. 构建 Symbol ===
        for file_path, syms in defined.items():
            file_hash = make_hash(file_path)

            for csym in syms:
                if csym.kind != "function":
                    continue
                if csym.demangled in seen_demangled:
                    continue  # 重复的模板实例化

                name_hash = make_hash(csym.demangled)
                self._hash_map[name_hash] = csym.demangled

                kind = SymbolKind.FUNCTION
                if csym.parent_class:
                    kind = SymbolKind.METHOD

                sym_id = self._next_sym_id()
                seen_demangled[csym.demangled] = sym_id

                sym = Symbol(
                    id=sym_id,
                    kind=kind,
                    name_hash=name_hash,
                    location=SourceLocation(
                        file_hash=file_hash,
                        line_start=0,  # 编译器符号表没有行号
                        line_end=0,
                    ),
                    signature=csym.signature,
                    parent_class_hash=make_hash(csym.parent_class) if csym.parent_class else None,
                    complexity=None,  # 符号表不包含复杂度信息
                )
                self._symbols[sym_id] = sym

        # === 2. 构建 CallEdge ===
        for file_path, undef_syms in undefined.items():
            file_hash = make_hash(file_path)

            for callee_sym in undef_syms:
                if callee_sym.kind != "function":
                    continue

                callee_id = seen_demangled.get(callee_sym.demangled)
                if callee_id is None:
                    # 被调用但未在本项目中定义 → 外部库函数
                    callee_hash = make_hash(callee_sym.demangled)
                    self._hash_map[callee_hash] = callee_sym.demangled
                    callee_id = callee_hash  # 使用哈希作为 ID
                    callee_id = callee_hash

                # 找到调用者: 同文件中的 defined symbols
                for caller_sym in defined.get(file_path, []):
                    if caller_sym.kind != "function":
                        continue
                    caller_id = seen_demangled.get(caller_sym.demangled)
                    if caller_id is None:
                        continue

                    call_type = CallType.STATIC
                    if callee_sym.is_qt_slot or callee_sym.is_qt_signal:
                        call_type = CallType.SIGNAL_SLOT

                    self._call_edges.append(CallEdge(
                        caller=caller_id,
                        callee=callee_id,
                        call_type=call_type,
                        location=SourceLocation(
                            file_hash=file_hash,
                            line_start=0,
                            line_end=0,
                        ),
                    ))

    def _reset_state(self):
        self._symbols.clear()
        self._call_edges.clear()
        self._hash_map.clear()
        self._sym_counter = 0

    def _next_sym_id(self) -> str:
        self._sym_counter += 1
        return f"comp_sym_{self._sym_counter:05d}"


# ============================================================
# 快速检测
# ============================================================

def detect_available_compilers() -> dict[str, bool]:
    """快速检测哪些编译器可用"""
    result = {}

    msvc = MSVCBackend()
    result["msvc"] = msvc.is_available()
    if msvc.is_available():
        result["msvc_dumpbin"] = str(msvc._dumpbin_path)

    mingw = MinGWBackend()
    result["mingw"] = mingw.is_available()
    if mingw.is_available():
        result["mingw_objdump"] = str(mingw._objdump_path) if mingw._objdump_path else "N/A"
        result["mingw_nm"] = str(mingw._nm_path) if mingw._nm_path else "N/A"

    result["best_backend"] = (
        "msvc" if msvc.is_available()
        else "mingw" if mingw.is_available()
        else "tree-sitter (fallback)"
    )

    return result


if __name__ == "__main__":
    # Quick self-test
    print("=== Compiler Detection ===")
    info = detect_available_compilers()
    for k, v in info.items():
        print(f"  {k}: {v}")

    if info["best_backend"] != "tree-sitter (fallback)":
        extractor = CompilerSymbolExtractor()
        extractor.detect_compilers()
        print(f"\n  Active backends: {len(extractor.backends)}")
