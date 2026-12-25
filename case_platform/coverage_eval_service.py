# -*- coding: utf-8 -*-
"""测试用例代码覆盖率评估：解析"用例管理-导出"格式的表格 + 读取 PR 变更，AI 静态评估用例对 PR 代码的覆盖程度（不运行代码）"""
import json
import logging

from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from ai_core import (
    AI_MODEL_CONFIG,
    DEFAULT_MODEL_ID,
    AIServiceError,
    MAX_PR_URLS,
    chat,
    get_model_choices,
    pop_ai_error_status,
)
from ai_core.docs.web import fetch_pr_diffs

logger = logging.getLogger(__name__)

MAX_ROWS = 300                       # 解析用例行数上限
MAX_CASE_TEXT_CHARS = 20000          # 送入模型的用例文本上限
SUPPORTED_FILE_SUFFIX = (".xlsx", ".xlsm")

# 表头别名：与"用例管理"导出模板对齐，同时兼容常见同义写法
COLUMN_ALIASES = {
    "case_id": ["用例ID", "用例id", "用例编号", "编号", "ID", "id", "用例标识"],
    "name": ["用例名称", "用例标题", "标题", "名称", "测试用例名称", "测试用例标题"],
    "hoster_name": ["作者", "作者名称", "编写人", "作者姓名", "创建人", "设计人"],
    "tag": ["标签", "用例标签", "模块标签"],
    "model": ["模块", "所属模块", "用例模块", "功能模块", "所属功能"],
    "annotation": ["注释", "说明", "用例注释", "用例描述", "备注", "描述"],
    "case_setup": ["前置条件", "预置条件"],
    "case_teardown": ["后置条件", "后置步骤"],
    "steps": ["操作步骤", "步骤", "测试步骤", "操作步骤说明", "步骤说明"],
    "asserts": ["断言", "预期结果", "用例断言", "预期", "预期结果说明"],
}


def _cell_text(value):
    """把单元格值统一转为字符串（数字去掉多余的小数 .0）"""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def parse_case_file(file_obj):
    """
    解析上传的用例表格（沿用"用例管理-导出"生成的格式，第一行为表头）

    Returns:
        tuple: (用例行列表, 表头识别结果说明)
    Raises:
        ValueError: 文件格式不支持、缺少必要列或没有有效数据行
    """
    from io import BytesIO
    from openpyxl import load_workbook

    name = (getattr(file_obj, "name", "") or "").lower()
    if not name.endswith(SUPPORTED_FILE_SUFFIX):
        raise ValueError("请上传 .xlsx 格式的表格文件（使用用例管理页面的「导出」按钮生成）")

    try:
        wb = load_workbook(BytesIO(file_obj.read()), read_only=True, data_only=True)
    except Exception:
        raise ValueError("表格无法读取，请确认文件未损坏且不是 CSV 格式")
    ws = wb.active
    rows = list(ws.iter_rows(values_only=True))
    wb.close()
    if len(rows) < 2:
        raise ValueError("表格中没有数据行，请先在用例管理中创建用例后导出")

    header = [_cell_text(c) for c in rows[0]]
    col_map = {}
    for key, aliases in COLUMN_ALIASES.items():
        for idx, title in enumerate(header):
            if title in aliases:
                col_map[key] = idx
                break
    if "name" not in col_map:
        raise ValueError("表格缺少「用例名称」列，请使用用例管理页面导出的表格格式。当前表头：" + "、".join(header[:12]))

    cases = []
    for row in rows[1:MAX_ROWS + 1]:
        cells = [_cell_text(c) for c in row]
        case = {}
        for key in COLUMN_ALIASES:
            idx = col_map.get(key)
            case[key] = cells[idx] if idx is not None and idx < len(cells) else ""
        if not case["name"]:
            continue
        cases.append(case)
    if not cases:
        raise ValueError("表格中没有包含「用例名称」的有效数据行")

    picked = "、".join(f"{COLUMN_ALIASES[k][0]}→{header[v]}" for k, v in sorted(col_map.items(), key=lambda kv: kv[1]))
    return cases, picked


def build_cases_text(cases):
    """把解析出的用例行组装成评估文本，返回 (文本, 参与评估的用例数)"""
    lines = []
    for case in cases:
        lines.append(
            f"用例 {case.get('case_id') or '-'}：{case.get('name')} | 模块：{case.get('model') or '未分类'} | "
            f"标签：{case.get('tag') or '无'} | 作者：{case.get('hoster_name') or '未知'} | "
            f"说明：{case.get('annotation') or '无'}"
        )
        if case.get("case_setup"):
            lines.append(f"  前置条件：{case['case_setup']}")
        if case.get("case_teardown"):
            lines.append(f"  后置条件：{case['case_teardown']}")
        steps = [s.strip() for s in (case.get("steps") or "").split("\n") if s.strip()]
        if steps:
            lines.append("  操作步骤：" + "；".join(steps))
        if case.get("asserts"):
            lines.append("  预期结果/断言：" + case["asserts"])
        if not steps and not case.get("asserts"):
            lines.append("  （该行未填写操作步骤与预期结果）")
    return "\n".join(lines)[:MAX_CASE_TEXT_CHARS], len(cases)


