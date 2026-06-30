# ============================================================
# 去标识化引擎
# ============================================================
"""
对 IR 中的所有敏感信息进行去标识化处理。

核心原则: 出去的是"关系的骨架"，不是"内容的血肉"。

- 符号名称 → SHA256 哈希
- 字符串字面量 → 剥离
- 注释 → 剥离
- 文件路径 → 条件哈希 (取决于隐私级别)
- 类型签名 → 保留 (泛化信息，无法还原源码)
- 复杂度指标 → 保留 (统计信息)
"""

from __future__ import annotations

import hashlib
import re
from enum import Enum
from typing import Any, Callable

from loguru import logger


class PrivacyLevel(str, Enum):
    MINIMAL = "minimal"
    STANDARD = "standard"
    VERBOSE = "verbose"


class Deidentifier:
    """IR 去标识化处理器"""

    def __init__(self, level: PrivacyLevel = PrivacyLevel.STANDARD,
                 hash_algorithm: str = "sha256",
                 sensitive_patterns: list[str] | None = None,
                 field_rules: dict[str, Any] | None = None):
        self.level = level
        self.hash_algorithm = hash_algorithm
        self.sensitive_patterns = sensitive_patterns or [
            r"(?i)(password|secret|api[_-]?key|token|auth[_-]?token|"
            r"private[_-]?key|credential)",
        ]
        self._compiled_patterns = [re.compile(p) for p in self.sensitive_patterns]
        self.field_rules = field_rules or {}
        # 哈希缓存 (相同输入→相同输出，防止重复计算)
        self._hash_cache: dict[str, str] = {}

    # -------------------------------------------------------
    # Public API
    # -------------------------------------------------------

    def deidentify_ir(self, ir: dict) -> dict:
        """对整个 IR 进行去标识化处理"""
        logger.info(f"Deidentifying IR with privacy level: {self.level.value}")

        # 处理 symbols 列表
        if "symbols" in ir:
            ir["symbols"] = [
                self._deidentify_symbol(s) for s in ir["symbols"]
            ]

        # 处理数据流 (移除变量名)
        if "data_flow" in ir:
            for df in ir["data_flow"]:
                if "variable_name" in df:
                    df["variable_name"] = self._hash(df["variable_name"])

        # 清理 _hash_map (绝不出本地)
        ir.pop("_hash_map", None)

        # 移除原始注释内容（如果存在）
        ir.pop("comments", None)
        ir.pop("raw_strings", None)

        # 应用模式级敏感词遮蔽
        ir = self._apply_pattern_redaction(ir)

        logger.info("Deidentification complete")
        return ir

    def hash_name(self, name: str) -> str:
        """对单个名称生成哈希"""
        return self._hash(name)

    def hash_map(self) -> dict[str, str]:
        """返回哈希映射表 (哈希→原名) — 仅保留在本地"""
        return dict(self._hash_cache)

    # -------------------------------------------------------
    # Internal
    # -------------------------------------------------------

    def _deidentify_symbol(self, symbol: dict) -> dict:
        """对单个符号进行去标识化"""
        s = symbol.copy()

        # 始终哈希的字段
        for field in ["name", "name_hash"]:
            if field in s and s[field]:
                # 如果已经是哈希格式就不重复处理
                if not self._looks_like_hash(s[field]):
                    s[field] = self._hash(s[field])

        # 文件路径 — 条件哈希
        if "location" in s and "file" in s["location"]:
            if self.level != PrivacyLevel.VERBOSE:
                fpath = s["location"]["file"]
                if isinstance(fpath, str) and not self._looks_like_hash(fpath):
                    s["location"]["file"] = self._hash(fpath)

        # 签名中的参数名
        if "signature" in s and s["signature"]:
            sig = s["signature"]
            if "params" in sig:
                for param in sig["params"]:
                    if "name" in param:
                        param["name"] = self._hash(param["name"])

        # 基类哈希
        if "base_classes" in s:
            s["base_classes"] = [
                self._hash(bc) if not self._looks_like_hash(bc) else bc
                for bc in s["base_classes"]
            ]

        return s

    def _apply_pattern_redaction(self, ir: dict) -> dict:
        """对 IR 中的所有字符串值应用敏感模式遮蔽"""
        def _redact_strings(obj):
            if isinstance(obj, dict):
                return {k: _redact_strings(v) for k, v in obj.items()}
            elif isinstance(obj, list):
                return [_redact_strings(item) for item in obj]
            elif isinstance(obj, str):
                for pattern in self._compiled_patterns:
                    if pattern.search(obj):
                        return "[REDACTED]"
                return obj
            else:
                return obj

        return _redact_strings(ir)

    def _hash(self, text: str) -> str:
        """生成文本的 SHA256 哈希"""
        if text in self._hash_cache:
            return self._hash_cache[text]

        h = hashlib.new(self.hash_algorithm)
        h.update(text.encode("utf-8"))
        hashed = h.hexdigest()
        self._hash_cache[hashed] = text  # 反向映射
        return hashed

    @staticmethod
    def _looks_like_hash(text: str) -> bool:
        """判断文本是否已经是哈希值"""
        if len(text) == 64 and all(c in "0123456789abcdef" for c in text):
            return True
        return False

    # -------------------------------------------------------
    # Privacy audit
    # -------------------------------------------------------

    def audit(self, ir: dict) -> dict[str, Any]:
        """审计 IR 的隐私保护程度"""
        issues = []
        stats = {"total_strings": 0, "hashed_strings": 0, "raw_strings": 0}

        def _scan(obj, path=""):
            if isinstance(obj, dict):
                for k, v in obj.items():
                    _scan(v, f"{path}.{k}")
            elif isinstance(obj, list):
                for i, item in enumerate(obj):
                    _scan(item, f"{path}[{i}]")
            elif isinstance(obj, str):
                stats["total_strings"] += 1
                if Deidentifier._looks_like_hash(obj):
                    stats["hashed_strings"] += 1
                else:
                    stats["raw_strings"] += 1
                    # 检查是否看起来像原始代码标识符
                    if re.match(r'^[a-zA-Z_]\w*$', obj) and len(obj) > 2:
                        issues.append(f"Unhashed identifier at {path}: '{obj}'")

        _scan(ir)
        stats["issues"] = issues
        stats["pass"] = len(issues) == 0

        return stats
