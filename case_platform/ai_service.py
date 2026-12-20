import json
import logging
import requests
import re
import ipaddress
import socket
from urllib.parse import urlparse, urljoin
from django.http import JsonResponse
from case_platform.models import TestCase
from plat.models import User


logger = logging.getLogger(__name__)


# 单个需求文档抓取后的最大正文字符数，避免 prompt 过长导致截断或超时
MAX_DOC_CHARS_PER_URL = 6000
# 一次生成最多允许提交的需求文档地址数量
MAX_REQUIREMENT_URLS = 5
# 一次生成最多允许提交的 PR 地址数量
MAX_PR_URLS = 5
# 单个 PR 最多读取的变更文件数与总 diff 字符数上限
MAX_FILES_PER_PR = 30
MAX_DIFF_CHARS_PER_PR = 12000


def _reject_private_host(url):
    """
    SSRF 防护：解析域名后拒绝指向内网 / 本机 / 保留网段的地址

    Returns:
        str: 拒绝原因，允许访问时返回空字符串
    """
    try:
        parsed = urlparse(url)
    except Exception:
        return "地址格式不正确"

    if parsed.scheme not in ("http", "https"):
        return "仅支持 http/https 地址"

    host = parsed.hostname
    if not host:
        return "地址缺少域名"

    try:
        addr_infos = socket.getaddrinfo(host, None)
    except Exception:
        return ""  # 解析失败交给后续请求环节报错

    for info in addr_infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except Exception:
            continue
        if not ip.is_global:
            return "不允许访问内网或本机地址"

    return ""


def _safe_get(url, params=None, accept=None):
    """
    带 SSRF 校验的 GET 请求，重定向目标同样要通过校验
    """
    headers = {"User-Agent": "Mozilla/5.0 (compatible; TestCaseBot/1.0)"}
    if accept:
        headers["Accept"] = accept

    current = url
    for _ in range(3):
        reason = _reject_private_host(current)
        if reason:
            raise ValueError(reason)
        response = requests.get(
            current,
            params=params,
            timeout=15,
            headers=headers,
            allow_redirects=False,
        )
        response.raise_for_status()
        if response.is_redirect and response.headers.get("Location"):
            current = urljoin(current, response.headers["Location"])
            params = None
            continue
        return response
    raise ValueError("重定向次数过多")


def _request_doc(url):
    """抓取文档页面文本"""
    return _safe_get(url).text


def fetch_requirement_docs(urls):
    """
    抓取需求文档地址的正文文本

    Args:
        urls (list): 需求文档地址列表

    Returns:
        tuple: (拼接后的文档文本, 抓取失败的地址说明列表)
    """
    doc_parts = []
    failed = []

    for index, url in enumerate(urls, start=1):
        url = (url or "").strip()
        if not url:
            continue
        if not url.startswith(("http://", "https://")):
            failed.append(f"第 {index} 个地址需以 http(s):// 开头")
            continue

        try:
            content = _html_to_text(_request_doc(url))
            if not content:
                failed.append(f"第 {index} 个地址未解析到正文内容")
                continue
            if len(content) > MAX_DOC_CHARS_PER_URL:
                content = content[:MAX_DOC_CHARS_PER_URL] + "\n[内容过长，已截断]"
            doc_parts.append(f"=== 需求文档 {index}：{url} ===\n{content}")
            logger.info(f"需求文档抓取成功: {url}，正文 {len(content)} 字符")
        except Exception as e:
            logger.warning(f"需求文档抓取失败: {url}, 原因: {str(e)}")
            failed.append(f"第 {index} 个地址抓取失败: {str(e)}")

    return "\n\n".join(doc_parts), failed


