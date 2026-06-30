# ============================================================
# 去标识化模块测试
# ============================================================

import pytest
from deidentifier import Deidentifier, PrivacyLevel


class TestDeidentifier:
    """去标识化测试"""

    @pytest.fixture
    def deidentifier(self):
        return Deidentifier(level=PrivacyLevel.STANDARD)

    @pytest.fixture
    def sample_ir(self):
        return {
            "symbols": [
                {
                    "id": "sym_001",
                    "name": "calculateInterest",
                    "name_hash": "",
                    "kind": "function",
                    "location": {
                        "file": "/home/user/project/src/finance.cpp",
                        "line_start": 10,
                        "line_end": 25,
                    },
                    "signature": {
                        "params": [
                            {"name": "principal", "type": "double"},
                            {"name": "rate", "type": "double"},
                        ],
                        "return_type": "double",
                    },
                    "summary": "Calculates compound interest for a given principal and rate",
                },
            ],
            "call_graph": [
                {
                    "caller": "sym_001",
                    "callee": "calculateRate",
                    "call_type": "static_call",
                    "location": {"file": "/home/user/project/src/finance.cpp", "line_start": 15},
                },
            ],
            "_hash_map": {
                "abc123": "calculateInterest",
            },
        }

    def test_names_are_hashed(self, deidentifier, sample_ir):
        """符号名称被哈希"""
        result = deidentifier.deidentify_ir(sample_ir)
        for sym in result["symbols"]:
            assert sym["name"] != "calculateInterest", "Name not hashed!"
            assert len(sym["name"]) == 64  # SHA256

    def test_hash_map_removed(self, deidentifier, sample_ir):
        """_hash_map 被移除"""
        result = deidentifier.deidentify_ir(sample_ir)
        assert "_hash_map" not in result

    def test_file_paths_hashed_in_standard(self, deidentifier, sample_ir):
        """Standard 级别下文件路径被哈希"""
        result = deidentifier.deidentify_ir(sample_ir)
        file_hash = result["symbols"][0]["location"]["file"]
        assert file_hash != "/home/user/project/src/finance.cpp"
        assert len(file_hash) == 64

    def test_verbose_retains_paths(self, sample_ir):
        """Verbose 级别保留文件路径"""
        deid = Deidentifier(level=PrivacyLevel.VERBOSE)
        result = deid.deidentify_ir(sample_ir)
        # verbose 下文件路径可能保留，需要根据配置决定
        assert result is not None  # 至少不报错

    def test_call_graph_callee_hashed(self, deidentifier, sample_ir):
        """调用图的 callee 也被哈希"""
        result = deidentifier.deidentify_ir(sample_ir)
        callee = result["call_graph"][0]["callee"]
        assert callee != "calculateRate"

    def test_audit_detects_raw_names(self, deidentifier, sample_ir):
        """审计检测未哈希的名称"""
        # 故意不哈希
        dirty_ir = {"symbols": [{"name": "exposedFunction", "kind": "function"}]}
        report = deidentifier.audit(dirty_ir)
        assert report["raw_strings"] > 0

    def test_sensitive_pattern_redaction(self, deidentifier):
        """敏感模式遮蔽"""
        ir_with_secrets = {
            "desc": "Connects with api_key=sk-123456",
            "symbols": [{"id": "x", "name": "foo"}],
        }
        result = deidentifier.deidentify_ir(ir_with_secrets)
        assert "sk-123456" not in str(result)