COVERAGE_EVAL_PROMPT = """
你是一名资深测试架构师。请评估以下测试用例对 PR 代码变更的覆盖程度。这是静态语义评估，不要假设代码被真实执行。

【测试用例内容】
{cases_text}

【PR 代码变更（diff）】
{pr_text}

评估要求：
1. 先从 PR diff 中提取有测试意义的变更点（新增/修改的接口、函数、关键逻辑分支、参数校验、异常处理、数据落库等），忽略纯格式调整、注释、重命名等无行为变化的改动
2. 逐个变更点判断现有用例是否覆盖：covered=用例明确验证了该变更的行为；partial=用例涉及相关功能但未验证变更的关键行为（如只测正常值未测新增校验）；uncovered=没有用例涉及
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
    """AI 静态评估用例对 PR 变更的覆盖程度，返回 {"success", "message", "data"}"""
    try:
        prompt = COVERAGE_EVAL_PROMPT.format(cases_text=cases_text, pr_text=pr_text)
        messages = [
            {"role": "system", "content": "你是专业的测试覆盖评估专家，擅长将测试用例与代码变更逐一匹配并给出严谨的覆盖判断"},
            {"role": "user", "content": prompt},
        ]
        raw, _truncated = chat(messages, model_id=model_id)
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
        logger.info(f"用例覆盖率评估完成：{total} 个变更点，覆盖度 {percent}%")
        return {"success": True, "message": f"评估完成，共识别 {total} 个变更点", "data": report}
    except json.JSONDecodeError as e:
        logger.error(f"用例覆盖率评估响应解析失败: {e}")
        return {"success": False, "message": "AI 返回的数据格式不正确，请重试或更换模型", "data": None}
    except AIServiceError as e:
        return {"success": False, "message": str(e), "data": None, "ai_error_status": e.http_status}
    except Exception as e:
        logger.error(f"用例覆盖率评估失败: {e}", exc_info=True)
        return {"success": False, "message": f"评估失败: {e}", "data": None}


def _as_url_list(raw):
    """把前端传来的地址列表 JSON 清洗为去重后的地址列表"""
    try:
        urls = json.loads(raw or "[]")
    except (TypeError, ValueError):
        urls = []
    if not isinstance(urls, list):
        return []
    result = []
    for u in urls:
        url = u.strip() if isinstance(u, str) else ""
        if url and url not in result:
            result.append(url)
    return result


def _fetch_grouped_pr_text(groups):
    """
    分组读取 PR 变更代码

    Args:
        groups (list): [(分组名称, 地址列表)]

    Returns:
        tuple: (带分组标题的 PR 文本, 带分组前缀的失败说明列表)
    """
    parts, failed_all = [], []
    for label, urls in groups:
        if not urls:
            continue
        text, failed = fetch_pr_diffs(urls)
        if text:
            parts.append(f"========== {label} PR ==========\n{text}")
        failed_all.extend(f"{label} PR {msg}" for msg in failed)
    return "\n\n".join(parts), failed_all


def case_coverage_eval_view(request):
    """测试用例代码覆盖率分析页面"""
    return render(request, "case_platform/case_coverage_eval.html",
                  context={"ai_models": get_model_choices(), "max_pr_urls": MAX_PR_URLS})


# 本项目在 settings.py 里整体注释掉了 CsrfViewMiddleware，全站接口都用 csrf_exempt 豁免；
# 若日后启用 CSRF 中间件，去掉这行并让前端带上 X-CSRFToken 头即可。
@csrf_exempt
@require_http_methods(["POST"])
def evaluate_case_coverage(request):
    """接收上传的用例表格 + 前端/后端 PR 地址，评估用例对 PR 代码变更的覆盖程度"""
    try:
        upload = request.FILES.get("case_file")
        if not upload:
            return JsonResponse({"status": "failed", "message": "请上传测试用例表格文件"}, status=400)
        frontend_urls = _as_url_list(request.POST.get("frontend_pr_urls"))
        backend_urls = _as_url_list(request.POST.get("backend_pr_urls"))
        if not frontend_urls and not backend_urls:
            return JsonResponse({"status": "failed", "message": "前端 PR 与后端 PR 至少填写一个"}, status=400)
        if len(frontend_urls) > MAX_PR_URLS:
            return JsonResponse({"status": "failed", "message": f"前端 PR 最多支持 {MAX_PR_URLS} 个地址"}, status=400)
        if len(backend_urls) > MAX_PR_URLS:
            return JsonResponse({"status": "failed", "message": f"后端 PR 最多支持 {MAX_PR_URLS} 个地址"}, status=400)
        model_id = (request.POST.get("model_id") or "").strip() or DEFAULT_MODEL_ID
        if model_id not in AI_MODEL_CONFIG:
            return JsonResponse({"status": "failed", "message": f"不支持的模型: {model_id}"}, status=400)

        try:
            cases, picked_columns = parse_case_file(upload)
        except ValueError as e:
            return JsonResponse({"status": "failed", "message": str(e)}, status=400)

        cases_text, case_count = build_cases_text(cases)
        groups = [("前端", frontend_urls), ("后端", backend_urls)]
        pr_text, pr_failed = _fetch_grouped_pr_text(groups)
        if not pr_text:
            return JsonResponse({"status": "failed", "message": "PR 均读取失败：" + "；".join(pr_failed)}, status=400)

        result = evaluate_coverage(cases_text, pr_text, model_id=model_id)
        if result["success"]:
            data = result["data"]
            data["case_count"] = case_count
            data["matched_columns"] = picked_columns
            data["pr_failed"] = pr_failed
            data["pr_scope"] = "、".join(
                f"{label} {len(urls)} 个" for label, urls in groups if urls
            )
            message = result["message"]
            if pr_failed:
                message += f"；其中 {len(pr_failed)} 个 PR 未能读取：" + "；".join(pr_failed)
            return JsonResponse({"status": "success", "message": message, "data": data})
        return JsonResponse({"status": "failed", "message": result["message"]},
                            status=pop_ai_error_status(result))
    except Exception as e:
        logger.error(f"用例覆盖率评估请求异常: {e}", exc_info=True)
        return JsonResponse({"status": "failed", "message": f"评估失败: {str(e)}"}, status=500)
