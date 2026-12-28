# -*- coding: utf-8 -*-
"""
执行测试用例（端到端网页自动化）

用例管理里的用例步骤是自然语言（例如「打开登录页，输入账号密码后点击登录按钮」），
本服务负责把用例来源整理成统一的用例结构，再交给网页自动化引擎执行：
1. 合并两路来源：上传的用例表格（沿用「用例管理-导出」表头）+ 库内已存在的用例，
   两者同时提供时按用例ID / 用例名称取并集去重；
2. 交给 web_case_service 用浏览器逐条操作页面执行步骤，并回写执行结果。

接口用例的执行归接口管理平台，这里只跑端到端的测试用例，两者不再混在一起。
"""
import json
import logging
import re

from django.conf import settings
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from case_platform.models import TestCase
from case_platform.coverage_eval_service import parse_case_file

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "http://127.0.0.1:8000"
# 网页自动化默认打开的页面：平台自身登录页（/test_plat/login/ 是提交接口，不是页面）
DEFAULT_WEB_TARGET = DEFAULT_BASE_URL + "/test_plat/"
MAX_CASES = 200

# 上传表格里步骤按换行拆，库内步骤可能是 dict 的两种历史键名
STEP_TEXT_KEYS = ("action", "step_description", "step_text", "description", "text", "content")
STEP_EXPECT_KEYS = ("expected", "expected_result", "assert", "assert_result")


# ---------------------------------------------------------------- 步骤文本归一


def _step_text(item):
    """把一条步骤（可能是 dict 或字符串）统一成文本"""
    if isinstance(item, dict):
        for key in STEP_TEXT_KEYS:
            value = item.get(key)
            if value:
                return str(value)
        return json.dumps(item, ensure_ascii=False)
    return str(item or "")


def _step_expect(item):
    if isinstance(item, dict):
        for key in STEP_EXPECT_KEYS:
            value = item.get(key)
            if value:
                return str(value)
    return ""


def _assert_texts(raw):
    """把用例级预期结果（JSON 数组字符串或纯文本）拆成断言文本列表"""
    if not raw:
        return []
    if isinstance(raw, (list, tuple)):
        items = list(raw)
    else:
        text = str(raw).strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
        except (ValueError, TypeError):
            parsed = None
        if isinstance(parsed, list):
            items = parsed
        elif isinstance(parsed, dict):
            items = [parsed]
        else:
            return [seg.strip() for seg in re.split(r"[;\n；]+", text) if seg.strip()]
    result = []
    for item in items:
        if isinstance(item, dict):
            text = item.get("text") or item.get("assert") or item.get("expected_result")
            if text:
                result.append(str(text))
                continue
            field = item.get("field")
            operator = item.get("operator") or "=="
            if field:
                result.append(f"{field} {operator} {item.get('expected', '')}".rstrip())
        elif item:
            result.append(str(item))
    return [t.strip() for t in result if t and t.strip()]


# ---------------------------------------------------------------- 用例归一化

def _norm_db_case(case):
    """库内 TestCase -> 统一执行结构"""
    steps = []
    raw_steps = case.case_steps
    if isinstance(raw_steps, str):
        raw_steps = [seg for seg in re.split(r"\n+", raw_steps) if seg.strip()]
    if not isinstance(raw_steps, (list, tuple)):
        raw_steps = []
    for item in raw_steps:
        text = _step_text(item)
        if text.strip():
            steps.append({"text": text, "expect": _step_expect(item)})
    return {
        "case_id": str(case.case_id),
        "name": case.name,
        "model": case.case_model or "未分类",
        "source": "库内用例",
        "steps": steps,
        "asserts": _assert_texts(case.case_asserts),
        "db_id": case.case_id,
    }


def _norm_upload_case(row):
    """上传表格的一行 -> 统一执行结构"""
    steps = []
    for seg in re.split(r"\n+", str(row.get("steps") or "")):
        if seg.strip():
            steps.append({"text": seg.strip(), "expect": ""})
    case_id = str(row.get("case_id") or "").strip()
    return {
        "case_id": case_id,
        "name": str(row.get("name") or "").strip(),
        "model": str(row.get("model") or "未分类").strip() or "未分类",
        "source": "上传表格",
        "steps": steps,
        "asserts": _assert_texts(row.get("asserts")),
        "db_id": None,
    }


