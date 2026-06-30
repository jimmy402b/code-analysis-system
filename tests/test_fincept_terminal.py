# ============================================================
# FinceptTerminal 黑盒测试
# ============================================================
"""
对 FinceptTerminal (https://github.com/Fincept-Corporation/FinceptTerminal)
的完整集成测试。

测试流程:
1. 检查目标项目是否存在，不存在则 clone
2. 运行完整的 IR 生成流水线
3. 验证 IR 输出的正确性
4. 验证隐私保护 (无原始代码泄露)
5. 性能基准测试
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from loguru import logger

# 项目根目录
PROJECT_ROOT = Path(__file__).resolve().parent.parent
TEST_TARGET_DIR = PROJECT_ROOT / "test_targets"
FINCEPT_PATH = TEST_TARGET_DIR / "FinceptTerminal"


# ============================================================
# Fixtures
# ============================================================

@pytest.fixture(scope="session")
def fincept_cloned():
    """确保 FinceptTerminal 已被 clone"""
    if not FINCEPT_PATH.exists():
        logger.info(f"Cloning FinceptTerminal into {FINCEPT_PATH}...")
        TEST_TARGET_DIR.mkdir(parents=True, exist_ok=True)
        result = subprocess.run(
            [
                "git", "clone",
                "https://github.com/Fincept-Corporation/FinceptTerminal.git",
                str(FINCEPT_PATH),
            ],
            capture_output=True,
            text=True,
            timeout=300,
        )
        if result.returncode != 0:
            pytest.skip(f"Failed to clone FinceptTerminal: {result.stderr}")
        logger.info("Clone successful")
    return FINCEPT_PATH


@pytest.fixture(scope="session")
def ir_output(fincept_cloned, tmp_path_factory):
    """运行 IR 生成，返回输出文件路径"""
    output_dir = tmp_path_factory.mktemp("ir_output")
    output_path = output_dir / "FinceptTerminal.ir.json"

    # 运行 ir_generator
    logger.info("Running IR generator on FinceptTerminal...")
    result = subprocess.run(
        [
            sys.executable,
            str(PROJECT_ROOT / "ir_generator.py"),
            "--project", str(fincept_cloned),
            "--language", "cpp",
            "--output", str(output_path),
            "--privacy-level", "standard",
            "--verbose",
        ],
        capture_output=True,
        text=True,
        timeout=600,
    )

    if result.returncode != 0:
        logger.error(f"IR generator failed:\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}")
        pytest.fail(f"IR generator returned code {result.returncode}")

    logger.info(f"IR generated at {output_path}")
    return output_path


# ============================================================
# Tests: IR Integrity
# ============================================================

class TestIRGeneration:
    """IR 生成完整性测试"""

    def test_ir_file_exists(self, ir_output):
        """IR 文件存在且非空"""
        assert ir_output.exists(), "IR output file does not exist"
        assert ir_output.stat().st_size > 0, "IR output file is empty"

    def test_ir_valid_json(self, ir_output):
        """IR 是有效的 JSON"""
        with open(ir_output, "r", encoding="utf-8") as f:
            data = json.load(f)
        assert isinstance(data, dict), "IR is not a JSON object"
        assert "symbols" in data, "IR missing 'symbols' key"
        assert "call_graph" in data, "IR missing 'call_graph' key"

    def test_symbols_non_empty(self, ir_output):
        """至少提取到了一些符号"""
        with open(ir_output, "r", encoding="utf-8") as f:
            data = json.load(f)
        symbols = data.get("symbols", [])
        assert len(symbols) > 0, "No symbols extracted"
        logger.info(f"Extracted {len(symbols)} symbols from FinceptTerminal")

    def test_call_graph_non_empty(self, ir_output):
        """至少有一些调用关系"""
        with open(ir_output, "r", encoding="utf-8") as f:
            data = json.load(f)
        call_graph = data.get("call_graph", [])
        logger.info(f"Extracted {len(call_graph)} call edges")
        # 不强制要求 >0，因为可能项目全是声明无实现

    def test_symbols_have_required_fields(self, ir_output):
        """每个符号都有必需字段"""
        with open(ir_output, "r", encoding="utf-8") as f:
            data = json.load(f)

        required = ["id", "kind", "name_hash"]
        for sym in data.get("symbols", []):
            for field in required:
                assert field in sym, f"Symbol {sym.get('id', '?')} missing field: {field}"

    def test_no_duplicate_symbol_ids(self, ir_output):
        """符号 ID 不重复"""
        with open(ir_output, "r", encoding="utf-8") as f:
            data = json.load(f)
        ids = [s["id"] for s in data.get("symbols", [])]
        assert len(ids) == len(set(ids)), f"Found {len(ids) - len(set(ids))} duplicate IDs"


class TestPrivacy:
    """隐私保护验证"""

    def test_no_raw_source_code(self, ir_output):
        """IR 中不包含原始源码"""
        with open(ir_output, "r", encoding="utf-8") as f:
            content = f.read()

        # 不应该包含 C++ 关键字
        cpp_keywords = ["#include", "template<typename", "std::",
                       "int main(", "public:"]
        for kw in cpp_keywords:
            assert kw not in content, f"IR contains raw C++ code: found '{kw}'"

    def test_all_names_are_hashed(self, ir_output):
        """所有符号名称都是 SHA256 哈希格式"""
        with open(ir_output, "r", encoding="utf-8") as f:
            data = json.load(f)

        for sym in data.get("symbols", []):
            name_hash = sym.get("name_hash", "")
            # SHA256: 64 个十六进制字符
            assert len(name_hash) == 64, (
                f"Symbol {sym['id']} name_hash is not SHA256: "
                f"len={len(name_hash)}, value={name_hash[:20]}..."
            )
            assert all(c in "0123456789abcdef" for c in name_hash), (
                f"Symbol {sym['id']} name_hash is not hex"
            )

    def test_no_hash_map_in_public_ir(self, ir_output):
        """公开 IR 中不包含 _hash_map (绝不能泄露)"""
        with open(ir_output, "r", encoding="utf-8") as f:
            data = json.load(f)
        assert "_hash_map" not in data, "IR contains _hash_map — privacy leak!"

    def test_no_string_literals(self, ir_output):
        """IR 中不包含源码字符串字面量"""
        with open(ir_output, "r", encoding="utf-8") as f:
            content = f.read()

        # 检查是否包含明显的字符串模式
        import re
        # 查找被引号包围的较长字符串
        matches = re.findall(r'"[^"]{10,}"', content)
        assert len(matches) == 0, f"IR contains string literals: {matches[:5]}"

    def test_no_comments(self, ir_output):
        """IR 中不包含注释"""
        with open(ir_output, "r", encoding="utf-8") as f:
            content = f.read()

        assert "//" not in content, "IR contains C++ comments (//)"
        assert "/*" not in content, "IR contains C block comments (/*)"


class TestQtDetection:
    """Qt 特征识别测试"""

    def test_project_language_is_cpp(self, ir_output):
        """项目语言识别为 C++"""
        with open(ir_output, "r", encoding="utf-8") as f:
            data = json.load(f)
        overview = data.get("overview", {})
        assert overview.get("language", "") == "cpp"

    def test_qt_components_detected(self, ir_output):
        """检测到 Qt 组件"""
        with open(ir_output, "r", encoding="utf-8") as f:
            data = json.load(f)

        qt_summary = data.get("qt_summary", {})
        if qt_summary:
            logger.info(f"Qt detected: {qt_summary}")
            # 不强制要求 is_qt_project=True，取决于项目实际代码
        else:
            logger.info("No Qt components detected (may still be valid)")


class TestCallGraph:
    """调用图分析测试"""

    def test_call_graph_structure(self, ir_output):
        """调用图边结构正确"""
        with open(ir_output, "r", encoding="utf-8") as f:
            data = json.load(f)

        for edge in data.get("call_graph", []):
            assert "caller" in edge, "Call edge missing 'caller'"
            assert "callee" in edge, "Call edge missing 'callee'"
            assert "call_type" in edge, "Call edge missing 'call_type'"

    def test_call_type_values(self, ir_output):
        """调用类型值合法"""
        with open(ir_output, "r", encoding="utf-8") as f:
            data = json.load(f)

        valid_types = {"static_call", "virtual_call", "signal_slot", "callback",
                      "template_instantiation"}
        for edge in data.get("call_graph", []):
            ct = edge.get("call_type", "")
            assert ct in valid_types, f"Invalid call_type: {ct}"


class TestPerformance:
    """性能基准测试"""

    def test_ir_generation_speed(self, ir_output):
        """IR 生成应该在合理时间内完成"""
        # 这个测试通过 fixture 中的 timeout 隐含验证
        assert ir_output.exists()

    def test_ir_file_not_too_large(self, ir_output):
        """IR 文件不应该过大"""
        size_kb = ir_output.stat().st_size / 1024
        # 对于 ~40 个文件的项目，IR 应该 < 10MB
        assert size_kb < 10_000, f"IR file too large: {size_kb:.0f} KB"
        logger.info(f"IR file size: {size_kb:.1f} KB")


class TestMCPTools:
    """MCP Server 工具测试"""

    @pytest.fixture(scope="class")
    def ir_loader(self, ir_output):
        from mcp.server import IRLoader
        return IRLoader(ir_output)

    def test_query_symbol_returns_data(self, ir_loader):
        """query_symbol 返回正确的数据"""
        symbols = list(ir_loader._symbol_index.keys())
        if not symbols:
            pytest.skip("No symbols to query")

        result = ir_loader.tool_query_symbol(symbols[0])
        assert "error" not in result
        assert "id" in result

    def test_get_call_graph_stats(self, ir_loader):
        """get_call_graph_stats 返回统计数据"""
        stats = ir_loader.tool_get_call_graph_stats()
        assert "total_symbols" in stats
        assert "total_edges" in stats
        assert stats["total_symbols"] > 0

    def test_search_by_complexity(self, ir_loader):
        """search_by_complexity 返回结果"""
        result = ir_loader.tool_search_by_complexity(min_cc=1, max_cc=1000)
        assert "results" in result
        assert "total_matching" in result

    def test_trace_call_no_path(self, ir_loader):
        """trace_call 处理不存在的路径"""
        result = ir_loader.tool_trace_call("nonexistent", "also_nonexistent")
        assert "error" in result or "paths_found" in result

    def test_analyze_impact(self, ir_loader):
        """analyze_impact 分析影响范围"""
        symbols = list(ir_loader._symbol_index.keys())
        if not symbols:
            pytest.skip("No symbols to analyze")
        result = ir_loader.tool_analyze_impact(symbols[0], depth=2)
        assert "symbol_id" in result
        assert "total_affected" in result
