"""Pydantic 请求/响应模型。"""

import re
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, field_validator

# 标准机器名(slug)允许字符: MCP 命名空间(io.github.user/server-name) 与 Skill 名(pdf-processing)
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._/-]*$")

# 运行时依赖声明(CLI 类)允许的键
_REQUIRES_KEYS = ("binary", "min_version", "install", "auth")


def _normalize_requires(value: Any) -> dict[str, str]:
    """校验并规范化 requires(空/None → {})。"""
    if value is None or value == "":
        return {}
    if not isinstance(value, dict):
        raise ValueError("requires 必须是对象")
    out: dict[str, str] = {}
    for key, val in value.items():
        if key not in _REQUIRES_KEYS:
            raise ValueError(f"requires 不支持的键: {key}(允许: {', '.join(_REQUIRES_KEYS)})")
        if not isinstance(val, str) or not val.strip():
            raise ValueError(f"requires.{key} 必须是非空字符串")
        out[key] = val.strip()
    return out

CAPABILITY_TYPES = (
    "agent",
    "tool",
    "skill",
    "mcp",
    "workflow",
    "plugin",
    "rule",
    "command",
    "hook",
)
CapabilityType = Literal[
    "agent", "tool", "skill", "mcp", "workflow", "plugin", "rule", "command", "hook"
]
VISIBILITY_LEVELS = ("private", "team", "internal", "public")
STATUS_LEVELS = ("draft", "reviewing", "published", "deprecated", "archived", "rejected", "returned")
ROLES = ("admin", "user")  # 内置；自定义角色存 roles 表，写入时校验


def canonical_binding(value: Any) -> str:
    """执行身份三档：service 仅平台 / user 仅用户 / user&service 用户优先、平台兜底。

    兼容历史值：``user_only`` -> ``user``；``user+service`` -> ``user&service``。
    """
    raw = str(value or "service").strip()
    if raw in ("user+service",):
        return "user&service"
    if raw == "user_only":
        return "user"
    if raw in ("user", "service", "user&service"):
        return raw
    return "service"


def _normalize_role(value: Any) -> Any:
    """历史 ``publisher`` 角色并入 ``user``（发布者角色已取消，所有登录用户均可发布）。"""
    if value is None:
        return value
    text = str(value).strip()
    if text.lower() == "publisher":
        return "user"
    return text


AdminRole = Annotated[str, BeforeValidator(_normalize_role)]


class UserLogin(BaseModel):
    username: str
    password: str


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    username: str
    email: str
    name: str
    work_id: str = ""
    phone: str = ""
    role: str
    team: str
    department: str = ""
    is_active: bool = True
    created_at: datetime


class UserAdminCreate(BaseModel):
    username: str = Field(min_length=3, max_length=64, pattern=r"^[\w.\-]+$")
    email: str = Field(max_length=255)
    password: str = Field(min_length=6, max_length=128)
    name: str = Field(default="", max_length=64)
    work_id: str = Field(default="", max_length=64)
    phone: str = Field(default="", max_length=32)
    team: str = Field(default="", max_length=100)
    department: str = Field(default="", max_length=100)
    role: AdminRole = Field(default="user", max_length=64)


class UserAdminUpdate(BaseModel):
    username: str | None = Field(default=None, min_length=3, max_length=64, pattern=r"^[\w.\-]+$")
    email: str | None = Field(default=None, max_length=255)
    password: str | None = Field(default=None, min_length=6, max_length=128, description="留空不修改")
    name: str | None = Field(default=None, max_length=64)
    work_id: str | None = Field(default=None, max_length=64)
    phone: str | None = Field(default=None, max_length=32)
    team: str | None = Field(default=None, max_length=100)
    department: str | None = Field(default=None, max_length=100)
    role: AdminRole | None = Field(default=None, max_length=64)
    is_active: bool | None = None


class RoleOut(BaseModel):
    name: str
    label: str = ""
    description: str = ""
    permissions: list[str] = Field(default_factory=list)
    builtin: bool = False
    created_at: datetime | None = None
    updated_at: datetime | None = None


class RoleCreate(BaseModel):
    name: str = Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z][\w.\-]{0,63}$")
    label: str = Field(default="", max_length=64)
    description: str = Field(default="", max_length=255)
    permissions: list[str] = Field(default_factory=list)


class RoleUpdate(BaseModel):
    label: str | None = Field(default=None, max_length=64)
    description: str | None = Field(default=None, max_length=255)
    permissions: list[str] | None = None


class ChangePasswordRequest(BaseModel):
    old_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=6, max_length=128)


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserOut


