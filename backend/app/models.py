"""数据模型：用户 / 能力 / 工件 / 审核 / 评分 / 订阅 / 用量 / 通知。"""

import uuid
from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.ext.mutable import MutableDict, MutableList  # noqa: F401 — MutableList used by Role/lists

from app.database import Base


def _uuid() -> str:
    return str(uuid.uuid4())


class Role(Base):
    """可扩展角色：内置 admin/user + 自定义；permissions 为权限键列表。"""

    __tablename__ = "roles"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    label: Mapped[str] = mapped_column(String(64), default="")
    description: Mapped[str] = mapped_column(String(255), default="")
    permissions: Mapped[list] = mapped_column(MutableList.as_mutable(JSON), default=list)
    builtin: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    name: Mapped[str] = mapped_column(String(64), default="")
    work_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    phone: Mapped[str] = mapped_column(String(32), default="")
    role: Mapped[str] = mapped_column(String(64), default="user")  # admin | user | 自定义
    organization: Mapped[str] = mapped_column(String(100), default="")  # 历史字段, 已并入 department
    team: Mapped[str] = mapped_column(String(100), default="")
    department: Mapped[str] = mapped_column(String(100), default="")  # 部门(唯一来源)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    # 企业登录时换到的个人网关密钥（Fernet 密文）。试用按这把密钥计费。
    router_key_ciphertext: Mapped[str] = mapped_column(Text, default="")
    # 企业登录托管的 SSO id_token / refresh_token（Fernet），供工作流知识检索 OBO 换 gateway。
    sso_id_token_ciphertext: Mapped[str] = mapped_column(Text, default="")
    sso_refresh_ciphertext: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    capabilities: Mapped[list["Capability"]] = relationship(back_populates="author")


