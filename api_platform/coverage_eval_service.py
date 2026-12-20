# -*- coding: utf-8 -*-
"""代码覆盖率评估服务：从用例库所选取的接口用例组装评估文本，AI 静态评估用例对 PR 代码变更的覆盖程度（不运行代码）"""
import json
import logging

from case_platform.ai_service import AITestCaseGenerator, AIServiceError

logger = logging.getLogger(__name__)

MAX_CASE_TEXT_CHARS = 20000             # 送入模型的用例文本上限

COVERAGE_EVAL_PROMPT = """
你是一名资深测试架构师。请评估以下接口测试用例对 PR 代码变更的覆盖程度。这是静态语义评估，不要假设代码被真实执行。

【接口测试用例内容】
{cases_text}

【PR 代码变更（diff）】
{pr_text}

评估要求：
1. 先从 PR diff 中提取有测试意义的变更点（新增/修改的接口、函数、关键逻辑分支、参数校验、异常处理等），忽略纯格式调整、注释、重命名等无行为变化的改动
2. 逐个变更点判断现有用例是否覆盖：covered=用例明确验证了该变更的行为；partial=用例涉及相关接口但未验证变更的关键行为（如只测正常值未测新增校验）；uncovered=没有用例涉及
3. covered_cases 填写覆盖该变更点的用例名称（来自用例列表，partial 时填涉及的用例，uncovered 时为空数组）
4. reason 用一句话说明判断依据；uncovered/partial 的变更点在 suggestions 中给出具体补测建议
5. summary 用两三句话总结整体覆盖情况与主要风险

请严格按照以下 JSON 格式返回（不要包含其他文本）：
{{
    "change_points": [
        {{
            "file": "变更文件路径",
            "description": "变更点描述",
            "status": "covered",
            "covered_cases": ["用例名称"],
            "reason": "判断依据"
        }}
    ],
    "suggestions": [
        {{"file": "变更文件路径", "point": "未覆盖的变更点", "suggestion": "补测建议"}}
    ],
    "summary": "总体评估结论"
}}
"""


def build_cases_text(case_ids):
    """
    按用例库中的用例 ID 组装评估文本，返回 (cases_text, case_count)

    包含用例名称/模块/标签/说明及每个步骤的接口、参数、断言；用例不存在抛 ValueError
    """
    from api_platform.models import Case, ApiUsing, Api

    cases = list(Case.objects.filter(id__in=case_ids).order_by("id"))
    if not cases:
        raise ValueError("所选用例不存在，请刷新后重新选择")
    lines = []
    for case in cases:
        lines.append(
            f"用例 #{case.id}：{case.name} | 模块：{case.model or '未分类'} | 标签：{case.tag or '无'} | "
            f"作者：{case.hoster_name or '未知'} | 说明：{case.annotation or '无'}"
        )
        steps = list(ApiUsing.objects.filter(case_id=case).order_by("id"))
        for idx, step in enumerate(steps, 1):
            try:
                api = Api.objects.filter(id=step.api_id).first()
            except (ValueError, TypeError):
                api = None
            api_name = api.name if api else "未知接口"
            api_path = api.api_path if api else ""
            method = step.method or (api.method if api else "")
            parts = [f"步骤{idx}：{api_name} {method} {api_path}"]
            if step.params:
                parts.append("params=" + json.dumps(step.params, ensure_ascii=False))
            if step.body:
                parts.append("body=" + json.dumps(step.body, ensure_ascii=False))
            if step.assert_result:
                parts.append("断言：" + step.assert_result)
            lines.append("  " + " | ".join(parts))
        if not steps:
            lines.append("  （该用例暂无接口步骤）")
    return "\n".join(lines)[:MAX_CASE_TEXT_CHARS], len(cases)


def _parse_eval_json(response_text):
    text = (response_text or "").strip()
    if text.startswith("```json"):
        text = text[7:]
    elif text.startswith("```"):
        text = text[3:]
    if text.endswith("```"):
        text = text[:-3]
    parsed = json.loads(text.strip())
    if not isinstance(parsed.get("change_points"), list):
        raise ValueError("AI 返回的数据缺少 change_points 数组")
    return parsed


def evaluate_coverage(cases_text, pr_text, model_id=None):
    """
    AI 静态评估用例对 PR 变更的覆盖程度

    Returns:
        dict: {"success": bool, "message": str, "data": 评估报告}
    """
    try:
        prompt = COVERAGE_EVAL_PROMPT.format(cases_text=cases_text, pr_text=pr_text)
        generator = AITestCaseGenerator(model_id=model_id)
        messages = [
            {"role": "system", "content": "你是专业的测试覆盖评估专家，擅长将测试用例与代码变更逐一匹配并给出严谨的覆盖判断"},
            {"role": "user", "content": prompt},
        ]
        raw = generator._call_ai_api(messages)
        parsed = _parse_eval_json(raw)

        change_points = []
        for p in parsed.get("change_points", []):
            status = str(p.get("status") or "").strip().lower()
            if status not in ("covered", "partial", "uncovered"):
                status = "uncovered"
            covered_cases = p.get("covered_cases") or []
            if not isinstance(covered_cases, list):
                covered_cases = [str(covered_cases)]
            change_points.append({
                "file": str(p.get("file") or "")[:200],
                "description": str(p.get("description") or "")[:300],
                "status": status,
                "covered_cases": [str(x)[:100] for x in covered_cases[:10]],
                "reason": str(p.get("reason") or "")[:300],
            })
        if not change_points:
            return {"success": False, "message": "AI 未识别出有效的代码变更点，请确认 PR 包含实质性代码改动", "data": None}

        suggestions = []
        for s in parsed.get("suggestions") or []:
            if not isinstance(s, dict):
                continue
            suggestions.append({
                "file": str(s.get("file") or "")[:200],
                "point": str(s.get("point") or "")[:300],
                "suggestion": str(s.get("suggestion") or "")[:500],
            })

        total = len(change_points)
        covered = sum(1 for p in change_points if p["status"] == "covered")
        partial = sum(1 for p in change_points if p["status"] == "partial")
        uncovered = total - covered - partial
        # 覆盖度 = (完全覆盖 + 部分覆盖×0.5) / 变更点总数，百分比由后端统一计算
        percent = round((covered + partial * 0.5) * 100.0 / total, 1)

        report = {
            "overall_percent": percent,
            "total_points": total,
            "covered_count": covered,
            "partial_count": partial,
            "uncovered_count": uncovered,
            "change_points": change_points,
            "suggestions": suggestions[:30],
            "summary": str(parsed.get("summary") or "")[:1000],
            "note": "统计口径：本报告为 AI 静态语义评估，未真实运行代码。覆盖度 =（完全覆盖变更点数 + 部分覆盖变更点数×0.5）/ 变更点总数。"
                    "变更点由 AI 从 PR diff 中提取，判断存在主观性，结果供测试设计参考；超大 PR 的 diff 会被截断，可能影响完整性。",
        }
        logger.info(f"覆盖率评估完成：{total} 个变更点，覆盖度 {percent}%")
        return {"success": True, "message": f"评估完成，共识别 {total} 个变更点", "data": report}
    except json.JSONDecodeError as e:
        logger.error(f"覆盖率评估响应解析失败: {e}")
        return {"success": False, "message": "AI 返回的数据格式不正确，请重试或更换模型", "data": None}
    except AIServiceError as e:
        return {"success": False, "message": str(e), "data": None, "ai_error_status": e.http_status}
    except Exception as e:
        logger.error(f"覆盖率评估失败: {e}", exc_info=True)
        return {"success": False, "message": f"评估失败: {e}", "data": None}