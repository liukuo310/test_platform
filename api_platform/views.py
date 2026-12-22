import json
import re
import time
import requests
from django.contrib.admin.templatetags.admin_list import result_list
from django.shortcuts import render
from django.http import HttpResponse, JsonResponse
from django.views.generic import View
from django.db import models, transaction
from django.db.models import Count, Q
from api_platform.models import Api, Case, ApiUsing, Task
from plat.models import User
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.core.paginator import Paginator, EmptyPage, PageNotAnInteger


en_map = {
            "1": "http://127.0.0.1:8000/",
            "2": "http://127.0.0.1:8000/",
            "3": "http://127.0.0.1:8000/",
        }


def api_main_view(request):
    """测试试图函数"""
    api_counts = Api.objects.aggregate(
        all_api_count=Count('id'),
        publish_api_count=Count('id', filter=Q(publish=True))
    )
    case_counts = Case.objects.aggregate(
        all_case_count=Count('id'),
        publish_case_count=Count('id', filter=Q(publish=True))
    )
    all_api_count = api_counts['all_api_count']
    all_case_count = case_counts['all_case_count']
    publish_api_count = api_counts['publish_api_count']
    publish_case_count = case_counts['publish_case_count']
    if not all_api_count:
        all_api_count = 10
    if not all_case_count:
        all_case_count = 10
    if not publish_api_count:
        publish_api_count = 5
    if not publish_case_count:
        publish_case_count = 5
    data = {
        "all_api_count": all_api_count,
        "all_case_count": all_case_count,
        "publish_api_count": publish_api_count,
        "publish_case_count": publish_case_count
    }
    return render(request, "api_platform/api_main.html", context=data)


@xframe_options_sameorigin
def api_manage_view(request):
    """接口管理页面"""
    return render(request, "api_platform/api_manage.html")


@xframe_options_sameorigin
def case_manage_view(request):
    """用例管理页面"""
    return render(request, "api_platform/case_manage.html")


@xframe_options_sameorigin
def ci_di(request):
    """持续集成界面"""
    # 任务运行时是按「模块/标签 精确等于」筛选用例的（见 run_task），
    # 所以可选项只能取用例表里已经存在的值：填错一个字符就一条用例都跑不到。
    modules = sorted({m for m in Case.objects.values_list("model", flat=True).distinct() if m})
    tags = sorted({t for t in Case.objects.values_list("tag", flat=True).distinct() if t})
    return render(request, "api_platform/ci_di.html",
                  context={"case_modules": modules, "case_tags": tags})


@xframe_options_sameorigin
def ai_api_complete_view(request):
    """AI 接口用例生成页面（含代码覆盖率分析）"""
    from ai_core import get_model_choices
    return render(request, "api_platform/ai_api_complete.html", context={"ai_models": get_model_choices()})


def generate_api_case(request):
    """AI 生成接口用例预览（不入库）"""
    from ai_core import (AI_MODEL_CONFIG, DEFAULT_MODEL_ID, MAX_LOCAL_DOC_FILES, MAX_PR_URLS,
                         MAX_REQUIREMENT_URLS, pop_ai_error_status)
    from ai_core.docs.local import as_local_doc_list
    from ai_core.docs.web import fetch_pr_diffs, fetch_requirement_docs
    from api_platform.ai_api_service import generate_api_cases
    if request.method != "POST":
        return JsonResponse({'message': '仅支持 POST 请求'}, status=405)
    try:
        data = json.loads(request.body)
        requirement_urls = [u.strip() for u in (data.get("requirement_urls") or []) if isinstance(u, str) and u.strip()]
        pr_urls = [u.strip() for u in (data.get("pr_urls") or []) if isinstance(u, str) and u.strip()]
        local_prd_docs = as_local_doc_list(data.get("local_prd_docs"))
        if not requirement_urls and not pr_urls and not local_prd_docs:
            return JsonResponse({'message': '请至少填写需求文档地址、上传本地 PRD 文档或填写 PR 地址中的一项'}, status=400)
        if len(requirement_urls) > MAX_REQUIREMENT_URLS:
            return JsonResponse({'message': f'最多支持 {MAX_REQUIREMENT_URLS} 个需求文档地址'}, status=400)
        if len(pr_urls) > MAX_PR_URLS:
            return JsonResponse({'message': f'最多支持 {MAX_PR_URLS} 个 PR 地址'}, status=400)
        if len(local_prd_docs) > MAX_LOCAL_DOC_FILES:
            return JsonResponse({'message': f'最多支持 {MAX_LOCAL_DOC_FILES} 个本地 PRD 文档'}, status=400)
        user_count = request.session.get("user_count")
        if not user_count:
            return JsonResponse({'message': '用户未登录'}, status=401)
        model_id = data.get("model_id") or DEFAULT_MODEL_ID
        if model_id not in AI_MODEL_CONFIG:
            return JsonResponse({'message': f'不支持的模型: {model_id}'}, status=400)
        requirement_text, doc_failed = ("", [])
        if requirement_urls:
            requirement_text, doc_failed = fetch_requirement_docs(requirement_urls)
        # 本地上传的 PRD 与在线需求文档同角色，并到需求文本里
        if local_prd_docs:
            local_prd_text = "\n\n".join(
                f"=== 本地 PRD 文档 {i}：{item['name']} ===\n{item['content']}"
                for i, item in enumerate(local_prd_docs, start=1)
            )
            requirement_text = f"{requirement_text}\n\n【以下为本地上传的 PRD 文档内容】\n{local_prd_text}" if requirement_text \
                else f"【以下为本地上传的 PRD 文档内容】\n{local_prd_text}"
        pr_text, pr_failed = ("", [])
        if pr_urls:
            pr_text, pr_failed = fetch_pr_diffs(pr_urls)
        if not requirement_text and not pr_text:
            if doc_failed and pr_failed:
                reason = '需求文档与 PR 均读取失败：' + '；'.join(doc_failed + pr_failed)
            elif doc_failed:
                reason = '需求文档均读取失败：' + '；'.join(doc_failed)
            elif pr_failed:
                reason = 'PR 均读取失败：' + '；'.join(pr_failed)
            else:
                reason = '未取到可分析的内容，请检查需求文档地址或 PR 地址是否可访问'
            return JsonResponse({'message': reason}, status=400)
        apis = list(Api.objects.all().order_by("id")[:100])
        result = generate_api_cases(requirement_text, pr_text, apis, model_id=model_id)
        if result["success"]:
            message = result["message"]
            if doc_failed:
                message += f"；其中 {len(doc_failed)} 个需求文档未能读取：" + '；'.join(doc_failed)
            if pr_failed:
                message += f"；其中 {len(pr_failed)} 个 PR 未能读取：" + '；'.join(pr_failed)
            return JsonResponse({'status': 'success', 'message': message, 'data': result['data']}, status=200)
        return JsonResponse({'status': 'failed', 'message': result['message']},
                            status=pop_ai_error_status(result))
    except json.JSONDecodeError:
        return JsonResponse({'message': 'Invalid JSON format'}, status=400)
    except Exception as e:
        return JsonResponse({'message': f'生成失败: {str(e)}'}, status=500)


def _has_scene_suffix(name):
    """接口名是否带场景后缀（如「用户登录（错误密码1）」），带后缀的不适合做通用接口名"""
    return '（' in name or '(' in name


