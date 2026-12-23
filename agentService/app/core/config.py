from pathlib import Path

from pydantic import Field, PostgresDsn, computed_field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# 以当前文件为基准，找向上2级的父目录，也就是项目的根目录
APP_ROOT = Path(__file__).resolve().parents[2]

class EnvSettings(BaseSettings):
    """公共settings，配置.env文件位置"""
    model_config = SettingsConfigDict(
        env_file=(APP_ROOT / ".env",),
        env_file_encoding="utf-8",
        extra="ignore",  # settings中未定义的字段被忽略
    )

class AppSettings(EnvSettings):
    """应用相关设置"""
    name: str = Field(alias="APP_NAME", default="安心保")
    host: str = Field(alias="APP_HOST", default="127.0.0.1")
    port: int = Field(alias="APP_PORT", default=8001)
    debug: bool = Field(alias="APP_DEBUG", default=False, description="是否开启FastAPI的DEBUG模式（生产默认关闭）")
    cors_origins: list[str] = Field(
        alias="CORS_ORIGINS",
        default=["http://127.0.0.1:5173", "http://localhost:5173"],
    )

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _parse_cors_origins(cls, value: object) -> object:
        if isinstance(value, str):
            items = [item.strip() for item in value.split(",") if item.strip()]
            return items or ["http://127.0.0.1:5173", "http://localhost:5173"]
        return value

class DatabaseSettings(EnvSettings):
    """数据库相关设置"""

    host: str = Field(alias="DB_HOST", default="localhost")
    port: int = Field(alias="DB_PORT", default=5432)
    name: str = Field(alias="DB_NAME", default="insurance")
    user: str = Field(alias="DB_USER", default="insurance")
    password: str = Field(alias="DB_PASSWORD", default="insurance123")
    echo: bool = Field(alias="DB_ECHO", default=False)
    pool_size: int = Field(alias="DB_POOL_SIZE", default=5)
    max_overflow: int = Field(alias="DB_MAX_OVERFLOW", default=10)
    coordination_pool_size: int = Field(alias="DB_COORDINATION_POOL_SIZE", default=16, ge=1)
    checkpoint_pool_min_size: int = Field(alias="DB_CHECKPOINT_POOL_MIN_SIZE", default=1, ge=0)
    checkpoint_pool_max_size: int = Field(alias="DB_CHECKPOINT_POOL_MAX_SIZE", default=5, ge=1)
    pool_timeout: int = Field(alias="DB_POOL_TIMEOUT", default=30)
    pool_recycle: int = Field(alias="DB_POOL_RECYCLE", default=1800)

    def build_url(self, scheme: str) -> str:
        return PostgresDsn.build(
            scheme=scheme,
            host=self.host,
            port=self.port,
            username=self.user,
            password=self.password,
            path=self.name,
        ).encoded_string()

    @computed_field
    @property
    def url(self) -> str:
        return self.build_url("postgresql+asyncpg")

    @computed_field
    @property
    def checkpoint_url(self) -> str:
        return self.build_url("postgresql")

class DashScopeSettings(EnvSettings):
    """百炼服务凭据：不随 CHAT_PROVIDER 切换。

    知识库向量化（rag/vector_store.py）始终用这里的 api_key；
    语义重排由 Milvus 服务端通过 MILVUS_DASHSCOPE_API_KEY 环境变量提供凭据，与这里的 key 无关。
    """
    api_key: str = Field(alias="DASHSCOPE_API_KEY", default="")
    base_url: str = Field(
        alias="DASHSCOPE_BASE_URL",
        default="https://dashscope.aliyuncs.com/compatible-mode/v1",
    )


class LLMSettings(EnvSettings):
    """生成类模型配置：由 CHAT_PROVIDER 单开关决定走哪条通道。

    覆盖范围：意图识别 / 保险顾问 / 闲聊 / 条款 Markdown 整理。
    不包含 Embedding 与 Rerank，二者固定走百炼。
    两条通道的参数分开存放，切换时只改 provider，模型名不会互相串。
    """
    # 全局通道开关：ollama（205 服务器经隧道映射）| dashscope（阿里百炼）
    # 下面四个节点级开关留空时跟随此值；填值则本节点单独走指定通道。
    provider: str = Field(alias="CHAT_PROVIDER", default="dashscope")

    # 节点级通道覆盖：None = 跟随 provider；否则为 ollama / dashscope
    route_provider: str | None = Field(alias="ROUTE_PROVIDER", default=None)
    advisor_provider: str | None = Field(alias="ADVISOR_PROVIDER", default=None)
    chitchat_provider: str | None = Field(alias="CHITCHAT_PROVIDER", default=None)
    claim_provider: str | None = Field(alias="CLAIM_PROVIDER", default=None)
    handoff_provider: str | None = Field(alias="HANDOFF_PROVIDER", default=None)
    clause_provider: str | None = Field(alias="CLAUSE_PROVIDER", default=None)

    # 通道 A：原生 Ollama
    ollama_model: str = Field(alias="OLLAMA_MODEL", default="qwen3.8")
    ollama_base_url: str = Field(alias="OLLAMA_BASE_URL", default="http://127.0.0.1:11434")
    # 是否开启思考模式。qwen3.8 默认会思考，关掉可避免 <think> 混入正文
    ollama_reasoning: bool = Field(alias="OLLAMA_REASONING", default=False)

    # 通道 B：百炼聊天模型（key/地址复用 DashScopeSettings）
    dashscope_chat_model: str = Field(
        alias="DASHSCOPE_CHAT_MODEL", default="deepseek-v4.1-flash"
    )

    max_chitchat_count: int = Field(alias="MAX_CHITCHAT_COUNT", default=5)
    # 生成类模型请求超时与重试（在线对话走短超时，离线条款整理单独传 RAG_PARSE_TIMEOUT）
    request_timeout_seconds: float = Field(alias="LLM_REQUEST_TIMEOUT_SECONDS", default=60.0, gt=0)
    stream_chunk_timeout_seconds: float = Field(
        alias="LLM_STREAM_CHUNK_TIMEOUT_SECONDS", default=30.0, gt=0
    )
    max_retries: int = Field(alias="LLM_MAX_RETRIES", default=2, ge=0)
    # 会话历史送模前裁剪窗口：仅限制传给模型的上下文长度，不删除检查点里的完整展示历史。
    max_history_turns: int = Field(alias="LLM_MAX_HISTORY_TURNS", default=12, ge=1)
    max_history_chars: int = Field(alias="LLM_MAX_HISTORY_CHARS", default=24_000, ge=1000)
    max_additional_info_entries: int = Field(
        alias="LLM_MAX_ADDITIONAL_INFO_ENTRIES", default=200, ge=10
    )