class Capability(Base):
    """能力元数据。同一逻辑能力的不同版本各自成行，由 (name, version) 唯一约束。"""

    __tablename__ = "capabilities"
    __table_args__ = (
        UniqueConstraint("name", "version", name="uq_capability_name_version"),
        Index("ix_capabilities_type_status_visibility", "type", "status", "visibility"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(255), index=True, nullable=False)
    description: Mapped[str] = mapped_column(Text, default="")
    type: Mapped[str] = mapped_column(String(16), index=True, nullable=False)  # agent|tool|skill|mcp|workflow|plugin|rule|command|hook
    version: Mapped[str] = mapped_column(String(50), nullable=False)
    changelog: Mapped[str] = mapped_column(Text, default="")
    readme_md: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default="draft", index=True)
    # draft | reviewing | published | deprecated | archived | rejected | returned
    category: Mapped[str] = mapped_column(String(100), default="", index=True)
    tags: Mapped[list] = mapped_column(JSON, default=list)
    icon_path: Mapped[str] = mapped_column(String(255), default="")
    # 头像文件相对路径（存于 data/icons/{cap_id}.{ext}）；空 = 无图
    input_schema: Mapped[dict] = mapped_column(JSON, default=dict)  # 工具参数定义（来自 schema.json）
    author_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), index=True)
    organization: Mapped[str] = mapped_column(String(100), default="")  # 提供方/来源部门(取自作者 department)
    visibility: Mapped[str] = mapped_column(String(16), default="internal")
    # private | team | internal | public
    access_policy: Mapped[str] = mapped_column(String(20), default="open")
    # open（所有登录用户可加入并调用）| admin_only（仅管理员/作者）| restricted（白名单用户名）
    allowed_users: Mapped[list] = mapped_column(JSON, default=list)
    allowed_departments: Mapped[list] = mapped_column(JSON, default=list)
    allowed_roles: Mapped[list] = mapped_column(JSON, default=list)
    # 三门白名单：任一非空即按 AND 生效（admin_only 除外），判定见 services/access.py
    install_policy: Mapped[str] = mapped_column(String(20), default="optional")
    # optional | default_on | required
    distribution: Mapped[str] = mapped_column(String(16), default="both")
    # local | remote | both —— 本地安装 / 平台网关 / 双形态
    binding: Mapped[str] = mapped_column(String(16), default="service")
    # 能力自带配置 UI 声明（如 {"auth":"device_code","provider":"dws",...}）；通用前端按声明渲染
    config_ui: Mapped[dict] = mapped_column(JSON, default=dict)
    # 能力执行器名（空=默认 tool sandbox）；由服务端 executor 注册表解析，避免通用代码写能力名
    executor: Mapped[str] = mapped_column(String(32), default="")
    # user | service —— 执行身份绑定: user=按提问者(当前用户 token, 走 /api/runtime/* 逐请求),
    # service=服务身份(平台持久会话);平台 MCP 轨只挂载 service,user 由 agent 的 market_runtime 调用
    display_name: Mapped[str] = mapped_column(String(255), default="")
    # 用户展示名(可中文); name 保持内部身份键不变(M1), 展示一律用本字段
    slug: Mapped[str] = mapped_column(String(255), default="", index=True)
    # 标准机器名(MCP server.json.name 命名空间 / Skill SKILL.md.name 小写连字符); 空=未声明标准名
    provenance: Mapped[dict] = mapped_column(JSON, default=dict)
    # 来源与合规: {origin, registry_name, source_url, commit, checksum, license, imported_at}
    requires: Mapped[dict] = mapped_column(JSON, default=dict)
    # 运行时依赖声明(CLI 类): {binary, min_version, install, auth}; 空=无外部依赖
    verified: Mapped[bool] = mapped_column(Boolean, default=False)
    # 可信标识: 管理员认证(官方/可信发布者); 前端展示徽标
    risk_default: Mapped[str] = mapped_column(String(20), default="read")
    # read | write | destructive
    data_domain: Mapped[str] = mapped_column(String(64), default="")
    # 设备/客户/财务/… 业务域标签
    validation_report: Mapped[dict] = mapped_column(JSON, default=dict)
    # 最近一次上传包的结构校验摘要：{ok, warnings, errors?, files}
    usage_count: Mapped[int] = mapped_column(Integer, default=0)
    rating_sum: Mapped[float] = mapped_column(Float, default=0.0)
    rating_count: Mapped[int] = mapped_column(Integer, default=0)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    author: Mapped["User"] = relationship(back_populates="capabilities")
    artifacts: Mapped[list["CapabilityArtifact"]] = relationship(
        back_populates="capability", cascade="all, delete-orphan"
    )
    reviews: Mapped[list["Review"]] = relationship(
        back_populates="capability", cascade="all, delete-orphan"
    )

    @property
    def avg_rating(self) -> float:
        if self.rating_count == 0:
            return 0.0
        return round(self.rating_sum / self.rating_count, 1)


class CapabilityArtifact(Base):
    """能力包工件（本地文件或 MinIO 对象）。"""

    __tablename__ = "capability_artifacts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    capability_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("capabilities.id"), index=True
    )
    storage_type: Mapped[str] = mapped_column(String(16), default="local")  # local | minio
    uri: Mapped[str] = mapped_column(String(512), nullable=False)
    filename: Mapped[str] = mapped_column(String(255), default="")
    checksum: Mapped[str] = mapped_column(String(128), default="")
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    uploaded_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    capability: Mapped["Capability"] = relationship(back_populates="artifacts")


class Review(Base):
    """审核记录。latest 用于判断当前处于待审 / 审核中。"""

    __tablename__ = "reviews"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    capability_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("capabilities.id"), index=True
    )
    reviewer_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"))
    action: Mapped[str] = mapped_column(String(20), nullable=False)
    # submitted(待审) | reviewing(审核中) | approved | rejected | returned
    comment: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    capability: Mapped["Capability"] = relationship(back_populates="reviews")