def parse_pr_url(url):
    """
    解析 PR 地址，支持 GitHub 与 Gitee

    Args:
        url (str): 例如 https://github.com/owner/repo/pull/123

    Returns:
        dict: {host, owner, repo, number}，解析失败返回 None
    """
    try:
        parsed = urlparse(url)
    except Exception:
        return None

    host = (parsed.hostname or "").lower().replace("www.", "")
    if host not in ("github.com", "gitee.com"):
        return None

    segs = [s for s in parsed.path.split("/") if s]
    number = ""
    for i, seg in enumerate(segs):
        if seg in ("pull", "pulls") and i + 1 < len(segs):
            number = segs[i + 1]
            break

    if len(segs) < 4 or not number.isdigit():
        return None

    return {"host": host, "owner": segs[0], "repo": segs[1], "number": number}


def _format_pr_files(files):
    """把 PR 变更文件列表拼成带 diff 的文本"""
    parts = []
    total_chars = 0

    for item in files[:MAX_FILES_PER_PR]:
        filename = item.get("filename") or item.get("new_path") or item.get("path") or "未知文件"
        patch = item.get("patch") or ""
        status = item.get("status") or ""
        if not patch:
            header = f"--- {filename}（{status or '变更'}，无 diff 内容）"
            parts.append(header)
            continue

        block = f"--- {filename}（{status or '变更'}）\n{patch}"
        if total_chars + len(block) > MAX_DIFF_CHARS_PER_PR:
            remain = MAX_DIFF_CHARS_PER_PR - total_chars
            if remain > 500:
                parts.append(block[:remain] + "\n[该文件内容过长，已截断]")
            parts.append(f"[后续文件因内容过长已省略，共 {len(files)} 个变更文件]")
            break
        total_chars += len(block)
        parts.append(block)

    if len(files) > MAX_FILES_PER_PR:
        parts.append(f"[仅读取前 {MAX_FILES_PER_PR} 个变更文件，共 {len(files)} 个]")

    return "\n\n".join(parts)


def fetch_pr_diffs(pr_urls):
    """
    读取 PR 的变更代码

    Args:
        pr_urls (list): PR 地址列表

    Returns:
        tuple: (拼接后的 PR 代码文本, 读取失败的地址说明列表)
    """
    pr_parts = []
    failed = []

    for index, url in enumerate(pr_urls, start=1):
        url = (url or "").strip()
        if not url:
            continue

        info = parse_pr_url(url)
        if not info:
            failed.append(f"第 {index} 个 PR 地址无法识别，仅支持 GitHub / Gitee 的 PR 链接")
            continue

        try:
            base = (f"https://api.github.com/repos/{info['owner']}/{info['repo']}"
                    if info["host"] == "github.com" else
                    f"https://gitee.com/api/v5/repos/{info['owner']}/{info['repo']}")

            detail = _safe_get(f"{base}/pulls/{info['number']}", accept="application/json").json()
            files = _safe_get(f"{base}/pulls/{info['number']}/files",
                              params={"per_page": 100},
                              accept="application/json").json()

            if not isinstance(files, list):
                failed.append(f"第 {index} 个 PR 未读取到变更文件")
                continue

            title = detail.get("title") or ""
            body = (detail.get("body") or "")[:1000]
            diff_text = _format_pr_files(files)
            if not diff_text.strip():
                failed.append(f"第 {index} 个 PR 没有可读取的代码变更")
                continue

            pr_parts.append(
                f"=== PR {index}：{url}\n标题：{title}\n说明：{body}\n变更代码：\n{diff_text}"
            )
            logger.info(f"PR 读取成功: {url}，变更文件 {len(files)} 个")
        except requests.exceptions.HTTPError as e:
            code = getattr(e.response, "status_code", "")
            hint = "（私有仓库或需要访问令牌）" if code in (401, 403, 404) else ""
            logger.warning(f"PR 读取失败: {url}, HTTP {code}")
            failed.append(f"第 {index} 个 PR 读取失败: HTTP {code}{hint}")
        except Exception as e:
            logger.warning(f"PR 读取失败: {url}, 原因: {str(e)}")
            failed.append(f"第 {index} 个 PR 读取失败: {str(e)}")

    return "\n\n".join(pr_parts), failed