def import_api_cases(request):
    """把确认后的 AI 接口用例导入用例库（Case + ApiUsing，建议接口自动登记）"""
    if request.method != "POST":
        return JsonResponse({'message': '仅支持 POST 请求'}, status=405)
    try:
        data = json.loads(request.body)
        cases = data.get("cases") or []
        if not isinstance(cases, list) or not cases:
            return JsonResponse({'message': '没有可导入的用例'}, status=400)
        user_count = request.session.get("user_count")
        if not user_count:
            return JsonResponse({'message': '用户未登录'}, status=401)
        user_name = User.objects.get(count=user_count).name
        # 先按 方法+地址 汇总建议接口：接口是通用的，名称优先用不带场景后缀的功能名
        # （「用户登录」优于「用户登录（错误密码1）」），入参取第一条有内容的示例即可
        suggested = {}
        for case_data in cases:
            for step in case_data.get("steps") or []:
                raw = (step.get("api_path") or "").strip().strip('/')
                if not raw:
                    continue
                key = (step.get("method") or "GET").strip().upper() + "|" + raw
                info = suggested.setdefault(key, {"name": "", "params": {}, "headers": {}, "body": {}})
                cand = (step.get("api_name") or "").strip()
                name_picked = False
                if cand and (not info["name"] or (_has_scene_suffix(info["name"]) and not _has_scene_suffix(cand))):
                    info["name"] = cand
                    name_picked = True
                for field in ("params", "headers", "body"):
                    val = step.get(field)
                    if not isinstance(val, dict) or not val:
                        continue
                    # 名称被更新时一并采用该步骤的入参，让接口名与示例入参来自同一条通用步骤
                    if name_picked or not info[field]:
                        info[field] = val
        created, skipped_steps, unpublished = 0, 0, set()
        # 整批用例与接口、步骤明细在同一事务内写入：任何一步失败就整单回滚，
        # 不会留下「导入失败但已经建了一半用例」的脏数据。
        with transaction.atomic():
            for case_data in cases:
                name = (case_data.get("name") or "").strip()
                if not name:
                    continue
                case = Case.objects.create(
                    name=name[:60],
                    hoster_name=user_name,
                    # AI 生成的用例直接置为已发布，用例可以立刻被使用，
                    # 不需要用户再逐条点发布；手工新建的用例仍保持未发布。
                    publish=True,
                    api_ids=[],
                    annotation=(case_data.get("annotation") or "")[:60],
                    model=(case_data.get("model") or "")[:60],
                    tag=(case_data.get("tag") or "")[:60],
                )
                using_ids = []
                for step in case_data.get("steps") or []:
                    try:
                        api_id = int(step.get("api_id") or 0)
                    except (TypeError, ValueError):
                        api_id = 0
                    api = Api.objects.filter(id=api_id).first()
                    if not api:
                        # 没带接口编号：可能是 AI 建议的新接口。平台理念是「用例使用接口」，
                        # 同一个方法+地址就是一个通用接口，怎么调用由用例里的入参决定，
                        # 所以先按 地址+方式 查已有接口直接复用，确实没有才登记，避免重复。
                        raw_path = (step.get("api_path") or "").strip().strip('/')
                        if not raw_path:
                            skipped_steps += 1
                            continue
                        method = (step.get("method") or "GET").strip().upper()
                        # 与执行器的地址拼接规则对齐：域名以 / 结尾 + 路径不以 / 开头且以 / 结尾
                        api_path = f"{raw_path}/"[:60]
                        api = Api.objects.filter(api_path=api_path, method__iexact=method).first()
                        if not api:
                            info = suggested.get(method + "|" + raw_path, {})
                            api = Api.objects.create(
                                name=(info.get("name") or raw_path)[:60],
                                hoster_name=user_name,
                                base_url="http://127.0.0.1:8000/",
                                api_path=api_path,
                                method=method,
                                headers=info.get("headers") or {},
                                body=info.get("body") or {},
                                params=info.get("params") or {},
                                desc="AI生成用例时自动登记",
                                # AI 登记的接口直接已发布，用例才能立刻用起来；
                                # 用例选接口时只列已发布接口，未发布会挑不到。
                                publish=True,
                            )
                    using = ApiUsing.objects.create(
                        case_id=case,
                        api_id=str(api.id),
                        hoster_name=user_name,
                        params=step.get("params") or {},
                        headers=step.get("headers") or {},
                        body=step.get("body") or {},
                        method=step.get("method") or api.method or "GET",
                        assert_result=(step.get("assert_result") or "")[:60],
                        globla_values="",
                    )
                    using_ids.append(using.id)
                    if not api.publish:
                        # 复用了用户手工建的未发布接口：用例虽然建好了，
                        # 但用例选接口时只列已发布接口，需要提示用户去发布。
                        unpublished.add(api.name or api.api_path)
                case.api_ids = using_ids
                case.save()
                created += 1
        message = f'成功导入 {created} 个接口用例'
        if skipped_steps:
            message += f'，{skipped_steps} 个步骤因缺少接口地址被跳过'
        if unpublished:
            message += (f'，其中 {len(unpublished)} 个接口尚未发布，'
                        f'发布后用例才能选用它们：{"、".join(sorted(unpublished)[:3])}')
        return JsonResponse({'status': 'success', 'message': message, 'created': created}, status=201)
    except json.JSONDecodeError:
        return JsonResponse({'message': 'Invalid JSON format'}, status=400)
    except User.DoesNotExist:
        return JsonResponse({'message': '用户不存在'}, status=404)
    except Exception as e:
        return JsonResponse({'message': f'导入失败: {str(e)}'}, status=500)


def create_suggested_api(request):
    """把 AI 建议的新接口登记到接口管理（AI 来源直接已发布，配套用例可立刻使用）"""
    if request.method != "POST":
        return JsonResponse({'message': '仅支持 POST 请求'}, status=405)

    def as_dict(val):
        if isinstance(val, dict):
            return val
        if isinstance(val, str) and val.strip():
            try:
                parsed = json.loads(val)
                return parsed if isinstance(parsed, dict) else {}
            except json.JSONDecodeError:
                return {}
        return {}

    try:
        data = json.loads(request.body)
        api_path = (data.get("api_path") or "").strip().strip('/')
        if not api_path:
            return JsonResponse({'status': 'failed', 'message': '该建议接口缺少接口地址，无法生成'}, status=400)
        user_count = request.session.get("user_count")
        if not user_count:
            return JsonResponse({'message': '用户未登录'}, status=401)
        user_name = User.objects.get(count=user_count).name
        method = (data.get("method") or "GET").strip().upper()
        if method not in ("GET", "POST", "PUT", "DELETE", "PATCH"):
            return JsonResponse({'status': 'failed', 'message': f'不支持的请求方式: {method}'}, status=400)
        # 与执行器的地址拼接规则对齐：域名以 / 结尾 + 路径不以 / 开头且以 / 结尾
        api_path = f"{api_path}/"[:60]
        exist = Api.objects.filter(api_path=api_path, method=method).first()
        if exist:
            tip = '' if exist.publish else '（该接口当前未发布，发布后用例才能选用）'
            return JsonResponse({'status': 'success',
                                 'message': f'接口「{exist.name}」已存在，无需重复生成{tip}',
                                 'api_id': exist.id, 'existed': True}, status=200)
        api = Api.objects.create(
            name=(data.get("api_name") or api_path)[:60],
            hoster_name=user_name,
            base_url="http://127.0.0.1:8000/",
            api_path=api_path,
            method=method,
            headers=as_dict(data.get("headers")),
            body=as_dict(data.get("body")),
            params=as_dict(data.get("params")),
            desc="AI 接口用例生成时建议的新接口",
            # AI 生成的接口直接已发布，配套用例可以立刻使用
            publish=True,
        )
        return JsonResponse({'status': 'success', 'message': f'接口「{api.name}」已生成',
                             'api_id': api.id}, status=201)
    except json.JSONDecodeError:
        return JsonResponse({'message': 'Invalid JSON format'}, status=400)
    except User.DoesNotExist:
        return JsonResponse({'message': '用户不存在'}, status=404)
    except Exception as e:
        return JsonResponse({'status': 'failed', 'message': f'接口生成失败: {str(e)}'}, status=500)


@xframe_options_sameorigin
def coverage_eval_view(request):
    """代码覆盖率评估页面：选用接口用例 + PR 的静态语义覆盖评估"""
    from ai_core import get_model_choices
    return render(request, "api_platform/coverage_eval.html", context={"ai_models": get_model_choices()})


def eval_case_options(request):
    """覆盖率评估页用例选择栏数据：用例列表 + 标签/作者/模块筛选项"""
    cases = list(Case.objects.all().order_by("id")[:200])
    tags, authors, modules = set(), set(), set()
    for c in cases:
        if c.tag:
            tags.add(c.tag)
        if c.hoster_name:
            authors.add(c.hoster_name)
        if c.model:
            modules.add(c.model)
    return JsonResponse({'status': 'success', 'data': {
        'cases': [{'id': c.id, 'name': c.name, 'hoster_name': c.hoster_name, 'model': c.model,
                   'tag': c.tag, 'publish': c.publish, 'annotation': c.annotation} for c in cases],
        'tags': sorted(tags),
        'authors': sorted(authors),
        'modules': sorted(modules),
    }})


def evaluate_coverage(request):
    """评估所选接口测试用例对 PR 内代码变更的覆盖程度（AI 静态语义评估，不运行代码）"""
    from ai_core import AI_MODEL_CONFIG, DEFAULT_MODEL_ID, MAX_PR_URLS, pop_ai_error_status
    from ai_core.docs.web import fetch_pr_diffs
    from api_platform.coverage_eval_service import build_cases_text, evaluate_coverage as run_eval
    if request.method != "POST":
        return JsonResponse({'message': '仅支持 POST 请求'}, status=405)
    try:
        data = json.loads(request.body)
        if not request.session.get("user_count"):
            return JsonResponse({'message': '用户未登录'}, status=401)
        raw_ids = data.get("case_ids") or []
        if not isinstance(raw_ids, list) or not raw_ids:
            return JsonResponse({'message': '请至少选择一条接口用例'}, status=400)
        try:
            case_ids = [int(i) for i in raw_ids]
        except (TypeError, ValueError):
            return JsonResponse({'message': '用例 ID 格式不正确'}, status=400)
        pr_urls = [u.strip() for u in (data.get("pr_urls") or []) if isinstance(u, str) and u.strip()]
        if not pr_urls:
            return JsonResponse({'message': '请至少填写一个 PR 地址'}, status=400)
        if len(pr_urls) > MAX_PR_URLS:
            return JsonResponse({'message': f'最多支持 {MAX_PR_URLS} 个 PR 地址'}, status=400)
        model_id = data.get("model_id") or DEFAULT_MODEL_ID
        if model_id not in AI_MODEL_CONFIG:
            return JsonResponse({'message': f'不支持的模型: {model_id}'}, status=400)
        try:
            cases_text, case_count = build_cases_text(case_ids)
        except ValueError as e:
            return JsonResponse({'message': str(e)}, status=400)
        pr_text, pr_failed = fetch_pr_diffs(pr_urls)
        if not pr_text:
            return JsonResponse({'message': 'PR 均读取失败：' + '；'.join(pr_failed)}, status=400)
        result = run_eval(cases_text, pr_text, model_id=model_id)
        if result["success"]:
            data = result["data"]
            data["case_count"] = case_count
            data["pr_failed"] = pr_failed
            message = result["message"]
            if pr_failed:
                message += f"；其中 {len(pr_failed)} 个 PR 未能读取：" + '；'.join(pr_failed)
            return JsonResponse({'status': 'success', 'message': message, 'data': data}, status=200)
        return JsonResponse({'status': 'failed', 'message': result['message']},
                            status=pop_ai_error_status(result))
    except json.JSONDecodeError:
        return JsonResponse({'message': 'Invalid JSON format'}, status=400)
    except Exception as e:
        return JsonResponse({'message': f'评估失败: {str(e)}'}, status=500)


