"""用例平台的 AI 生成服务：只负责「组装 prompt + 把模型输出转成用例结构」。

模型密钥、端点、超时、报错翻译、JSON 容错、文档与 PR 抓取统一由 ai_core 维护，
本模块不再自己发请求，也不再保存任何密钥。
"""

import json
import logging

from django.http import JsonResponse
from plat.models import User

from ai_core import (
    AI_MODEL_CONFIG,
    DEFAULT_MODEL_ID,
    AIServiceError,
    MAX_LOCAL_DOC_FILES,
    MAX_PR_URLS,
    MAX_REQUIREMENT_URLS,
    chat,
    load_json_lenient,
    pop_ai_error_status,
)
from ai_core.docs.local import as_local_doc_list
from ai_core.docs.web import fetch_pr_diffs, fetch_requirement_docs

logger = logging.getLogger(__name__)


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
        # 上次调用是否因达到长度上限被截断，供外部服务读取
        self.last_truncated = False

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

            has_requirement = bool(requirement_text and requirement_text.strip())

            prompt = f"""
            你是一个专业的测试工程师，请根据以下需求描述生成详细的测试用例。

            需求描述：
            {requirement_text or "（未填写文字需求，请依据下方 PR 变更代码进行分析）"}
            """

            if pr_text and has_requirement:
                prompt += f"""

            参考代码（来自 PR 变更）：
            {pr_text}

            【重要：以需求为主】本次同时提供了需求描述和 PR 代码，请按以下原则处理：
            1. 需求描述是唯一的判定标准，测试用例必须围绕需求里明确的功能点来设计
            2. PR 代码中不属于本次需求的内容（顺带的重构、历史功能改动、其他需求的代码、
               日志与格式化改动等），一律不要为它单独生成用例
            3. 代码只用来做两件事：
               a) 补充实现细节：把需求里写得不具体的地方补成可执行的步骤与断言
                  （如字段长度、取值范围、错误码、提示文案、默认值）
               b) 识别影响点：本次改动波及到的已有功能、公共方法、数据表、接口、配置项等，
                  为这些影响点补充回归用例
            4. 若需求描述与代码实现冲突，以需求描述为准，并在该用例的 annotation 里写明
               "疑似实现与需求不一致：xxx"
            5. 用例数量按需求功能点的复杂度决定，宁少而准，不要为凑覆盖率生成需求外的用例

            要求：
            1. 覆盖需求里的正常场景、异常场景和边界场景
            2. 针对识别出的影响点补充回归用例，case_tag 里带上"回归"
            3. 步骤清晰明确、可执行，断言具体可验证
            """
            elif pr_text:
                prompt += f"""

            参考代码（来自 PR 变更）：
            {pr_text}

            本次未提供需求描述，请以 PR 变更代码为依据，生成能够覆盖所有代码分支的测试用例，包括：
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
            """

            if pr_text and not has_requirement:
                prompt += """
            2. 确保测试用例能够覆盖所有代码路径
            3. 对于每个条件判断，都要有对应的测试用例
            4. 考虑所有可能的输入组合和边界情况
            """
            else:
                scope_line = (
                    "每条用例都必须对应到需求里的某个功能点或由改动识别出的影响点，"
                    if pr_text
                    else "每条用例都必须对应到需求里的某个功能点，"
                )
                prompt += f"""
            2. {scope_line}
               不要生成需求范围之外的用例
            3. 每个功能点都要考虑正常输入、异常输入和边界情况
            4. 用例名称简洁体现所验证的需求点，不要出现需求里不存在的功能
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
            tail = ""
            if parsed_data.get("_truncated"):
                tail = "（模型单次输出已达上限，以上为完整生成的部分；可减少一次提交的需求/PR 数量后再补生成）"
            logger.info(f"成功生成 {len(generated_cases)} 个测试用例{coverage_info}")

            return {
                "success": True,
                "message": f"成功生成 {len(generated_cases)} 个测试用例{coverage_info}，请确认后创建{tail}",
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

    def _call_ai_api(self, messages, max_tokens=None):
        """
        调用模型接口，请求细节统一由 ai_core.client 处理

        Args:
            messages: 对话消息列表
            max_tokens: 单次输出 token 上限，默认 AI_MAX_TOKENS

        Returns:
            str: AI 返回的文本
        """
        text, truncated = chat(messages, model_id=self.model_id, max_tokens=max_tokens)
        # 记录本次是否因达到长度上限被截断，供上层提示用户
        self.last_truncated = truncated
        return text

    def _parse_ai_response(self, response_text):
        """
        解析 AI 返回的响应

        Args:
            response_text (str): AI 返回的文本

        Returns:
            dict: 解析后的 JSON 数据
        """
        try:
            cases, truncated = load_json_lenient(response_text, "test_cases")

            if not cases:
                raise ValueError("AI 返回的数据缺少 test_cases 字段")

            if truncated:
                logger.warning(f"AI 输出被截断，已挽回 {len(cases)} 条完整用例")
            else:
                logger.info(f"成功解析 AI 响应，包含 {len(cases)} 个测试用例")

            return {"test_cases": cases, "_truncated": truncated}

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

        local_docs = as_local_doc_list(data.get('local_docs'))

        # 需求描述非必填，需求描述、需求文档地址、本地文件、PR 地址至少有一项
        if not requirement_text and not requirement_urls and not local_docs and not pr_urls:
            return JsonResponse({
                'status': 'failed',
                'message': '请至少提供需求描述、需求文档地址、本地文件或 PR 地址中的一项'
            }, status=400)

        if len(local_docs) > MAX_LOCAL_DOC_FILES:
            return JsonResponse({
                'status': 'failed',
                'message': f'最多支持 {MAX_LOCAL_DOC_FILES} 个本地需求文档'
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

        # 本地文件解析出的正文，直接并入需求描述
        if local_docs:
            local_text = "\n\n".join(
                f"=== 本地文件 {i}：{item['name']} ===\n{item['content']}"
                for i, item in enumerate(local_docs, start=1)
            )
            requirement_text = f"{requirement_text}\n\n【以下为本地需求文档内容】\n{local_text}"
            logger.info(f"已并入 {len(local_docs)} 个本地需求文档")

        # 读取 PR 变更代码，作为参考代码交给模型
        pr_text = ''
        pr_failed = []
        if pr_urls:
            pr_text, pr_failed = fetch_pr_diffs(pr_urls)
            if pr_text and not pr_failed:
                logger.info(f"成功读取 {len(pr_urls)} 个 PR 的变更代码")
            elif not pr_text:
                return JsonResponse({
                    'status': 'failed',
                    'message': 'PR 均读取失败：' + '；'.join(pr_failed)
                }, status=400)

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

        # 模型、key、url 全部由 ai_core 维护，前端只传 model_id
        model_id = data.get('model_id') or DEFAULT_MODEL_ID
        if model_id not in AI_MODEL_CONFIG:
            return JsonResponse({
                'status': 'failed',
                'message': f'不支持的模型: {model_id}'
            }, status=400)

        generator = AITestCaseGenerator(model_id=model_id)
        result = generator.generate_test_case_from_requirement(requirement_text, user_name, pr_text)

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
