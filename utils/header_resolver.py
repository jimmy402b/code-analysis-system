# ============================================================
# 头文件解析器 — 区分项目代码 vs 外部依赖
# ============================================================
"""
解析 C/C++ 项目中的 #include 指令, 精确区分:

  1. 项目本地头文件  → 加入分析队列
  2. 标准库头文件    → 跳过, 记录为外部引用
  3. 第三方库头文件  → 跳过, 记录为外部引用

核心原则: 只分析"这个项目自己写的代码"。

判断逻辑:
  #include "foo.h"       → 在项目目录树中查找 → 找到=本地, 找不到=可能第三方
  #include <QWidget>     → Qt 库 → 跳过
  #include <string>      → C++ 标准库 → 跳过
  #include <boost/...>   → Boost → 跳过
  #include <Python.h>    → Python C API → 跳过

结果: 完整文件列表 = 源文件(.cpp) + 解析出的本地头文件(.h/.hpp)
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

from loguru import logger


class HeaderResolver:
    """C/C++ 头文件解析器"""

    # 已知的标准库 / 第三方库前缀 (不需要去文件系统查找)
    EXTERNAL_PATTERNS = {
        # C++ 标准库
        "algorithm", "any", "array", "atomic", "barrier", "bit",
        "bitset", "cassert", "cctype", "cerrno", "cfenv", "cfloat",
        "charconv", "chrono", "cinttypes", "ciso646", "climits",
        "clocale", "cmath", "codecvt", "compare", "complex",
        "concepts", "condition_variable", "coroutine", "csetjmp",
        "csignal", "cstdarg", "cstddef", "cstdint", "cstdio",
        "cstdlib", "cstring", "ctime", "cuchar", "cwchar", "cwctype",
        "deque", "exception", "execution", "expected", "filesystem",
        "format", "forward_list", "fstream", "functional", "future",
        "initializer_list", "iomanip", "ios", "iosfwd", "iostream",
        "istream", "iterator", "latch", "limits", "list", "locale",
        "map", "memory", "memory_resource", "mutex", "new", "numbers",
        "numeric", "optional", "ostream", "queue", "random", "ranges",
        "ratio", "regex", "scoped_allocator", "semaphore", "set",
        "shared_mutex", "source_location", "span", "sstream", "stack",
        "stdexcept", "stop_token", "streambuf", "string", "string_view",
        "strstream", "syncstream", "system_error", "thread", "tuple",
        "type_traits", "typeindex", "typeinfo", "unordered_map",
        "unordered_set", "utility", "valarray", "variant", "vector",
        # C 标准库
        "assert.h", "complex.h", "ctype.h", "errno.h", "fenv.h",
        "float.h", "inttypes.h", "iso646.h", "limits.h", "locale.h",
        "math.h", "setjmp.h", "signal.h", "stdarg.h", "stdbool.h",
        "stddef.h", "stdint.h", "stdio.h", "stdlib.h", "string.h",
        "tgmath.h", "time.h", "uchar.h", "wchar.h", "wctype.h",
    }

    # 已知的第三方库路径前缀
    THIRD_PARTY_PREFIXES = {
        # Qt
        "Q", "Qt", "qt",
        # Boost
        "boost/",
        # Windows
        "windows.h", "win", "Winsock2", "ws2",
        # POSIX
        "pthread", "unistd", "sys/", "netinet/", "arpa/",
        # Python
        "Python.h", "pyconfig",
        # 其他常见
        "curl/", "openssl/", "zlib", "libpq", "mysql",
        "gtest/", "gmock/", "benchmark/", "doctest",
        "spdlog/", "fmt/", "nlohmann/", "yaml-cpp/",
        "GL/", "vulkan/", "SDL", "sfml",
        "d3d", "d3dx", "DirectX",
        "Eigen/", "opencv2/", "tbb/",
        "protobuf/", "grpc", "absl/",
    }

    def __init__(self, project_root: Path):
        self.project_root = project_root.resolve()
        self._header_index: dict[str, Path] = {}  # filename → full path
        self._build_header_index()

    # -----------------------------------------------------------
    # 主入口
    # -----------------------------------------------------------

    def resolve_all(self, source_files: list[Path]) -> list[Path]:
        """
        给定源文件列表, 解析所有 #include, 返回完整的待分析文件列表
        (源文件 + 项目本地头文件)。

        不会包含: 标准库头文件、第三方库头文件、系统头文件。
        """
        all_files: set[Path] = set(source_files)
        resolved_count = 0
        external_count = 0
        skipped_count = 0

        for src_file in source_files:
            includes = self._parse_includes(src_file)
            for inc in includes:
                result = self._resolve_include(inc, src_file)
                if result["type"] == "local":
                    all_files.add(result["path"])
                    resolved_count += 1
                elif result["type"] == "external":
                    external_count += 1
                else:
                    skipped_count += 1

        logger.info(
            f"Header resolution: {len(source_files)} sources → "
            f"{len(all_files)} total files "
            f"(+{resolved_count} local headers, "
            f"{external_count} external refs recorded, "
            f"{skipped_count} skipped)"
        )

        return sorted(all_files)

    def classify_includes(self, source_files: list[Path]) -> dict:
        """
        对源文件中的所有 #include 进行分类, 返回结构化结果。
        用于构建模块依赖图 (ModuleDep)。
        """
        result = {
            "local": [],     # 项目自己的头文件
            "external": [],  # 标准库/三方库
            "unresolved": [], # 无法确定
        }

        for src_file in source_files:
            includes = self._parse_includes(src_file)
            for inc in includes:
                resolution = self._resolve_include(inc, src_file)
                entry = {
                    "include": inc["raw"],
                    "path": inc["path"],
                    "source_file": str(src_file),
                    "resolved_to": str(resolution.get("path", "")),
                }
                result[resolution["type"]].append(entry)

        return result

    # -----------------------------------------------------------
    # 内部实现
    # -----------------------------------------------------------

    def _build_header_index(self):
        """构建项目内所有头文件的索引 (filename → path)"""
        self._header_index.clear()
        for ext in (".h", ".hpp", ".hxx", ".hh", ".H"):
            for hfile in self.project_root.rglob(f"*{ext}"):
                # 跳过构建目录和第三方目录
                rel = str(hfile.relative_to(self.project_root))
                if self._is_in_excluded_dir(rel):
                    continue
                # 用文件名作为 key (可能重名, 保留第一个)
                name = hfile.name
                if name not in self._header_index:
                    self._header_index[name] = hfile

        logger.debug(f"Header index: {len(self._header_index)} project headers")

    def _is_in_excluded_dir(self, rel_path: str) -> bool:
        """判断路径是否在排除目录中"""
        excluded = [
            "build", "cmake-build", "_autogen", "3rdparty",
            "third_party", "thirdparty", "vendor", "node_modules",
            ".git", "__pycache__",
        ]
        parts = Path(rel_path).parts
        return any(excl in parts for excl in excluded)

    def _parse_includes(self, file_path: Path) -> list[dict]:
        """解析单个文件中的 #include 指令"""
        includes = []

        try:
            content = file_path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            return includes

        # 匹配 #include "..." 和 #include <...>
        pattern = re.compile(
            r'^\s*#\s*include\s+([<"])(.+?)([>"])\s*',
            re.MULTILINE,
        )

        for match in pattern.finditer(content):
            bracket_open = match.group(1)
            path = match.group(2).strip()
            bracket_close = match.group(3)

            includes.append({
                "raw": match.group(0).strip(),
                "path": path,
                "is_quoted": bracket_open == '"',  # "" = quoted, <> = angle
            })

        return includes

    def _resolve_include(self, inc: dict, source_file: Path) -> dict:
        """
        解析单个 #include 指令, 判断是项目本地还是外部。

        返回: {"type": "local"|"external"|"unresolved", "path": Path|None}
        """
        path = inc["path"]
        is_quoted = inc["is_quoted"]

        # ---- Step 1: 已知外部库快速判断 ----
        if self._is_known_external(path):
            return {"type": "external", "path": None}

        # ---- Step 2: 引号形式 → 优先本地查找 ----
        if is_quoted:
            # 2a. 相对于源文件所在目录
            source_dir = source_file.parent
            candidate = source_dir / path
            if candidate.exists():
                return {"type": "local", "path": candidate}

            # 2b. 相对于项目根目录
            candidate = self.project_root / path
            if candidate.exists():
                return {"type": "local", "path": candidate}

            # 2c. 在 header index 中按文件名查找
            filename = Path(path).name
            if filename in self._header_index:
                return {"type": "local", "path": self._header_index[filename]}

        # ---- Step 3: 尖括号形式 → 检查是否碰巧在项目内 ----
        # 有些项目用 #include <...> 引用自己的头文件 (如 CMake target_include_directories)
        filename = Path(path).name
        if filename in self._header_index:
            return {"type": "local", "path": self._header_index[filename]}

        # 也检查相对于项目的路径
        candidate = self.project_root / path
        if candidate.exists():
            return {"type": "local", "path": candidate}

        # ---- Step 4: 已知外部库二次判断 (带路径前缀) ----
        if self._has_third_party_prefix(path):
            return {"type": "external", "path": None}

        # ---- Step 5: 无法确定 → 保守标记为 external ----
        return {"type": "external", "path": None}

    def _is_known_external(self, path: str) -> bool:
        """检查是否匹配已知的外部库模式"""
        # 纯文件名匹配 (不带路径)
        filename = Path(path).name
        bare = filename.rsplit(".", 1)[0] if "." in filename else filename
        if bare in self.EXTERNAL_PATTERNS:
            return True

        # 路径前缀匹配
        if self._has_third_party_prefix(path):
            return True

        return False

    def _has_third_party_prefix(self, path: str) -> bool:
        """检查路径是否以已知第三方库前缀开头"""
        for prefix in self.THIRD_PARTY_PREFIXES:
            if path.startswith(prefix):
                return True
        return False


