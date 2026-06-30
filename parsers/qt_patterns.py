# ============================================================
# Qt 特有模式识别
# ============================================================
"""
Qt 框架特有的代码模式识别规则。

这些规则用于从 AST 中提取 Qt 特有的语义信息:
- SIGNAL/SLOT 宏
- connect() 调用
- Q_OBJECT / Q_PROPERTY
- MOC 相关
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class QtConnectCall:
    """解析出的 connect() 调用"""
    sender: str = ""
    signal: str = ""
    receiver: str = ""
    slot: str = ""
    connection_type: str = "AutoConnection"  # Qt::DirectConnection / QueuedConnection etc.
    # 源码位置
    file_path: str = ""
    line_start: int = 0
    line_end: int = 0


@dataclass
class QtClassMeta:
    """从 Q_OBJECT 宏提取的类级别 Qt 元信息"""
    class_name: str = ""
    has_qobject_macro: bool = False
    signals: list[str] = field(default_factory=list)  # 类中定义的 signal
    slots: list[str] = field(default_factory=list)     # 类中定义的 slot
    properties: list[QtPropertyDef] = field(default_factory=list)
    is_widget: bool = False  # 是否继承 QWidget
    is_window: bool = False  # 是否继承 QMainWindow / QDialog
    is_qml_type: bool = False  # 是否有 QML_ELEMENT 等宏
    file_path: str = ""
    line_range: tuple[int, int] = (0, 0)


@dataclass
class QtPropertyDef:
    """Q_PROPERTY 定义"""
    type_name: str = ""
    name: str = ""
    read_func: str = ""
    write_func: str = ""
    notify_signal: str = ""
    is_constant: bool = False
    is_designable: bool = True


# ============================================================
# Qt 模式匹配 S-expression 查询字符串
# ============================================================

QT_CONNECT_QUERY = """
;; 匹配 QObject::connect(...) 调用
(call_expression
    function: (template_function
        name: (qualified_identifier
            name: (identifier) @func_name
            (#match? @func_name "^(connect|disconnect)$")))
    arguments: (argument_list
        (call_expression) @connect_args
    )
)
"""

QT_CLASS_DECLARATION_QUERY = """
;; 匹配带有 Q_OBJECT 的类声明
(class_specifier
    name: (type_identifier) @class_name
    body: (field_declaration_list
        ;; Q_OBJECT 宏调用
        (expression_statement
            (call_expression
                function: (identifier) @qt_macro
                (#match? @qt_macro "Q_OBJECT"))))
) @qt_class
"""

QT_SIGNAL_SLOT_QUERY = """
;; 匹配 signals: 和 slots: 标签
(access_specifier
    name: (identifier) @access_label
    (#match? @access_label "^(signals|public slots|protected slots|private slots)$"))
"""

QT_PROPERTY_QUERY = """
;; 匹配 Q_PROPERTY(...) 宏
(call_expression
    function: (identifier) @prop_macro
    (#eq? @prop_macro "Q_PROPERTY")
    arguments: (argument_list) @prop_args)
"""

QT_INVOKABLE_QUERY = """
;; 匹配 Q_INVOKABLE 方法
(function_declarator
    (identifier) @invokable_func) @invokable_decl
"""

QT_SLOT_LAMBDA_QUERY = """
;; Qt5 新式 connect 语法: connect(sender, &Sender::signal, receiver, [this]() { ... })
(call_expression
    function: (qualified_identifier
        name: (identifier) @connect_name
        (#match? @connect_name "^(connect|disconnect)$"))
    arguments: (argument_list) @connect_all_args)
"""

# ============================================================
# C/C++ 预处理指令需要特殊处理的 Qt 宏
# ============================================================

# Qt 宏列表 — 这些宏在 tree-sitter 解析时需要特殊对待
QT_MACROS = {
    "Q_OBJECT",
    "Q_PROPERTY",
    "Q_INVOKABLE",
    "Q_SIGNALS",
    "Q_SLOTS",
    "Q_SIGNAL",
    "Q_SLOT",
    "Q_EMIT",
    "Q_DISABLE_COPY",
    "Q_DECLARE_METATYPE",
    "Q_DECLARE_FLAGS",
    "Q_DECLARE_OPERATORS_FOR_FLAGS",
    "QML_ELEMENT",
    "QML_NAMED_ELEMENT",
    "QML_SINGLETON",
    "QML_UNCREATABLE",
    "Q_ENUM",
    "Q_ENUM_NS",
    "Q_FLAG",
    "Q_FLAG_NS",
    "Q_INTERFACES",
    "Q_CLASSINFO",
    "Q_REVISION",
}

# ============================================================
# 模式匹配辅助函数
# ============================================================

def extract_qt_connect_from_ast(call_node: Any, source: bytes) -> QtConnectCall | None:
    """
    从 connect() 调用的 AST 节点中提取信号-槽连接信息。

    支持两种形式:
    1. 旧式: connect(sender, SIGNAL(clicked()), receiver, SLOT(onClicked()))
    2. 新式: connect(sender, &Sender::signal, receiver, &Receiver::slot)
    3. Lambda: connect(sender, &Sender::signal, receiver, [this]() { ... })
    """
    if call_node is None:
        return None

    result = QtConnectCall()

    try:
        text = call_node.text.decode("utf-8") if hasattr(call_node, "text") else ""
    except Exception:
        text = ""

    # 简单的文本级解析（在 AST 级解析有困难时回退）
    result._raw_text = text

    # 检测是哪种形式的 connect
    if "SIGNAL(" in text:
        return _parse_old_style_connect(text, call_node)
    else:
        return _parse_new_style_connect(text, call_node)


def _parse_old_style_connect(text: str, node: Any) -> QtConnectCall:
    """解析旧式 SIGNAL/SLOT 宏 connect 调用"""
    import re

    result = QtConnectCall()

    # SIGNAL(xxx) 提取
    signal_match = re.search(r'SIGNAL\s*\(\s*(\w+)\s*\(', text)
    if signal_match:
        result.signal = signal_match.group(1)

    # SLOT(xxx) 提取
    slot_match = re.search(r'SLOT\s*\(\s*(\w+)\s*\(', text)
    if slot_match:
        result.slot = slot_match.group(1)

    return result


def _parse_new_style_connect(text: str, node: Any) -> QtConnectCall:
    """解析新式函数指针 connect 调用"""
    import re

    result = QtConnectCall()

    # &ClassName::methodName 模式
    ptr_matches = re.findall(r'&(\w+)::(\w+)', text)
    if len(ptr_matches) >= 1:
        result.sender = ptr_matches[0][0]
        result.signal = ptr_matches[0][1]
    if len(ptr_matches) >= 2:
        result.receiver = ptr_matches[1][0]
        result.slot = ptr_matches[1][1]

    # Lambda 检测
    if '[' in text and ']' in text:
        result.slot = "[lambda]"

    # Qt::ConnectionType 检测
    ct_match = re.search(r'Qt::(\w+Connection)', text)
    if ct_match:
        result.connection_type = ct_match.group(1)

    return result


def is_qt_macro(name: str) -> bool:
    """判断一个标识符是否是 Qt 宏"""
    return name in QT_MACROS


def is_qt_include(path: str) -> bool:
    """判断 #include 路径是否是 Qt 头文件"""
    qt_prefixes = ["Q", "q", "Qt", "qt"]
    qt_modules = [
        "QWidget", "QObject", "QString", "QList", "QMap",
        "QVariant", "QApplication", "QMainWindow", "QDialog",
        "QPushButton", "QLabel", "QLineEdit", "QTextEdit",
        "QTimer", "QThread", "QProcess", "QFile",
        "QJson", "QNetwork", "QSql", "QXml",
        "QQuick", "QQml",
    ]
    for prefix in qt_prefixes:
        if path.startswith(prefix):
            return True
    for mod in qt_modules:
        if mod in path:
            return True
    return False
