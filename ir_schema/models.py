# ============================================================
# IR Schema — 数据模型定义
# ============================================================
"""
中间表示 (Intermediate Representation) 的数据模型。

所有模型均使用 Pydantic 以保证序列化/反序列化的类型安全，
同时提供 JSON Schema 用于 MCP 协议的工具定义。
"""

from __future__ import annotations

import hashlib
from enum import Enum
from typing import Any, Optional

from pydantic import BaseModel, Field, PrivateAttr


# ============================================================
# 枚举类型
# ============================================================

class SymbolKind(str, Enum):
    """符号类型"""
    FUNCTION = "function"
    METHOD = "method"
    CONSTRUCTOR = "constructor"
    DESTRUCTOR = "destructor"
    CLASS = "class"
    STRUCT = "struct"
    ENUM = "enum"
    VARIABLE = "variable"
    FIELD = "field"
    NAMESPACE = "namespace"
    TYPEDEF = "typedef"
    # Qt 特有
    SIGNAL = "signal"
    SLOT = "slot"
    Q_PROPERTY = "q_property"
    QML_COMPONENT = "qml_component"


class AccessLevel(str, Enum):
    PUBLIC = "public"
    PROTECTED = "protected"
    PRIVATE = "private"


class CallType(str, Enum):
    STATIC = "static_call"
    VIRTUAL = "virtual_call"
    SIGNAL_SLOT = "signal_slot"
    CALLBACK = "callback"
    TEMPLATE_INSTANTIATION = "template_instantiation"


class VariableScope(str, Enum):
    LOCAL = "local"
    PARAMETER = "parameter"
    MEMBER = "member"
    GLOBAL = "global"
    STATIC = "static"


# ============================================================
# 基础类型
# ============================================================

class SourceLocation(BaseModel):
    """源码位置（去标识化后的形式）"""
    file_hash: str = Field(description="SHA256 hash of the file path")
    line_start: int
    line_end: int
    column_start: int = 0
    column_end: int = 0


class TypeInfo(BaseModel):
    """类型信息"""
    name_hash: str = Field(description="SHA256 hash of the type name")
    base_type: Optional[str] = Field(default=None, description="基础类型 (int, void, QString, etc.)")
    is_pointer: bool = False
    is_reference: bool = False
    is_const: bool = False
    is_template: bool = False
    template_params: list[str] = Field(default_factory=list, description="模板参数 (去标识化)")
    # Qt 特有
    is_qt_type: bool = False  # QObject/QWidget/QString 等
    is_qt_container: bool = False  # QList/QMap/QVector 等


class ComplexityMetrics(BaseModel):
    """复杂度指标"""
    cyclomatic: int = Field(default=0, description="圈复杂度 (McCabe)")
    cognitive: int = Field(default=0, description="认知复杂度")
    loc: int = Field(default=0, description="代码行数 (不含注释/空行)")
    param_count: int = Field(default=0, description="参数数量")
    nesting_depth: int = Field(default=0, description="最大嵌套深度")


# ============================================================
# 核心 IR 实体
# ============================================================

class FunctionSignature(BaseModel):
    """函数签名"""
    params: list[ParamInfo] = Field(default_factory=list)
    return_type: Optional[TypeInfo] = None
    is_async: bool = False
    is_virtual: bool = False
    is_override: bool = False
    is_static: bool = False
    is_const: bool = False  # const 成员函数
    # Qt 特有
    is_signal: bool = False
    is_slot: bool = False
    access: AccessLevel = AccessLevel.PUBLIC


class ParamInfo(BaseModel):
    """参数信息"""
    name_hash: str = Field(description="SHA256 hash of param name")
    type: TypeInfo
    has_default: bool = False
    index: int = 0


class Symbol(BaseModel):
    """符号 (函数/类/变量等)"""
    id: str = Field(description="唯一符号 ID (symbol_001)")
    kind: SymbolKind
    name_hash: str = Field(description="SHA256 hash of the original name")
    location: SourceLocation = Field(description="源码位置")
    signature: Optional[FunctionSignature] = Field(default=None, description="仅函数/方法有")
    complexity: Optional[ComplexityMetrics] = Field(default=None)
    # 类/结构体特有
    parent_class_hash: Optional[str] = Field(default=None, description="所属类的名称哈希")
    base_classes: list[str] = Field(default_factory=list, description="基类名称哈希列表")
    # Qt 特有
    qt_meta: Optional[QtMetaInfo] = Field(default=None)
    # 摘要 (由本地 LLM 生成)
    summary: Optional[str] = Field(default=None, description="自然语言摘要")


class QtMetaInfo(BaseModel):
    """Qt 元对象信息"""
    has_qobject_macro: bool = False
    signals: list[str] = Field(default_factory=list, description="signal 名称哈希列表")
    slots: list[str] = Field(default_factory=list, description="slot 名称哈希列表")
    properties: list[QtPropertyInfo] = Field(default_factory=list)
    qml_accessible: bool = False


