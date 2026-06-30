# ============================================================
# Tree-sitter 基础封装
# ============================================================
"""
通用的 tree-sitter 解析封装，支持多种语言。

设计原则:
- 不依赖语言特定的 tree-sitter binding 包
- 使用 tree-sitter 的 Language 对象进行动态加载
- 提供统一的 AST 查询接口
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from loguru import logger


@dataclass
class ParseResult:
    """单个文件的解析结果"""
    file_path: Path
    language: str
    ast_root: Any  # tree-sitter Node (root)
    source_bytes: bytes
    success: bool
    error_message: Optional[str] = None


class TreeSitterBase:
    """Tree-sitter 基础解析器"""

    def __init__(self):
        self._parser = None
        self._language = None
        self._lang_module = None

    def _ensure_language(self):
        """确保语言模块已加载（子类实现）"""
        raise NotImplementedError

    def parse_file(self, file_path: Path) -> ParseResult:
        """解析单个文件，返回 AST 根节点"""
        self._ensure_language()

        try:
            source_bytes = file_path.read_bytes()

            # 检查文件大小
            if len(source_bytes) > 1_048_576:  # 1MB
                logger.warning(f"Skipping large file: {file_path}")
                return ParseResult(
                    file_path=file_path,
                    language=self._language_name,
                    ast_root=None,
                    source_bytes=source_bytes,
                    success=False,
                    error_message="File too large (>1MB)",
                )

            tree = self._parser.parse(source_bytes)
            root = tree.root_node

            if root.has_error:
                logger.debug(f"Parse errors in {file_path.name} (tree may still be usable)")

            return ParseResult(
                file_path=file_path,
                language=self._language_name,
                ast_root=root,
                source_bytes=source_bytes,
                success=True,
            )

        except UnicodeDecodeError as e:
            logger.error(f"Encoding error in {file_path}: {e}")
            return ParseResult(
                file_path=file_path,
                language=self._language_name,
                ast_root=None,
                source_bytes=b"",
                success=False,
                error_message=f"UnicodeDecodeError: {e}",
            )
        except Exception as e:
            logger.error(f"Failed to parse {file_path}: {e}")
            return ParseResult(
                file_path=file_path,
                language=self._language_name,
                ast_root=None,
                source_bytes=b"",
                success=False,
                error_message=str(e),
            )

    def query_ast(
        self,
        root: Any,
        query_string: str,
    ) -> list[dict[str, Any]]:
        """用 S-expression 查询 AST，返回捕获列表"""
        try:
            query = self._language.query(query_string)
            captures = query.captures(root)

            results: list[dict[str, Any]] = []
            for node, capture_name in captures:
                results.append({
                    "capture": capture_name,
                    "node": node,
                    "text": node.text.decode("utf-8") if hasattr(node, "text") else str(node),
                    "start_point": node.start_point,
                    "end_point": node.end_point,
                })

            return results

        except Exception as e:
            logger.error(f"Query failed: {e}")
            return []

    def extract_text(self, node: Any, source: bytes) -> str:
        """从节点中提取源码文本"""
        return source[node.start_byte:node.end_byte].decode("utf-8", errors="replace")

    def find_all_of_kind(self, root: Any, kind: str) -> list[Any]:
        """查找所有指定类型的子节点"""
        cursor = root.walk()
        results: list[Any] = []

        def _visit():
            if cursor.node.type == kind:
                results.append(cursor.node)

        self._walk_tree(cursor, _visit)
        return results

    @staticmethod
    def _walk_tree(cursor, callback) -> None:
        """深度优先遍历 AST"""
        callback()
        if cursor.goto_first_child():
            TreeSitterBase._walk_tree(cursor, callback)
            while cursor.goto_next_sibling():
                TreeSitterBase._walk_tree(cursor, callback)
            cursor.goto_parent()