def merge_cases(db_cases, upload_rows):
    """库内用例 + 上传用例取并集，按用例ID 去重，无 ID 的按名称去重"""
    merged = []
    seen_ids = set()
    seen_names = set()

    for db_case in db_cases:
        case = _norm_db_case(db_case)
        key = case["case_id"]
        if key and key in seen_ids:
            continue
        if key:
            seen_ids.add(key)
        else:
            seen_names.add(case["name"])
        merged.append(case)

    for row in upload_rows:
        case = _norm_upload_case(row)
        key = case["case_id"]
        if key and key in seen_ids:
            continue
        if not key and case["name"] in seen_names:
            continue
        if key:
            seen_ids.add(key)
        else:
            seen_names.add(case["name"])
        merged.append(case)
    return merged


# ---------------------------------------------------------------- 视图

def run_case_view(request):
    """执行用例页面"""
    from ai_core import get_model_choices

    return render(request, "case_platform/run_case.html", {
        "default_base_url": DEFAULT_BASE_URL,
        "default_target_url": DEFAULT_WEB_TARGET,
        "ai_models": get_model_choices(),
    })


def _as_id_list(raw):
    try:
        ids = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    if not isinstance(ids, list):
        return []
    result = []
    for item in ids:
        text = str(item).strip()
        if text.isdigit() and text not in result:
            result.append(text)
    return result


# 本站在 settings.py 里整体关闭了 CsrfViewMiddleware，全站接口都用 csrf_exempt；
@csrf_exempt
@require_http_methods(["POST"])
def execute_case(request):
    """接收测试账号 + 上传的用例表格 + 勾选的库内用例，执行后返回逐条结果"""
    try:
        case_ids = _as_id_list(request.POST.get("case_ids"))
        upload_rows = []
        upload = request.FILES.get("case_file")
        if upload:
            try:
                upload_rows, _picked = parse_case_file(upload)
            except ValueError as e:
                return JsonResponse({"status": "failed", "message": str(e)}, status=400)
        if not case_ids and not upload_rows:
            return JsonResponse({"status": "failed", "message": "请先上传用例表格，或从现有用例中勾选"}, status=400)

        db_cases = []
        if case_ids:
            missing = [i for i in case_ids if not TestCase.objects.filter(case_id=i).exists()]
            if missing:
                return JsonResponse({"status": "failed",
                                     "message": f"用例 {'、'.join(missing[:5])} 已不存在，请重新勾选"}, status=400)
            db_cases = list(TestCase.objects.filter(case_id__in=case_ids))

        merged = merge_cases(db_cases, upload_rows)
        if len(merged) > MAX_CASES:
            return JsonResponse({"status": "failed",
                                 "message": f"一次最多执行 {MAX_CASES} 条用例，当前 {len(merged)} 条"}, status=400)

        base_url = request.POST.get("base_url") or DEFAULT_BASE_URL

        # 延迟导入：没装 Playwright 的环境里，页面本身仍可正常打开，只在点击执行时才会报错
        from case_platform.web_case_service import run_web_cases

        results, stat, note = run_web_cases(
            merged,
            base_url=base_url,
            model_id=(request.POST.get("model_id") or "").strip() or None,
            target_url=(request.POST.get("target_url") or "").strip(),
        )
        message = f"执行完成：通过 {stat['passed']} 条，失败 {stat['failed']} 条"
        if stat["skipped"]:
            message += f"，{stat['skipped']} 条未执行或无从验证"
        logger.info("网页自动化执行完成：%s", message)
        return JsonResponse({
            "status": "success", "message": message,
            "data": {"cases": results, "stat": stat, "login_note": note},
        })
    except Exception as e:
        # 完整堆栈只进日志；对外提示按调试开关区分，避免线上把内部细节透给前端
        logger.exception("执行用例失败")
        message = f"执行失败：{e}" if settings.DEBUG else "执行失败，请联系管理员并查看服务端日志"
        return JsonResponse({"status": "failed", "message": message}, status=500)