# ============================================================
# 便捷函数
# ============================================================

def resolve_project_files(project_path: Path,
                          source_extensions: tuple = (".cpp", ".cc", ".cxx")) -> list[Path]:
    """
    一站式: 给定项目根目录, 返回需要分析的所有文件。

    只返回项目自己编写的代码:
      - 所有源文件 (.cpp/.cc/cxx)
      - 通过 #include 引用的项目本地头文件
      - 不包含: 标准库、Qt、Boost 等外部库
    """
    walker = _make_walker(project_path)

    # 收集源文件
    source_files = []
    for ext in source_extensions:
        for f in project_path.rglob(f"*{ext}"):
            rel = str(f.relative_to(project_path))
            if not _is_excluded(rel):
                source_files.append(f)

    logger.info(f"Found {len(source_files)} source files")

    # 解析头文件
    resolver = HeaderResolver(project_path)
    all_files = resolver.resolve_all(source_files)

    return all_files


def _make_walker(project_path: Path):
    """为避免循环导入, 内联创建 ProjectWalker"""
    from utils.file_walker import ProjectWalker
    return ProjectWalker(project_path)


def _is_excluded(rel_path: str) -> bool:
    excluded_dirs = [
        "build", "cmake-build", "_autogen", "3rdparty",
        "third_party", "thirdparty", "vendor",
    ]
    parts = Path(rel_path).parts
    return any(e in parts for e in excluded_dirs)
