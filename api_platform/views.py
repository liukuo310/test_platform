import json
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
    return render(request, "api_platform/ci_di.html")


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
        created, skipped_steps = 0, 0
        for case_data in cases:
            name = (case_data.get("name") or "").strip()
            if not name:
                continue
            case = Case.objects.create(
                name=name[:60],
                hoster_name=user_name,
                publish=False,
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
                    # AI 建议的新接口：自动登记为未发布接口，保证用例可执行
                    api_path = (step.get("api_path") or "").strip()
                    if not api_path:
                        skipped_steps += 1
                        continue
                    api = Api.objects.create(
                        name=(step.get("api_name") or "AI建议接口")[:60],
                        hoster_name=user_name,
                        base_url="http://127.0.0.1:8000/",
                        api_path=api_path[:60],
                        method=step.get("method") or "GET",
                        headers=step.get("headers") or {},
                        body=step.get("body") or {},
                        params=step.get("params") or {},
                        desc="AI生成用例时自动登记",
                        publish=False,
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
            case.api_ids = using_ids
            case.save()
            created += 1
        message = f'成功导入 {created} 个接口用例'
        if skipped_steps:
            message += f'，{skipped_steps} 个步骤因缺少接口地址被跳过'
        return JsonResponse({'status': 'success', 'message': message, 'created': created}, status=201)
    except json.JSONDecodeError:
        return JsonResponse({'message': 'Invalid JSON format'}, status=400)
    except User.DoesNotExist:
        return JsonResponse({'message': '用户不存在'}, status=404)
    except Exception as e:
        return JsonResponse({'message': f'导入失败: {str(e)}'}, status=500)


def create_suggested_api(request):
    """把 AI 建议的新接口登记到接口管理（默认未发布）"""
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
            return JsonResponse({'status': 'success', 'message': f'接口「{exist.name}」已存在，无需重复生成',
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
            publish=False,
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
        print(f"账号：{acount}")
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
        # 检查数据库中是否存在相同的接口
        if Api.objects.filter(api_path=api_path).exists() and Api.objects.filter(
                base_url=api_url).exists() and Api.objects.filter(method=api_method).exists() and Api.objects.filter(
                headers=api_header).exists() and Api.objects.filter(body=api_body).exists() and Api.objects.filter(
                params=api_params).exists():
            return JsonResponse({'message': 'API already exists'}, status=400)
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
    except Exception as e:
        return JsonResponse({'message': str(e)}, status=500)


def update_api(request):
    """更新接口"""
    data = json.loads(request.body)
    print(f"传递的参数是:{data}")
    api_id = data.get("api_id")
    update_type = data.get("update_type")
    api_name = data.get("api_name")
    api_url = data.get("api_url")
    api_path = data.get("api_path")
    api_method = data.get("api_method", "GET")
    api_header = data.get("api_header")
    api_body = data.get("api_body")
    api_params = data.get("api_params")
    api_desc = data.get("api_desc")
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
    api_data.name = api_name
    api_data.base_url = api_url
    api_data.api_path = api_path
    api_data.method = api_method
    api_data.headers = api_header
    api_data.body = api_body
    api_data.params = api_params
    api_data.desc = api_desc
    api_data.save()
    return JsonResponse({'message': "Update API successfully", "data": api_data.to_dict()}, status=200)


@csrf_exempt
def get_api(request):
    """获取接口"""
    try:
        query_params = json.loads(request.body)
    except json.JSONDecodeError:
        return JsonResponse({'message': 'Invalid JSON format'}, status=400)
    page = int(query_params.get("page", 1))  # 不传参数情况默认为1
    page_size = int(query_params.get("page_size", 10))
    # 初始化查询集
    apis = Api.objects.all()
    # 处理查询参数
    query = Q()
    for key, value in query_params.items():
        if not value:
            continue
        if key == "page" or key == "page_size":
            continue
        if key in [field.name for field in Api._meta.fields]:
            field_name = f"{key}__icontains"
            query &= Q(**{field_name: value})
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
        api = Api.objects.get(id=api_id)
        if not api:
            return JsonResponse({'message': 'API not found'}, status=404)
        api.delete()
        return JsonResponse({'message': 'Delete API successfully'}, status=200)
    except Exception as e:
        return JsonResponse({'message': str(e)}, status=500)


def _filter_by_char_fields(model, data):
    """按列表查询的同一口径构造过滤条件：仅对模型自身的文本字段做模糊匹配。

    分页参数、模型上不存在的字段（如前端传来的 author、api_url）一律忽略，
    保证"删除的条数"与"页面显示的条数"始终一致。
    """
    query = Q()
    field_map = {
        field.name: field for field in model._meta.fields
        if isinstance(field, (models.CharField, models.TextField))
    }
    for key, value in data.items():
        if not value or key not in field_map:
            continue
        query &= Q(**{f"{key}__icontains": value})
    return query


def batch_delete_api(request):
    """按当前查询条件批量删除接口（删除接口列表页当前查询结果的全部匹配记录）"""
    try:
        data = json.loads(request.body) if request.body else {}
    except json.JSONDecodeError:
        return JsonResponse({'message': 'Invalid JSON format'}, status=400)

    query = _filter_by_char_fields(Api, data)
    count = Api.objects.filter(query).count()
    if count == 0:
        return JsonResponse({'status': 'failed', 'message': '当前没有查询结果，无法删除'}, status=400)
    Api.objects.filter(query).delete()
    return JsonResponse({'status': 'success', 'message': f'已删除 {count} 个接口', 'deleted_count': count})


def update_case(request):
    """修改用例"""
    try:
        data = json.loads(request.body)
        update_type = data.get("update_type")
        case_id = data.get("case_id")
        case = Case.objects.get(id=case_id)
        if update_type == "publish":
            case.publish = data.get("case_publish")
            case.save()
            return JsonResponse({'message': "Update Case successfully"}, status=200)
        new_api_list = data.get("api_data_list")
        acount = request.session.get("user_count")
        user_name = User.objects.get(count=acount).name
        if not case_id:
            return JsonResponse({'message': 'Invalid Case ID'}, status=400)

        old_api_list = ApiUsing.objects.filter(case_id=case_id)
        old_api_using_id_list = [api.id for api in old_api_list]
        # 更新用例数据
        case.name = data.get("case_name")
        case.publish = data.get("case_publish")
        api_using_ids_list = data.get("api_using_ids")
        case.annotation = data.get("case_desc")
        case.model = data.get("case_model", "")
        case.tag = data.get("case_tag", "")
        for index, new_api_data in enumerate(new_api_list):
            api_using_id = new_api_data.get("api_using_id", 0)
            api_id = new_api_data.get("api_id")
            if api_using_id==0:  # 0为没有，没有则创建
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
                old_api_using_id_list.remove(api_using_id)
        for old_api_using_id in old_api_using_id_list:  # 更新需要删除的接口数据
            ApiUsing.objects.get(id=old_api_using_id).delete()
        case.api_ids = api_using_ids_list
        case.save()
        return JsonResponse({'message': 'Update Case successfully'}, status=200)
    except Case.DoesNotExist:
        return JsonResponse({'message': 'Case not found'}, status=404)
    except json.JSONDecodeError:
        return JsonResponse({'message': 'Invalid JSON format'}, status=400)
    except Exception as e:
        return JsonResponse({'message': str(e)}, status=500)


def get_case(request):
    """查询用例"""
    try:
        query_params = json.loads(request.body)
        page = int(query_params.get("page", 1))  # 不传参数情况默认为1
        page_size = int(query_params.get("page_size", 10))
        cases = Case.objects.all()
        query = Q()
        for key, value in query_params.items():
            if not value:  # 防止传空值
                 continue
            if key == "page" or key == "page_size":
                continue
            if key in [field.name for field in Case._meta.fields]:
                field_name = f"{key}__icontains"
                query &= Q(**{field_name: value})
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
    user_name = User.objects.get(count=acount).name
    api_id_list = []
    case_name = data.get("case_name")
    case_desc = data.get("case_desc")
    if not case_name:
        return JsonResponse({'message': 'Invalid Case Name'}, status=400)
    if not case_desc:
        return JsonResponse({'message': 'Invalid Case Desc'}, status=400)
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
    api_data_list = data.get("api_data_list")
    if api_data_list:  # 允许没有借口的情况，仅创建用例
        for api_data in api_data_list:
            api_id = api_data.get("api_id")
            api_id_list.append(api_id)
            ApiUsing.objects.create(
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
    case.api_ids = api_id_list
    case.save()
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
    case = Case.objects.get(id=case_id)
    if not case:
        return JsonResponse({'message': 'case not found'}, status=404)
    ApiUsing.objects.filter(case_id=case_id).delete()  # 删除用例关联的接口信息
    case.delete()
    return JsonResponse({'message': 'Delete case successfully'}, status=200)

def batch_delete_case(request):
    """按当前查询条件批量删除用例（同时清理用例下的关联接口，删除范围与列表查询一致）"""
    try:
        data = json.loads(request.body) if request.body else {}
    except json.JSONDecodeError:
        return JsonResponse({'message': 'Invalid JSON format'}, status=400)

    query = _filter_by_char_fields(Case, data)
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
            return JsonResponse({'message': '用例运行成功', 'data': result}, status=200)
        elif test_type == "api":
            print("测试运行接口")
            result = run_api(test_type, data.get("id"), en)
            return JsonResponse({'message': '接口运行成功', 'data': result}, status=200)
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


def run_api(api_type, api_id, en):
    """运行接口"""
    import requests
    if api_type == "api_using":  # 使用接口单独调试
        api_using = ApiUsing.objects.get(id=api_id)
        api = Api.objects.get(id=api_using.api_id)
        url = en + api.api_path
        # ✅ 确保 URL 以斜杠结尾
        if not url.endswith('/'):
            url += '/'

        # 确保 headers 和 body 是字典类型
        headers = api_using.headers
        if isinstance(headers, str):
            try:
                headers = json.loads(headers)
            except:
                headers = {}

        method = api_using.method
        body = api_using.body
        if isinstance(body, str):
            try:
                body = json.loads(body)
            except:
                body = {}
        print(f"请求体:{body}", type(body))
    else:
        api = Api.objects.get(id=api_id)
        url = en + api.api_path
        if not url.endswith('/'):
            url += '/'
        # 确保 headers 和 body 是字典类型
        headers = api.headers
        if isinstance(headers, str):
            try:
                headers = json.loads(headers)
            except:
                headers = {}

        method = api.method
        body = api.body
        if isinstance(body, str):
            try:
                body = json.loads(body)
            except:
                body = {}
        print(f"请求体:{body}", type(body))
        print(f"请求头:{headers}", type(headers))
    try:
        if method == "GET":
            response = requests.get(url, headers=headers)
        elif method == "POST":
            response = requests.post(url, headers=headers, json=body)
        elif method == "PUT":
            response = requests.put(url, headers=headers, json=body)
        elif method == "DELETE":
            response = requests.delete(url, headers=headers)
        else:
            raise ValueError("Invalid method")
        return response.json()
    except requests.exceptions.RequestException as e:
        return {"error": str(e)}

def run_case(case_id, en):
    """运行用例"""
    all_apiusing = list(ApiUsing.objects.filter(case_id=case_id))
    result_list = []
    for apiusing_data in all_apiusing:
        result = run_api("api_using", apiusing_data.id, en)
        result_list.append(result)
    return result_list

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
        run_case_list = Case.objects.filter(publish=True)
        if test_model:
            run_case_list = run_case_list.filter(model=test_model)
        if test_tag:
            run_case_list = run_case_list.filter(tag=test_tag)
        run_case_list = list(run_case_list)
        run_result_list = []
        for case in run_case_list:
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