def create_api(request):
    """创建接口"""
    try:
        # 查看请求携带的cookies
        data = json.loads(request.body)
        acount = request.session.get("user_count")
        if acount is None:
            return JsonResponse({'message': '登录已失效，请重新登录'}, status=401)
        user_name = User.objects.get(count=acount).name
        api_hoster = user_name
        api_name = data.get("api_name")
        api_url = data.get("api_url")
        api_path = data.get("api_path")
        api_method = data.get("api_method", "GET")
        api_header = data.get("api_header")
        api_body = data.get("api_body")
        api_params = data.get("api_params")
        api_desc = data.get("api_desc")
        # 接口唯一性按"方法 + 路径"判定：同一方法同一路径就是同一个接口，
        # 域名/请求头/入参不同也不能再建第二条，否则接口列表会出现重复项。
        if Api.objects.filter(api_path=api_path, method__iexact=api_method).exists():
            return JsonResponse({
                'status': 'failed',
                'message': f'接口已存在（{api_method} {api_path}），请直接编辑已有接口，或在用例中通过不同入参复用该接口',
            }, status=400)
        overlong = _overlong_items(Api, [
            ("name", "接口名称", api_name, "api_name"),
            ("base_url", "域名", api_url, "api_url"),
            ("api_path", "接口地址", api_path, "api_path"),
            ("method", "请求方式", api_method, "api_method"),
            ("desc", "接口注释", api_desc, "api_desc"),
        ])
        if overlong:
            return _overflow_response(overlong, "接口")
        api = Api(
            name=api_name,
            hoster_name=api_hoster,
            base_url=api_url,
            api_path=api_path,
            method=api_method,
            headers=api_header,
            body=api_body,
            params=api_params,
            desc=api_desc,
            publish=False  # 默认不发布
        )
        api.save()
        return JsonResponse({'message': 'Create API successfully'}, status=201)
    except json.JSONDecodeError:
        return JsonResponse({'message': 'Invalid JSON format'}, status=400)
    except User.DoesNotExist:
        return JsonResponse({'message': '账号不存在，请重新登录'}, status=401)
    except Exception as e:
        return JsonResponse({'message': str(e)}, status=500)


def update_api(request):
    """更新接口"""
    try:
        data = json.loads(request.body)
    except json.JSONDecodeError:
        return JsonResponse({'message': 'Invalid JSON format'}, status=400)
    api_id = data.get("api_id")
    update_type = data.get("update_type")
    if not api_id:
        return JsonResponse({'message': 'Invalid API ID'}, status=400)
    try:
        api_data = Api.objects.get(id=api_id)
    except Api.DoesNotExist:
        return JsonResponse({'message': 'API not found'}, status=404)
    if update_type:  # 传发布状态时仅更新发布状态
        api_data.publish = not api_data.publish
        api_data.save()
        return JsonResponse({'message': "Update API successfully", "data": api_data.to_dict()}, status=200)

    # 只覆盖本次真正提交上来的字段。编辑弹窗并未展示"接口入参"，
    # 之前无条件赋值会把没提交的字段（尤其是 params）直接清空。
    submitted = {
        "name": data.get("api_name"),
        "base_url": data.get("api_url"),
        "api_path": data.get("api_path"),
        "method": data.get("api_method"),
        "desc": data.get("api_desc"),
    }
    for field_name, value in submitted.items():
        if value is not None:
            setattr(api_data, field_name, value)
    # JSON 字段同样要求前端显式提交，否则保持原值不变
    for field_name, key in (("headers", "api_header"), ("body", "api_body"), ("params", "api_params")):
        if key in data and data[key] is not None:
            setattr(api_data, field_name, data[key])

    overlong = _overlong_items(Api, [
        ("name", "接口名称", api_data.name, "api_name"),
        ("base_url", "域名", api_data.base_url, "api_url"),
        ("api_path", "接口地址", api_data.api_path, "api_path"),
        ("method", "请求方式", api_data.method, "api_method"),
        ("desc", "接口注释", api_data.desc, "api_desc"),
    ])
    if overlong:
        return _overflow_response(overlong, "接口")
    # 改完仍要保证"方法 + 路径"唯一（排除自己）
    if Api.objects.filter(api_path=api_data.api_path,
                          method__iexact=api_data.method).exclude(id=api_data.id).exists():
        return JsonResponse({
            'status': 'failed',
            'message': f'接口已存在（{api_data.method} {api_data.api_path}），不能改成和另一个接口重复',
        }, status=400)
    api_data.save()
    return JsonResponse({'message': "Update API successfully", "data": api_data.to_dict()}, status=200)


@csrf_exempt
def get_api(request):
    """获取接口"""
    try:
        query_params = json.loads(request.body)
    except json.JSONDecodeError:
        return JsonResponse({'message': 'Invalid JSON format'}, status=400)
    page = _safe_positive_int(query_params.get("page", 1), 1)      # 不传或非法时回到第 1 页
    page_size = _safe_positive_int(query_params.get("page_size", 10), 10)
    # 初始化查询集
    apis = Api.objects.all()
    # 与一键删除共用同一个过滤器，保证列表显示范围与删除范围完全一致
    query = _build_query(Api, query_params, skip_keys=("page", "page_size", "query_type"))
    query_type = query_params.get("query_type")
    if query_type == "using":
        apis = apis.filter(publish=True)
    apis_query = apis.filter(query).order_by('-id')
    if not apis_query:
        # 查无结果是正常情况（例如刚把当前查询结果删完），返回空列表而不是 404，
        # 否则前端会把它当成"查询失败"弹错误提示。
        return JsonResponse({
            'data': [],
            'pagination': {
                'current_page': 1, 'page_size': page_size, 'total_count': 0, 'total_pages': 1,
                'has_next': False, 'has_previous': False, 'next_page': None, 'previous_page': None
            }
        }, status=200)
    paginator = Paginator(apis_query, page_size)
    try:
        paginated_apis = paginator.page(page)
    except PageNotAnInteger:
        paginated_apis = paginator.page(1)
    except EmptyPage:
        paginated_apis = paginator.page(paginator.num_pages)
        page = paginator.num_pages
    # 将查询结果转换为字典列表
    data_list = []
    for api in paginated_apis:
        api_dict = api.to_dict()
        api_dict['id'] = api.id  # 手动添加ID字段
        data_list.append(api_dict)
    # 返回分页数据
    data = {
        "data": data_list,
        "pagination": {
            "current_page": page,
            "page_size": page_size,
            "total_count": paginator.count,
            "total_pages": paginator.num_pages,
            "has_next": paginated_apis.has_next(),
            "has_previous": paginated_apis.has_previous(),
            "next_page": paginated_apis.next_page_number() if paginated_apis.has_next() else None,
            "previous_page": paginated_apis.previous_page_number() if paginated_apis.has_previous() else None
        }
    }
    return JsonResponse(data, status=200)


def delete_api(request):
    """删除接口"""
    try:
        query_params = json.loads(request.body)
        api_id = query_params.get("api_id")
        if not api_id:
            return JsonResponse({'message': 'Invalid API ID'}, status=400)
        try:
            api = Api.objects.get(id=api_id)
        except Api.DoesNotExist:
            return JsonResponse({'message': 'API not found'}, status=404)
        # 接口被用例引用时不能直接删：用例里的关联关系不是外键，
        # 删掉接口后用例运行时会在"接口不存在"上直接报错。
        if _referenced_api_ids([api_id]):
            using_cases = Case.objects.filter(
                id__in=ApiUsing.objects.filter(api_id=str(api_id)).values_list("case_id", flat=True)
            ).order_by("-id")
            names = "、".join(f"「{c.name}」" for c in using_cases[:3])
            more = f" 等 {using_cases.count()} 个用例" if using_cases.count() > 3 else ""
            return JsonResponse({
                'status': 'failed',
                'message': f'该接口正在被用例使用：{names}{more}。请先在用例中移除对该接口的引用，或删除相应用例后再删除接口。',
            }, status=400)
        api.delete()
        return JsonResponse({'message': 'Delete API successfully'}, status=200)
    except json.JSONDecodeError:
        return JsonResponse({'message': 'Invalid JSON format'}, status=400)
    except Exception as e:
        return JsonResponse({'message': str(e)}, status=500)