class CapabilityBase(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    description: str = Field(default="", max_length=20000)
    display_name: str = Field(default="", max_length=255)
    slug: str = Field(default="", max_length=255, description="标准机器名(MCP server.json.name / Skill name)")
    requires: dict[str, Any] = Field(default_factory=dict, description="运行时依赖(CLI): binary/min_version/install/auth")
    type: CapabilityType
    version: str = Field(default="0.1.0", max_length=50)
    category: str = Field(default="", max_length=100)
    tags: list[str] = Field(default_factory=list)
    visibility: Literal["private", "team", "internal", "public"] = "internal"
    access_policy: Literal["open", "admin_only", "restricted"] = "open"
    allowed_users: list[str] = Field(default_factory=list, description="restricted 时的白名单用户名")
    install_policy: Literal["optional", "default_on", "required"] = "optional"
    distribution: Literal["local", "remote", "both"] = "both"
    binding: Literal["user", "service", "user&service"] = "service"
    risk_default: Literal["read", "write", "destructive"] = "read"
    data_domain: str = Field(default="", max_length=64)

    @field_validator("binding", mode="before")
    @classmethod
    def normalize_binding(cls, value: Any) -> str:
        return canonical_binding(value)

    @field_validator("version")
    @classmethod
    def validate_semver(cls, v: str) -> str:
        parts = v.split(".")
        if len(parts) != 3 or not all(p.isdigit() for p in parts):
            raise ValueError("版本号必须符合语义化版本 MAJOR.MINOR.PATCH，如 1.2.3")
        return v

    @field_validator("tags")
    @classmethod
    def validate_tags(cls, v: list[str]) -> list[str]:
        return [t.strip()[:32] for t in v if t.strip()][:20]

    @field_validator("data_domain")
    @classmethod
    def validate_data_domain(cls, v: str) -> str:
        return (v or "").strip()[:64]

    @field_validator("slug")
    @classmethod
    def validate_slug(cls, v: str) -> str:
        """标准机器名: 空允许; 否则须匹配行业命名(MCP 命名空间 / Skill 小写连字符)。"""
        value = (v or "").strip()
        if not value:
            return ""
        if len(value) > 255 or not _SLUG_RE.match(value) or value.endswith(("/", ".", "-")):
            raise ValueError(
                "slug 须为小写字母/数字/./_/- 且以字母或数字开头(MCP 命名空间或 Skill 名), 如 io.github.x/y 或 pdf-processing"
            )
        return value

    @field_validator("requires")
    @classmethod
    def validate_requires(cls, v: Any) -> dict[str, str]:
        return _normalize_requires(v)


class CapabilityCreate(CapabilityBase):
    pass


class CapabilityUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    type: CapabilityType | None = None
    description: str | None = None
    display_name: str | None = Field(default=None, max_length=255)
    slug: str | None = Field(default=None, max_length=255)
    requires: dict[str, Any] | None = None
    category: str | None = Field(default=None, max_length=100)
    tags: list[str] | None = None
    visibility: Literal["private", "team", "internal", "public"] | None = None
    access_policy: Literal["open", "admin_only", "restricted"] | None = None
    allowed_users: list[str] | None = None
    install_policy: Literal["optional", "default_on", "required"] | None = None
    distribution: Literal["local", "remote", "both"] | None = None
    binding: Literal["user", "service", "user&service"] | None = None
    risk_default: Literal["read", "write", "destructive"] | None = None
    data_domain: str | None = Field(default=None, max_length=64)

    @field_validator("slug")
    @classmethod
    def validate_slug_opt(cls, v: str | None) -> str | None:
        if v is None:
            return None
        return CapabilityBase.validate_slug(v)

    @field_validator("requires")
    @classmethod
    def validate_requires_opt(cls, v: Any) -> dict[str, str] | None:
        if v is None:
            return None
        return _normalize_requires(v)


class InstallPolicyUpdate(BaseModel):
    install_policy: Literal["optional", "default_on", "required"]


class BindingUpdate(BaseModel):
    """执行身份绑定：service=仅平台身份 / user=仅用户身份 / user&service=用户优先、平台兜底。

    user 级凭据：个人凭据优先；缺个人凭据且 market 用户 role=admin 时用平台凭据，
    普通用户 403 + X-Market-Error-Code: user_credentials_missing（仅 user 不发标记）；
    服务令牌（平台身份）仅 market 管理员可用平台凭据，user 身份下 403 拒绝。
    """

    binding: Literal["user", "service", "user&service"]


class VersionCreate(BaseModel):
    new_version: str | None = Field(default=None, max_length=50)
    change_type: Literal["major", "minor", "patch"] = "patch"
    changelog: str = Field(default="", max_length=5000)

    @field_validator("new_version")
    @classmethod
    def validate_semver(cls, v: str | None) -> str | None:
        if v is None or v == "":
            return None
        parts = v.split(".")
        if len(parts) != 3 or not all(p.isdigit() for p in parts):
            raise ValueError("版本号必须符合语义化版本 MAJOR.MINOR.PATCH")
        return v


class CollaboratorAdd(BaseModel):
    user_id: str = Field(min_length=1, max_length=36)


class TransferOwnershipRequest(BaseModel):
    to_user_id: str = Field(min_length=1, max_length=36)


class UserBriefOut(BaseModel):
    id: str
    username: str
    name: str = ""
    department: str = ""


class ArtifactOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    filename: str
    storage_type: str
    checksum: str
    size_bytes: int
    uploaded_at: datetime


class ReviewOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    action: str
    comment: str
    reviewer_id: str
    created_at: datetime


class RatingCreate(BaseModel):
    score: int = Field(ge=1, le=5)
    comment: str = Field(default="", max_length=2000)


class RatingOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    user_id: str
    username: str = ""
    score: int
    comment: str
    created_at: datetime


class RuntimeSpecOut(BaseModel):
    """能力运行规格（设计文档 §3）：两端只消费、不各自推导。"""

    cloud: bool = True
    local: bool = True
    recommended: str = "cloud"
    transport: str = ""
    command: str = ""
    args: list[str] = Field(default_factory=list)
    url: str = ""
    env: dict[str, str] = Field(default_factory=dict)
    tool_count: int = 0
    risk: str = "read"
    dependencies: list[dict[str, str]] = Field(default_factory=list)


class CapabilityOut(CapabilityBase):
    model_config = ConfigDict(from_attributes=True)

    id: str
    status: str
    author_id: str
    author_name: str = ""
    organization: str
    changelog: str = ""
    readme_md: str = ""
    provenance: dict[str, Any] = Field(default_factory=dict)
    verified: bool = False
    required_scopes: list[str] = Field(default_factory=list)
    icon_url: str = ""
    runtime: RuntimeSpecOut = Field(default_factory=RuntimeSpecOut)
    input_schema: dict[str, Any] = Field(default_factory=dict)
    # 能力声明的配置 UI / 执行器；前端不按能力名做特判
    config_ui: dict[str, Any] = Field(default_factory=dict)
    executor: str = ""
    validation_report: dict[str, Any] = Field(default_factory=dict)
    allowed_departments: list[str] = Field(default_factory=list)
    allowed_roles: list[str] = Field(default_factory=list)
    usage_count: int
    rating_sum: float
    rating_count: int
    avg_rating: float = 0.0
    created_at: datetime
    updated_at: datetime
    artifacts: list[ArtifactOut] = Field(default_factory=list)
    latest: bool = False
    # skill/mcp：被哪些 agent/plugin 引用；plugin 子能力：父插件 id
    used_by: list[dict[str, Any]] = Field(default_factory=list)
    parent_plugin_id: str | None = None
    # 桌面消费投影；plugin 的已发布子能力（与 input_schema.components 同源）
    consumers: dict[str, Any] = Field(default_factory=dict)
    components: list[dict[str, Any]] = Field(default_factory=list)
    # 最近一次「提交审核」时间；治理队列用它，而不是会随改包变化的 updated_at
    submitted_at: datetime | None = None
    # 同名同类型当前已上架版本；审新版本时用来提示通过后旧版会弃用
    live_version: str = ""


class CapabilityPage(BaseModel):
    items: list[CapabilityOut]
    total: int
    page: int
    page_size: int


class TagsMetaOut(BaseModel):
    """标签聚合（浏览页筛选 chips）：Top N，过滤 plugin-component。"""

    tags: list[str] = Field(default_factory=list)


class TaskSearchHitOut(CapabilityOut):
    """任务搜索单条：在 CapabilityOut 上附带打分与命中词。"""

    match_score: float = 0.0
    matched_terms: list[str] = Field(default_factory=list)
    # 当前 viewer 是否可直接调用: 已加入「我的能力」(按名跨版本) 或作者/管理员
    joined: bool = False


class TaskSearchOut(BaseModel):
    """按要办的事搜索：分组结果。"""

    q: str = ""
    terms: list[str] = Field(default_factory=list)
    agents: list[TaskSearchHitOut] = Field(default_factory=list)
    skills: list[TaskSearchHitOut] = Field(default_factory=list)
    mcps: list[TaskSearchHitOut] = Field(default_factory=list)
    plugins: list[TaskSearchHitOut] = Field(default_factory=list)
    others: list[TaskSearchHitOut] = Field(default_factory=list)


class ReviewRequest(BaseModel):
    action: Literal["approve", "reject", "return", "take"]
    comment: str = Field(default="", max_length=2000)


class SubscribeRequest(BaseModel):
    capability_name: str = Field(min_length=1, max_length=255)


class NotificationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    title: str
    body: str
    link: str = ""
    read: bool
    created_at: datetime


class StatsOut(BaseModel):
    total_capabilities: int
    published_count: int
    reviewing_count: int
    total_usage: int
    total_users: int
    type_breakdown: dict[str, int]
    top_used: list[dict[str, Any]]
    recent_usage: list[dict[str, Any]]


class UsageEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    user_id: str
    capability_id: str
    capability_version: str = ""
    action: str
    params: dict
    result_status: str
    duration_ms: int = 0
    conversation_id: str = ""
    source: str = "platform"
    created_at: datetime


class UserSecretUpsert(BaseModel):
    key_name: str = Field(min_length=1, max_length=128)
    value: str = Field(min_length=1, max_length=8192)
    # 空=全局；填 capability.name（也兼容旧 capability id，由后端归一）
    scope: str = Field(default="", max_length=255)
    label: str = Field(default="", max_length=128)


class UserSecretBulkUpsert(BaseModel):
    secrets: dict[str, str] = Field(default_factory=dict, description="key_name → 明文值")
    scope: str = Field(
        default="", max_length=255, description="空=全局；或 capability.name（兼容 id）"
    )


class UserSecretOut(BaseModel):
    id: str
    key_name: str
    scope: str = ""
    label: str = ""
    has_value: bool = True
    updated_at: datetime | None = None
    created_at: datetime | None = None


class UserSecretStatusOut(BaseModel):
    required: list[str] = Field(default_factory=list)
    filled: list[str] = Field(default_factory=list)
    missing: list[str] = Field(default_factory=list)
    complete: bool = False


class CapabilitySecretUpsert(BaseModel):
    secrets: dict[str, str] = Field(default_factory=dict, description="key_name → 明文值，空值跳过")


class CapabilitySecretItemOut(BaseModel):
    key_name: str
    updated_at: datetime | None = None
    updated_by: str = ""


class CapabilitySecretsOut(BaseModel):
    """平台密钥元数据（不含明文）+ 能力声明的固定配置项（env）键。"""

    items: list[CapabilitySecretItemOut] = Field(default_factory=list)
    declared_env: list[str] = Field(default_factory=list)
    required_env: list[str] = Field(default_factory=list)
    optional_env: list[str] = Field(default_factory=list)


class ServiceTokenCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    scopes: list[str] = Field(default_factory=lambda: ["gateway", "sync"])
    expires_days: int | None = Field(default=365, ge=1, le=3650)
    # 绑定已有用户；留空则自动创建 svc_<slug> 服务账号
    user_id: str | None = None


class ServiceTokenOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    token_prefix: str
    user_id: str
    username: str = ""
    scopes: list[str] = Field(default_factory=list)
    expires_at: datetime | None = None
    last_used_at: datetime | None = None
    revoked: bool = False
    revoked_at: datetime | None = None
    created_by: str
    created_at: datetime


class ServiceTokenCreated(ServiceTokenOut):
    """创建时一次性返回明文 token。"""

    token: str


class AccessPolicyUpdate(BaseModel):
    access_policy: Literal["open", "admin_only", "restricted"] = "open"
    allowed_users: list[str] = Field(default_factory=list, description="restricted 时的白名单用户名")
    allowed_departments: list[str] | None = Field(default=None, description="部门白名单；None 表示保持原值，[] 表示清空")
    allowed_roles: list[str] | None = Field(default=None, description="角色白名单；None 表示保持原值，[] 表示清空")


class RuntimeResult(BaseModel):
    ok: bool = True
    capability: CapabilityOut | None = None
    action: str
    message: str
    result: dict[str, Any] = Field(default_factory=dict)


class RuntimeInvokeRequest(BaseModel):
    params: dict[str, Any] = Field(default_factory=dict)


class RuntimeActivateRequest(BaseModel):
    context: str = ""


class RuntimeInstallRequest(BaseModel):
    config: dict[str, Any] = Field(default_factory=dict)


class McpCallRequest(BaseModel):
    tool: str = Field(min_length=1, max_length=200, description="MCP 暴露的工具名（mcp_<服务>_<工具>）")
    params: dict[str, Any] = Field(default_factory=dict)


class AssembleDependency(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    type: Literal["tool", "skill", "mcp", "rule", "command", "hook"]
    version: str = Field(default="", max_length=50, description="留空取最新发布版")


class AssembleRequest(BaseModel):
    persona: str = Field(min_length=1, max_length=255, description="作为人设的 agent 能力名")
    persona_version: str = Field(default="", max_length=50)
    name: str = Field(min_length=1, max_length=255, description="组装后 agent 的名称")
    version: str = Field(default="0.1.0", max_length=50)
    description: str = Field(default="", max_length=20000)
    category: str = Field(default="组装", max_length=100)
    tags: list[str] = Field(default_factory=list)
    dependencies: list[AssembleDependency] = Field(default_factory=list)


class AgentBindingCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=20000)
    version: str = Field(default="0.1.0", max_length=50)
    dependencies: list[AssembleDependency] = Field(default_factory=list)
    enabled: bool = True


class AgentBindingUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = None
    version: str | None = None
    dependencies: list[AssembleDependency] | None = None
    enabled: bool | None = None


class AgentBindingOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    agent_id: str
    agent_name: str = ""
    name: str
    description: str = ""
    version: str
    dependencies: list[dict[str, str]]
    enabled: bool
    created_by: str
    created_at: datetime
    updated_at: datetime


class WorkflowCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    display_name: str = Field(default="", max_length=255)
    description: str = Field(default="", max_length=20000)
    version: str = Field(default="0.1.0", max_length=50)
    category: str = Field(default="能力编排", max_length=100)
    tags: list[str] = Field(default_factory=list)
    visibility: Literal["private", "team", "internal", "public"] = "internal"
    access_policy: Literal["open", "admin_only", "restricted"] = "open"
    allowed_users: list[str] = Field(default_factory=list, description="restricted 时的白名单用户名")
    workflow: dict[str, Any] = Field(description="workflow.json 内容：nodes + edges")


class WorkflowUpdate(BaseModel):
    workflow: dict[str, Any] = Field(description="workflow.json 内容：nodes + edges")


class WorkflowExecuteRequest(BaseModel):
    input: dict[str, Any] = Field(default_factory=dict)


class WorkflowChatRequest(BaseModel):
    query: str = Field(min_length=1, max_length=20000)
    conversation_id: str = Field(default="", max_length=36, description="留空则新建会话")
    inputs: dict[str, Any] = Field(default_factory=dict, description="start 节点的额外入参")


class WorkflowChatOut(BaseModel):
    conversation_id: str
    execution_id: str
    state: str
    answer: str = ""
    outputs: dict[str, Any] = Field(default_factory=dict)
    variables: dict[str, Any] = Field(default_factory=dict)
    error: str = ""


class WorkflowConversationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    workflow_id: str
    workflow_name: str = ""
    title: str = ""
    variables: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime


class WorkflowMessageOut(BaseModel):
    role: str
    content: str = ""
    execution_id: str = ""
    state: str = ""
    created_at: datetime | None = None


class RuntimeInstantiateRequest(BaseModel):
    task: str = "执行任务"
    binding: str = Field(default="", description="绑定名称或 ID，留空用默认绑定")
    bindings: list[AssembleDependency] = Field(default_factory=list, description="临时绑定，不落库")


class RuntimeTaskRequest(BaseModel):
    task: str = Field(min_length=1, max_length=20000)


class RuntimeTaskOut(BaseModel):
    task_id: str
    agent: str
    version: str
    mode: str
    output: str
    tool_calls: int = 0
    runtime: dict[str, Any] = Field(
        default_factory=dict,
        description="运行时绑定快照；仅 include_trace=true 时由接口回传",
    )
    steps: list[dict[str, Any]] = Field(
        default_factory=list,
        description="执行步骤轨迹（LLM/工具/技能/连接器调用）；仅 include_trace=true 时由接口回传",
    )
    llm_module: str = ""
    gateway_request_id: str = ""
    gateway_usage: Any = None
    truncated: bool = False


class AgentWizardRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    display_name: str = Field(default="", max_length=255)
    description: str = Field(default="", max_length=20000)
    prompt: str = Field(default="", max_length=200000)
    template: str = Field(default="general", max_length=50)
    dependencies: list[AssembleDependency] = Field(default_factory=list)
    runtime: dict[str, Any] = Field(default_factory=dict)
    visibility: str = Field(default="private", max_length=20)
    category: str = Field(default="", max_length=100)
    tags: list[str] = Field(default_factory=list)


class AgentWizardOut(BaseModel):
    id: str
    name: str
    version: str
    visibility: str = "private"
    status: str = "draft"


class LLMModuleCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    display_name: str = Field(default="", max_length=255)
    description: str = Field(default="", max_length=20000)
    model: str = Field(min_length=1, max_length=255)
    provider: str = Field(default="gateway", max_length=64)
    context_window: int = Field(default=0, ge=0)
    supports_tools: bool = True
    supports_streaming: bool = True
    tags: list[str] = Field(default_factory=list)


class LLMModuleUpdate(BaseModel):
    display_name: str | None = Field(default=None, max_length=255)
    description: str | None = Field(default=None, max_length=20000)
    model: str | None = Field(default=None, max_length=255)
    provider: str | None = Field(default=None, max_length=64)
    context_window: int | None = Field(default=None, ge=0)
    supports_tools: bool | None = None
    supports_streaming: bool | None = None
    enabled: bool | None = None
    tags: list[str] | None = None


class LLMModuleOut(BaseModel):
    id: str
    name: str
    display_name: str = ""
    description: str = ""
    model: str
    provider: str = "gateway"
    context_window: int = 0
    supports_tools: bool = True
    supports_streaming: bool = True
    enabled: bool = True
    tags: list[str] = Field(default_factory=list)
    created_at: datetime | None = None
    updated_at: datetime | None = None


class AgentEditOut(BaseModel):
    capability: CapabilityOut
    prompt: str = ""
    dependencies: list[dict[str, str]] = Field(default_factory=list)
    base_version: str = ""
    runtime: dict[str, Any] = Field(default_factory=dict)


class AgentEditSave(BaseModel):
    prompt: str = Field(default="", max_length=200000)
    description: str = Field(default="", max_length=20000)
    category: str = Field(default="", max_length=100)
    tags: list[str] = Field(default_factory=list)
    new_version: str = Field(default="", max_length=50, description="留空则基于最新版本 patch+1")
    dependencies: list[AssembleDependency] = Field(default_factory=list)
    runtime: dict[str, Any] | None = None


class SkillEditOut(BaseModel):
    capability: CapabilityOut
    skill_md: str = ""
    files: list[dict[str, Any]] = Field(default_factory=list)
    base_version: str = ""


class SkillEditSave(BaseModel):
    skill_md: str = Field(default="", max_length=500000)
    description: str = Field(default="", max_length=20000)
    category: str = Field(default="", max_length=100)
    tags: list[str] = Field(default_factory=list)
    new_version: str = Field(default="", max_length=50, description="留空则基于最新版本 patch+1")


class MarkdownKindEditOut(BaseModel):
    capability: CapabilityOut
    body: str = ""
    files: list[dict[str, Any]] = Field(default_factory=list)
    base_version: str = ""
    always_apply: bool = False
    globs: str = ""


class MarkdownKindEditSave(BaseModel):
    body: str = Field(default="", max_length=500000)
    description: str = Field(default="", max_length=20000)
    category: str = Field(default="", max_length=100)
    tags: list[str] = Field(default_factory=list)
    new_version: str = Field(default="", max_length=50, description="留空则基于最新版本 patch+1")
    always_apply: bool | None = None
    globs: str = Field(default="", max_length=500)


class HookEditOut(BaseModel):
    capability: CapabilityOut
    hooks_json: str = ""
    files: list[dict[str, Any]] = Field(default_factory=list)
    base_version: str = ""


class HookEditSave(BaseModel):
    hooks_json: str = Field(default="", max_length=500000)
    description: str = Field(default="", max_length=20000)
    category: str = Field(default="", max_length=100)
    tags: list[str] = Field(default_factory=list)
    new_version: str = Field(default="", max_length=50, description="留空则基于最新版本 patch+1")


class ToolEditOut(BaseModel):
    capability: CapabilityOut
    tool_schema: dict[str, Any] = Field(default_factory=dict)
    implementation: str = ""
    files: list[dict[str, Any]] = Field(default_factory=list)
    base_version: str = ""


class ToolEditSave(BaseModel):
    tool_schema: dict[str, Any] = Field(default_factory=dict)
    implementation: str = Field(default="", max_length=500000)
    description: str = Field(default="", max_length=20000)
    category: str = Field(default="", max_length=100)
    tags: list[str] = Field(default_factory=list)
    new_version: str = Field(default="", max_length=50, description="留空则基于最新版本 patch+1")


class McpImplementationFile(BaseModel):
    path: str = Field(max_length=255, description="相对路径，须为 implementation/*.py")
    content: str = Field(default="", max_length=500000)


class McpEditOut(BaseModel):
    capability: CapabilityOut
    connection: dict[str, Any] = Field(default_factory=dict)
    tools_json: Any = None
    implementations: list[McpImplementationFile] = Field(default_factory=list)
    files: list[dict[str, Any]] = Field(default_factory=list)
    base_version: str = ""


class McpEditSave(BaseModel):
    connection: dict[str, Any] = Field(default_factory=dict)
    tools_json: Any = None
    implementations: list[McpImplementationFile] | None = Field(
        default=None,
        description="为 null 时保留原 implementation/*.py；传入列表则整体替换",
    )
    description: str = Field(default="", max_length=20000)
    category: str = Field(default="", max_length=100)
    tags: list[str] = Field(default_factory=list)
    new_version: str = Field(default="", max_length=50, description="留空则基于最新版本 patch+1")


class PackageEditFile(BaseModel):
    path: str = Field(min_length=1, max_length=500, description="包内相对路径，如 skills/demo/SKILL.md")
    content: str = Field(default="", max_length=500000)


class PackageEditSave(BaseModel):
    files: list[PackageEditFile] = Field(default_factory=list, description="可编辑文本文件（覆盖同路径）")
    deleted: list[str] = Field(default_factory=list, description="从能力包中删除的相对路径")


class WorkflowExecutionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    workflow_id: str
    workflow_name: str = ""
    state: str
    input_data: dict[str, Any]
    outputs: dict[str, Any]
    node_outputs: dict[str, Any] = Field(default_factory=dict)
    node_states: dict[str, Any]
    node_metrics: dict[str, Any] = Field(default_factory=dict)
    timeline: list[dict[str, Any]] = Field(default_factory=list)
    pending: list[dict[str, Any]] = Field(default_factory=list)
    error: str = ""
    duration_ms: int = 0
    failed_node_id: str = ""
    parent_execution_id: str = ""
    started_at: datetime | None = None
    finished_at: datetime | None = None
    created_by: str
    created_at: datetime
    updated_at: datetime


class WorkflowApprovalRequest(BaseModel):
    node_id: str = Field(min_length=1, max_length=128)
    approved: bool
    comment: str = Field(default="", max_length=2000)


class WorkflowApprovalOut(BaseModel):
    execution_id: str
    workflow_name: str = ""
    node_id: str
    title: str = ""
    description: str = ""
    assignee: str = ""
    created_by: str = ""
    created_at: datetime | None = None


class MCPGatewayServerIn(BaseModel):
    name: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
    description: str = Field(default="", max_length=2000)
    transport: Literal["stdio", "http", "sse"] = "stdio"
    url: str = Field(default="", max_length=500)
    headers: dict[str, str] = Field(default_factory=dict)
    command: str = Field(default="", max_length=255)
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    cwd: str = Field(default="", max_length=500)
    api_token: str = Field(default="", max_length=255)
    capability_id: str = Field(default="", max_length=36, description="关联的市场 mcp 能力 id；空 = 未绑定")
    enabled: bool = True


class MCPGatewayServerOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    description: str = ""
    transport: str = "stdio"
    url: str = ""
    headers: dict = {}
    command: str = ""
    args: list = []
    env: dict = {}
    cwd: str = ""
    api_token: str = ""
    capability_id: str = ""
    enabled: bool = True
    created_at: datetime
    updated_at: datetime


class MCPGatewayTestOut(BaseModel):
    connected: bool
    error: str = ""
    tools: list[dict] = []


class MessageOut(BaseModel):
    message: str


class PackageFileEntry(BaseModel):
    path: str
    size: int
    text: bool = True


class PackageTreeOut(BaseModel):
    files: list[PackageFileEntry] = Field(default_factory=list)
    artifact_filename: str = ""
    artifact_size: int = 0


class PackageFileContentOut(BaseModel):
    path: str
    size: int
    truncated: bool = False
    binary: bool = False
    content: str = ""
    encoding: str = ""


class MyCapabilityAdd(BaseModel):
    capability_id: str


class MyCapabilityPatch(BaseModel):
    enabled: bool


class MySubscriptionsOut(BaseModel):
    """订阅更新清单（能力名），详情页两态按钮用。"""

    names: list[str] = Field(default_factory=list)


class HostSyncItem(BaseModel):
    """宿主（零号员工 / 桌面）应安装的一条已加入且启用能力。"""

    id: str
    name: str
    type: str
    version: str
    description: str = ""
    enabled: bool = True
    download_url: str = ""
    consumers: dict[str, Any] = Field(default_factory=dict)


class HostSyncOut(BaseModel):
    items: list[HostSyncItem] = Field(default_factory=list)
    hint: str = (
        "只含已加入且启用的项。宿主安装后应尊重 enabled："
        "停用后下次同步请忽略或卸载，不必再复制 cap install。"
    )


class AuthoringRequest(BaseModel):
    """AI 创作助手请求：按类型生成/润色能力内容草稿。"""

    kind: str = Field(description="agent | skill | tool | mcp")
    name: str = Field(default="", max_length=200)
    description: str = Field(default="", max_length=8000, description="需求描述/目标")
    instruction: str = Field(default="", max_length=8000, description="补充创作或修改要求")
    current: dict[str, Any] = Field(default_factory=dict, description="现有内容(可选，用于修改)")


class AuthoringOut(BaseModel):
    kind: str
    fields: dict[str, Any] = Field(default_factory=dict)
    raw: str = ""


class AuthoringJobOut(BaseModel):
    job_id: str
    status: str
    kind: str = ""
    fields: dict[str, Any] = Field(default_factory=dict)
    raw: str = ""
    error: str = ""


class RuntimeSettingsOut(BaseModel):
    agent_max_iterations: int
    default: int
    overridden: bool


class RuntimeSettingsUpdate(BaseModel):
    agent_max_iterations: int | None = Field(default=None, ge=1, le=1000)


class WorkflowRunMetaOut(BaseModel):
    shape: str = "form"
    engine_mode: str = ""
    input_fields: list[dict[str, Any]] = Field(default_factory=list)
    outputs: dict[str, str] = Field(default_factory=dict)
    trigger: dict[str, Any] = Field(default_factory=dict)


class WorkflowRunRequest(BaseModel):
    input: dict[str, Any] = Field(default_factory=dict)


class AgentConversationCreate(BaseModel):
    title: str = Field(default="", max_length=200)
    channel: str = Field(default="web", max_length=32)
    context: dict[str, Any] = Field(default_factory=dict)


class AgentConversationUpdate(BaseModel):
    title: str | None = Field(default=None, max_length=200)


class AgentConversationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    agent_id: str
    agent_name: str = ""
    agent_version: str = ""
    owner_id: str
    title: str = ""
    channel: str = "web"
    context: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime | None = None
    updated_at: datetime | None = None


class AgentMessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    conversation_id: str
    role: str
    content: str = ""
    name: str = ""
    tool_call_id: str = ""
    run_id: str = ""
    meta: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime | None = None


class AgentConversationDetailOut(BaseModel):
    conversation: AgentConversationOut
    messages: list[AgentMessageOut] = Field(default_factory=list)


class AgentChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=20000)


class ToolApprovalOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    run_id: str
    conversation_id: str
    agent_name: str = ""
    tool_call_id: str = ""
    tool_name: str = ""
    arguments: dict[str, Any] = Field(default_factory=dict)
    status: str
    comment: str = ""
    approver_id: str = ""
    created_at: datetime | None = None
    decided_at: datetime | None = None
    expires_at: datetime | None = None


class ToolInvocationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    run_id: str = ""
    conversation_id: str = ""
    user_id: str = ""
    agent_name: str = ""
    tool_name: str = ""
    arguments: dict[str, Any] = Field(default_factory=dict)
    status: str
    result_preview: str = ""
    error: str = ""
    duration_ms: int = 0
    created_at: datetime | None = None


class AgentChatOut(BaseModel):
    conversation_id: str
    run_id: str = ""
    status: str
    output: str = ""
    tool_calls: int = 0
    steps: list[dict[str, Any]] = Field(default_factory=list)
    approvals: list[ToolApprovalOut] = Field(default_factory=list)
    message_id: str = ""
    llm_module: str = ""
    gateway_request_id: str = ""
    gateway_usage: Any = None
    truncated: bool = False


class ToolApprovalDecisionRequest(BaseModel):
    approved: bool
    comment: str = Field(default="", max_length=2000)


class ToolApprovalDecisionOut(BaseModel):
    approval: ToolApprovalOut
    run: AgentChatOut | None = None
    pending_count: int = 0


class ToolPolicyIn(BaseModel):
    agent_name: str = Field(default="", max_length=255)
    tool_name: str = Field(min_length=1, max_length=255)
    effect: Literal["allow", "deny", "require_approval"] = "allow"
    enabled: bool = True
    risk: str = Field(default="", max_length=20)
    description: str = Field(default="", max_length=2000)


class ToolPolicyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    agent_name: str = ""
    tool_name: str
    effect: str
    enabled: bool = True
    risk: str = ""
    description: str = ""
    created_by: str = ""
    created_at: datetime | None = None
    updated_at: datetime | None = None

