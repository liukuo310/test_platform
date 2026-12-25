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
    choice = _post_chat(cfg, messages, temperature, max_tokens or AI_MAX_TOKENS)
    # finish_reason=length 表示输出撞到长度上限被切断
    truncated = choice.get("finish_reason") == "length"
    return choice["message"]["content"], truncated


def chat_with_tools(messages, tools, model_id=None, temperature=0.2,
                    max_tokens=None, tool_choice="auto"):
    """
    带工具（function calling）的模型调用

    把模型能做的动作声明成 tools 交给它，模型返回「想调用哪个工具、参数是什么」，
    由调用方在本地执行。适合模型连续决策、本地执行的自动化场景（如网页用例执行）。

    Args:
        messages (list): 对话消息列表 [{role, content}]
        tools (list): 工具声明，OpenAI function calling 格式
        model_id (str): 前端选择的模型标识，未传或无效时回落默认模型
        temperature (float): 采样温度，动作决策类用低值保证稳定
        max_tokens (int): 单次输出 token 上限，默认 AI_MAX_TOKENS
        tool_choice (str): 工具选择策略，默认 auto

    Returns:
        tuple: (模型返回的 message 字典, 是否因达到长度上限被截断)
               message 里可能带 tool_calls:[{id, function:{name, arguments}}]，
               arguments 是 JSON 字符串，由调用方解析后执行

    Raises:
        AIServiceError: 与 chat 一致，message 可直接展示给用户
    """
    cfg = get_model_config(model_id)
    choice = _post_chat(cfg, messages, temperature, max_tokens or AI_MAX_TOKENS,
                        extra={"tools": tools, "tool_choice": tool_choice})
    truncated = choice.get("finish_reason") == "length"
    message = choice.get("message")
    if not isinstance(message, dict):
        raise AIServiceError("模型服务返回内容异常，请重试或更换模型", 502)
    return message, truncated


def _post_chat(cfg, messages, temperature, tokens, extra=None):
    """
    发送一次 Chat Completions 请求，返回 choices[0]

    网络异常、密钥缺失、欠费、额度用尽等统一在这里翻译成 AIServiceError，
    chat 与 chat_with_tools 共用同一套处理，避免两份实现的报错口径漂移。
    """
    api_key = cfg.get("api_key")
    if not api_key:
        raise AIServiceError(NO_API_KEY_HINT, 502)

    model = cfg["model"]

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
        if extra:
            payload.update(extra)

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
            return _post_chat(cfg, messages, temperature, AI_MAX_TOKENS_FALLBACK, extra)

        # 模型服务返回非 2xx：读取原始报错定位原因，只记日志，对外统一抛中文提示
        if response.status_code != 200:
            raw_error = (response.text or "")[:500]
            hint, http_status = describe_ai_error(response.status_code, raw_error)
            logger.error(
                f"模型服务返回异常 HTTP {response.status_code}，模型={model}，"
                f"原始报错={raw_error}，前端提示={hint}"
            )
            raise AIServiceError(hint, http_status)

        return response.json()["choices"][0]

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