def _overlong_items(model, specs):
    """按模型字段定义校验文本长度，返回超长清单（不裁剪、不改数据）。

    specs: [(模型字段名, 中文标签, 提交值, 前端表单字段名), ...]
    与用例平台同一口径：超长不入库，把清单返回给前端统一提示并标红，
    避免 MySQL 直接抛 DataError(1406) 变成看不懂的 500。
    """
    field_map = {field.name: field for field in model._meta.get_fields()}
    overflow = []
    for field_name, label, value, form_field in specs:
        limit = getattr(field_map.get(field_name), 'max_length', None)
        if not limit or value is None or value == '':
            continue
        # JSON 字段（请求头/请求体/入参）不按文本长度卡
        if isinstance(value, (list, dict, bool, int, float)):
            continue
        text = str(value)
        if len(text) > limit:
            overflow.append({
                'field': form_field,
                'label': label,
                'length': len(text),
                'limit': limit,
            })
    return overflow


def _overflow_response(overflow, where='当前内容'):
    """超长统一提示：只点出第一处，其余数量概括说明"""
    first = overflow[0]
    message = (
        f"内容超出长度限制：{where}的「{first['label']}」现有 {first['length']} 字，"
        f"最多 {first['limit']} 字"
    )
    if len(overflow) > 1:
        message += f"；共 {len(overflow)} 处超长，已全部在页面上标红，请改短后重新提交"
    else:
        message += "，请改短后重新提交"
    return JsonResponse({
        'status': 'failed',
        'message': message,
        'data': {'overflow': overflow},
    }, status=400)


def _safe_positive_int(value, default):
    """分页参数容错：非法或小于 1 时回落到默认值，避免 int() 抛异常变成 500"""
    try:
        num = int(value)
    except (TypeError, ValueError):
        return default
    return num if num >= 1 else default


def _build_query(model, data, skip_keys=()):
    """按模型上真实存在的字段做模糊匹配，构造查询条件。

    列表查询与一键删除共用本函数，保证「删掉的」和「页面上看到的」永远是同一批数据。
    之前删除侧只认文本字段、把请求头/请求体等 JSON 字段条件整段丢掉，
    出现过「列表显示 1 条、一键删除删掉 6 条」的误删。
    分页参数、以及模型上不存在的字段一律忽略。
    """
    query = Q()
    field_map = {
        field.name: field for field in model._meta.fields
        if isinstance(field, (models.CharField, models.TextField, models.JSONField))
    }
    for key, value in data.items():
        if not value or key in skip_keys or key not in field_map:
            continue
        query &= Q(**{f"{key}__icontains": value})
    return query


def _referenced_api_ids(api_ids):
    """返回其中被用例步骤引用的接口 id，这些接口不能删，否则用例运行时会找不到接口"""
    if not api_ids:
        return set()
    used = ApiUsing.objects.filter(api_id__in=[str(i) for i in api_ids]).values_list("api_id", flat=True)
    return {int(x) for x in used if str(x).isdigit()}


def batch_delete_api(request):
    """按当前查询条件批量删除接口（与列表查询同一口径，跳过被用例引用的接口）"""
    try:
        data = json.loads(request.body) if request.body else {}
    except json.JSONDecodeError:
        return JsonResponse({'message': 'Invalid JSON format'}, status=400)

    matched = list(Api.objects.filter(_build_query(Api, data)).values_list("id", flat=True))
    if not matched:
        return JsonResponse({'status': 'failed', 'message': '当前没有查询结果，无法删除'}, status=400)
    referenced = _referenced_api_ids(matched)
    deletable = [i for i in matched if i not in referenced]
    if not deletable:
        return JsonResponse({'status': 'failed',
                             'message': f'当前查询结果的 {len(matched)} 个接口都已被用例引用，请先删除相关用例后再删接口'},
                            status=400)
    Api.objects.filter(id__in=deletable).delete()
    message = f'已删除 {len(deletable)} 个接口'
    if referenced:
        message += f'，{len(referenced)} 个接口因被用例引用已跳过'
    return JsonResponse({'status': 'success', 'message': message, 'deleted_count': len(deletable)})


def _case_text_specs(data, case_name=None):
    """把前端提交的用例文本字段整理成长度校验用的清单"""
    return [
        ("name", "用例名称", data.get("case_name"), "case_name"),
        ("annotation", "用例描述", data.get("case_desc"), "case_desc"),
        ("model", "模块", data.get("case_model"), "case_model"),
        ("tag", "标签", data.get("case_tag"), "case_tag"),
    ]


def _using_overlong(api_list):
    """校验用例步骤里接口断言等文本字段长度，超长项带上步骤序号方便前端定位"""
    field_map = {field.name: field for field in ApiUsing._meta.get_fields()}
    overflow = []
    for index, item in enumerate(api_list or []):
        if not isinstance(item, dict):
            continue
        for field_name, label, form_field in (
                ("assert_result", "断言规则", "assert_result"),
                ("globla_values", "全局变量", "globla_values"),
                ("method", "请求方式", "method"),
                ("api_id", "接口编号", "api_id"),
        ):
            limit = getattr(field_map.get(field_name), 'max_length', None)
            value = item.get(form_field)
            if not limit or value is None or value == '' or isinstance(value, (list, dict, bool, int, float)):
                continue
            text = str(value)
            if len(text) > limit:
                overflow.append({
                    'field': form_field,
                    'label': f'第 {index + 1} 步 · {label}',
                    'length': len(text),
                    'limit': limit,
                    'step_index': index,
                })
    return overflow


def _apply_using_rows(case, api_list, api_using_ids_list, user_name):
    """同步用例下的接口明细（须在事务内调用）"""
    old_api_using_id_list = list(ApiUsing.objects.filter(case_id=case).values_list("id", flat=True))
    for index, new_api_data in enumerate(api_list or []):
        api_using_id = new_api_data.get("api_using_id", 0)
        api_id = new_api_data.get("api_id")
        if api_using_id == 0:  # 0为没有，没有则创建
            new_api_using = ApiUsing.objects.create(
                case_id=case,
                api_id=api_id,
                hoster_name=user_name,
                params=new_api_data.get("params", ""),
                headers=new_api_data.get("headers", ""),
                body=new_api_data.get("body", ""),
                method=new_api_data.get("method", "GET"),
                assert_result=new_api_data.get("assert_result", ""),
                globla_values=new_api_data.get("globla_values", ""),
            )
            api_using_ids_list[index] = new_api_using.id
        else:  # 存在则更新
            api_using_old = ApiUsing.objects.get(id=api_using_id)
            for key, value in new_api_data.items():
                if key == "api_id" or key == "api_using_id":
                    continue
                if hasattr(api_using_old, key):
                    setattr(api_using_old, key, value)
            api_using_old.save()
            if api_using_id in old_api_using_id_list:
                old_api_using_id_list.remove(api_using_id)
    for old_api_using_id in old_api_using_id_list:  # 更新需要删除的接口数据
        ApiUsing.objects.filter(id=old_api_using_id).delete()


def update_case(request):
    """修改用例"""
    try:
        data = json.loads(request.body)
    except json.JSONDecodeError:
        return JsonResponse({'message': 'Invalid JSON format'}, status=400)
    update_type = data.get("update_type")
    case_id = data.get("case_id")
    if not case_id:
        return JsonResponse({'message': 'Invalid Case ID'}, status=400)
    try:
        case = Case.objects.get(id=case_id)
    except (Case.DoesNotExist, ValueError):
        return JsonResponse({'message': 'Case not found'}, status=404)
    if update_type == "publish":
        case.publish = data.get("case_publish")
        case.save()
        return JsonResponse({'message': "Update Case successfully"}, status=200)

    acount = request.session.get("user_count")
    if acount is None:
        return JsonResponse({'message': '登录已失效，请重新登录'}, status=401)
    try:
        user_name = User.objects.get(count=acount).name
    except User.DoesNotExist:
        return JsonResponse({'message': '账号不存在，请重新登录'}, status=401)

    new_api_list = data.get("api_data_list") or []
    api_using_ids_list = data.get("api_using_ids") or []

    # 先校验长度，超长就整单不保存，避免明细改了一半主记录写不进去
    overlong = _overlong_items(Case, _case_text_specs(data)) + _using_overlong(new_api_list)
    if overlong:
        return _overflow_response(overlong, f"用例「{(case.name or '')[:20]}」")

    try:
        # 主记录与明细要么一起改成功，要么整体回滚，不留半套步骤
        with transaction.atomic():
            case.name = data.get("case_name")
            case.publish = data.get("case_publish")
            case.annotation = data.get("case_desc")
            case.model = data.get("case_model", "")
            case.tag = data.get("case_tag", "")
            _apply_using_rows(case, new_api_list, api_using_ids_list, user_name)
            case.api_ids = api_using_ids_list
            case.save()
        return JsonResponse({'message': 'Update Case successfully'}, status=200)
    except Case.DoesNotExist:
        return JsonResponse({'message': 'Case not found'}, status=404)
    except Exception as e:
        return JsonResponse({'message': str(e)}, status=500)


