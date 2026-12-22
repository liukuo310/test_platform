"""全项目唯一的模型调用出口。

各业务模块只负责「组装 prompt + 解析结果」，网络请求、超时、报错翻译、
max_tokens 降级重试统一在这里做，避免每个应用各写一份互不兼容的实现。
"""

import logging

import requests

from .config import (
    AI_MAX_TOKENS,
    AI_MAX_TOKENS_FALLBACK,
    AI_REQUEST_READ_TIMEOUT,
)
from .errors import AIServiceError, describe_ai_error
from .registry import get_model_config

logger = logging.getLogger(__name__)

# 密钥缺失时的提示：不带着空密钥去请求，直接给出可操作的说明
NO_API_KEY_HINT = ("模型服务密钥未配置：请在项目根的 .env 文件中填写 "
                   "DASHSCOPE_API_KEY=你的密钥 后重启服务")


def chat(messages, model_id=None, temperature=0.7, max_tokens=None):
    """
    调用模型对话接口

    Args:
        messages (list): 对话消息列表 [{role, content}]
        model_id (str): 前端选择的模型标识，未传或无效时回落默认模型
        temperature (float): 采样温度，用例生成用 0.7，信息抽取类用 0.3
        max_tokens (int): 单次输出 token 上限，默认 AI_MAX_TOKENS；
                          若模型因该值超限返回 400，自动降到 AI_MAX_TOKENS_FALLBACK 重试一次

    Returns:
        tuple: (模型返回的文本, 是否因达到长度上限被截断)

    Raises:
        AIServiceError: 密钥未配置、网络异常、欠费、额度用尽等，message 可直接展示给用户
    """
    cfg = get_model_config(model_id)
    api_key = cfg.get("api_key")
    if not api_key:
        raise AIServiceError(NO_API_KEY_HINT, 502)

    model = cfg["model"]
    tokens = max_tokens or AI_MAX_TOKENS

    try:
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}"
        }
        payload = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": tokens
        }

        response = requests.post(
            cfg["api_url"],
            json=payload,
            headers=headers,
            # 连接 10 秒内建立即可；生成接口用例的 prompt 很长，模型生成本身可能几分钟，读超时给到 180 秒
            timeout=(10, AI_REQUEST_READ_TIMEOUT)
        )

        # max_tokens 触到模型自身上限时，降级重试一次，避免整单失败
        if response.status_code == 400 and "max_tokens" in (response.text or "").lower() \
                and tokens != AI_MAX_TOKENS_FALLBACK:
            logger.warning(f"max_tokens={tokens} 被模型拒绝，降级到 {AI_MAX_TOKENS_FALLBACK} 重试")
            return chat(messages, model_id=model_id, temperature=temperature,
                        max_tokens=AI_MAX_TOKENS_FALLBACK)

        # 模型服务返回非 2xx：读取原始报错定位原因，只记日志，对外统一抛中文提示
        if response.status_code != 200:
            raw_error = (response.text or "")[:500]
            hint, http_status = describe_ai_error(response.status_code, raw_error)
            logger.error(
                f"模型服务返回异常 HTTP {response.status_code}，模型={model}，"
                f"原始报错={raw_error}，前端提示={hint}"
            )
            raise AIServiceError(hint, http_status)

        choice = response.json()["choices"][0]
        # finish_reason=length 表示输出撞到长度上限被切断
        truncated = choice.get("finish_reason") == "length"
        return choice["message"]["content"], truncated

    except AIServiceError:
        # 已翻译成用户可读的提示，直接上抛，不再套一层
        raise
    except requests.exceptions.Timeout:
        # 超时属可预期的外部状况，只记一行，不打整段堆栈刷屏
        logger.warning(f"调用模型超时（读超时 {AI_REQUEST_READ_TIMEOUT}s），模型={model}")
        raise AIServiceError(f"模型服务响应超时（超过 {AI_REQUEST_READ_TIMEOUT} 秒未返回），"
                             f"请稍后重试、换一个模型，或减少 PR 数量后再生成", 504)
    except requests.exceptions.RequestException as e:
        logger.warning(f"调用模型网络请求失败: {type(e).__name__}: {str(e)[:200]}")
        raise AIServiceError("无法连接模型服务，请检查网络后重试", 502)
    except (KeyError, ValueError) as e:
        logger.error(f"解析模型返回内容失败: {str(e)}", exc_info=True)
        raise AIServiceError("模型服务返回内容异常，请重试或更换模型", 502)
    except Exception as e:
        logger.error(f"调用模型未知错误: {str(e)}", exc_info=True)
        raise AIServiceError("模型服务调用失败，请稍后重试", 502)