class Rating(Base):
    __tablename__ = "ratings"
    __table_args__ = (
        UniqueConstraint("capability_name", "user_id", name="uq_rating_name_user"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    # 稳定逻辑键：同名能力跨版本共用评分；不使用版本记录 id。
    capability_name: Mapped[str] = mapped_column(String(255), index=True, nullable=False)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"))
    score: Mapped[int] = mapped_column(Integer, nullable=False)
    comment: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class Subscription(Base):
    """订阅逻辑能力（按 name 订阅），发布新版本时通知。"""

    __tablename__ = "subscriptions"
    __table_args__ = (UniqueConstraint("user_id", "capability_name", name="uq_subscription"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), index=True)
    capability_name: Mapped[str] = mapped_column(String(255), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class UsageEvent(Base):
    """调用/使用记录：实例化 Agent、调用工具、激活技能、安装 MCP 等。"""

    __tablename__ = "usage_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), index=True)
    capability_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("capabilities.id"), index=True
    )
    capability_version: Mapped[str] = mapped_column(String(50), default="")
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    # instantiate | invoke | activate | install | discover | fork | mcp_connect | mcp_call | gateway_call
    params: Mapped[dict] = mapped_column(JSON, default=dict)
    result_status: Mapped[str] = mapped_column(String(16), default="ok")
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    conversation_id: Mapped[str] = mapped_column(String(128), default="", index=True)
    source: Mapped[str] = mapped_column(String(16), default="platform")
    # platform | local —— 平台轨 / 本地轨
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), index=True)


class ServiceToken(Base):
    """服务令牌（M2M）：Agent / CI / 网关消费方用 Bearer，不绑交互式登录。"""

    __tablename__ = "service_tokens"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    token_prefix: Mapped[str] = mapped_column(String(16), default="")
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), index=True)
    scopes: Mapped[list] = mapped_column(JSON, default=list)
    # runtime | gateway | sync | admin
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_by: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class Notification(Base):
    __tablename__ = "notifications"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), index=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    body: Mapped[str] = mapped_column(Text, default="")
    link: Mapped[str] = mapped_column(String(255), default="")
    read: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class A2ATask(Base):
    """A2A 协议任务：Agent 之间的互调记录。"""

    __tablename__ = "a2a_tasks"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    agent_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("capabilities.id"), index=True
    )
    state: Mapped[str] = mapped_column(String(20), default="submitted", index=True)
    # submitted | working | completed | failed | canceled | rejected
    message: Mapped[dict] = mapped_column(JSON, default=dict)  # 输入消息
    output_message: Mapped[dict] = mapped_column(JSON, default=dict)  # 输出消息
    artifacts: Mapped[list] = mapped_column(JSON, default=list)
    history: Mapped[list] = mapped_column(JSON, default=list)
    task_metadata: Mapped[dict] = mapped_column(JSON, default=dict)
    client_task_id: Mapped[str] = mapped_column(String(128), default="")
    created_by: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )


class WorkflowExecution(Base):
    """工作流执行实例：记录一次 workflow 能力调用的状态、节点结果与输出。"""

    __tablename__ = "workflow_executions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    workflow_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("capabilities.id"), index=True
    )
    state: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    # pending | running | succeeded | failed | canceled | waiting
    input_data: Mapped[dict] = mapped_column(MutableDict.as_mutable(JSON), default=MutableDict)
    outputs: Mapped[dict] = mapped_column(MutableDict.as_mutable(JSON), default=MutableDict)
    node_states: Mapped[dict] = mapped_column(MutableDict.as_mutable(JSON), default=MutableDict)
    error: Mapped[str] = mapped_column(Text, default="")
    conversation_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    runtime: Mapped[dict] = mapped_column(MutableDict.as_mutable(JSON), default=MutableDict)
    # 可观测：started/finished/duration；嵌套：parent_execution_id；失败节点
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    failed_node_id: Mapped[str] = mapped_column(String(128), default="")
    parent_execution_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    created_by: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), index=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )


class WorkflowConversation(Base):
    """工作流会话（chatflow）：跨轮持久化会话变量，绑定某个 workflow 能力与用户。"""

    __tablename__ = "workflow_conversations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    workflow_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("capabilities.id"), index=True
    )
    created_by: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), index=True)
    title: Mapped[str] = mapped_column(String(255), default="")
    variables: Mapped[dict] = mapped_column(MutableDict.as_mutable(JSON), default=MutableDict)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )


class AgentBinding(Base):
    """Agent 动态绑定：给 agent 人设挂载工具/技能/MCP（运行时组装，不生成能力包）。"""

    __tablename__ = "agent_bindings"
    __table_args__ = (UniqueConstraint("agent_id", "name", name="uq_binding_agent_name"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    agent_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("capabilities.id"), index=True
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="")
    version: Mapped[str] = mapped_column(String(50), default="0.1.0")
    dependencies: Mapped[list] = mapped_column(
        MutableList.as_mutable(JSON), default=MutableList
    )
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )


class MCPGatewayServer(Base):
    """MCP HTTP 中转网关注册表：把 stdio / HTTP / SSE 的 MCP 服务统一暴露为 HTTP 端点。"""

    __tablename__ = "mcp_gateway_servers"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(100), unique=True, index=True, nullable=False)
    description: Mapped[str] = mapped_column(Text, default="")
    transport: Mapped[str] = mapped_column(String(20), default="stdio")
    # stdio | http(streamable_http) | sse
    url: Mapped[str] = mapped_column(String(512), default="")
    headers: Mapped[dict] = mapped_column(JSON, default=dict)
    command: Mapped[str] = mapped_column(String(255), default="")
    args: Mapped[list] = mapped_column(JSON, default=list)
    env: Mapped[dict] = mapped_column(JSON, default=dict)
    cwd: Mapped[str] = mapped_column(String(512), default="")
    api_token: Mapped[str] = mapped_column(String(255), default="")
    # 外部调用该网关端点所需的令牌；留空表示内部免鉴权
    capability_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    # 关联的市场 mcp 能力 id；空 = 未绑定（同步 API 按此关联能力与网关）
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )


class MCPGatewayCall(Base):
    """MCP 网关调用审计：每条入站 JSON-RPC 消息一行（匿名与未绑定能力也记录）。

    user_id/capability_id 用默认空串而非外键：网关调用可匿名、也可未绑定能力。
    """

    __tablename__ = "mcp_gateway_calls"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    server_name: Mapped[str] = mapped_column(String(100), index=True)
    capability_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    capability_version: Mapped[str] = mapped_column(String(50), default="")
    user_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    username: Mapped[str] = mapped_column(String(64), default="")
    source: Mapped[str] = mapped_column(String(16), default="")
    # jwt | sso | service_token | server_token | anonymous
    method: Mapped[str] = mapped_column(String(20), default="other")
    # initialize | tools_list | tools_call | other
    tool: Mapped[str] = mapped_column(String(255), default="")
    conversation_id: Mapped[str] = mapped_column(String(64), default="")
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    ok: Mapped[bool] = mapped_column(Boolean, default=True)
    error: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), index=True)


class UserCapability(Base):
    """用户从市场加入的能力（「我的能力」集合）。

    以稳定逻辑键 ``capability.name`` 关联；发布新版本不再需要迁移加入记录。
    """

    __tablename__ = "user_capabilities"
    __table_args__ = (
        UniqueConstraint("user_id", "capability_name", name="uq_user_capability_name"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), index=True)
    capability_name: Mapped[str] = mapped_column(String(255), index=True, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class UserSecret(Base):
    """用户业务密钥托管（Fernet 密文）。scope=空为全局；否则为稳定的 capability.name。"""

    __tablename__ = "user_secrets"
    __table_args__ = (
        UniqueConstraint("user_id", "key_name", "scope", name="uq_user_secret_key_scope"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), index=True)
    key_name: Mapped[str] = mapped_column(String(128), nullable=False)
    # "" = 全局；否则为 capability.name（跨版本稳定，不是版本记录 id）。
    scope: Mapped[str] = mapped_column(String(255), default="", index=True)
    ciphertext: Mapped[str] = mapped_column(Text, nullable=False)
    label: Mapped[str] = mapped_column(String(128), default="")
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    rotated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )


