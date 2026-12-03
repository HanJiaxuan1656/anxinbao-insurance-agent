from pathlib import Path
from pydantic import Field, SecretStr, computed_field, PostgresDsn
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
    name: str = Field(alias="APP_NAME")
    host: str = Field(alias="APP_HOST", default="127.0.0.1")
    port: int = Field(alias="APP_PORT", default=8001)
    debug: bool = Field(alias="APP_DEBUG", default=True, description="是否开启FastAPI的DEBUG模式")


class OperatorSettings(EnvSettings):
    """Shared bearer credential for the small demo operator console."""

    api_token: SecretStr | None = Field(alias="OPERATOR_API_TOKEN", default=None)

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
    """百炼服务凭据：只有选择 dashscope 通道的使用点才需要。

    生成类模型与 Embedding 的 dashscope 分支使用这里的 api_key / base_url；
    语义重排由 Milvus 服务端通过 MILVUS_DASHSCOPE_API_KEY 单独提供凭据。
    纯 ollama 部署下这两项可以留空，应用仍能启动。
    """
    api_key: str | None = Field(alias="DASHSCOPE_API_KEY", default=None)
    base_url: str = Field(
        alias="DASHSCOPE_BASE_URL",
        default="https://dashscope.aliyuncs.com/compatible-mode/v1",
    )


class LLMSettings(EnvSettings):
    """生成类模型配置：每个使用点各自指定通道，没有全局开关。

    覆盖：意图识别 / 方案顾问 / 转人工收集 / 产品研究员 / 方案复核员 /
    闲聊 / 回答质量评测。
    Embedding 由 RAGSettings 的 EMBEDDING_PROVIDER 单独控制，Rerank 在 Milvus 服务端。
    两条通道的模型名按通道共享，切换单个节点只改对应的 *_PROVIDER。
    """
    route_provider: str = Field(alias="ROUTE_PROVIDER", default="ollama")
    advisor_provider: str = Field(alias="ADVISOR_PROVIDER", default="ollama")
    handoff_provider: str = Field(alias="HANDOFF_PROVIDER", default="ollama")
    researcher_provider: str = Field(alias="RESEARCHER_PROVIDER", default="ollama")
    reviewer_provider: str = Field(alias="REVIEWER_PROVIDER", default="ollama")
    chitchat_provider: str = Field(alias="CHITCHAT_PROVIDER", default="ollama")
    evaluation_provider: str = Field(alias="EVALUATION_PROVIDER", default="ollama")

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
    # Approximate total input budgets (system prompt and tool schemas included).
    # Leave room for model output and provider-specific tokenization overhead.
    route_context_tokens: int = Field(alias="ROUTE_CONTEXT_TOKENS", default=8192, ge=1024)
    chitchat_context_tokens: int = Field(alias="CHITCHAT_CONTEXT_TOKENS", default=4096, ge=256)
    chitchat_context_turns: int = Field(alias="CHITCHAT_CONTEXT_TURNS", default=6, ge=1)
    advisor_context_tokens: int = Field(alias="ADVISOR_CONTEXT_TOKENS", default=32768, ge=1024)
    advisor_tool_history_turns: int = Field(alias="ADVISOR_TOOL_HISTORY_TURNS", default=2, ge=1)
    # Optional per-specialist overrides; when unset they follow the advisor budget.
    researcher_context_tokens: int | None = Field(alias="RESEARCHER_CONTEXT_TOKENS", default=None, ge=1024)
    reviewer_context_tokens: int | None = Field(alias="REVIEWER_CONTEXT_TOKENS", default=None, ge=1024)
    handoff_context_tokens: int = Field(alias="HANDOFF_CONTEXT_TOKENS", default=12288, ge=1024)
    context_chars_per_token: float = Field(alias="CONTEXT_CHARS_PER_TOKEN", default=1.0, gt=0, le=4)


class LoggingSettings(EnvSettings):
    """日志相关配置"""
    level: str = Field(alias="LOGGING_LEVEL", default="INFO") # 可选值：DEBUG、INFO、WARNING、ERROR、CRITICAL

class RAGSettings(EnvSettings):
    """RAG相关配置"""
    milvus_host: str = Field(alias="MILVUS_HOST", default="127.0.0.1")
    milvus_port: int = Field(alias="MILVUS_PORT", default=19530)
    milvus_collection_name: str = Field(
        alias="MILVUS_COLLECTION_NAME", default="insurance_collection",
        min_length=1, max_length=255, pattern=r"^[A-Za-z_][A-Za-z0-9_]*$",
    )
    embedding_provider: str = Field(alias="EMBEDDING_PROVIDER", default="ollama")
    # 当前通道下的向量模型名；切换 provider 时必须同步改成该通道的模型名。
    # 必须与 Ollama /api/tags 的 name 一致：本机 GGUF 导入名为 qwen3-embedding8:latest，
    # 标准官方标签为 qwen3-embedding:8b（均 4096 维）；dashscope 用 text-embedding-v3（1024 维）。
    embedding_model: str = Field(alias="EMBEDDING_MODEL", default="qwen3-embedding8:latest")
    # 稠密向量维度，用于评测元数据与配置核对。Milvus collection 的 dim 在首次建表时固定，
    # 切换 provider 后必须重建 collection 并从 PDF 重新导入，不能与旧向量混用。
    embedding_dim: int = Field(alias="EMBEDDING_DIM", default=4096, ge=32, le=8192)
    reranker_model: str = Field(alias="RERANKER_MODEL")
    cache_dir: Path = Field(
        alias="RAG_CACHE_DIR", default=APP_ROOT / "data" / "cache" / "rag"
    )
    @computed_field
    @property
    def milvus_url(self) -> str:
        return f"http://{self.milvus_host}:{self.milvus_port}"

class Settings(BaseSettings):
    app: AppSettings = Field(default_factory=AppSettings)
    operator: OperatorSettings = Field(default_factory=OperatorSettings)
    db: DatabaseSettings = Field(default_factory=DatabaseSettings)
    dashscope: DashScopeSettings = Field(default_factory=DashScopeSettings)  
    llm: LLMSettings = Field(default_factory=LLMSettings)
    logging: LoggingSettings = Field(default_factory=LoggingSettings)
    rag: RAGSettings = Field(default_factory=RAGSettings)

# 项目启动直接初始化
settings = Settings()
