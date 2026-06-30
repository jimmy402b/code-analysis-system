# Code Analysis System — 本地化代码分析流水线

## 项目概述

基于混合确定性工具 + LLM 的分层架构，实现 **保护源码不泄露** 前提下的深度代码分析。

### 核心设计原则

1. **源码不出本地**：原始代码始终保留在本地边界内，仅向云端传输去标识化的结构化 IR
2. **确定性工具做解析**：语法级别任务由 tree-sitter / Clang / 编译器符号表 (MSVC/MinGW) 完成，不用 LLM 做 parser
3. **LLM 做推理**：大模型接收调用图、类型图、复杂度指标等结构化 IR，提供架构理解、调试建议、影响分析
4. **人在回路**：用户是最终决策者，桥接云端建议与本地代码

### 架构总览

```
源码 (本地) → [Layer 1: tree-sitter | Clang | MSVC/MinGW 编译器符号表]
                → [Layer 2: 本地 LLM 语义摘要(可选)]
                              │
                        结构化 IR (JSON)
                              │
                  ═══════ 隐私边界 ═══════
                              │
                  [Layer 3: 云端大模型推理]
                              │
                  [Layer 4: 人在回路]
```

### 三种分析后端

| 后端 | 命令 | 精度 | 前提条件 |
|------|------|------|----------|
| **tree-sitter** | `--backend treesitter` | 语法级 | 零依赖 |
| **Clang** | `--backend clang --compile-commands compile_commands.json` | 语义级 | libclang + 编译数据库 |
| **compiler** | `--backend compiler --build-dir ./build` | 编译器符号表 (最高) | MSVC 或 MinGW + 已编译的项目 |

---

## 开发约束

- **开发语言**：Python 3.10+
- **目标项目类型**：C++ 结合 Qt 的项目
- **黑盒测试目标**：https://github.com/Fincept-Corporation/FinceptTerminal
- **测试项目本地路径**：`./test_targets/FinceptTerminal`

---

## 项目结构

```
code_analysis_system/
├── CLAUDE.md                    # 本文件 — 项目级 claude 指令
├── config.yaml                  # 系统配置（隐私级别、解析选项、LLM 设置）
├── requirements.txt             # Python 依赖
├── ir_generator.py              # 主入口 — IR 生成流水线
├── parsers/
│   ├── __init__.py
│   ├── cpp_qt_parser.py         # C++/Qt 解析器 (tree-sitter + clang)
│   ├── treesitter_base.py       # Tree-sitter 基础封装
│   └── qt_patterns.py           # Qt 特有模式识别 (SIGNAL/SLOT, MOC, Q_OBJECT)
├── ir_schema/
│   ├── __init__.py
│   ├── models.py                # IR 数据模型 (dataclass)
│   └── validator.py             # IR Schema 校验
├── deidentifier/
│   ├── __init__.py
│   └── deidentifier.py          # 名称→哈希 去标识化引擎
├── mcp/
│   ├── __init__.py
│   └── server.py                # MCP Server — 供大模型通过 MCP 协议查询 IR
├── llm_local/
│   ├── __init__.py
│   └── summarizer.py            # 本地 LLM (ollama/llama.cpp) 语义摘要
├── utils/
│   ├── __init__.py
│   ├── file_walker.py           # 项目文件遍历与分类
│   ├── call_graph.py            # 调用图构建算法
│   └── data_flow.py             # 数据流 / define-use chain 分析
├── config/
│   └── privacy_rules.yaml       # 隐私规则配置（细粒度）
├── tests/
│   ├── test_parser.py
│   ├── test_deidentifier.py
│   ├── test_ir_generator.py
│   └── test_fincept_terminal.py # 对 FinceptTerminal 的集成测试
└── test_targets/
    └── FinceptTerminal/         # git clone 的黑盒测试目标
```

---

## 使用方式

### 1. 环境准备

```bash
cd /z/code_analysis_system
pip install -r requirements.txt
```

### 2. 下载测试目标

```bash
mkdir -p test_targets
cd test_targets
git clone https://github.com/Fincept-Corporation/FinceptTerminal.git
cd ..
```

### 3. 生成 IR

```bash
python ir_generator.py \
    --project ./test_targets/FinceptTerminal \
    --language cpp \
    --output ir_output/FinceptTerminal.ir.json \
    --privacy-level standard \
    --summary     # 可选：启用本地 LLM 语义摘要
```

### 4. 启动 MCP Server（供大模型交互）

```bash
python -m mcp.server --ir ir_output/FinceptTerminal.ir.json
```

### 5. 与 Claude / 其他大模型交互

大模型通过 MCP 协议调用以下工具：
- `query_symbol(symbol_id)` — 查询符号详情
- `trace_call(from_id, to_id)` — 追踪调用路径
- `analyze_impact(symbol_id)` — 影响范围分析
- `get_module_deps(module_id)` — 模块依赖关系
- `search_by_complexity(min_cc, max_cc)` — 按圈复杂度搜索
- `get_call_graph_stats()` — 调用图统计信息

---

## 隐私保护规则

### 去标识化策略

| 信息类别 | 处理方式 |
|----------|----------|
| 函数名 / 变量名 / 类名 | SHA256 哈希 |
| 字符串字面量 | 完全剥离，仅保留类型标记 |
| 注释 | 完全剥离，仅保留注释密度 |
| 函数签名 (参数类型/返回类型) | 保留（类型信息是泛化的） |
| 文件路径 | 默认 SHA256 哈希，可选保留 |
| 调用图拓扑 | 保留（图结构不含源码内容） |
| 圈复杂度 / 认知复杂度 | 保留（数值不可逆推源码） |

### 隐私级别

- `minimal`：仅上传调用图拓扑 + 类型签名，所有名称哈希
- `standard`（默认）：额外上传复杂度指标 + define-use 链
- `verbose`：额外上传文件相对路径 + 注释密度 + 行数统计

---

## Qt/C++ 专项分析能力

### Qt 特有结构的识别

- **SIGNAL/SLOT 机制**：自动识别 connect() 调用，构建信号-槽调用图
- **MOC 生成代码**：自动识别并跳过 `moc_*.cpp` 文件
- **Q_OBJECT / Q_PROPERTY**：提取元对象系统中的属性与方法
- **QML 文件**：解析 QML 组件树与信号绑定
- **UI 文件**：解析 .ui 文件中的 widget 层级
- **QRC 资源**：识别资源文件引用

### C++ 特有分析

- 虚函数调用解析 (vtable dispatch)
- 模板实例化追踪
- RAII 生命周期分析
- 智能指针所有权图
- 头文件/实现文件依赖

---

## 工作流最佳实践

### 场景 1：理解陌生项目架构

```
你：启动 MCP Server → 让大模型读取 IR
大模型：识别出 MVC 分层、核心模块列表、数据流向
你：在本地确认大模型的理解是否正确
```

### 场景 2：Debug 一条请求路径

```
你：描述问题 → 大模型追踪调用链
大模型：从 handler → controller → model → database 追踪，定位可疑分支
你：在本地查看定位处的真实代码，反馈给大模型
大模型：根据反馈给出修复建议
```

### 场景 3：评估修改影响

```
你：告诉大模型要改哪个函数（symbol_id）
大模型：通过调用图分析所有受影响的调用者
你：本地确认影响范围，决定修改方案
```
