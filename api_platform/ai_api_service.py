# -*- coding: utf-8 -*-
"""AI 接口用例生成服务：模型调用与 JSON 容错解析统一由 ai_core 提供"""
import json
import logging

from ai_core import AIServiceError, chat, load_json_lenient

logger = logging.getLogger(__name__)


API_CASE_PROMPT = """
你是一个专业的接口测试工程师，请根据以下信息设计接口测试用例。

需求/背景描述：
{requirement_text}

{pr_section}

平台已登记的接口清单（用例步骤中的 api_id 必须优先从这些接口中选取）：
{api_list}

要求：
1. 覆盖正常场景、异常场景（错误参数、缺失参数、非法值）和边界场景
2. 每个用例是一组按顺序执行的接口调用步骤，步骤中的 api_id 必须是接口清单中的数字 ID
3. 每个步骤给出该次调用的请求参数 params、请求体 body、请求头 headers（JSON 对象，可为空对象）
4. assert_result 填写对该步骤响应的具体断言描述（如：code 等于 200 且 message 为 登录成功）
5. api_path 每个步骤都必须填写，不能留空：api_id 有效时填该接口在清单中的路径；api_id 为 0 时必须从 PR 代码（路由注册、视图函数路径）或需求描述中推断出真实请求路径，形如 demo_biz/api/wallet/recharge/（不带域名、不带前导斜杠、以斜杠结尾）
6. 接口按「请求方式 + 接口路径」唯一：同一个 method + api_path 只能对应一个接口，不要为不同测试场景（如错误密码 1、错误密码 2、token 过期、token 正常等）另起新接口。这些场景差异一律通过该步骤的 params / body / headers / assert_result 来表达。api_name 用接口本身的功能名（如「用户登录」），不要带场景后缀。api_id 为 0 时给出的 api_name、api_path、method 必须能在平台里唯一定位到一个接口
7. body / params 为该接口的可用示例入参，填一组能正常调通的真实值即可（如已存在的账号密码），不需要按场景穷举，入参由各用例步骤自己规定

请严格按照以下 JSON 格式返回（不要包含其他文本）：
{{
    "cases": [
        {{
            "name": "用例名称",
            "annotation": "用例说明",
            "model": "所属模块",
            "tag": "用例标签",
            "steps": [
                {{
                    "api_id": 1,
                    "api_name": "接口名称",
                    "api_path": "demo_biz/api/user/login/",
                    "method": "POST",
                    "params": {{}},
                    "headers": {{}},
                    "body": {{}},
                    "assert_result": "断言描述"
                }}
            ]
        }}
    ]
}}
"""


def _build_api_list_text(apis):
    """把已登记接口拼成给模型看的清单文本"""
    if not apis:
        return "（暂无已登记接口，请按需求建议接口并将 api_id 填 0）"
    lines = []
    for api in apis:
        lines.append(
            f"- ID {api.id}：{api.name or '未命名'} | {api.method or 'GET'} {api.api_path or ''}"
            f" | 默认参数 {json.dumps(api.params or {}, ensure_ascii=False)}"
            f" | 默认请求体 {json.dumps(api.body or {}, ensure_ascii=False)}"
            f" | 说明 {api.desc or ''}"
        )
    return "\n".join(lines)


def _parse_cases_json(response_text):
    """解析模型返回的 JSON，容忍代码块包裹与尾部截断

    Returns:
        tuple: (用例列表, 是否发生过截断挽回)
    """
    return load_json_lenient(response_text, "cases")


def generate_api_cases(requirement_text, pr_text, apis, model_id=None):
    """
    生成接口用例预览数据（不入库）

    Returns:
        dict: {"success": bool, "message": str, "data": [用例...]}
    """
    try:
        pr_section = f"参考代码（来自 PR 变更）：\n{pr_text}" if pr_text else "（未提供 PR 变更代码）"
        prompt = API_CASE_PROMPT.format(
            requirement_text=requirement_text or "（未填写文字描述，请依据 PR 变更代码与接口清单分析）",
            pr_section=pr_section,
            api_list=_build_api_list_text(apis),
        )
        messages = [
            {"role": "system", "content": "你是专业的接口测试用例设计专家，擅长根据代码变更与接口定义设计高覆盖率的接口用例"},
            {"role": "user", "content": prompt},
        ]
        # 统一走 ai_core 出口，模型标识由前端传入
        raw, _truncated = chat(messages, model_id=model_id)
        cases, truncated = _parse_cases_json(raw)

        api_map = {api.id: api for api in apis}
        result = []
        for case in cases:
            steps = []
            for step in case.get("steps", []):
                try:
                    api_id = int(step.get("api_id") or 0)
                except (TypeError, ValueError):
                    api_id = 0
                api = api_map.get(api_id)
                steps.append({
                    "api_id": api_id if api else 0,
                    "api_name": (api.name if api else step.get("api_name")) or "",
                    "api_path": (api.api_path if api else step.get("api_path")) or "",
                    "method": step.get("method") or (api.method if api else "GET"),
                    "params": step.get("params") or {},
                    "headers": step.get("headers") or {},
                    "body": step.get("body") or {},
                    "assert_result": step.get("assert_result") or "",
                })
            result.append({
                "name": (case.get("name") or "AI生成接口用例")[:60],
                "annotation": (case.get("annotation") or "")[:60],
                "model": (case.get("model") or "AI生成")[:60],
                "tag": (case.get("tag") or "AI生成")[:60],
                "steps": steps,
            })
        if not result:
            return {"success": False, "message": "AI 未生成有效用例，请补充需求描述或更换模型重试", "data": []}
        logger.info(f"AI 接口用例生成成功：{len(result)} 个用例")
        tail = "（模型单次输出已达上限，仅保留完整部分，可减少一次提交的接口/PR 数量后再补生成）" if truncated else ""
        return {"success": True, "message": f"成功生成 {len(result)} 个接口用例，请确认后导入{tail}", "data": result}
    except ValueError as e:
        # 宽容解析后仍无法挽回，给出可操作的中文提示
        logger.error(f"AI 接口用例响应解析失败: {e}")
        return {"success": False, "message": str(e), "data": []}
    except AIServiceError as e:
        return {"success": False, "message": str(e), "data": [], "ai_error_status": e.http_status}
    except Exception as e:
        logger.error(f"AI 接口用例生成失败: {e}", exc_info=True)
        return {"success": False, "message": f"生成失败: {e}", "data": []}
