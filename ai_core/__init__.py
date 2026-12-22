"""全项目统一的模型调用层。

设计原则：各业务应用只写「prompt + 业务解析」，模型相关的密钥、端点、
超时、报错翻译、JSON 容错、文档抓取全部收在这个包里。

调用链单向：视图（HTTP）→ 各应用服务（prompt 与业务转换）→ ai_core.client → HTTP

常用入口：
    from ai_core import chat, AIServiceError, get_model_choices, load_json_lenient

外部资料读取按需从子模块取（避免不必要地引入 Django 依赖）：
    from ai_core.docs.web import fetch_requirement_docs, fetch_pr_diffs
    from ai_core.docs.local import parse_local_documents
"""

from .config import (
    AI_MAX_TOKENS,
    AI_MAX_TOKENS_FALLBACK,
    AI_REQUEST_READ_TIMEOUT,
    DASHSCOPE_CHAT_URL,
    LOCAL_DOC_EXTENSIONS,
    MAX_DIFF_CHARS_PER_PR,
    MAX_DOC_CHARS_PER_URL,
    MAX_FILES_PER_PR,
    MAX_LOCAL_DOC_BYTES,
    MAX_LOCAL_DOC_FILES,
    MAX_PR_URLS,
    MAX_REQUIREMENT_URLS,
    get_api_key,
)
from .errors import (
    AIServiceError,
    describe_ai_error,
    pop_ai_error_status,
)
from .jsonx import (
    extract_complete_json_objects,
    extract_json_object,
    load_json_lenient,
)
from .registry import (
    AI_MODEL_CONFIG,
    ALIAS_BACKEND_MODEL,
    DEFAULT_MODEL_ID,
    get_model_choices,
    get_model_config,
)
from .client import chat

__all__ = [
    # 模型调用
    "chat",
    # 异常与报错
    "AIServiceError",
    "describe_ai_error",
    "pop_ai_error_status",
    # 模型注册表
    "AI_MODEL_CONFIG",
    "ALIAS_BACKEND_MODEL",
    "DEFAULT_MODEL_ID",
    "get_model_choices",
    "get_model_config",
    # JSON 容错解析
    "extract_complete_json_objects",
    "extract_json_object",
    "load_json_lenient",
    # 配置与上限
    "AI_MAX_TOKENS",
    "AI_MAX_TOKENS_FALLBACK",
    "AI_REQUEST_READ_TIMEOUT",
    "DASHSCOPE_CHAT_URL",
    "LOCAL_DOC_EXTENSIONS",
    "MAX_DIFF_CHARS_PER_PR",
    "MAX_DOC_CHARS_PER_URL",
    "MAX_FILES_PER_PR",
    "MAX_LOCAL_DOC_BYTES",
    "MAX_LOCAL_DOC_FILES",
    "MAX_PR_URLS",
    "MAX_REQUIREMENT_URLS",
    "get_api_key",
]