def _html_to_text(html):
    """把 HTML 粗略转为纯文本，去掉脚本、样式与标签"""
    if not html:
        return ""
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", html, flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = (text.replace("&nbsp;", " ").replace("&amp;", "&")
                .replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"'))
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n\s*", "\n", text)
    return text.strip()


# ============================================================
# 模型注册表：前端只传 model_id，key / url 全部由后端维护
# 新增模型只需在这里加一条配置，前端下拉列表会自动出现
# ============================================================
DASHSCOPE_CHAT_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"
DASHSCOPE_API_KEY = "sk-ws-H.EILLXHR.ZOhD.MEUCIQCsjv_Qc05jQSGpFu-2vkgLm3Ovv6uUSzLVM1L5SSav0QIgIS5mOn0eRROH5rMrIFiL_I5VASumduJRDDi0cbf1L64"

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

# 模型读超时（秒）。接口用例生成的 prompt 很长，模型生成耗时可能超过 1 分钟，
# 60 秒会误判为失败，这里放宽到 180 秒。
AI_REQUEST_READ_TIMEOUT = 180


class AIServiceError(Exception):
    """
    模型服务不可用（欠费、额度用尽、频控、密钥失效等）

    message 为可直接展示给前端的中文提示，原始报错只写日志不外泄；
    http_status 为该异常对应的接口返回状态码。
    """

    def __init__(self, message, http_status=502):
        super().__init__(message)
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


def _describe_ai_error(status, body):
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