class QtPropertyInfo(BaseModel):
    """Q_PROPERTY 信息"""
    name_hash: str
    type: TypeInfo
    read_func_hash: Optional[str] = None
    write_func_hash: Optional[str] = None
    notify_signal_hash: Optional[str] = None


class CallEdge(BaseModel):
    """调用图中的一条边"""
    caller: str = Field(description="调用者 symbol ID")
    callee: str = Field(description="被调用者 symbol ID (可能是哈希，如果只解析到名称)")
    call_type: CallType = CallType.STATIC
    location: SourceLocation = Field(description="调用点位置")
    # Qt 特有: connect() 调用
    is_qt_connect: bool = False
    connection_type: Optional[str] = None  # DirectConnection / QueuedConnection / AutoConnection


class DataFlowEdge(BaseModel):
    """数据流: define-use 链"""
    var_hash: str = Field(description="变量名哈希")
    type: TypeInfo
    scope: VariableScope = VariableScope.LOCAL
    defined_at: SourceLocation
    used_at: list[SourceLocation] = Field(default_factory=list)
    is_escaped: bool = Field(default=False, description="变量是否逃逸出作用域 (例如被 lambda 捕获)")


class ControlFlowSummary(BaseModel):
    """函数的控制流摘要 (不包含具体代码)"""
    symbol_id: str
    basic_block_count: int
    edge_count: int = 0
    branch_points: int
    loop_count: int
    # 分支结构 (去标识化条件)
    branches: list[BranchInfo] = Field(default_factory=list)


class BranchInfo(BaseModel):
    """分支信息"""
    from_bb: int
    to_bb: int
    condition_kind: Optional[str] = None  # if / switch / ternary / for / while
    condition_complexity: int = 0  # 条件表达式的 AST 节点数


class TypeEdge(BaseModel):
    """类型关系"""
    source_type_hash: str
    target_type_hash: str
    relation: str  # inherits | contains | uses_as_field | returns | takes_as_param


class ModuleDep(BaseModel):
    """模块依赖"""
    source_file_hash: str
    target_file_hash: str
    dep_type: str  # include | import | forward_declare | ui_form | qml_import
    is_qt: bool = False


# ============================================================
# 顶层 IR 容器
# ============================================================

class ProjectIR(BaseModel):
    """整个项目的 IR"""
    # 元信息
    schema_version: str = "1.0.0"
    generated_at: str = ""
    project_name_hash: str = ""

    # 项目概览
    overview: ProjectOverview = Field(default_factory=lambda: ProjectOverview())

    # 核心数据
    symbols: list[Symbol] = Field(default_factory=list)
    call_graph: list[CallEdge] = Field(default_factory=list)
    data_flow: list[DataFlowEdge] = Field(default_factory=list)
    control_flow: list[ControlFlowSummary] = Field(default_factory=list)
    type_graph: list[TypeEdge] = Field(default_factory=list)
    module_graph: list[ModuleDep] = Field(default_factory=list)

    # Qt 特有摘要
    qt_summary: Optional[QtProjectSummary] = None

    # 哈希映射表 (本地缓存，不出本地)
    # 格式: {hash → original_name}
    # 使用 PrivateAttr 确保不参与序列化和云端传输
    _hash_map: dict[str, str] = PrivateAttr(default_factory=dict)


class ProjectOverview(BaseModel):
    """项目概览"""
    language: str = "cpp"
    framework: Optional[str] = None  # "qt" | "boost" | "stl_only"
    file_count: int = 0
    total_loc: int = 0
    symbol_count: int = 0
    function_count: int = 0
    class_count: int = 0
    complexity_distribution: dict[str, int] = Field(default_factory=dict)
    # Qt 统计
    qt_signal_count: int = 0
    qt_slot_count: int = 0
    qobject_class_count: int = 0
    ui_file_count: int = 0
    qml_file_count: int = 0


class QtProjectSummary(BaseModel):
    """Qt 项目特征摘要"""
    is_qt_project: bool = False
    qt_major_version: Optional[int] = None
    # 模块使用情况
    used_modules: list[str] = Field(default_factory=list)
    # 信号-槽连接总数
    total_connections: int = 0
    # QObject 派生类数量
    qobject_classes: int = 0
    # UI 文件数
    ui_files: int = 0
    # QML 文件数
    qml_files: int = 0


# ============================================================
# 工具函数
# ============================================================

def make_hash(text: str, algorithm: str = "sha256") -> str:
    """生成文本的哈希值"""
    h = hashlib.new(algorithm)
    h.update(text.encode("utf-8"))
    return h.hexdigest()
