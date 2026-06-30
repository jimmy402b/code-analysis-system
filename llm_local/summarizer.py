# ============================================================
# 本地 LLM 语义摘要模块
# ============================================================
"""
使用本地部署的代码小模型 (ollama / llama.cpp) 生成函数级别的语义摘要。

摘要格式: 一行英文描述，说明该函数的业务用途。
例如: "Validates user login credentials against the database and returns a session token."

设计原则:
- 小模型可以读取原始源码 (本地边界内)
- 输出的是自然语言摘要 (不含原始代码)
- 摘要随 IR 上传到云端供大模型使用
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

from loguru import logger


class LocalSummarizer:
    """本地 LLM 语义摘要生成器"""

    # 摘要提示词模板
    SUMMARY_PROMPT = (
        "You are a code analysis assistant. Given the following C++ function, "
        "write a ONE-SENTENCE English summary describing what it does. "
        "Focus on the business logic, not syntax details. "
        "Do NOT include any code in your response. "
        "If the function is a Qt signal/slot, mention that.\n\n"
        "Function name: {func_name}\n"
        "Code:\n```cpp\n{code}\n```\n\n"
        "Summary:"
    )

    def __init__(self, ollama_host: str = "http://localhost:11434",
                 model: str = "qwen3-coder:7b-q4_K_M",
                 timeout: int = 120):
        self.ollama_host = ollama_host
        self.model = model
        self.timeout = timeout
        self._available = False
        self._check_availability()

    def _check_availability(self) -> None:
        """检查 ollama 服务是否可用"""
        try:
            import urllib.request
            req = urllib.request.Request(f"{self.ollama_host}/api/tags")
            with urllib.request.urlopen(req, timeout=5) as resp:
                data = json.loads(resp.read())
                models = [m["name"] for m in data.get("models", [])]
                if self.model in models or any(self.model.split(":")[0] in m for m in models):
                    self._available = True
                    logger.info(f"Local LLM available: {self.model}")
                else:
                    logger.warning(
                        f"Model {self.model} not found in ollama. "
                        f"Available models: {models}"
                    )
        except Exception as e:
            logger.warning(f"Local LLM not available: {e}")

    def summarize_symbols(
        self,
        symbols: list,
        project_path: Path,
        hash_map: dict[str, str],
    ) -> list:
        """为符号列表生成语义摘要"""
        if not self._available:
            logger.warning("Local LLM unavailable, skipping summarization")
            return symbols

        # 只摘要函数/方法
        func_symbols = [
            s for s in symbols
            if hasattr(s, 'kind') and str(s.kind) in (
                'SymbolKind.FUNCTION', 'SymbolKind.METHOD',
                'SymbolKind.CONSTRUCTOR', 'SymbolKind.DESTRUCTOR',
                'SymbolKind.SIGNAL', 'SymbolKind.SLOT',
                'function', 'method', 'constructor', 'destructor',
                'signal', 'slot',
            )
        ]
        logger.info(f"Summarizing {len(func_symbols)} functions...")

        from tqdm import tqdm
        batch_size = 10

        for i in tqdm(range(0, len(func_symbols), batch_size), desc="Summarizing"):
            batch = func_symbols[i:i + batch_size]
            for sym in batch:
                try:
                    summary = self._summarize_one(sym, project_path, hash_map)
                    if summary:
                        sym.summary = summary
                except Exception as e:
                    logger.debug(f"Failed to summarize {sym.id}: {e}")

        return symbols

    def _summarize_one(self, sym, project_path: Path, hash_map: dict) -> Optional[str]:
        """为单个符号生成摘要"""
        # 从 hash_map 获取原始名称
        func_name = hash_map.get(sym.name_hash, f"function_{sym.id}")

        # 获取源码
        code = self._read_source(sym, project_path, hash_map)
        if code is None:
            return None

        prompt = self.SUMMARY_PROMPT.format(
            func_name=func_name,
            code=code[:2000],  # 限制上下文长度
        )

        try:
            import urllib.request

            req_body = json.dumps({
                "model": self.model,
                "prompt": prompt,
                "stream": False,
                "options": {
                    "temperature": 0.0,
                    "num_predict": 64,
                },
            }).encode("utf-8")

            req = urllib.request.Request(
                f"{self.ollama_host}/api/generate",
                data=req_body,
                headers={"Content-Type": "application/json"},
            )

            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read())
                summary = data.get("response", "").strip()
                # 清理常见的无用前缀
                for prefix in ["Summary:", "This function", "The function"]:
                    if summary.startswith(prefix):
                        break
                else:
                    summary = summary
                return summary[:200] if summary else None

        except Exception as e:
            logger.debug(f"Ollama request failed: {e}")
            return None

    def _read_source(self, sym, project_path: Path, hash_map: dict) -> Optional[str]:
        """读取符号对应的源码"""
        try:
            file_hash = sym.location.file_hash
            # 从 hash_map 反查文件路径
            file_path_str = hash_map.get(file_hash)
            if file_path_str is None:
                # 尝试直接路径匹配
                return None

            file_path = Path(file_path_str)
            if not file_path.is_absolute():
                file_path = project_path / file_path

            if not file_path.exists():
                return None

            lines = file_path.read_text(encoding="utf-8", errors="replace").split("\n")
            start = max(0, sym.location.line_start - 1)
            end = min(len(lines), sym.location.line_end)
            selected = lines[start:end + 10]  # 多读 10 行获取上下文
            return "\n".join(selected)

        except Exception as e:
            logger.debug(f"Failed to read source for {sym.id}: {e}")
            return None