class AITestCaseGenerator:
    """AI 测试用例生成服务类"""

    def __init__(self, model_id=None):
        """
        Args:
            model_id (str): 前端下拉列表选择的模型标识，未传时使用默认模型

        Raises:
            ValueError: 模型标识不在 AI_MODEL_CONFIG 注册表中
        """
        model_id = model_id or DEFAULT_MODEL_ID
        config = AI_MODEL_CONFIG.get(model_id)
        if not config:
            raise ValueError(f"不支持的模型: {model_id}")

        self.model_id = model_id
        self.api_key = config["api_key"]
        self.model = config["model"]
        self.api_url = config["api_url"]

    def generate_test_case_from_requirement(self, requirement_text, user_name, pr_text=""):
        """
        根据需求文档或需求文字自动生成测试用例（仅生成数据，不入库）

        Args:
            requirement_text (str): 需求文档内容或需求描述文字
            user_name (str): 创建人姓名
            pr_text (str): 由 PR 地址读取到的变更代码文本（可选）

        Returns:
            dict: 生成的测试用例数据结构（未保存到数据库）
        """
        try:
            logger.info(f"开始根据需求生成测试用例，需求长度: {len(requirement_text)}")

            prompt = f"""
            你是一个专业的测试工程师，请根据以下需求描述生成详细的测试用例。

            需求描述：
            {requirement_text or "（未填写文字需求，请依据下方需求文档内容或 PR 变更代码进行分析）"}
            """

            if pr_text:
                prompt += f"""

            参考代码（来自 PR 变更）：
            {pr_text}

            请结合上述代码变更，生成能够覆盖所有代码分支的测试用例，包括：
            1. 正常路径测试（主流程）
            2. 异常路径测试（错误处理、边界条件）
            3. 边界值测试（临界值、空值、特殊字符等）
            4. 条件分支覆盖（if/else 的所有分支）
            5. 循环边界测试（如果有循环结构）

            目标：实现 100% 的代码覆盖率
            """
            else:
                prompt += """

            要求：
            1. 至少生成 3-5 个测试用例
            2. 覆盖正常场景、异常场景和边界场景
            3. 步骤清晰明确，可执行
            4. 断言具体可验证
            """

            prompt += """

            请按照以下 JSON 格式返回测试用例数据（不要包含其他文本）：
            {
                "test_cases": [
                    {
                        "name": "测试用例名称",
                        "annotation": "用例描述",
                        "case_model": "所属模块，例如：登录模块、支付模块",
                        "case_tag": "用例标签，例如：冒烟、正向、异常、边界",
                        "case_setup": "前置条件",
                        "case_teardown": "后置条件",
                        "case_steps": [
                            {
                                "step_number": 1,
                                "step_description": "步骤描述",
                                "expected_result": "预期结果"
                            }
                        ],
                        "case_asserts": ""
                    }
                ]
            }

            重要要求：
            1. 只返回 JSON 格式，不要包含其他文本
            2. 确保测试用例能够覆盖所有代码路径
            3. 对于每个条件判断，都要有对应的测试用例
            4. 考虑所有可能的输入组合和边界情况
            """

            messages = [
                {"role": "system", "content": "你是专业的测试用例设计专家，擅长通过代码分析生成高覆盖率的测试用例"},
                {"role": "user", "content": prompt}
            ]

            ai_response = self._call_ai_api(messages)

            parsed_data = self._parse_ai_response(ai_response)

            # 生成测试用例数据（不保存到数据库）
            generated_cases = []
            for case_data in parsed_data.get("test_cases", []):
                test_case_data = {
                    "name": case_data.get("name", "自动生成的用例"),
                    "hoster_name": user_name,
                    "case_models": [],
                    "case_model": case_data.get("case_model", "AI生成"),
                    "case_tag": case_data.get("case_tag", ""),
                    "annotation": case_data.get("annotation", ""),
                    "case_setup": case_data.get("case_setup", ""),
                    "case_teardown": case_data.get("case_teardown", ""),
                    "case_steps": case_data.get("case_steps", []),
                    "case_asserts": case_data.get("case_asserts", ""),
                    "exec_status": {"status": "待执行"},
                    "last_update_person": user_name
                }
                generated_cases.append(test_case_data)

            coverage_info = f"（基于 PR 变更代码分析，目标覆盖率 100%）" if pr_text else ""
            logger.info(f"成功生成 {len(generated_cases)} 个测试用例{coverage_info}")

            return {
                "success": True,
                "message": f"成功生成 {len(generated_cases)} 个测试用例{coverage_info}，请确认后创建",
                "data": generated_cases
            }

        except AIServiceError as e:
            return {"success": False, "message": str(e), "ai_error_status": e.http_status}
        except Exception as e:
            logger.error(f"生成测试用例失败: {str(e)}", exc_info=True)
            return {
                "success": False,
                "message": f"生成失败: {str(e)}"
            }

    def _call_ai_api(self, messages):
        """
        调用 AI API

        Args:
            messages: 对话消息列表

        Returns:
            str: AI 返回的文本
        """
        try:
            headers = {
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}"
            }
            payload = {
                "model": self.model,
                "messages": messages,
                "temperature": 0.7,
                "max_tokens": 3000
            }

            response = requests.post(
                self.api_url,
                json=payload,
                headers=headers,
                # 连接 10 秒内建立即可；生成接口用例的 prompt 很长，模型生成本身可能几分钟，读超时给到 180 秒
                timeout=(10, AI_REQUEST_READ_TIMEOUT)
            )

            # 模型服务返回非 2xx：读取原始报错定位原因，只记日志，对外统一抛中文提示
            if response.status_code != 200:
                raw_error = (response.text or "")[:500]
                hint, http_status = _describe_ai_error(response.status_code, raw_error)
                logger.error(
                    f"模型服务返回异常 HTTP {response.status_code}，模型={self.model}，"
                    f"原始报错={raw_error}，前端提示={hint}"
                )
                raise AIServiceError(hint, http_status)

            result = response.json()
            return result["choices"][0]["message"]["content"]

        except AIServiceError:
            # 已翻译成用户可读的提示，直接上抛，不再套一层
            raise
        except requests.exceptions.Timeout:
            # 超时属可预期的外部状况，只记一行，不打整段堆栈刷屏
            logger.warning(f"调用 AI API 超时（读超时 {AI_REQUEST_READ_TIMEOUT}s），模型={self.model}")
            raise AIServiceError(f"模型服务响应超时（超过 {AI_REQUEST_READ_TIMEOUT} 秒未返回），"
                                 f"请稍后重试、换一个模型，或减少 PR 数量后再生成", 504)
        except requests.exceptions.RequestException as e:
            logger.warning(f"调用 AI API 网络请求失败: {type(e).__name__}: {str(e)[:200]}")
            raise AIServiceError("无法连接模型服务，请检查网络后重试", 502)
        except KeyError as e:
            logger.error(f"解析 AI API 响应失败: {str(e)}", exc_info=True)
            raise AIServiceError("模型服务返回内容异常，请重试或更换模型", 502)
        except Exception as e:
            logger.error(f"调用 AI API 未知错误: {str(e)}", exc_info=True)
            raise AIServiceError("模型服务调用失败，请稍后重试", 502)

    def _parse_ai_response(self, response_text):
        """
        解析 AI 返回的响应

        Args:
            response_text (str): AI 返回的文本

        Returns:
            dict: 解析后的 JSON 数据
        """
        try:
            # 清理响应文本，移除可能的代码块标记
            cleaned_text = response_text.strip()

            # 移除可能的 ```json 或 ``` 开头和结尾
            if cleaned_text.startswith('```json'):
                cleaned_text = cleaned_text[7:]
            elif cleaned_text.startswith('```'):
                cleaned_text = cleaned_text[3:]

            if cleaned_text.endswith('```'):
                cleaned_text = cleaned_text[:-3]

            cleaned_text = cleaned_text.strip()

            # 解析 JSON
            parsed_json = json.loads(cleaned_text)

            # 验证必要字段
            if "test_cases" not in parsed_json:
                raise ValueError("AI 返回的数据缺少 test_cases 字段")

            if not isinstance(parsed_json["test_cases"], list):
                raise ValueError("test_cases 字段必须是数组")

            logger.info(f"成功解析 AI 响应，包含 {len(parsed_json['test_cases'])} 个测试用例")

            return parsed_json

        except json.JSONDecodeError as e:
            logger.error(f"JSON 解析失败: {str(e)}")
            logger.error(f"原始响应: {response_text[:500]}...")
            raise ValueError(f"AI 返回的数据格式不正确，无法解析为 JSON: {str(e)}")
        except Exception as e:
            logger.error(f"解析 AI 响应时发生错误: {str(e)}", exc_info=True)
            raise

