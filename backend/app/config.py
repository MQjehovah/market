"""应用配置：通过环境变量覆盖，默认开箱即用（SQLite + 本地存储 + 内存缓存）。"""

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.env_guard import require_secret


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "企业AI能力平台"
    app_version: str = "0.1.0"
    debug: bool = False
    # 内嵌定时触发器开关：多 worker 生产部署请置 0（WORKFLOW_SCHEDULER_IN_APP=0），
    # 改用独立调度进程 `python -m app.scheduler`（扫描→到期后 HTTP 派发给 worker 执行）。
    workflow_scheduler_in_app: bool = True
    # 独立触发层（triggers 表）的 schedule 调度开关：默认关，避免测试/多 worker 干扰；
    # 生产在 Market web 容器设 TRIGGER_SCHEDULER_IN_APP=1（跨进程锁领取，同分钟只跑一次）。
    trigger_scheduler_in_app: bool = False

    # 数据库
    database_url: str = "sqlite+aiosqlite:///./data/marketplace.db"

    # Redis（可选）：配置后网关限流/熔断跨 worker 共享；空则进程内回退
    redis_url: str = ""

    # 能力包存储
    artifact_storage: str = "local"  # local | minio
    artifact_dir: str = "./data/artifacts"
    # 能力头像目录（本地文件系统，{cap_id}.{ext}）
    icon_dir: str = "./data/icons"
    minio_endpoint: str = "localhost:9000"
    minio_access_key: str = "minioadmin"
    minio_secret_key: str = "minioadmin"
    minio_bucket: str = "marketplace"
    minio_secure: bool = False

    # 安全
    jwt_secret: str = "dev-secret-change-me-please-32-bytes-minimum"
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 720  # 本地会话 12h(默认),可用 JWT_EXPIRE_MINUTES 覆盖
    # 逗号分隔；生产请配置实际前端源。空则仅允许本机 Vite。
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    # MCP 网关：True 时 api_token 为空则拒绝外部调用（强制配置令牌）
    mcp_gateway_require_token: bool = False
    # 网关治理：限流（每用户每分钟）与熔断（连续失败次数 / 冷却秒）
    mcp_gateway_rate_limit_per_minute: int = 120
    mcp_gateway_circuit_fail_threshold: int = 5
    mcp_gateway_circuit_cooldown_seconds: int = 60
    # /stream 单请求（JSON-RPC）转发超时秒数；<=0 关闭，/sse 长连接不受此限
    mcp_gateway_request_timeout: float = 60.0
    # 传给用户级（binding=user/user_only）连接器的自家地址：连接器子进程与市场同宿主，
    # 默认回环即可；容器/反代部署时覆盖 MARKET_SELF_URL。
    market_self_url: str = "http://127.0.0.1:8093"

    # 用户业务密钥托管：Fernet 密钥；开发留空可由 JWT_SECRET 派生；生产必须单独配置
    secret_vault_key: str = ""
    # 轮换：旧密钥（仍可解密历史密文）；新写入一律用 secret_vault_key
    secret_vault_key_previous: str = ""

    # 数据保留（天）；<=0 表示不自动清理该表
    retention_usage_days: int = 90
    retention_obo_days: int = 90
    retention_gateway_calls_days: int = 60
    retention_admin_audit_days: int = 180
    retention_workflow_exec_days: int = 90
    retention_soft_delete_purge_days: int = 30

    # 配额（0=不限制）：用户 QPS / 用户并发 / 部门并发 / 试用日额度
    quota_user_qps: int = 0
    quota_user_concurrent: int = 0
    quota_dept_concurrent: int = 0
    quota_trial_daily: int = 0

    # 种子数据
    seed_admin_username: str = "admin"
    seed_admin_password: str = "admin123"
    seed_admin_email: str = "admin@example.com"
    # 第三个演示账号的口令(账号名为 publisher, 角色已并入 user)
    seed_publisher_password: str = "change-me"
    seed_user_password: str = "change-me"

    # 能力包上传限制
    max_artifact_size_mb: int = 50

    # 钉钉 DWS 云端能力：每用户一个 workspace，market 侧执行 dws 子进程。
    dws_workspace_root: str = "./data/workspaces"
    dws_bin: str = "dws"
    # >0 时以该 uid/gid 降权运行 dws（需要 market 进程为 root）
    dws_run_uid: int = 0
    dws_run_gid: int = 0
    dws_max_file_mb: int = 50
    dws_call_timeout: int = 180
    # 可选：钉钉自建应用 OAuth client（留空则用 DWS 官方客户端）
    dws_client_id: str = ""
    dws_client_secret: str = ""
    # 公网前端根地址（用于返回能力登录链接），例如 https://ai.xzrobot.com/market
    public_base_url: str = "http://localhost:5173"

    # IM 通道适配：IM 机器人 mention 事件 → Market A2A 专家 → 用机器人 App Key 回写 IM。
    # 单机器人试点配置；webhookSecret 非空时校验 X-IM-Signature。
    im_channel_enabled: bool = False
    im_base_url: str = ""
    im_app_key: str = ""
    im_channel_service_token: str = ""
    im_channel_bot_id: str = ""
    im_channel_agent: str = ""
    im_channel_webhook_secret: str = ""
    im_channel_timeout: int = 300
    im_channel_max_concurrency: int = 3
    im_channel_reply_max_chars: int = 3500
    # 多机器人绑定（JSON 数组）：[{"botId","agent","appKey?","webhookSecret?"}]；为空时沿用旧单绑定配置
    im_channel_bindings: str = ""
    # 按提问人限流：默认 10 次 / 300 秒；limit<=0 关闭
    im_channel_user_rate_limit: int = 10
    im_channel_user_window_seconds: int = 300
    # IM 工作台工具 OBO 受众：Market 用用户 SSO 令牌换取 aud=im 的短期访问令牌
    market_im_audience: str = "im"

    # 工具沙箱
    tool_timeout_seconds: int = 15
    tool_max_output_bytes: int = 2 * 1024 * 1024
    tool_max_extract_bytes: int = 256 * 1024 * 1024

    # Agent 真实执行（OpenAI 兼容网关）。试用走个人密钥，这两项是网关地址和模型名。
    # 默认与桌面端一致：管理端 https://ai.xzrobot.com/router ，模型 deepseek-flash。
    # 桌面端把 /v1 拼在 routerUrl 后面；这里的网关根要自己带上 /v1。
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = "deepseek-flash"
    router_admin_url: str = "https://ai.xzrobot.com/router"
    router_base_url: str = "https://ai.xzrobot.com/router/v1"
    agent_max_iterations: int = 20
    # 未在 Agent runtime.context.max_tokens / LLM 能力中声明上下文窗口时的默认预算
    agent_default_context_tokens: int = 32000
    # 后台摘要/反思/记忆抽取任务
    agent_background_jobs_in_app: bool = True
    agent_background_worker_interval: int = 5
    agent_background_job_timeout: int = 90
    # 内置 Agent 默认绑定的底层 LLM 模块名（空=平台默认 Gateway 配置）
    agent_default_llm_module: str = ""
    # 全局记忆提案提炼（MemoryCurator）后台任务
    agent_memory_curator_enabled: bool = True
    agent_memory_curator_interval_hours: int = 24
    # 编程工具隔离执行后端（独立 coding-runner 服务）
    coding_runner_url: str = "http://127.0.0.1:8094"
    coding_runner_token: str = ""
    coding_runner_timeout: int = 120

    # runtime 调用授权：只有这些角色可以调用/执行能力（工具调用、Agent 任务、技能激活、
    # MCP 安装、工作流执行、A2A 委派）。默认仅管理员，可配成 "admin,user" 等。
    runtime_access_roles: str = "admin"

    # MCP 网关 Streamable HTTP 是否无状态：多 worker 部署必须为 True（服务器不分配会话，
    # 任意 worker 可服务任意请求，避免会话落单 worker 导致 404）；单 worker 可设 False 复用上游。
    mcp_gateway_stateless: bool = True

    # 每账户默认开通的能力名（逗号分隔）：登录时自动加入「我的能力」（含连带依赖），
    # 用户可自行移除。取代旧的 install_policy=default_on 机制。
    default_capabilities: str = ""

    # SSO/OIDC 可选接入:配置 sso_issuer 后认证认 SSO token(D-ready)
    sso_issuer: str = ""
    sso_audience: str = ""
    sso_jwks_uri: str = ""
    sso_client_id: str = "market"
    sso_client_secret: str = ""
    sso_redirect_uri: str = ""
    # 回调成功后浏览器落地页(可相对路径或绝对 URL)
    sso_redirect_target: str = "/login"

    @property
    def base_dir(self) -> Path:
        """后端项目根目录（backend/）。"""
        return Path(__file__).resolve().parent.parent

    @property
    def data_dir(self) -> Path:
        return self.base_dir / "data"

    @property
    def artifact_path(self) -> Path:
        p = Path(self.artifact_dir)
        if not p.is_absolute():
            p = self.base_dir / p
        return p.resolve()

    @property
    def icon_path(self) -> Path:
        p = Path(self.icon_dir)
        if not p.is_absolute():
            p = self.base_dir / p
        return p.resolve()

    @property
    def dws_workspace_path(self) -> Path:
        p = Path(self.dws_workspace_root)
        if not p.is_absolute():
            p = self.base_dir / p
        return p.resolve()

    def resolved_database_url(self) -> str:
        if self.database_url.startswith("sqlite") and "///" in self.database_url:
            scheme, raw = self.database_url.split("///", 1)
            if raw not in (":memory:", "") and not Path(raw).is_absolute():
                return f"{scheme}///{(self.base_dir / raw).as_posix()}"
        return self.database_url


@lru_cache
def get_settings() -> Settings:
    from app.core.env_guard import is_production

    settings = Settings()
    # 启动即校验:生产环境缺失或仍为弱值则抛错,开发环境告警放行。
    require_secret("JWT_SECRET", settings.jwt_secret)
    require_secret("SEED_ADMIN_PASSWORD", settings.seed_admin_password)
    require_secret("SEED_PUBLISHER_PASSWORD", settings.seed_publisher_password)
    require_secret("SEED_USER_PASSWORD", settings.seed_user_password)
    # 生产禁止用 JWT_SECRET 派生保险箱密钥（密钥轮换/职责分离）
    if is_production():
        require_secret("SECRET_VAULT_KEY", settings.secret_vault_key)
    # 确保数据目录存在
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    settings.artifact_path.mkdir(parents=True, exist_ok=True)
    settings.icon_path.mkdir(parents=True, exist_ok=True)
    return settings


# 导入 app.config 即触发一次校验,保证生产环境在启动最早期失败。
get_settings()
