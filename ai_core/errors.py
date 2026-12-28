"""模型服务异常与报错翻译。

模型服务的原始报错（英文、含账号信息）只写日志，对外统一给出可读中文提示。
"""

import logging

logger = logging.getLogger(__name__)


class AIServiceError(Exception):
    """
    模型服务不可用（欠费、额度用尽、频控、密钥失效等）

    message 为可直接展示给前端的中文提示，原始报错只写日志不外泄；
    http_status 为该异常对应的接口返回状态码。
    """

    def __init__(self, message, http_status=502):
        super().__init__(message)
        # 同时挂成属性：调用方既可以用 str(exc) 也可以直接取 exc.message，
        # 只靠基类的 args 会让 exc.message 在异常兜底分支里再抛一次 AttributeError
        self.message = message
        self.http_status = http_status


# 模型服务报错关键字 → (前端提示, 接口状态码)，顺序即优先级，命中即返回
AI_ERROR_HINTS = (
    ("arrearage", "模型服务账号已欠费，请到百炼控制台充值后再试", 429),
    ("overdue", "模型服务账号已欠费，请到百炼控制台续费后再试", 429),
    ("insufficientbalance", "模型服务账号余额不足，请充值后再试", 429),
    ("free allocated", "模型服务免费额度已用完，请开通付费额度后再试", 429),
    ("insufficient", "模型服务额度不足，请充值后再试", 429),
    ("quota", "模型服务调用额度已用尽，请稍后再试或联系管理员", 429),
    ("limit_requests", "模型服务请求过于频繁，请稍候片刻再试", 429),
    ("rate-limit", "模型服务请求过于频繁，请稍候片刻再试", 429),
    ("throttling", "模型服务请求过于频繁，请稍候片刻再试", 429),
    ("invalid_api_key", "模型服务密钥无效，请联系管理员检查配置", 502),
    ("model_not_found", "所选模型暂不可用，请换一个模型重试", 502),
    ("data_inspection_failed", "内容未通过模型服务安全审核，请调整描述后重试", 400),
)


def describe_ai_error(status, body):
    """把模型服务的原始报错翻译成用户能看懂的提示，返回 (提示, 状态码)"""
    text = str(body or "").lower()
    for keyword, hint, http_status in AI_ERROR_HINTS:
        if keyword in text:
            return hint, http_status
    if status in (401, 403):
        return "模型服务密钥无效或无权限，请联系管理员检查配置", 502
    if status == 429:
        return "模型服务请求过于频繁，请稍候片刻再试", 429
    if status >= 500:
        return "模型服务暂时不可用，请稍后重试或更换模型", 502
    return f"模型服务返回异常（HTTP {status}），请稍后重试或更换模型", 502


def pop_ai_error_status(result, default=500):
    """取出服务层回传的模型服务状态码，供视图决定接口状态码"""
    try:
        return int(result.pop("ai_error_status", None) or default)
    except (TypeError, ValueError):
        return default