def get_case(request):
    """查询用例"""
    try:
        query_params = json.loads(request.body)
        page = _safe_positive_int(query_params.get("page", 1), 1)  # 不传或非法值时回到第 1 页
        page_size = _safe_positive_int(query_params.get("page_size", 10), 10)
        cases = Case.objects.all()
        # 与一键删除共用同一套过滤规则，保证"看到的"和"删掉的"是同一批
        query = _build_query(Case, query_params, skip_keys=("page", "page_size"))
        cases_ = cases.filter(query).order_by('-id')
        if not cases_:
            # 查无结果是正常情况（例如刚把当前查询结果删完），返回空列表而不是 404，
            # 否则前端会把它当成"查询失败"弹错误提示。
            return JsonResponse({
                'data': [],
                'pagination': {
                    'current_page': 1, 'page_size': page_size, 'total_count': 0, 'total_pages': 1,
                    'has_next': False, 'has_previous': False, 'next_page': None, 'previous_page': None
                }
            }, status=200)
        paginator = Paginator(cases_, page_size)
        try:
            paginated_cases = paginator.page(page)
        except PageNotAnInteger:
            paginated_cases = paginator.page(1)
        except EmptyPage:
            paginated_cases = paginator.page(paginator.num_pages)
            page = paginator.num_pages
        data_list = []
        for case in paginated_cases:
            api_dict = case.to_dict()
            api_dict['id'] = case.id  # 手动添加ID字段
            data_list.append(api_dict)
        data = {
            "data": data_list,
            "pagination": {
                "current_page": page,
                "page_size": page_size,
                "total_count": paginator.count,
                "total_pages": paginator.num_pages,
                "has_next": paginated_cases.has_next(),
                "has_previous": paginated_cases.has_previous(),
                "next_page": paginated_cases.next_page_number() if paginated_cases.has_next() else None,
                "previous_page": paginated_cases.previous_page_number() if paginated_cases.has_previous() else None
            }
        }
        return JsonResponse(data, status=200)
    except Case.DoesNotExist:
        return JsonResponse({'message': 'Case not found'}, status=404)
    except json.JSONDecodeError:
        return JsonResponse({'message': 'Invalid JSON format'}, status=400)
    except Exception as e:
        return JsonResponse({'message': str(e)}, status=500)


def create_case(request):
    """创建用例"""
    try:
        data = json.loads(request.body)
    except json.JSONDecodeError:
        return JsonResponse({'message': 'Invalid JSON format'}, status=400)
    acount = request.session.get("user_count")
    if acount is None:
        return JsonResponse({'message': '登录已失效，请重新登录'}, status=401)
    try:
        user_name = User.objects.get(count=acount).name
    except User.DoesNotExist:
        return JsonResponse({'message': '账号不存在，请重新登录'}, status=401)
    api_id_list = []
    case_name = data.get("case_name")
    case_desc = data.get("case_desc")
    if not case_name:
        return JsonResponse({'message': 'Invalid Case Name'}, status=400)
    if not case_desc:
        return JsonResponse({'message': 'Invalid Case Desc'}, status=400)
    api_data_list = data.get("api_data_list")
    # 先整体校验长度，有任何超长就整单不入库，前端统一提示并标红
    overlong = _overlong_items(Case, _case_text_specs(data)) + _using_overlong(api_data_list)
    if overlong:
        return _overflow_response(overlong, f"用例「{(case_name or '')[:20]}」")
    try:
        # 用例主记录与接口步骤明细在同一事务内写入，
        # 避免以前"用例建好了、步骤一条没进去"的半成功数据。
        with transaction.atomic():
            case = Case(
                name=case_name,
                hoster_name=user_name,
                publish=False,
                api_ids=[],
                annotation=data.get("case_desc"),
                model=data.get("case_model", ""),
                tag=data.get("case_tag", ""),
            )
            case.save()
            if api_data_list:  # 允许没有接口的情况，仅创建用例
                for api_data in api_data_list:
                    api_id = api_data.get("api_id")
                    using = ApiUsing.objects.create(
                        case_id=case,
                        api_id=api_id,
                        hoster_name=user_name,
                        params=api_data.get("params", ""),
                        headers=api_data.get("headers", ""),
                        body=api_data.get("body", ""),
                        method=api_data.get("method", "GET"),
                        assert_result=api_data.get("assert_result", ""),
                        globla_values=api_data.get("globla_values", ""),
                    )
                    # 统一存步骤明细编号，与修改用例、导入用例写入口径一致
                    api_id_list.append(using.id)
            case.api_ids = api_id_list
            case.save()
    except Exception as e:
        return JsonResponse({'message': str(e)}, status=500)
    return JsonResponse({'message': '用例创建成功', 'case_id': case.id})

def delete_case(request):
    """删除接口"""
    try:
        data = json.loads(request.body)
    except json.JSONDecodeError:
        return JsonResponse({'message': 'Invalid JSON format'}, status=400)
    case_id = data.get("case_id")
    if not case_id:
        return JsonResponse({'message': 'Invalid case ID'}, status=400)
    try:
        case = Case.objects.get(id=case_id)
    except (Case.DoesNotExist, ValueError):
        return JsonResponse({'message': 'case not found'}, status=404)
    # 用例与它的步骤明细一起删，避免留下指向已删用例的脏关联
    with transaction.atomic():
        ApiUsing.objects.filter(case_id=case_id).delete()
        case.delete()
    return JsonResponse({'message': 'Delete case successfully'}, status=200)

def batch_delete_case(request):
    """按当前查询条件批量删除用例（同时清理用例下的关联接口，删除范围与列表查询一致）"""
    try:
        data = json.loads(request.body) if request.body else {}
    except json.JSONDecodeError:
        return JsonResponse({'message': 'Invalid JSON format'}, status=400)

    query = _build_query(Case, data, skip_keys=("page", "page_size"))
    case_ids = list(Case.objects.filter(query).values_list("id", flat=True))
    if not case_ids:
        return JsonResponse({'status': 'failed', 'message': '当前没有查询结果，无法删除'}, status=400)
    # 事务内删除，用例与关联接口要么一起删掉，要么都不删，避免留下指向已删用例的脏关联
    with transaction.atomic():
        ApiUsing.objects.filter(case_id__in=case_ids).delete()
        Case.objects.filter(id__in=case_ids).delete()
    return JsonResponse({'status': 'success', 'message': f'已删除 {len(case_ids)} 条用例',
                         'deleted_count': len(case_ids)})


def update_using_api(request):
    """修改接口关联信息"""
    try:
        data = json.loads(request.body)
        api_using_id = data.get("api_using_id")
        if not api_using_id:
            return JsonResponse({'message': 'Invalid API Using ID'}, status=400)
        api_using = ApiUsing.objects.get(id=api_using_id)
        api_using.params = data.get("params")
        api_using.headers = data.get("headers")
        api_using.body = data.get("body")
        api_using.method = data.get("method")
        api_using.assert_result = data.get("assert_result")
        api_using.globla_values = data.get("globla_values")
        api_using.save()
        return JsonResponse({'message': '修改接口关联信息成功'}, status=200)
    except json.JSONDecodeError:
        return JsonResponse({'message': 'Invalid JSON format'}, status=400)
    except User.DoesNotExist:
        return JsonResponse({'message': 'User not found'}, status=404)
    except Exception as e:
        return JsonResponse({'message': f'Internal server error: {str(e)}'}, status=500)

def create_using_api(request):
    """创建接口关联信息"""
    try:
        data = json.loads(request.body)
        acount = request.session.get("user_count")
        user_name = User.objects.get(count=acount).name
        ApiUsing.objects.create(
            case_id=data.get("case_id"),
            api_id=data.get("api_id"),
            hoster_name=user_name,
            params=data.get("params"),
            headers=data.get("headers"),
            body=data.get("body"),
            method=data.get("method"),
            assert_result=data.get("assert_result"),
            globla_values=data.get("globla_values"),
        )
        return JsonResponse({'message': '接口关联信息创建成功'}, status=200)
    except json.JSONDecodeError:
        return JsonResponse({'message': 'Invalid JSON format'}, status=400)
    except User.DoesNotExist:
        return JsonResponse({'message': 'User not found'}, status=404)
    except Exception as e:
        return JsonResponse({'message': f'Internal server error: {str(e)}'}, status=500)

def delete_using_api(request):
    """删除接口关联信息"""
    try:
        data = json.loads(request.body)
        ApiUsing.objects.get(id=data.get("api_using_id")).delete()
        return JsonResponse({'message': '接口关联信息删除成功'}, status=200)
    except json.JSONDecodeError:
        return JsonResponse({'message': 'Invalid JSON format'}, status=400)
    except User.DoesNotExist:
        return JsonResponse({'message': 'User not found'}, status=404)
    except Exception as e:
        return JsonResponse({'message': f'Internal server error: {str(e)}'}, status=500)

