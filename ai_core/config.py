"""模型服务的端点、密钥与各类长度上限。

密钥不写进代码：优先读系统环境变量 DASHSCOPE_API_KEY，其次读项目根的 .env。
两者都没有时不在导入期报错（否则服务起不来），等到真正发起调用时再由 client
给出明确提示，避免带着空密钥去请求。
"""

from .env import get_env

# 模型服务地址（OpenAI 兼容模式）
DASHSCOPE_CHAT_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"


def get_api_key():
    """取模型服务密钥，未配置时返回空字符串，由调用方判断并提示"""
    return get_env("DASHSCOPE_API_KEY", "").strip()


# 密钥在导入期读取一次，供模型注册表引用；改 .env 后需重启服务生效
DASHSCOPE_API_KEY = get_api_key()

# 模型读超时（秒）。接口用例生成的 prompt 很长，模型生成耗时可能超过 1 分钟，
# 60 秒会误判为失败，这里放宽到 180 秒。
AI_REQUEST_READ_TIMEOUT = 180

# 模型单次输出的 token 上限。用例 JSON 体积大，过小会被中途截断导致 JSON 不完整，
# 首选值触到模型自身上限时会自动降级重试（见 AI_MAX_TOKENS_FALLBACK）
AI_MAX_TOKENS = 8000
AI_MAX_TOKENS_FALLBACK = 2000

# ===== 需求文档 / PR 输入的规模上限，防止 prompt 过长导致截断或超时 =====
# 单个需求文档抓取后的最大正文字符数
MAX_DOC_CHARS_PER_URL = 6000
# 一次生成最多允许提交的需求文档地址数量
MAX_REQUIREMENT_URLS = 5
# 一次生成最多允许提交的 PR 地址数量
MAX_PR_URLS = 5
# 单个 PR 最多读取的变更文件数与总 diff 字符数上限
MAX_FILES_PER_PR = 30
MAX_DIFF_CHARS_PER_PR = 12000

# ===== 本地上传文件的规模上限 =====
# 单个文件大小上限
MAX_LOCAL_DOC_BYTES = 10 * 1024 * 1024
# 一次最多提交的本地文件数量
MAX_LOCAL_DOC_FILES = 10
# 支持的需求文档扩展名
LOCAL_DOC_EXTENSIONS = (".txt", ".md", ".csv", ".json", ".log", ".xml", ".html", ".htm",
                        ".docx", ".xlsx", ".xlsm", ".pdf")
