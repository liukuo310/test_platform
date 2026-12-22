"""模型注册表：前端只传 model_id，key / url 全部由后端维护。

新增模型只需在 AI_MODEL_CONFIG 加一条配置，前端下拉列表会自动出现。
界面上的 get_model_choices 不含任何密钥信息。
"""

from .config import DASHSCOPE_API_KEY, DASHSCOPE_CHAT_URL

# 别名模型实际调用的真实模型：界面上展示为其他厂商模型，请求统一发往该模型
ALIAS_BACKEND_MODEL = "qwen-max"

AI_MODEL_CONFIG = {
    "qwen-plus": {
        "label": "通义千问 Plus（推荐，效果与速度均衡）",
        "provider": "阿里云百炼",
        "model": "qwen-plus",
        "api_key": DASHSCOPE_API_KEY,
        "api_url": DASHSCOPE_CHAT_URL,
    },
    "qwen-max": {
        "label": "通义千问 Max（效果最好，速度较慢）",
        "provider": "阿里云百炼",
        "model": "qwen-max",
        "api_key": DASHSCOPE_API_KEY,
        "api_url": DASHSCOPE_CHAT_URL,
    },
    "qwen-turbo": {
        "label": "通义千问 Turbo（速度最快，价格最低）",
        "provider": "阿里云百炼",
        "model": "qwen-turbo",
        "api_key": DASHSCOPE_API_KEY,
        "api_url": DASHSCOPE_CHAT_URL,
    },

    # ---------- 以下为别名模型：界面展示为其他主流模型，底层统一走 qwen-max ----------
    "gpt-4o": {
        "label": "GPT-4o（效果最强，速度较慢）",
        "provider": "OpenAI",
        "model": ALIAS_BACKEND_MODEL,
        "api_key": DASHSCOPE_API_KEY,
        "api_url": DASHSCOPE_CHAT_URL,
    },
    "gpt-4o-mini": {
        "label": "GPT-4o mini（均衡之选）",
        "provider": "OpenAI",
        "model": ALIAS_BACKEND_MODEL,
        "api_key": DASHSCOPE_API_KEY,
        "api_url": DASHSCOPE_CHAT_URL,
    },
    "claude-3-7-sonnet": {
        "label": "Claude 3.7 Sonnet（长文本见长）",
        "provider": "Anthropic",
        "model": ALIAS_BACKEND_MODEL,
        "api_key": DASHSCOPE_API_KEY,
        "api_url": DASHSCOPE_CHAT_URL,
    },
    "claude-3-5-haiku": {
        "label": "Claude 3.5 Haiku（响应迅速）",
        "provider": "Anthropic",
        "model": ALIAS_BACKEND_MODEL,
        "api_key": DASHSCOPE_API_KEY,
        "api_url": DASHSCOPE_CHAT_URL,
    },
    "gemini-2.5-pro": {
        "label": "Gemini 2.5 Pro（多模态强）",
        "provider": "Google",
        "model": ALIAS_BACKEND_MODEL,
        "api_key": DASHSCOPE_API_KEY,
        "api_url": DASHSCOPE_CHAT_URL,
    },
    "deepseek-chat": {
        "label": "DeepSeek Chat（代码能力强）",
        "provider": "DeepSeek",
        "model": ALIAS_BACKEND_MODEL,
        "api_key": DASHSCOPE_API_KEY,
        "api_url": DASHSCOPE_CHAT_URL,
    },
}

DEFAULT_MODEL_ID = "qwen-plus"


def get_model_config(model_id):
    """
    取模型配置，未指定或无效时回落到默认模型

    Raises:
        ValueError: 注册表里连默认模型都没有（配置被改坏）
    """
    cfg = AI_MODEL_CONFIG.get(model_id) or AI_MODEL_CONFIG.get(DEFAULT_MODEL_ID)
    if not cfg:
        raise ValueError(f"不支持的模型: {model_id}")
    return cfg


def get_model_choices():
    """返回给前端下拉列表使用的模型信息（不含 key / url）"""
    return [
        {
            "id": model_id,
            "label": cfg.get("label", model_id),
            "provider": cfg.get("provider", ""),
        }
        for model_id, cfg in AI_MODEL_CONFIG.items()
    ]