def query_using_api(request):
    """查询接口关联信息"""
    try:
        data = json.loads(request.body)
        response_data = []
        for api_using in ApiUsing.objects.filter(case_id=data.get("case_id")):
            api_response_data = api_using.to_dict()
            Api_data = Api.objects.get(id=api_using.api_id)
            api_response_data["api_path"] = Api_data.api_path
            api_response_data["api_name"] = Api_data.name
            response_data.append(api_response_data)
        return JsonResponse({'message': '接口关联信息查询成功', 'data': response_data}, status=200)
    except json.JSONDecodeError:
        return JsonResponse({'message': 'Invalid JSON format'}, status=400)
    except User.DoesNotExist:
        return JsonResponse({'message': 'User not found'}, status=404)
    except Exception as e:
        return JsonResponse({'message': f'Internal server error: {str(e)}'}, status=500)

def run_test(request):
    """运行接口"""
    try:
        data = json.loads(request.body)
        test_type = data.get("type")
        en_re = str(data.get("environment", "1"))  # 转换为字符串

        en = en_map.get(en_re, "http://127.0.0.1:8000/")

        print(f"选择的环境URL: {en}")
        print("=" * 50)

        if test_type == "case":
            result = run_case(data.get("id"), en)
            message = '用例运行完成' if result.get("passed") else '用例运行未通过'
            return JsonResponse({'message': message, 'data': result}, status=200)
        elif test_type == "api":
            print("测试运行接口")
            result = run_api(test_type, data.get("id"), en)
            message = '接口运行成功' if result.get("ok") else '接口运行失败'
            return JsonResponse({'message': message, 'data': result}, status=200)
        elif test_type == "cidi":  # 持续集成
            pass
        else:
            return JsonResponse({'message': f'不支持的测试类型: {test_type}'}, status=400)
    except json.JSONDecodeError:
        return JsonResponse({'message': 'Invalid JSON format'}, status=400)
    except Exception as e:
        print(f"运行测试异常: {str(e)}")
        import traceback
        traceback.print_exc()
        return JsonResponse({'message': f'Internal server error: {str(e)}'}, status=500)


def _to_dict(value):
    """把请求头/请求体等统一成字典，字符串会尝试解析，失败就当没有"""
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except (ValueError, TypeError):
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _pick_path(obj, path):
    """按 data.token 这种点路径从响应里取值，取不到返回 (False, None)"""
    current = obj
    for part in str(path).split("."):
        if isinstance(current, dict):
            if part in current:
                current = current[part]
                continue
            return False, None
        if isinstance(current, list) and part.isdigit() and int(part) < len(current):
            current = current[int(part)]
            continue
        return False, None
    return True, current


_ASSERT_OPS = (
    ('不等于', '!='), ('不包含', 'not_in'), ('不包括', 'not_in'), ('<>', '!='), ('!=', '!='),
    ('大于等于', '>='), ('>=', '>='), ('小于等于', '<='), ('<=', '<='),
    ('等于', '=='), ('==', '=='), ('大于', '>'), ('>', '>'), ('小于', '<'), ('<', '<'),
    ('不为空', 'exists'), ('存在', 'exists'), ('包含', 'in'), ('返回码', '=='),
    ('返回', '=='), ('为', '=='), ('是', '=='),
)
_STATUS_WORDS = ('状态码', '状态', 'http', 'status')
_DEFAULT_PASS_CODES = (200, 201, 204)
# 需要剥掉的边界字符：空白、中英文冒号与等号、中英文引号
_STRIP_CHARS = ' :：=＝\u0020\u0027\u0022\u201c\u201d'
# 既是连接词又点明了比较字段的写法
_FIELD_ALIAS = {'返回码': 'status_code'}


def _parse_assert(text):
    '''把"预期结果"里的自由文本解析成 (比较字段, 操作符, 期望值)。

    例：状态码等于200 / code 等于 0 / 包含 token / data.token 存在 / 返回登录成功
    操作符取最先出现的那个（长的先匹配，"不等于"不会被"等于"抢走）。
    解析不出来时返回 None，由调用方标注"无法自动判定"，不擅自算通过。
    '''
    if not text or not str(text).strip():
        return None
    raw = str(text).strip()
    low = raw.lower()
    hit = None  # (位置, 词长, 操作符)
    for word, symbol in _ASSERT_OPS:
        pos = low.find(word.lower())
        if pos >= 0 and (hit is None or pos < hit[0] or (pos == hit[0] and len(word) > hit[1])):
            hit = (pos, len(word), symbol)
    if hit is None:
        return None
    pos, word_len, op = hit
    matched = raw[pos:pos + word_len]
    head = raw[:pos]
    # 「返回码为0」这类写法里连接词会连着出现两次，逐个剥掉
    tail = raw[pos + word_len:].strip(_STRIP_CHARS)
    for _ in range(3):
        stripped = False
        low_tail = tail.lower()
        for word, symbol in _ASSERT_OPS:
            if symbol == op and low_tail.startswith(word.lower()) and len(tail) > len(word):
                tail = tail[len(word):].strip(_STRIP_CHARS)
                stripped = True
                break
        if not stripped:
            break
    # 字段只看操作符前面的部分，避免期望值里带"状态"等词被误认成字段
    field = _FIELD_ALIAS.get(matched)
    if field is None:
        if any(word in head.lower() for word in _STATUS_WORDS):
            field = 'status_code'
        else:
            candidate = head.strip(_STRIP_CHARS)
            if candidate:
                field = candidate
    if op == 'exists':
        return (field or 'status_code', 'exists', None)
    if op in ('in', 'not_in'):
        needle = tail.strip(_STRIP_CHARS)
        if not needle:
            return None
        return (field, op, needle)
    number = re.search(r'-?\d+(?:\.\d+)?', tail)
    if number and (field == 'status_code' or not re.search(r'[A-Za-z一-鿿]', tail)):
        value = number.group()
        return (field or 'status_code', op, float(value) if '.' in value else int(value))
    value = tail.strip(_STRIP_CHARS)
    if not value:
        return None
    if field is None:
        # "返回登录成功"这类没写字段的，退化为在整个响应里找这个内容
        if op == '==':
            return (None, 'in', value)
        return None
    return (field, op, value)


def _compare(actual, op, expected):
    """按操作符比较，类型不匹配时退回字符串比较"""
    try:
        if op == "==":
            return actual == expected or str(actual) == str(expected)
        if op == "!=":
            return not (actual == expected or str(actual) == str(expected))
        if op in (">", ">=", "<", "<="):
            a = float(actual)
            b = float(expected)
            return {">": a > b, ">=": a >= b, "<": a < b, "<=": a <= b}[op]
    except (TypeError, ValueError):
        return str(actual) == str(expected)
    return False


def _check_assert(assert_text, status_code, resp_data, raw_text=""):
    """执行断言，返回 (是否通过, 说明文字)。返回值为 None 表示无法自动判定。"""
    parsed = _parse_assert(assert_text)
    if parsed is None:
        if not assert_text or not str(assert_text).strip():
            return True, "未设置预期结果，仅执行请求"
        return None, f"预期结果「{str(assert_text)[:30]}」无法自动判定，请人工核对响应"
    field, op, expected = parsed
    label = {"==": "等于", "!=": "不等于", ">": "大于", ">=": "大于等于", "<": "小于",
             "<=": "小于等于", "in": "包含", "not_in": "不包含", "exists": "存在"}[op]
    where = "响应" if field is None else ("状态码" if field == "status_code" else field)

    if op == "exists":
        if field in (None, "status_code"):
            return True, f"{where} 存在"
        ok = resp_data is not None and _pick_path(resp_data, field)[0]
        return ok, f"{where} {'存在' if ok else '不存在'}"

    if op in ("in", "not_in"):
        if field == "status_code":
            haystack = str(status_code)
        elif field is None:
            haystack = json.dumps(resp_data, ensure_ascii=False) if resp_data is not None else (raw_text or "")
        elif resp_data is None:
            return False, f"响应不是 JSON，无法在 {where} 中查找"
        else:
            haystack = str(_pick_path(resp_data, field)[1])
        ok = (str(expected) in haystack) != (op == "not_in")
        return ok, f"{where} {label}「{expected}」→ {'通过' if ok else '不通过'}"

    if field == "status_code":
        actual = status_code
    elif resp_data is None:
        return False, f"响应不是 JSON，无法取字段 {where}"
    else:
        found, actual = _pick_path(resp_data, field)
        if not found:
            top = list(resp_data.keys())[:8] if isinstance(resp_data, dict) else []
            return False, f"响应里没有字段 {where}（可用字段：{top}）"
    ok = _compare(actual, op, expected)
    return ok, f"{where} 实际 {actual} {label} 期望 {expected} → {'通过' if ok else '不通过'}"