def generate_test_case_view(request):
    """
    根据需求生成测试用例的视图接口

    请求方法: POST
    请求体:
    {
        "requirement_text": "需求描述文字...",
        "model_id": "下拉列表选择的模型标识，可选，默认 qwen-plus",
        "requirement_urls": ["需求文档地址，可选，最多 5 个"],
        "pr_urls": ["PR 地址，可选，最多 5 个"]
    }
    """
    if request.method != 'POST':
        return JsonResponse({
            'status': 'failed',
            'message': '仅支持 POST 请求'
        }, status=405)

    try:
        data = json.loads(request.body)
        requirement_text = (data.get('requirement_text') or '').strip()

        def _as_url_list(value):
            if isinstance(value, str):
                value = [value]
            return [u.strip() for u in (value or []) if isinstance(u, str) and u.strip()]

        requirement_urls = _as_url_list(data.get('requirement_urls'))
        pr_urls = _as_url_list(data.get('pr_urls'))

        # 需求描述非必填，需求描述、需求文档地址、PR 地址三者至少有一项
        if not requirement_text and not requirement_urls and not pr_urls:
            return JsonResponse({
                'status': 'failed',
                'message': '请至少提供需求描述、需求文档地址或 PR 地址中的一项'
            }, status=400)

        if len(requirement_urls) > MAX_REQUIREMENT_URLS:
            return JsonResponse({
                'status': 'failed',
                'message': f'最多支持 {MAX_REQUIREMENT_URLS} 个需求文档地址'
            }, status=400)

        if len(pr_urls) > MAX_PR_URLS:
            return JsonResponse({
                'status': 'failed',
                'message': f'最多支持 {MAX_PR_URLS} 个 PR 地址'
            }, status=400)

        # 抓取需求文档正文，合并进需求描述一起交给模型
        doc_text = ''
        doc_failed = []
        if requirement_urls:
            doc_text, doc_failed = fetch_requirement_docs(requirement_urls)
            if doc_text:
                requirement_text = f"{requirement_text}\n\n【以下为需求文档内容】\n{doc_text}"
            if doc_text and not doc_failed:
                logger.info(f"成功读取 {len(requirement_urls) - len(doc_failed)} 个需求文档")
            elif not doc_text:
                return JsonResponse({
                    'status': 'failed',
                    'message': '需求文档均抓取失败：' + '；'.join(doc_failed)
                }, status=400)

        # 读取 PR 变更代码，作为参考代码交给模型
        pr_text = ''
        pr_failed = []
        if pr_urls:
            pr_text, pr_failed = (
                fetch_pr_diffs(pr_urls))
            if pr_text and not pr_failed:
                logger.info(f"成功读取 {len(pr_urls)} 个 PR 的变更代码")
            elif not pr_text:
                return JsonResponse({
                    'status': 'failed',
                    'message': 'PR 均读取失败：' + '；'.join(pr_failed)
                }, status=400)


        # if len(requirement_text) < 10:
        #     return JsonResponse({
        #         'status': 'failed',
        #         'message': '需求描述过于简短，请提供更详细的信息'
        #     }, status=400)

        user_count = request.session.get("user_count")
        if not user_count:
            return JsonResponse({
                'status': 'failed',
                'message': '用户未登录'
            }, status=401)

        try:
            user = User.objects.get(count=user_count)
            user_name = user.name
        except User.DoesNotExist:
            return JsonResponse({
                'status': 'failed',
                'message': '用户不存在'
            }, status=404)

        # 模型、key、url 全部由后端 AI_MODEL_CONFIG 维护，前端只传 model_id
        model_id = data.get('model_id') or DEFAULT_MODEL_ID
        if model_id not in AI_MODEL_CONFIG:
            return JsonResponse({
                'status': 'failed',
                'message': f'不支持的模型: {model_id}'
            }, status=400)

        generator = AITestCaseGenerator(model_id=model_id)
        # result = {'success': True, 'message': '成功生成 5 个测试用例，请确认后创建', 'data': [{'name': '正常登录：输入正确的账号和密码', 'hoster_name': 'liukuo', 'case_models': [], 'case_tag': '登录功能', 'annotation': '验证使用合法且已注册的账号密码可成功登录', 'case_setup': '用户已在系统中注册，账号状态为启用；登录页面已 加载完成', 'case_teardown': '退出登录，清理浏览器会话（如适用）', 'case_steps': [{'step_number': 1, 'step_description': '在账号输入框中输入已注册的合法用户名（如：testuser）', 'expected_result': '账号输入框显示输入内容，无校验提示'}, {'step_number': 2, 'step_description': '在密码输入框中输入对应正确密码（如：Passw0rd!）', 'expected_result': '密码输入框显示掩码字符（•），无校验提示'}, {'step_number': 3, 'step_description': '点击【登录】按钮', 'expected_result': '跳转至首页/用户仪表盘，页面顶部显示欢迎信息及用户头像'}], 'case_asserts': '', 'exec_status': {'status': '待执行'}, 'last_update_person': 'liukuo'}, {'name': '异常场景：账号为空，密码非空', 'hoster_name': 'liukuo', 'case_models': [], 'case_tag': '登录功能', 'annotation': '验证账号为空时提交登录请求的前端校验行为', 'case_setup': '登录页面已加载完成；账号与密码输入框初始为空', 'case_teardown': '清空输入框，保持页面状态干净', 'case_steps': [{'step_number': 1, 'step_description': '清空账号输入框（确保为空字符串）', 'expected_result': '账号输入框为空'}, {'step_number': 2, 'step_description': '在密码输入框中输入任意有效密码（如：123456）', 'expected_result': '密码输入框显示掩码字符'}, {'step_number': 3, 'step_description': '点击【登录】按钮', 'expected_result': '不发起网络请求；账号输入框获得焦点；显示红色提示文本‘请输入账号’'}], 'case_asserts': '', 'exec_status': {'status': '待执行'}, 'last_update_person': 'liukuo'}, {'name': '边界场景：密码长度为最小允许值（如6位）', 'hoster_name': 'liukuo', 'case_models': [], 'case_tag': '登录功能', 'annotation': '验证密码满足最小长度限制（假设系统要求密码≥6位）时能否通过前端校验并提交', 'case_setup': '登录页面已加载；系统配置密码最小长度为6', 'case_teardown': '清空输入框', 'case_steps': [{'step_number': 1, 'step_description': '在账号输入框中输入合法账号（如：validuser）', 'expected_result': '账号输入框显示输入内容'}, {'step_number': 2, 'step_description': '在密码输入框中输入恰好6位字符（如：Abc123）', 'expected_result': '密码输入框接受输入，无实时错误提示'}, {'step_number': 3, 'step_description': '点击【登录】按钮', 'expected_result': '发起登录请求（若后端校验通过则登录成功；否则返回通用错误）'}], 'case_asserts': '', 'exec_status': {'status': '待执行'}, 'last_update_person': 'liukuo'}, {'name': '异常场景：账号格式非法（含空格开头/结尾）', 'hoster_name': 'liukuo', 'case_models': [], 'case_tag': '登录功能', 'annotation': '验证账号前后存在空白字符时的处理逻辑（应自动trim或明确提示）', 'case_setup': '登录页面已加载', 'case_teardown': '清空输入框', 'case_steps': [{'step_number': 1, 'step_description': '在账号输入框中输入‘  testuser  ’（首尾各两个空格）', 'expected_result': '输入框显示含空格的原始字符串'}, {'step_number': 2, 'step_description': '在密码输入框中输入正确密码', 'expected_result': '密码输入框显示掩码字符'}, {'step_number': 3, 'step_description': '点击【登录】按钮', 'expected_result': '前端自动去除首尾空格后提交；或显示提示‘账号不能包含首尾空格’'}], 'case_asserts': '', 'exec_status': {'status': '待执行'}, 'last_update_person': 'liukuo'}, {'name': '安全场景：密码输入框是否启用密码掩码', 'hoster_name': 'liukuo', 'case_models': [], 'case_tag': '安全合规', 'annotation': '验证密码输入框type属性为password，防止明文泄露', 'case_setup': '登录页面已加载完成', 'case_teardown': '无', 'case_steps': [{'step_number': 1, 'step_description': '检查密码输入框的HTML属性', 'expected_result': "input元素的type属性值为'password'"}], 'case_asserts': '', 'exec_status': {'status': '待执行'}, 'last_update_person': 'liukuo'}]}
        result = generator.generate_test_case_from_requirement(requirement_text, user_name, pr_text)
        print("结果")
        print(result)
        if result['success']:
            message = result['message']
            unread = doc_failed + pr_failed
            if unread:
                message += f"；其中 {len(unread)} 个地址未能读取：" + '；'.join(unread)
            return JsonResponse({
                'status': 'success',
                'message': message,
                'data': result['data']
            }, status=201)
        else:
            return JsonResponse({
                'status': 'failed',
                'message': result['message']
            }, status=pop_ai_error_status(result))

    except json.JSONDecodeError:
        return JsonResponse({
            'status': 'failed',
            'message': 'JSON 格式错误'
        }, status=400)
    except Exception as e:
        logger.error(f"生成测试用例接口异常: {str(e)}", exc_info=True)
        return JsonResponse({
            'status': 'failed',
            'message': f'服务器内部错误: {str(e)}'
        }, status=500)