class CapabilitySecret(Base):
    """能力级平台密钥（Fernet 密文）：按能力名跨版本、全用户共用，作者/admin 配置。

    平台轨（网关 / runtime / 安装探测）统一注入；与用户个人密钥（user_secrets）无关。
    """

    __tablename__ = "capability_secrets"
    __table_args__ = (
        UniqueConstraint("capability_name", "key_name", name="uq_capability_secret_name_key"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    capability_name: Mapped[str] = mapped_column(String(255), index=True, nullable=False)
    key_name: Mapped[str] = mapped_column(String(128), nullable=False)
    ciphertext: Mapped[str] = mapped_column(Text, nullable=False)
    updated_by: Mapped[str] = mapped_column(String(36), default="")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )


class AuthoringJob(Base):
    """AI 创作助手后台任务：长耗时 LLM 生成异步化，不阻塞请求。"""

    __tablename__ = "authoring_jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), default="")
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)  # pending|running|done|error
    request: Mapped[dict] = mapped_column(JSON, default=dict)
    fields: Mapped[dict] = mapped_column(JSON, default=dict)
    raw: Mapped[str] = mapped_column(Text, default="")
    error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )


class DwsAccount(Base):
    """钉钉 DWS 用户账号状态（不存 token；登录态在用户 workspace 的 keychain）。"""

    __tablename__ = "dws_accounts"

    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id"), primary_key=True
    )
    status: Mapped[str] = mapped_column(String(20), default="unauthorized", index=True)
    profiles: Mapped[list] = mapped_column(JSON, default=list)
    current_profile: Mapped[str] = mapped_column(String(255), default="")
    corp_id: Mapped[str] = mapped_column(String(128), default="")
    corp_name: Mapped[str] = mapped_column(String(255), default="")
    dingtalk_user_id: Mapped[str] = mapped_column(String(128), default="")
    dingtalk_user_name: Mapped[str] = mapped_column(String(255), default="")
    client_id: Mapped[str] = mapped_column(String(128), default="")
    access_expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    refresh_expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    login_session_id: Mapped[str] = mapped_column(String(64), default="")
    login_code: Mapped[str] = mapped_column(String(32), default="")
    login_url: Mapped[str] = mapped_column(Text, default="")
    login_expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )


class DwsCall(Base):
    """DWS 调用审计：只存命令/风险/耗时，不存消息或文档正文。"""

    __tablename__ = "dws_calls"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), index=True)
    command: Mapped[str] = mapped_column(String(255), default="")
    mode: Mapped[str] = mapped_column(String(16), default="")
    effect: Mapped[str] = mapped_column(String(16), default="")
    status: Mapped[str] = mapped_column(String(16), default="")
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    args_summary: Mapped[dict] = mapped_column(JSON, default=dict)
    error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), index=True)


class DwsFile(Base):
    """DWS 文件输入/输出记录；path 相对该用户 dws workspace。"""

    __tablename__ = "dws_files"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), index=True)
    name: Mapped[str] = mapped_column(String(255), default="")
    path: Mapped[str] = mapped_column(Text, default="")
    size: Mapped[int] = mapped_column(Integer, default=0)
    direction: Mapped[str] = mapped_column(String(8), default="in")  # in|out
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class CapabilityCollaborator(Base):
    """能力协作者名单（按能力名，全部版本共享编辑权；属主/admin 管理）。"""

    __tablename__ = "capability_collaborators"
    __table_args__ = (
        UniqueConstraint("capability_name", "user_id", name="uq_collab_name_user"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    capability_name: Mapped[str] = mapped_column(String(255), index=True, nullable=False)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), index=True, nullable=False)
    added_by: Mapped[str] = mapped_column(String(36), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class WorkflowTriggerToken(Base):
    """工作流 Webhook 触发令牌（按逻辑能力名跨版本共享；密文存库，后端生成/轮换）。"""

    __tablename__ = "workflow_trigger_tokens"

    capability_name: Mapped[str] = mapped_column(String(255), primary_key=True)
    token_ciphertext: Mapped[str] = mapped_column(Text, default="")
    updated_by: Mapped[str] = mapped_column(String(36), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )


class Trigger(Base):
    """独立触发器：source（何时/什么事件）→ target（agent/workflow）→ delivery。"""

    __tablename__ = "triggers"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(128), unique=True, index=True, nullable=False)
    description: Mapped[str] = mapped_column(Text, default="")
    source_type: Mapped[str] = mapped_column(String(32), default="schedule", index=True)
    # schedule | webhook | gitlab（后续扩展 im_event 等）
    source_config: Mapped[dict] = mapped_column(
        MutableDict.as_mutable(JSON), default=MutableDict
    )
    filter: Mapped[dict] = mapped_column(MutableDict.as_mutable(JSON), default=MutableDict)
    target_type: Mapped[str] = mapped_column(String(16), default="agent")
    # agent | workflow
    target_name: Mapped[str] = mapped_column(String(255), nullable=False)
    target_version: Mapped[str] = mapped_column(String(50), default="")
    target_input: Mapped[dict] = mapped_column(
        MutableDict.as_mutable(JSON), default=MutableDict
    )
    delivery: Mapped[dict] = mapped_column(MutableDict.as_mutable(JSON), default=MutableDict)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    created_by: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_status: Mapped[str] = mapped_column(String(20), default="")
    last_error: Mapped[str] = mapped_column(Text, default="")
    run_count: Mapped[int] = mapped_column(Integer, default=0)