def _do_request(method, url, headers, body):
    """发一次 HTTP 请求，返回 (状态码, 响应JSON或None, 原始文本, 错误信息)"""
    import requests
    method = (method or "GET").upper()
    try:
        if method == "GET":
            response = requests.get(url, headers=headers, timeout=15)
        elif method == "POST":
            response = requests.post(url, headers=headers, json=body, timeout=15)
        elif method == "PUT":
            response = requests.put(url, headers=headers, json=body, timeout=15)
        elif method == "DELETE":
            response = requests.delete(url, headers=headers, timeout=15)
        elif method in ("PATCH", "HEAD", "OPTIONS"):
            response = requests.request(method, url, headers=headers, json=body, timeout=15)
        else:
            return None, None, "", f"不支持的请求方式：{method}"
    except requests.exceptions.RequestException as e:
        return None, None, "", f"请求失败：{str(e)[:200]}"
    try:
        data = response.json()
    except ValueError:
        data = None
    return response.status_code, data, response.text[:2000], None


def run_api(api_type, api_id, en):
    """运行接口，返回结构化结果 {ok, status_code, response, error, assert}"""
    if api_type == "api_using":  # 使用接口单独调试
        api_using = ApiUsing.objects.filter(id=api_id).first()
        if api_using is None:
            return {"ok": False, "status_code": None, "response": None,
                    "error": f"用例步骤不存在（id={api_id}）", "assert": None}
        api = Api.objects.filter(id=api_using.api_id).first()
        if api is None:
            return {"ok": False, "status_code": None, "response": None,
                    "error": f"该步骤关联的接口已不存在（接口编号 {api_using.api_id}），请重新选择接口",
                    "assert": None}
        url = en + api.api_path
        if not url.endswith('/'):
            url += '/'
        headers = _to_dict(api_using.headers) or _to_dict(api.headers)
        body = _to_dict(api_using.body) or _to_dict(api.body)
        method = api_using.method or api.method
        assert_text = api_using.assert_result
    else:
        api = Api.objects.filter(id=api_id).first()
        if api is None:
            return {"ok": False, "status_code": None, "response": None,
                    "error": f"接口不存在（id={api_id}）", "assert": None}
        url = en + api.api_path
        if not url.endswith('/'):
            url += '/'
        headers = _to_dict(api.headers)
        body = _to_dict(api.body)
        method = api.method
        assert_text = ""

    status_code, data, raw_text, error = _do_request(method, url, headers, body)
    if error:
        return {"ok": False, "status_code": status_code, "response": None,
                "error": error, "assert": None, "request": {"method": method, "url": url}}
    passed, reason = _check_assert(assert_text, status_code, data, raw_text)
    if passed is None:
        ok = True  # 无法自动判定时不判失败，但会明确标注需人工核对
    elif passed is False:
        ok = False
    elif not str(assert_text or "").strip():
        # 没填预期结果时，退化成只看 HTTP 状态码
        ok = status_code in _DEFAULT_PASS_CODES
        if not ok:
            reason = f"未设置预期结果，且状态码为 {status_code}（非 2xx 成功码）"
    else:
        ok = True
    return {
        "ok": ok,
        "status_code": status_code,
        "response": data if data is not None else raw_text,
        "error": None,
        "assert": {"text": assert_text or "", "passed": passed, "reason": reason},
        "request": {"method": method, "url": url},
    }

def run_case(case_id, en):
    """运行用例：逐步请求并按"预期结果"断言，任一步失败则整体判失败"""
    all_apiusing = list(ApiUsing.objects.filter(case_id=case_id).order_by("id"))
    if not all_apiusing:
        return {"passed": False, "summary": "该用例没有关联任何接口，无法运行", "steps": []}
    steps = []
    failed = []
    for index, apiusing_data in enumerate(all_apiusing, start=1):
        api = Api.objects.filter(id=apiusing_data.api_id).first()
        name = api.name if api else f"接口编号 {apiusing_data.api_id}"
        result = run_api("api_using", apiusing_data.id, en)
        result["step"] = index
        result["api_name"] = name
        steps.append(result)
        if not result.get("ok"):
            failed.append({"step": index, "api_name": name, "reason": result.get("error")
                           or (result.get("assert") or {}).get("reason") or "请求失败"})
    if failed:
        first = failed[0]
        summary = (f"用例失败：第 {first['step']} 步「{first['api_name']}」{first['reason']}"
                   + (f"；共 {len(failed)} 步未通过" if len(failed) > 1 else ""))
    else:
        manual = [s for s in steps if (s.get("assert") or {}).get("passed") is None]
        summary = "用例通过"
        if manual:
            summary += f"（其中 {len(manual)} 步的预期结果无法自动判定，已标出请人工核对）"
    return {"passed": not failed, "summary": summary, "steps": steps}

def _normalize_case_ids(value):
    """把前端传来的用例ID统一成去重后的正整数列表。

    前端可能传数组，也可能传 "1,2 3" 这种手输串；非数字直接忽略，
    免得一个错值让整批用例都跑不起来。
    """
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        tokens = list(value)
    else:
        tokens = re.split(r"[,\s;、，]+", str(value))
    result = []
    for token in tokens:
        token = str(token).strip()
        if not token:
            continue
        try:
            cid = int(token)
        except (TypeError, ValueError):
            continue
        if cid > 0 and cid not in result:
            result.append(cid)
    return result

def create_task(request):
    """创建持续集成任务"""
    try:
        data = json.loads(request.body)
        print( data)
        name = data.get("name")
        if not name:
            return JsonResponse({'message': '创建任务需要任务名称'}, status=400)
        Task.objects.create(
            name=name,
            task_model=data.get("task_model"),
            task_tag=data.get("task_tag"),
            task_case_ids=_normalize_case_ids(data.get("task_case_ids")),
            emails=data.get("emails"),
            runtime=data.get("runtime"),
            publish=False  # 创建之后默认不发布
        )
        return JsonResponse({'message': '持续集成任务创建成功'}, status=200)
    except json.JSONDecodeError:
        return JsonResponse({'message': 'Invalid JSON format'}, status=400)
    except User.DoesNotExist:
        return JsonResponse({'message': 'User not found'}, status=404)
    except Exception as e:
        return JsonResponse({'message': f'Internal server error: {str(e)}'}, status=500)

def update_task(request):
    """更新持续集成任务"""
    try:
        data = json.loads(request.body)
        task_id = data.get("task_id")
        if not task_id:
            return JsonResponse({'message': '更新任务需要任务ID'}, status=400)
        task = Task.objects.get(id=task_id)
        update_type = data.get("update_type")
        if update_type == "publish":
            print("修改发布")
            print(task.publish)
            task.publish = data.get("publish")
            task.save()
            print("修改成功")
            return JsonResponse({'message': '持续集成任务发布成功'}, status=200)
        task.name = data.get("name")
        task.task_tag = data.get("task_tag")
        task.task_model = data.get("task_model")
        # 只有请求里带了这个键才更新，否则保持原值，避免编辑时把已设的用例ID清空
        if "task_case_ids" in data:
            task.task_case_ids = _normalize_case_ids(data.get("task_case_ids"))
        task.emails = data.get("emails")
        task.runtime = data.get("runtime")
        task.save()
        return JsonResponse({'message': '持续集成任务更新成功'}, status=200)
    except json.JSONDecodeError:
        return JsonResponse({'message': 'Invalid JSON format'}, status=400)
    except User.DoesNotExist:
        return JsonResponse({'message': 'User not found'}, status=404)
    except Exception as e:
        return JsonResponse({'message': f'Internal server error: {str(e)}'}, status=500)

def query_task(request):
    """查询持续集成任务"""
    try:
        data = json.loads(request.body)
        print( data)
        page = int(data.get("page"))
        page_size = int(data.get("page_size"))
        tasks = Task.objects.all()
        query = Q()
        for key, value in data.items():
            if not value:
                continue
            if key in ("page", "page_size"):
                 continue
            if key in [field.name for field in Task._meta.fields]:
                field_name = f"{key}__icontains"
                query &= Q(**{field_name: value})
        tasks_qs = tasks.filter(query).order_by("-id")
        if not tasks_qs:
            return JsonResponse({'message': '没有查询到数据'}, status=200)
        paginator = Paginator(tasks_qs, page_size)
        try:
            paginated_tasks = paginator.page(page)
        except PageNotAnInteger:
            paginated_tasks = paginator.page(1)
        except EmptyPage:
            paginated_tasks = paginator.page(paginator.num_pages)
            page = paginator.num_pages
        data_list = []
        for task in paginated_tasks:
            task_dict = task.to_dict()
            task_dict['id'] = task.id
            data_list.append(task_dict)
        data = {
            "data": data_list,
            "pagination": {
                "current_page": page,
                "page_size": page_size,
                "total_count": paginator.count,
                "total_pages": paginator.num_pages,
                "has_next": paginated_tasks.has_next(),
                "has_previous": paginated_tasks.has_previous(),
                "next_page": paginated_tasks.next_page_number() if paginated_tasks.has_next() else None,
                "previous_page": paginated_tasks.previous_page_number() if paginated_tasks.has_previous() else None
            }
        }
        return JsonResponse(data, status=200)
    except json.JSONDecodeError:
        return JsonResponse({'message': 'Invalid JSON format'}, status=400)
    except User.DoesNotExist:
        return JsonResponse({'message': 'User not found'}, status=404)
    except Exception as e:
        return JsonResponse({'message': f'Internal server error: {str(e)}'}, status=500)