class LoggingSettings(EnvSettings):
    """日志相关配置"""
    level: str = Field(alias="LOGGING_LEVEL", default="INFO") # 可选值：DEBUG、INFO、WARNING、ERROR、CRITICAL


class AuthSettings(EnvSettings):
    """登录与 JWT 鉴权配置"""

    jwt_secret_key: str | None = Field(alias="JWT_SECRET_KEY", default=None)
    jwt_algorithm: str = Field(alias="JWT_ALGORITHM", default="HS256")
    jwt_expire_minutes: int = Field(
        alias="JWT_EXPIRE_MINUTES",
        default=60 * 24,
        ge=5,
        le=60 * 24 * 90,
    )


class RateLimitSettings(EnvSettings):
    """高频认证与对话接口的滑动窗口限流配置。"""

    enabled: bool = Field(alias="RATE_LIMIT_ENABLED", default=True)
    login_per_minute: int = Field(alias="RATE_LIMIT_LOGIN_PER_MINUTE", default=30, ge=1)
    register_per_minute: int = Field(alias="RATE_LIMIT_REGISTER_PER_MINUTE", default=20, ge=1)
    chat_per_minute: int = Field(alias="RATE_LIMIT_CHAT_PER_MINUTE", default=30, ge=1)
    trusted_proxies: list[str] = Field(
        alias="RATE_LIMIT_TRUSTED_PROXIES",
        default_factory=list,
    )

    @field_validator("trusted_proxies", mode="before")
    @classmethod
    def _parse_trusted_proxies(cls, value: object) -> object:
        if value is None:
            return []
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value


class AgentSettings(EnvSettings):
    """客服工作台配置：仅靠共享密钥访问，不接入登录体系。"""

    ticket_key: str | None = Field(alias="AGENT_TICKET_KEY", default=None)


class RAGSettings(EnvSettings):
    """RAG相关配置"""
    mineru_token: str | None = Field(alias="MINERU_TOKEN", default=None)
    milvus_host: str = Field(alias="MILVUS_HOST", default="127.0.0.1")
    milvus_port: int = Field(alias="MILVUS_PORT", default=19530)
    embedding_model: str = Field(
        alias="EMBEDDING_MODEL", default="qwen3.7-text-embedding-flash"
    )
    reranker_model: str = Field(
        alias="RERANKER_MODEL", default="qwen3.7-text-rerank"
    )
    enable_rerank: bool = Field(alias="RAG_ENABLE_RERANK", default=True)
    clause_fast_path: bool = Field(alias="RAG_CLAUSE_FAST_PATH", default=True)
    optimized_dir: Path = Field(
        alias="RAG_OPTIMIZED_DIR", default=APP_ROOT / "data" / "optimized"
    )
    parse_timeout: int = Field(alias="RAG_PARSE_TIMEOUT", default=900, gt=0)
    optimization_max_tokens: int = Field(
        alias="RAG_OPTIMIZATION_MAX_TOKENS", default=65_536, ge=1024
    )
    prefer_optimized: bool = Field(alias="RAG_PREFER_OPTIMIZED", default=False)

    @field_validator("mineru_token", mode="before")
    @classmethod
    def _normalize_optional_mineru_token(cls, value: object) -> object:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value

    @field_validator("prefer_optimized", mode="before")
    @classmethod
    def _normalize_prefer_optimized(cls, value: object) -> object:
        if value is None:
            return False
        if isinstance(value, str) and not value.strip():
            return False
        return value

    @computed_field
    @property
    def milvus_url(self) -> str:
        return f"http://{self.milvus_host}:{self.milvus_port}"

class Settings(BaseSettings):
    app: AppSettings = Field(default_factory=AppSettings)
    db: DatabaseSettings = Field(default_factory=DatabaseSettings)
    auth: AuthSettings = Field(default_factory=AuthSettings)
    rate_limit: RateLimitSettings = Field(default_factory=RateLimitSettings)
    agent: AgentSettings = Field(default_factory=AgentSettings)
    dashscope: DashScopeSettings = Field(default_factory=DashScopeSettings)  
    llm: LLMSettings = Field(default_factory=LLMSettings)
    logging: LoggingSettings = Field(default_factory=LoggingSettings)
    rag: RAGSettings = Field(default_factory=RAGSettings)

# 项目启动直接初始化
settings = Settings()