class TriggerRun(Base):
    """每次触发器的执行记录：事件摘要、目标结果、投递结果。"""

    __tablename__ = "trigger_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    trigger_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("triggers.id"), index=True
    )
    trigger_name: Mapped[str] = mapped_column(String(128), default="", index=True)
    source_type: Mapped[str] = mapped_column(String(32), default="")
    event: Mapped[dict] = mapped_column(MutableDict.as_mutable(JSON), default=MutableDict)
    status: Mapped[str] = mapped_column(String(20), default="running", index=True)
    # running | succeeded | failed
    target_type: Mapped[str] = mapped_column(String(16), default="")
    target_name: Mapped[str] = mapped_column(String(255), default="")
    target_ref: Mapped[str] = mapped_column(String(128), default="")
    output_text: Mapped[str] = mapped_column(Text, default="")
    error: Mapped[str] = mapped_column(Text, default="")
    delivery: Mapped[dict] = mapped_column(MutableDict.as_mutable(JSON), default=MutableDict)
    created_by: Mapped[str] = mapped_column(String(36), default="", index=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class AdminAuditLog(Base):
    """管理写操作审计：审核/用户/令牌/网关等；不存密文/token。"""

    __tablename__ = "admin_audit_logs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    actor_user_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    actor_username: Mapped[str] = mapped_column(String(100), default="")
    action: Mapped[str] = mapped_column(String(64), default="", index=True)
    # 如 capability.review / user.update / service_token.create / mcp_gateway.create
    target_type: Mapped[str] = mapped_column(String(64), default="", index=True)
    target_id: Mapped[str] = mapped_column(String(128), default="", index=True)
    detail: Mapped[dict] = mapped_column(MutableDict.as_mutable(JSON), default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), index=True
    )


class OboCall(Base):
    """OBO 全链路审计：Market→RAG（及同类下游）按用户身份代调记录。

    不存 token / 密文；仅记录 subject、鉴权来源、受众、目标、成败与耗时，供排障与合规。
    """

    __tablename__ = "obo_calls"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    source: Mapped[str] = mapped_column(String(32), default="market", index=True)
    # market | agent（本表由 market 写入时恒为 market）
    subject_user_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    subject_username: Mapped[str] = mapped_column(String(100), default="")
    subject_work_id: Mapped[str] = mapped_column(String(64), default="")
    auth_kind: Mapped[str] = mapped_column(String(16), default="")
    # sso | jwt | service | none
    token_source: Mapped[str] = mapped_column(String(32), default="")
    # request_exchange | hosted_id | none | service_rejected
    audience: Mapped[str] = mapped_column(String(64), default="")
    target: Mapped[str] = mapped_column(String(128), default="", index=True)
    # 如 rag:/api/search
    method: Mapped[str] = mapped_column(String(16), default="POST")
    query_preview: Mapped[str] = mapped_column(String(200), default="")
    ok: Mapped[bool] = mapped_column(Boolean, default=False)
    status_code: Mapped[int] = mapped_column(Integer, default=0)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    hit_count: Mapped[int] = mapped_column(Integer, default=0)
    force_retry: Mapped[bool] = mapped_column(Boolean, default=False)
    error: Mapped[str] = mapped_column(Text, default="")
    conversation_id: Mapped[str] = mapped_column(String(128), default="", index=True)
    execution_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    # 工作流执行 id（knowledge 节点 OBO 关联）；非工作流路径为空
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), index=True
    )