def delete_task(request):
    """删除持续集成任务"""
    try:
        data = json.loads(request.body)
        task_id = data.get("task_id")
        if not task_id:
            return JsonResponse({'message': '删除任务需要任务ID'}, status=400)
        Task.objects.get(id=task_id).delete()
        return JsonResponse({'message': '持续集成任务删除成功'}, status=200)
    except json.JSONDecodeError:
        return JsonResponse({'message': 'Invalid JSON format'}, status=400)
    except User.DoesNotExist:
        return JsonResponse({'message': 'User not found'}, status=404)
    except Exception as e:
        return JsonResponse({'message': f'Internal server error: {str(e)}'}, status=500)

def run_task(request):
    """持续集成接口"""
    try:
        data = json.loads(request.body)
        test_model = data.get("task_model")
        test_tag = data.get("task_tag")
        # 用例ID、模块、标签三者各自筛一批，再合并成一个任务（用户确认的并集口径）。
        # 注意：这会让同时填了模块和标签的任务比原来的「且」口径跑得更多。
        picked = []
        seen = set()

        def _add(qs):
            for obj in qs:
                if obj.id not in seen:
                    seen.add(obj.id)
                    picked.append(obj)

        # 先放用户点名指定的用例，再放模块/标签命中的，便于按直觉理解顺序
        _add(Case.objects.filter(id__in=_normalize_case_ids(data.get("task_case_ids"))))
        # 指定的ID不做 publish 过滤：用户点名要跑，未发布的也照跑
        if test_model:
            _add(Case.objects.filter(publish=True, model=test_model))
        if test_tag:
            _add(Case.objects.filter(publish=True, tag=test_tag))
        if not test_model and not test_tag and not data.get("task_case_ids"):
            # 三者都没填就是不限，保持原来「跑全部已发布用例」的语义
            _add(Case.objects.filter(publish=True))
        run_result_list = []
        for case in picked:
            run_result = run_case(case.id, "http://127.0.0.1:8000/")
            run_result_list.append(run_result)
        return JsonResponse({'message': '用例运行成功', 'data': run_result_list}, status=200)
    except json.JSONDecodeError:
        return JsonResponse({'message': 'Invalid JSON format'}, status=400)
    except User.DoesNotExist:
        return JsonResponse({'message': 'User not found'}, status=404)
    except Exception as e:
        return JsonResponse({'message': f'Internal server error: {str(e)}'}, status=500)

def test_get_body(request):
    """用户登录接口"""
    body = request.body
    if not body:
        return JsonResponse({'message': 'Invalid JSON format'}, status=400)
    data = json.loads(body)
    print(f"保存的请求体：{data}")
    print(type(data))
    username = data.get('username', '')
    password = data.get('password', '')

    # 模拟登录验证
    if username == 'admin' and password == '123456':
        return JsonResponse({
            'code': 200,
            'message': '登录成功',
            'data': {
                'token': 'eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJ1c2VyX2lkIjoxMjM0NTZ9.abc123',
                'user_id': 10001,
                'username': 'admin',
                'nickname': '测试用户',
                'avatar': 'https://example.com/avatar.png',
                'expires_in': 7200
            }
        }, status=200)
    else:
        return JsonResponse({
            'code': 401,
            'message': '用户名或密码错误',
            'data': None
        }, status=401)

def test_case2(request):
    """App初始化接口"""
    body = request.body
    if not body:
        return JsonResponse({'message': 'Invalid JSON format'}, status=400)
    return JsonResponse({
        'code': 200,
        'message': '初始化成功',
        'data': {
            'config': {
                'server_time': 1698765432,
                'version': "3.2.2",
                'update_required': False,
                'maintenance_mode': False
            },
            'features': {
                'gift_enabled': True,
                'payment_enabled': True,
                'withdraw_enabled': True
            },
            'banner_list': [
                {'id': 1, 'title': '活动1', 'image_url': 'https://example.com/banner1.jpg'},
                {'id': 2, 'title': '活动2', 'image_url': 'https://example.com/banner2.jpg'}
            ],
            'notice': '欢迎使用测试平台'
        }
    }, status=200)


def home_page(request):
    """首页数据接口"""
    body = request.body
    if not body:
        return JsonResponse({'message': 'Invalid JSON format'}, status=400)
    return JsonResponse({
        'code': 200,
        'message': '获取成功',
        'data': {
            'user_info': {
                'user_id': 10001,
                'nickname': '测试用户',
                'balance': 9999.99,
                'level': 10,
                'vip_status': True
            },
            'recommend_list': [
                {'id': 1, 'title': '推荐内容1', 'cover': 'https://example.com/cover1.jpg'},
                {'id': 2, 'title': '推荐内容2', 'cover': 'https://example.com/cover2.jpg'},
                {'id': 3, 'title': '推荐内容3', 'cover': 'https://example.com/cover3.jpg'}
            ],
            'hot_list': [
                {'id': 101, 'title': '热门内容1', 'view_count': 12345},
                {'id': 102, 'title': '热门内容2', 'view_count': 9876}
            ]
        }
    }, status=200)


def send_gift(request):
    """送礼接口"""
    body = request.body
    if not body:
        return JsonResponse({'message': 'Invalid JSON format'}, status=400)

    data = json.loads(body)
    gift_id = data.get('gift_id', 0)
    receiver_id = data.get('receiver_id', 0)
    quantity = data.get('quantity', 1)


    # 模拟送礼逻辑
    gift_price = gift_id * 10  # 假设礼物价格

    return JsonResponse({
        'code': 200,
        'message': '送礼成功',
        'data': {
            'gift_info': {
                'gift_id': gift_id,
                'gift_name': f'礼物{gift_id}',
                'price': gift_price,
                'quantity': quantity,
                'total_cost': gift_price * quantity
            },
            'sender_balance': 8999.99,
            'receiver_id': receiver_id,
            'effect_url': 'https://example.com/gift_effect.mp4'
        }
    }, status=200)


def payment(request):
    """支付接口"""
    body = request.body
    if not body:
        return JsonResponse({'message': 'Invalid JSON format'}, status=400)

    data = json.loads(body)
    order_id = data.get('order_id', '')
    amount = data.get('amount', 0)
    payment_method = data.get('payment_method', 'wechat')  # wechat/alipay

    # 模拟支付处理
    transaction_id = f'TXN{order_id}{int(time.time())}'

    return JsonResponse({
        'code': 200,
        'message': '支付成功',
        'data': {
            'order_id': order_id,
            'transaction_id': transaction_id,
            'amount': amount,
            'payment_method': payment_method,
            'pay_time': time.strftime('%Y-%m-%d %H:%M:%S'),
            'status': 'paid'
        }
    }, status=200)


def withdraw(request):
    """提现接口"""
    body = request.body
    if not body:
        return JsonResponse({'message': 'Invalid JSON format'}, status=400)

    data = json.loads(body)
    amount = data.get('amount', 0)
    account_type = data.get('account_type', 'alipay')  # alipay/wechat/bank
    account_info = data.get('account_info', '')

    # 模拟提现申请
    withdraw_id = f'WD{int(time.time())}'

    return JsonResponse({
        'code': 200,
        'message': '提现申请提交成功',
        'data': {
            'withdraw_id': withdraw_id,
            'amount': amount,
            'account_type': account_type,
            'account_info': account_info,
            'fee': amount * 0.01,  # 1%手续费
            'actual_amount': amount * 0.99,
            'status': 'processing',
            'estimated_arrival': '1-3个工作日'
        }
    }, status=200)


def logout(request):
    """退出登录接口"""
    body = request.body
    if not body:
        return JsonResponse({'message': 'Invalid JSON format'}, status=400)

    data = json.loads(body)
    token = data.get('token', '')

    # 模拟退出登录（实际应该清除token）
    return JsonResponse({
        'code': 200,
        'message': '退出登录成功',
        'data': {
            'token': token,
            'logout_time': time.strftime('%Y-%m-%d %H:%M:%S')
        }
    }, status=200)


def refresh_token(request):
    """刷新Token接口"""
    body = request.body
    if not body:
        return JsonResponse({'message': 'Invalid JSON format'}, status=400)

    data = json.loads(body)
    refresh_token = data.get('refresh_token', '')

    # if not refresh_token:
    #     return JsonResponse({
    #         'code': 401,
    #         'message': '缺少refresh_token',
    #         'data': None
    #     }, status=401)

    # 模拟刷新token
    new_token = f'eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.new_token.{int(time.time())}'
    new_refresh_token = f'refresh_{int(time.time())}'

    return JsonResponse({
        'code': 200,
        'message': 'Token刷新成功',
        'data': {
            'token': new_token,
            'refresh_token': new_refresh_token,
            'expires_in': 7200,
            'token_type': 'Bearer'
        }
    }, status=200)
