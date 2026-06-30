# ============================================================
# 项目文件遍历与分类
# ============================================================
"""
安全地遍历项目目录，对文件进行分类。

- 源码文件 (按语言)
- 构建文件 (CMakeLists.txt, .pro, Makefile)
- 资源文件 (.ui, .qml, .qrc, .png)
- 配置文件 (.json, .yaml, .ini)
- 第三方代码 (自动识别)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from loguru import logger


@dataclass
class FileCategory:
    """文件分类结果"""
    sources: list[Path] = field(default_factory=list)
    headers: list[Path] = field(default_factory=list)
    ui_files: list[Path] = field(default_factory=list)
    qml_files: list[Path] = field(default_factory=list)
    qrc_files: list[Path] = field(default_factory=list)
    build_files: list[Path] = field(default_factory=list)
    resources: list[Path] = field(default_factory=list)
    config_files: list[Path] = field(default_factory=list)
    third_party: list[Path] = field(default_factory=list)
    skipped: list[Path] = field(default_factory=list)


class ProjectWalker:
    """项目文件遍历器"""

    # C++ 源码扩展名
    CPP_SOURCE_EXTS = {".cpp", ".cc", ".cxx", ".c", ".C"}
    CPP_HEADER_EXTS = {".h", ".hpp", ".hxx", ".H"}

    # Qt 特有文件
    QT_UI_EXTS = {".ui"}
    QT_QML_EXTS = {".qml"}
    QT_QRC_EXTS = {".qrc"}

    # 构建文件
    BUILD_FILES = {
        "CMakeLists.txt", "*.cmake", "*.pro", "*.pri", "*.prf",
        "Makefile", "*.mk", "*.gradle", "meson.build", "BUILD",
    }

    # 敏感路径模式 (第三方代码)
    THIRD_PARTY_PATTERNS = [
        "3rdparty", "third_party", "thirdparty", "vendor",
        "external", "extern", "libs", "deps",
        "node_modules", "bower_components",
    ]

    def __init__(self, project_path: Path,
                 exclude_patterns: list[str] | None = None):
        self.project_path = project_path
        self.exclude_patterns = exclude_patterns or [
            "build/*", "cmake-build-*/*", "*.moc", "moc_*.cpp",
            "ui_*.h", "qrc_*.cpp", "*_autogen/*",
        ]

    def walk(self) -> FileCategory:
        """遍历项目并分类"""
        logger.info(f"Walking project: {self.project_path}")
        category = FileCategory()

        if not self.project_path.exists():
            logger.error(f"Project path does not exist: {self.project_path}")
            return category

        for file_path in self.project_path.rglob("*"):
            if not file_path.is_file():
                continue
            if self._should_skip(file_path):
                category.skipped.append(file_path)
                continue

            rel = file_path.relative_to(self.project_path)
            if self._is_third_party(rel):
                category.third_party.append(file_path)
                continue

            ext = file_path.suffix
            name = file_path.name

            if ext in self.CPP_SOURCE_EXTS:
                category.sources.append(file_path)
            elif ext in self.CPP_HEADER_EXTS:
                category.headers.append(file_path)
            elif ext in self.QT_UI_EXTS:
                category.ui_files.append(file_path)
            elif ext in self.QT_QML_EXTS:
                category.qml_files.append(file_path)
            elif ext in self.QT_QRC_EXTS:
                category.qrc_files.append(file_path)
            elif name in ("CMakeLists.txt", "Makefile", "meson.build", "BUILD"):
                category.build_files.append(file_path)
            elif name.endswith(".pro") or name.endswith(".cmake"):
                category.build_files.append(file_path)
            elif ext in (".png", ".jpg", ".jpeg", ".svg", ".ico", ".bmp",
                        ".gif", ".xpm", ".ttf", ".woff", ".woff2"):
                category.resources.append(file_path)
            elif ext in (".json", ".yaml", ".yml", ".ini", ".cfg", ".conf", ".xml"):
                category.config_files.append(file_path)
            else:
                category.resources.append(file_path)

        logger.info(
            f"Walk complete: {len(category.sources)} sources, "
            f"{len(category.headers)} headers, "
            f"{len(category.ui_files)} ui, "
            f"{len(category.qml_files)} qml"
        )
        return category

    def _should_skip(self, file_path: Path) -> bool:
        """检查文件是否应该被跳过"""
        from fnmatch import fnmatch

        try:
            rel_path = str(file_path.relative_to(self.project_path))
        except ValueError:
            return False

        for pattern in self.exclude_patterns:
            if fnmatch(rel_path, pattern):
                return True

        # 跳过超大文件 (>1MB)
        try:
            if file_path.stat().st_size > 1_048_576:
                logger.debug(f"Skipping large file: {rel_path}")
                return True
        except OSError:
            return True

        return False

    def _is_third_party(self, rel_path: Path) -> bool:
        """判断文件是否在第三方代码目录中"""
        parts = rel_path.parts
        for pattern in self.THIRD_PARTY_PATTERNS:
            if pattern in parts:
                return True
        return False