class AgentConversation(Base):
    """零号员工/专家多轮会话：一个用户与一个市场 Agent 的一段持续对话。"""

    __tablename__ = "agent_conversations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    agent_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("capabilities.id"), index=True
    )
    agent_name: Mapped[str] = mapped_column(String(255), default="", index=True)
    agent_version: Mapped[str] = mapped_column(String(50), default="")
    owner_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), index=True)
    title: Mapped[str] = mapped_column(String(255), default="")
    channel: Mapped[str] = mapped_column(String(32), default="web")
    context: Mapped[dict] = mapped_column(MutableDict.as_mutable(JSON), default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )


class AgentMessage(Base):
    """会话消息：只持久化用户可见的 user/assistant 消息；工具轨迹在 AgentRun/ToolInvocation。"""

    __tablename__ = "agent_messages"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    conversation_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agent_conversations.id"), index=True
    )
    role: Mapped[str] = mapped_column(String(16), default="user")
    content: Mapped[str] = mapped_column(Text, default="")
    name: Mapped[str] = mapped_column(String(128), default="")
    tool_call_id: Mapped[str] = mapped_column(String(128), default="")
    tool_calls: Mapped[list] = mapped_column(JSON, default=list)
    run_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    meta: Mapped[dict] = mapped_column(MutableDict.as_mutable(JSON), default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), index=True
    )


class AgentRun(Base):
    """一次 Agent 对话运行（可因工具审批暂停并在决定后从检查点恢复）。"""

    __tablename__ = "agent_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    conversation_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agent_conversations.id"), index=True
    )
    agent_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    agent_name: Mapped[str] = mapped_column(String(255), default="", index=True)
    owner_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), index=True)
    status: Mapped[str] = mapped_column(String(24), default="running", index=True)
    # running | waiting_approval | completed | failed | canceled
    input_text: Mapped[str] = mapped_column(Text, default="")
    output_text: Mapped[str] = mapped_column(Text, default="")
    state: Mapped[dict] = mapped_column(MutableDict.as_mutable(JSON), default=dict)
    error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class ToolPolicy(Base):
    """工具调用策略：按 Agent（空=全局）+ 工具名（支持 * 通配）决定 allow/deny/require_approval。"""

    __tablename__ = "tool_policies"
    __table_args__ = (
        UniqueConstraint("agent_name", "tool_name", name="uq_tool_policy_agent_tool"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    agent_name: Mapped[str] = mapped_column(String(255), default="", index=True)
    tool_name: Mapped[str] = mapped_column(String(255), nullable=False)
    effect: Mapped[str] = mapped_column(String(24), default="allow")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    risk: Mapped[str] = mapped_column(String(20), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(36), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )


class ToolApproval(Base):
    """高风险工具调用审批单：等待用户在 IM/工作台同意或拒绝后恢复 Agent 运行。"""

    __tablename__ = "tool_approvals"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    run_id: Mapped[str] = mapped_column(String(36), ForeignKey("agent_runs.id"), index=True)
    conversation_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agent_conversations.id"), index=True
    )
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), index=True)
    agent_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    agent_name: Mapped[str] = mapped_column(String(255), default="", index=True)
    tool_call_id: Mapped[str] = mapped_column(String(128), default="")
    tool_name: Mapped[str] = mapped_column(String(255), default="", index=True)
    arguments: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    # pending | approved | rejected | expired
    comment: Mapped[str] = mapped_column(Text, default="")
    approver_id: Mapped[str] = mapped_column(String(36), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), index=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class ToolInvocation(Base):
    """工具调用审计：每次运行时工具调用（成功/失败/策略拒绝/审批拒绝）一行。"""

    __tablename__ = "tool_invocations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    run_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    conversation_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    user_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    agent_name: Mapped[str] = mapped_column(String(255), default="", index=True)
    tool_name: Mapped[str] = mapped_column(String(255), default="", index=True)
    arguments: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(24), default="ok", index=True)
    # ok | error | denied | rejected | approved
    result_preview: Mapped[str] = mapped_column(Text, default="")
    error: Mapped[str] = mapped_column(Text, default="")
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), index=True)


