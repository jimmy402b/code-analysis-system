# 代码分析系统 — 人工验证报告

## 1. 原始源码

```cpp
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
```

## 2. tree-sitter 提取结果 (无编译器)

- 符号总数: **3**
- 函数数: **1**
- 类数: **2**
## 4. 隐私验证

| 检查项 | 状态 |
|--------|------|
| `#include` | ✅ 安全 |
| 原始类名 `PriceEngine` | ✅ 安全 |
| 原始函数名 `calculate` | ✅ 安全 |
| `_hash_map` 泄露 | ✅ 安全 |
| 字符串字面量 | ✅ 安全 |

---

## 提交给大模型

文件 `verify_for_llm.json` 包含以上所有信息的脱敏版本，
可直接上传到 Claude / ChatGPT 进行分析。
