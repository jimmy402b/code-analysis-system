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