class AgentMemoryItem(Base):
    """长期记忆条目：默认按 Agent + 用户隔离，scope=global 为同 Agent 公共知识。"""

    __tablename__ = "agent_memory_items"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    agent_name: Mapped[str] = mapped_column(String(255), default="", index=True)
    owner_user_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    scope: Mapped[str] = mapped_column(String(16), default="user", index=True)
    category: Mapped[str] = mapped_column(String(32), default="knowledge", index=True)
    content: Mapped[str] = mapped_column(Text, default="")
    source: Mapped[str] = mapped_column(String(128), default="manual")
    importance: Mapped[float] = mapped_column(Float, default=1.0)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class AgentMemoryProposal(Base):
    """待审批的全局记忆提案（第一版只建表与简单查询，不启用定时提炼）。"""

    __tablename__ = "agent_memory_proposals"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    agent_name: Mapped[str] = mapped_column(String(255), default="", index=True)
    owner_user_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    source_memory_id: Mapped[str] = mapped_column(String(36), default="")
    category: Mapped[str] = mapped_column(String(32), default="knowledge")
    content: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    decided_by: Mapped[str] = mapped_column(String(36), default="")


class AgentReflection(Base):
    """任务结束后的反思结果。"""

    __tablename__ = "agent_reflections"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    run_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    conversation_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    agent_name: Mapped[str] = mapped_column(String(255), default="", index=True)
    user_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    summary: Mapped[str] = mapped_column(Text, default="")
    lessons: Mapped[list] = mapped_column(JSON, default=list)
    score: Mapped[float] = mapped_column(Float, default=0.0)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), index=True)


class AgentConversationSummary(Base):
    """会话滚动摘要（随会话持久化，跨轮注入）。"""

    __tablename__ = "agent_conversation_summaries"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    conversation_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("agent_conversations.id"), unique=True, index=True
    )
    summary: Mapped[str] = mapped_column(Text, default="")
    message_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )


class LLMModule(Base):
    """底层 LLM 能力模块（与 agent loop/context 同层）：引用 Gateway 模型目录，供 Agent runtime.model.module 绑定。"""

    __tablename__ = "llm_modules"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(100), unique=True, index=True, nullable=False)
    display_name: Mapped[str] = mapped_column(String(255), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    model: Mapped[str] = mapped_column(String(255), nullable=False)
    provider: Mapped[str] = mapped_column(String(64), default="gateway")
    context_window: Mapped[int] = mapped_column(Integer, default=0)
    supports_tools: Mapped[bool] = mapped_column(Boolean, default=True)
    supports_streaming: Mapped[bool] = mapped_column(Boolean, default=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    tags: Mapped[list] = mapped_column(JSON, default=list)
    created_by: Mapped[str] = mapped_column(String(36), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )


class AgentBackgroundJob(Base):
    """持久化后台任务队列：摘要/反思/记忆抽取，支持重启恢复与幂等领取。"""

    __tablename__ = "agent_background_jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    job_type: Mapped[str] = mapped_column(String(64), default="", index=True)
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    # pending | running | succeeded | failed
    idempotency_key: Mapped[str | None] = mapped_column(String(255), nullable=True, unique=True)
    payload: Mapped[dict] = mapped_column(MutableDict.as_mutable(JSON), default=dict)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    available_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    locked_by: Mapped[str] = mapped_column(String(128), default="")
    locked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    error: Mapped[str] = mapped_column(Text, default="")
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), index=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )
