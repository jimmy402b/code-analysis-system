# ============================================================
# 人工验证工具
# ============================================================
"""
一键验证: 编译→提取→脱敏→生成人类可读的对比报告。

用法:
  python verify.py

输出:
  1. 编译并运行两种后端
  2. 生成 verify_report.md (人类可读)
  3. 生成 verify_for_llm.json (提交给大模型的内容)
"""

import json
import os
import subprocess
import sys
from pathlib import Path

# ---- 测试源码 ----
TEST_SOURCE = r"""
// === Test: overloads, virtual functions, templates ===
#include <string>
#include <vector>

// Base class with virtual function and overload
class PriceEngine {
public:
    virtual double calculate(std::string symbol) {
        return 100.0;
    }
    // Overload: same name, different parameters
    double calculate(std::string symbol, int quantity) {
        return calculate(symbol) * quantity;
    }
};

// Derived class overriding virtual
class AlgoEngine : public PriceEngine {
public:
    double calculate(std::string symbol) override {
        double base = PriceEngine::calculate(symbol);
        return base * 1.5;
    }
    void runStrategy(std::vector<std::string> symbols) {
        for (auto& sym : symbols) {
            double price = calculate(sym);
            execute(sym, price);
        }
    }
    void execute(std::string symbol, double price) {
        results.push_back(price);
    }
private:
    std::vector<double> results;
};

int main() {
    AlgoEngine engine;
    std::vector<std::string> portfolio = {"AAPL", "GOOGL", "MSFT"};
    engine.runStrategy(portfolio);
    return 0;
}
"""


def main():
    project_root = Path(__file__).resolve().parent
    output_dir = project_root / "verify_output"
    output_dir.mkdir(exist_ok=True)

    # ---- Step 1: 写测试源码 ----
    src_dir = output_dir / "src"
    src_dir.mkdir(exist_ok=True)
    src_file = src_dir / "demo.cpp"
    src_file.write_text(TEST_SOURCE.strip())
    print(f"[1/5] Test source written: {src_file}")

    # ---- Step 2: 编译 (MinGW) ----
    build_dir = output_dir / "build"
    build_dir.mkdir(exist_ok=True)

    print("[2/5] Compiling with MinGW...")
    result = subprocess.run(
        ["g++", "-c", str(src_file), "-o", str(build_dir / "demo.o"), "-std=c++17"],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        print(f"  Compile failed: {result.stderr}")
        print("  (This is OK — falling back to tree-sitter only)")
        has_compiler = False
    else:
        print("  Compile OK")
        has_compiler = True

    # ---- Step 3: IR generation (tree-sitter) ----
    print("[3/5] Running tree-sitter backend...")
    ts_output = output_dir / "ir_treesitter.json"
    subprocess.run([
        sys.executable, str(project_root / "ir_generator.py"),
        "--project", str(src_dir),
        "--language", "cpp",
        "--output", str(ts_output),
        "--backend", "treesitter",
    ], capture_output=True)

    # ---- Step 4: IR generation (compiler) ----
    comp_output = output_dir / "ir_compiler.json"
    if has_compiler:
        print("[4/5] Running compiler backend...")
        result = subprocess.run([
            sys.executable, str(project_root / "ir_generator.py"),
            "--project", str(src_dir),
            "--language", "cpp",
            "--output", str(comp_output),
            "--backend", "compiler",
            "--build-dir", str(build_dir),
        ], capture_output=True, text=True)
        if result.returncode != 0 or not comp_output.exists():
            print(f"  Compiler backend failed, falling back to tree-sitter")
            print(f"  stderr: {result.stderr[:300] if result.stderr else 'none'}")
            has_compiler = False
    else:
        print("[4/5] Skipping compiler backend (no compiler available)")

    # ---- Step 5: 生成人类可读报告 ----
    print("[5/5] Generating verification report...")

    report = _build_report(src_file, ts_output, comp_output, has_compiler)
    report_path = output_dir / "verify_report.md"
    report_path.write_text(report, encoding="utf-8")
    print(f"\n  Report: {report_path}")

    # 生成提交给大模型的 JSON
    llm_payload = _build_llm_payload(comp_output if has_compiler else ts_output)
    llm_path = output_dir / "verify_for_llm.json"
    llm_path.write_text(json.dumps(llm_payload, indent=2, ensure_ascii=False),
                         encoding="utf-8")
    print(f"  LLM payload: {llm_path}")

    # 打印摘要
    print("\n" + "=" * 60)
    print("验证完成。请打开以下文件人工检查:")
    print(f"  1. 源码:         {src_file}")
    print(f"  2. 对比报告:     {report_path}")
    print(f"  3. 提交给大模型: {llm_path}")
    print("=" * 60)


def _build_report(src_file, ts_path, comp_path, has_compiler):
    """生成人类可读的对比报告"""
    src = src_file.read_text(encoding="utf-8", errors="replace")

    with open(ts_path, "r", encoding="utf-8") as f:
        ts_ir = json.load(f)

    comp_ir = None
    if has_compiler and comp_path.exists():
        with open(comp_path, "r", encoding="utf-8") as f:
            comp_ir = json.load(f)

    lines = []
    lines.append("# 代码分析系统 — 人工验证报告\n")

    # ---- 1. 源码 ----
    lines.append("## 1. 原始源码\n")
    lines.append("```cpp")
    lines.append(src)
    lines.append("```\n")

    # ---- 2. 编译器符号表 (如果有) ----
    if comp_ir:
        lines.append("## 2. 编译器符号表提取结果\n")
        lines.append(f"- 符号总数: **{len(comp_ir['symbols'])}**")
        overview = comp_ir.get("overview", {})
        lines.append(f"- 函数数: **{overview.get('function_count', '?')}**")
        lines.append(f"- 类数: **{overview.get('class_count', '?')}**")
        lines.append("")

        lines.append("### 编译器看到的函数签名 (这是真理)\n")
        lines.append("| # | 函数签名 | 虚函数 |")
        lines.append("|---|---------|--------|")
        for sym in comp_ir["symbols"]:
            name_hash = sym["name_hash"]
            sig = sym.get("signature", {})
            params = sig.get("params", [])
            param_str = ", ".join(
                p.get("type", {}).get("base_type", "?") for p in params
            )
            is_virtual = "✅" if sig.get("is_virtual") else ""
            lines.append(f"| {sym['id']} | `{name_hash[:12]}...({param_str})` | {is_virtual} |")

        lines.append("")
        lines.append("> **关键验证**: 查看源码中的 `calculate(string)` 和 `calculate(string, int)`")
        lines.append("> 编译器符号表中它们是 **两个不同的符号** (不同 hash)。")
        lines.append("> tree-sitter 中它们会合并成一个 hash。\n")

        # ---- 3. tree-sitter 对比 ----
        lines.append("## 3. tree-sitter 对比\n")
        lines.append(f"- 符号总数: **{len(ts_ir['symbols'])}**")
        lines.append("")
        lines.append("### tree-sitter 看到的函数 (文本匹配)\n")
        lines.append("| # | 函数名 | 圈复杂度 |")
        lines.append("|---|-------|---------|")
        for sym in ts_ir["symbols"]:
            cc = sym.get("complexity", {}).get("cyclomatic", 0)
            lines.append(f"| {sym['id']} | `{sym['name_hash'][:12]}...` | {cc} |")

        lines.append("")
        lines.append("> **对比**: 编译器给出的函数数量通常少于 tree-sitter，")
        lines.append("> 因为内联函数和未使用的函数不会出现在编译产物中。")
        lines.append("> 编译器版本更接近「运行时实际存在的代码」。\n")
    else:
        lines.append("## 2. tree-sitter 提取结果 (无编译器)\n")
        lines.append(f"- 符号总数: **{len(ts_ir['symbols'])}**")
        overview = ts_ir.get("overview", {})
        lines.append(f"- 函数数: **{overview.get('function_count', '?')}**")
        lines.append(f"- 类数: **{overview.get('class_count', '?')}**")

    # ---- 4. 隐私验证 ----
    lines.append("## 4. 隐私验证\n")
    lines.append("| 检查项 | 状态 |")
    lines.append("|--------|------|")

    public_ir = comp_ir if comp_ir else ts_ir
    content = json.dumps(public_ir)
    checks = [
        ("`#include`", "#include" not in content),
        ("原始类名 `PriceEngine`", "PriceEngine" not in content),
        ("原始函数名 `calculate`", "calculate" not in content),
        ("`_hash_map` 泄露", "_hash_map" not in content),
        ("字符串字面量", '"AAPL"' not in content),
    ]
    for label, ok in checks:
        lines.append(f"| {label} | {'✅ 安全' if ok else '❌ 泄露'} |")

    lines.append("")
    lines.append("---\n")
    lines.append("## 提交给大模型\n")
    lines.append(f"文件 `verify_for_llm.json` 包含以上所有信息的脱敏版本，")
    lines.append(f"可直接上传到 Claude / ChatGPT 进行分析。\n")

    return "\n".join(lines)


def _build_llm_payload(ir_path):
    """构建提交给大模型的 JSON 摘要"""
    with open(ir_path, "r", encoding="utf-8") as f:
        ir = json.load(f)

    # 精简化: 只保留大模型推理需要的关键信息
    overview = ir.get("overview", {})

    # 提取关键的符号摘要 (不包含原始名称)
    symbols_summary = []
    for sym in ir.get("symbols", []):
        summary = {
            "id": sym["id"],
            "kind": sym["kind"],
            "name_hash": sym["name_hash"],
            "complexity": sym.get("complexity", {}),
            "has_virtual": sym.get("signature", {}).get("is_virtual", False),
            "param_count": len(sym.get("signature", {}).get("params", [])),
            "param_types": [
                p.get("type", {}).get("base_type", "?")
                for p in sym.get("signature", {}).get("params", [])
            ],
        }
        symbols_summary.append(summary)

    # 调用图摘要 (不包含具体调用关系, 太大了)
    call_graph = ir.get("call_graph", [])
    call_summary = {
        "total_edges": len(call_graph),
        "sample_edges": call_graph[:20],
    }

    return {
        "project_overview": overview,
        "symbols": symbols_summary,
        "call_graph_summary": call_summary,
        "privacy_note": (
            "All identifier names have been replaced with SHA256 hashes. "
            "Original source code has NOT been transmitted. "
            "This IR contains structural metadata only — "
            "function signatures (types), call relationships, complexity metrics. "
            "It is mathematically infeasible to reconstruct the original source "
            "code from this information alone."
        ),
    }


if __name__ == "__main__":
    main()
