import json
import logging

from django.db.models.query_utils import Q
from django.shortcuts import render
from django.http import JsonResponse, HttpResponse
from django.views.decorators.http import require_http_methods
from case_platform.models import TestCase
from django.core.paginator import Paginator, EmptyPage, PageNotAnInteger
from case_platform.ai_service import generate_test_case_view
from ai_core import get_model_choices


logger = logging.getLogger(__name__)


# 需要校验长度的文本字段：字段名 -> 前端展示名
CASE_TEXT_FIELDS = (
    ('name', '用例名称'),
    ('hoster_name', '负责人'),
    ('case_model', '模块'),
    ('case_tag', '标签'),
    ('annotation', '用例描述'),
    ('case_setup', '前置条件'),
    ('case_teardown', '后置条件'),
    ('case_asserts', '预期结果'),
    ('last_update_person', '最后修改人'),
)


def _case_field_limits():
    """字段名 -> 允许的最大字符数，取自模型定义，保证前后端口径一致"""
    field_map = {field.name: field for field in TestCase._meta.get_fields()}
    return {
        key: getattr(field_map[key], 'max_length', None)
        for key, _label in CASE_TEXT_FIELDS
        if getattr(field_map.get(key), 'max_length', None)
    }


def _check_case_fields(case_data, case_index=None, case_name=None):
    """
    按模型字段定义校验文本长度，返回超长字段清单（不修改、不裁剪数据）

    AI 生成的说明、前置条件等容易超出数据库列长度，直接入库会抛
    DataError(1406) 变成 500。这里提前校验，把超长项返回给前端标红，
    由用户自己改短后再提交。
    """
    limits = _case_field_limits()
    overflow = []
    for key, label in CASE_TEXT_FIELDS:
        if key not in case_data:
            continue
        value = case_data.get(key)
        if value is None or value == '':
            continue
        # 步骤、断言这类结构化字段由 JSONField 承载，或前端会拼成字符串，不按文本长度卡
        if isinstance(value, (list, dict, bool, int, float)):
            continue
        text = str(value)
        limit = limits.get(key)
        if limit and len(text) > limit:
            item = {
                'field': key,
                'label': label,
                'length': len(text),
                'limit': limit,
            }
            if case_index is not None:
                item['case_index'] = case_index
            if case_name is not None:
                item['case_name'] = case_name
            overflow.append(item)
    return overflow


def _overflow_response(overflow):
    """超长统一提示：只点出第一处，其余数量概括说明"""
    first = overflow[0]
    # 名称本身超长时截断，避免提示窗被一长串名称刷屏
    case_name = (first.get('case_name') or '')[:30]
    if first.get('case_index') is not None:
        where = f"第 {first['case_index'] + 1} 条用例「{case_name}」"
    elif case_name:
        where = f"用例「{case_name}」"
    else:
        where = "当前用例"
    message = (
        f"内容超出长度限制：{where} 的「{first['label']}」现有 {first['length']} 字，"
        f"最多 {first['limit']} 字"
    )
    if len(overflow) > 1:
        message += f"；共 {len(overflow)} 处超长，已全部在页面上标红，请逐条改短后重新提交"
    else:
        message += "，请改短后重新提交"
    return JsonResponse({
        'status': 'failed',
        'message': message,
        'data': {'overflow': overflow}
    }, status=400)


def test_case_view(request):
    return render(request, 'case_platform/case_main.html')


def ai_complete_view(request):
    return render(request, 'case_platform/ai_complete.html', {
        'ai_models': get_model_choices(),
        # 前端本地校验长度用，口径与模型定义保持一致
        'case_field_labels': dict(CASE_TEXT_FIELDS),
        'case_field_limits': _case_field_limits(),
    })


def batch_import_view(request):
    return render(request, 'case_platform/batch_import.html')


def create_test_case(request):
    try:
        data = json.loads(request.body)

        # 判断是批量创建还是单个创建
        if isinstance(data, list):
            # 批量创建（AI生成的用例列表）
            if len(data) == 0:
                return JsonResponse({
                    'status': 'failed',
                    'message': '用例列表不能为空'
                }, status=400)

            # 先整体校验长度，只要有一条超长就整批不入库，
            # 避免"建了一半"让用户搞不清哪些已经存进去了
            overflow = []
            for index, case_data in enumerate(data):
                if not isinstance(case_data, dict):
                    continue
                overflow.extend(_check_case_fields(
                    case_data, case_index=index, case_name=case_data.get('name')
                ))
            if overflow:
                return _overflow_response(overflow)

            created_cases = []
            failed_cases = []

            for index, case_data in enumerate(data):
                try:
                    test_case = TestCase.objects.create(
                        name=case_data.get('name'),
                        hoster_name=case_data.get('hoster_name'),
                        case_models=case_data.get('models', []),
                        case_model=case_data.get('case_model'),
                        case_tag=case_data.get('case_tag'),
                        annotation=case_data.get('annotation'),
                        case_setup=case_data.get('case_setup'),
                        case_teardown=case_data.get('case_teardown'),
                        case_steps=case_data.get('case_steps', []),
                        case_asserts=case_data.get('case_asserts', ""),
                        exec_status=case_data.get('exec_status', {}),
                        last_update_person=case_data.get('last_update_person', '')
                    )
                    created_cases.append(test_case.to_dict())
                except Exception as e:
                    logger.error(f"创建第 {index + 1} 个用例失败: {str(e)}")
                    failed_cases.append({
                        'index': index,
                        'name': case_data.get('name', '未知'),
                        'error': str(e)
                    })

            # 返回批量创建结果
            return JsonResponse({
                'status': 'success',
                'message': f'批量创建完成：成功 {len(created_cases)} 个，失败 {len(failed_cases)} 个',
                'data': {
                    'success_count': len(created_cases),
                    'failed_count': len(failed_cases),
                    'case_ids': [case['case_id'] for case in created_cases],
                    'cases': created_cases,
                    'failed_details': failed_cases
                }
            })

        elif isinstance(data, dict):
            # 单个创建（手动填写或前端逐个创建）
            overflow = _check_case_fields(data, case_name=data.get('name'))
            if overflow:
                return _overflow_response(overflow)

            test_case = TestCase.objects.create(
                name=data.get('name'),
                hoster_name=data.get('hoster_name'),
                case_models=data.get('models', []),
                case_model=data.get('case_model'),
                case_tag=data.get('case_tag'),
                annotation=data.get('annotation'),
                case_setup=data.get('case_setup'),
                case_teardown=data.get('case_teardown'),
                case_steps=data.get('case_steps', []),
                case_asserts=data.get('case_asserts', ""),
                exec_status=data.get('exec_status', {}),
                last_update_person=data.get('last_update_person', '')
            )

            return JsonResponse({
                'status': 'success',
                'message': '创建成功',
                'data': {
                    'case_id': test_case.case_id
                }
            })

        else:
            return JsonResponse({
                'status': 'failed',
                'message': '数据格式错误，必须是对象或数组'
            }, status=400)

    except json.JSONDecodeError:
        logger.error("JSON格式错误")
        return JsonResponse({
            'status': 'failed',
            'message': 'JSON格式错误'
        }, status=400)
    except Exception as e:
        logger.error(f"创建测试用例失败: {str(e)}", exc_info=True)
        return JsonResponse({
            'status': 'failed',
            'message': f'服务器内部错误: {str(e)}'
        }, status=500)


def delete_test_case(request):
    try:
        data = json.loads(request.body)
        case_id = data.get('case_id')

        if not case_id:
            return JsonResponse({
                'status': 'failed',
                'message': '缺少用例ID'
            }, status=400)

        try:
            test_case = TestCase.objects.get(case_id=case_id)
            test_case.delete()
            return JsonResponse({
                'status': 'success',
                'message': '删除成功'
            })
        except TestCase.DoesNotExist:
            return JsonResponse({
                'status': 'failed',
                'message': '测试用例不存在'
            }, status=404)

    except json.JSONDecodeError:
        logger.error("JSON格式错误")
        return JsonResponse({
            'status': 'failed',
            'message': 'JSON格式错误'
        }, status=400)
    except Exception as e:
        logger.error(f"删除测试用例失败: {str(e)}", exc_info=True)
        return JsonResponse({
            'status': 'failed',
            'message': f'服务器内部错误: {str(e)}'
        }, status=500)


def update_test_case(request):
    try:
        data = json.loads(request.body)
        case_id = data.get('case_id')

        if not case_id:
            return JsonResponse({
                'status': 'failed',
                'message': '缺少用例ID'
            }, status=400)

        try:
            test_case = TestCase.objects.get(case_id=case_id)

            overflow = _check_case_fields(data, case_name=data.get('name') or test_case.name)
            if overflow:
                return _overflow_response(overflow)

            if 'name' in data:
                test_case.name = data['name']
            if 'hoster_name' in data:
                test_case.hoster_name = data['hoster_name']
            if 'models' in data:
                test_case.case_models = data['models']
            if 'case_model' in data:
                test_case.case_model = data['case_model']
            if 'case_tag' in data:
                test_case.case_tag = data['case_tag']
            if 'annotation' in data:
                test_case.annotation = data['annotation']
            if 'case_setup' in data:
                test_case.case_setup = data['case_setup']
            if 'case_teardown' in data:
                test_case.case_teardown = data['case_teardown']
            if 'case_steps' in data:
                test_case.case_steps = data['case_steps']
            if 'case_asserts' in data:
                test_case.case_asserts = data['case_asserts']
            if 'exec_status' in data:
                test_case.exec_status = data['exec_status']
            if 'last_update_person' in data:
                test_case.last_update_person = data['last_update_person']

            test_case.save()

            return JsonResponse({
                'status': 'success',
                'message': '更新成功'
            })
        except TestCase.DoesNotExist:
            return JsonResponse({
                'status': 'failed',
                'message': '测试用例不存在'
            }, status=404)

    except json.JSONDecodeError:
        logger.error("JSON格式错误")
        return JsonResponse({
            'status': 'failed',
            'message': 'JSON格式错误'
        }, status=400)
    except Exception as e:
        logger.error(f"更新测试用例失败: {str(e)}", exc_info=True)
        return JsonResponse({
            'status': 'failed',
            'message': f'服务器内部错误: {str(e)}'
        }, status=500)


def get_filter_options(request):
    """查询条件下拉选项：全量去重的作者、模块与标签"""
    hosters = TestCase.objects.exclude(hoster_name__isnull=True).exclude(hoster_name='') \
        .values_list('hoster_name', flat=True).distinct().order_by('hoster_name')
    models_ = TestCase.objects.exclude(case_model__isnull=True).exclude(case_model='') \
        .values_list('case_model', flat=True).distinct().order_by('case_model')
    tags = TestCase.objects.exclude(case_tag__isnull=True).exclude(case_tag='') \
        .values_list('case_tag', flat=True).distinct().order_by('case_tag')
    return JsonResponse({
        'status': 'success',
        'data': {
            'hosters': list(hosters),
            'models': list(models_),
            'tags': list(tags)
        }
    })


def get_test_case(request):
    try:

        query_params = json.loads(request.body)
        case_id = query_params.get("case_id")
        if case_id:
            try:
                test_case = TestCase.objects.get(case_id=case_id)
                return JsonResponse({
                    'status': 'success',
                    'data': test_case.to_dict()
                })
            except TestCase.DoesNotExist:
                return JsonResponse({
                    'status': 'failed',
                    'message': '测试用例不存在'
                }, status=404)
        page = int(query_params.get("page", 1))  # 不传参数情况默认为1
        page_size = int(query_params.get("page_size", 10))
        cases = TestCase.objects.all()
        query = Q()
        # 用例ID精确查询（非数字直接返回空结果）
        # 注意：case_id 参数保留给单条详情查询，列表过滤用 query_case_id
        query_id = str(query_params.get("query_case_id") or "").strip()
        if query_id:
            if query_id.isdigit():
                query &= Q(case_id=int(query_id))
            else:
                query &= Q(case_id=-1)
        # 前端参数名与模型字段名的映射
        field_alias = {"status": "exec_status__status"}
        for key, value in query_params.items():
            if not value:
                continue
            if key == "page" or key == "page_size":
                continue
            field_name = field_alias.get(key, key)
            if key == "status":
                query &= Q(**{field_name: value})
            elif field_name in [field.name for field in TestCase._meta.fields]:
                query &= Q(**{field_name: value})
        case_query = cases.filter(query).order_by("-case_id")
        paginator = Paginator(case_query, page_size)
        try:
            paginated_cases = paginator.page(page)
        except PageNotAnInteger:
            paginated_cases = paginator.page(1)
        except EmptyPage:
            paginated_cases = paginator.page(paginator.num_pages)
            page = paginator.num_pages
        # 将查询结果转换为字典列表
        data_list = []
        for case in paginated_cases:
            api_dict = case.to_dict()
            data_list.append(api_dict)
        data = {
            "status": "success",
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
    except json.JSONDecodeError:
        logger.error("JSON格式错误")
        return JsonResponse({
            'status': 'failed',
            'message': 'JSON格式错误'
        }, status=400)
    except Exception as e:
        logger.error(f"获取测试用例失败: {str(e)}", exc_info=True)
        return JsonResponse({
            'status': 'failed',
            'message': f'服务器内部错误: {str(e)}'
        }, status=500)


@require_http_methods(["POST"])
def batch_delete_test_case(request):
    """按当前查询条件批量删除用例（筛选条件与列表/导出一致，删除全部匹配记录）"""
    try:
        data = json.loads(request.body) if request.body else {}

        query = Q()
        # 用例ID精确查询（非数字直接返回空结果），与列表/导出保持一致
        query_id = str(data.get("query_case_id") or "").strip()
        if query_id:
            if query_id.isdigit():
                query &= Q(case_id=int(query_id))
            else:
                query &= Q(case_id=-1)
        field_alias = {"status": "exec_status__status"}
        for key in ("name", "hoster_name", "case_model", "case_tag", "status"):
            value = str(data.get(key) or "").strip()
            if not value:
                continue
            query &= Q(**{field_alias.get(key, key): value})

        cases = TestCase.objects.filter(query)
        count = cases.count()
        if count == 0:
            return JsonResponse({
                'status': 'failed',
                'message': '当前没有查询结果，无法删除'
            })
        cases.delete()
        logger.info(f"批量删除测试用例成功: 共删除 {count} 条")
        return JsonResponse({
            'status': 'success',
            'message': f'已删除 {count} 条用例',
            'deleted_count': count
        })

    except json.JSONDecodeError:
        logger.error("JSON格式错误")
        return JsonResponse({
            'status': 'failed',
            'message': 'JSON格式错误'
        }, status=400)
    except Exception as e:
        logger.error(f"批量删除测试用例失败: {str(e)}", exc_info=True)
        return JsonResponse({
            'status': 'failed',
            'message': f'服务器内部错误: {str(e)}'
        }, status=500)


@require_http_methods(["GET"])
def export_test_case(request):
    """导出当前查询结果为 Excel 表格（过滤条件与列表查询一致，导出全部匹配记录不分页）"""
    from io import BytesIO
    from urllib.parse import quote
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter

    try:
        query_params = request.GET
        query = Q()
        # 用例ID精确查询（非数字直接返回空结果），与列表查询保持一致
        query_id = str(query_params.get("query_case_id") or "").strip()
        if query_id:
            if query_id.isdigit():
                query &= Q(case_id=int(query_id))
            else:
                query &= Q(case_id=-1)
        field_alias = {"status": "exec_status__status"}
        for key in ("name", "hoster_name", "case_model", "case_tag", "status"):
            value = (query_params.get(key) or "").strip()
            if not value:
                continue
            query &= Q(**{field_alias.get(key, key): value})
        cases = TestCase.objects.filter(query).order_by("-case_id")
        if not cases.exists():
            return JsonResponse({
                'status': 'failed',
                'message': '当前没有查询结果，无法导出'
            })

        headers = ["用例ID", "用例名称", "作者", "模块", "标签", "注释", "前置条件",
                   "后置条件", "操作步骤", "断言", "执行状态", "更新时间", "最后更新人"]
        rows = []
        for case in cases:
            # 操作步骤兼容新旧两种键名
            step_lines = []
            steps = case.case_steps or []
            if isinstance(steps, list):
                for i, s in enumerate(steps, 1):
                    if isinstance(s, dict):
                        action = s.get("action") or s.get("step_description") or ""
                        expected = s.get("expected") or s.get("expected_result") or ""
                        step_lines.append(f"{i}. {action} => {expected}")
                    else:
                        step_lines.append(f"{i}. {s}")
            asserts = case.case_asserts
            if isinstance(asserts, (list, dict)):
                asserts_text = json.dumps(asserts, ensure_ascii=False)
            else:
                asserts_text = str(asserts or "")
            status = case.exec_status or {}
            status_text = status.get("status", "") if isinstance(status, dict) else str(status)
            update_time = case.update_time.strftime("%Y-%m-%d %H:%M:%S") if case.update_time else ""
            rows.append([
                case.case_id, case.name or "", case.hoster_name or "", case.case_model or "",
                case.case_tag or "",
                case.annotation or "", case.case_setup or "", case.case_teardown or "",
                "\n".join(step_lines), asserts_text, status_text, update_time,
                case.last_update_person or ""
            ])

        wb = Workbook()
        ws = wb.active
        ws.title = "测试用例"
        thin = Side(style="thin", color="BFBFBF")
        border = Border(left=thin, right=thin, top=thin, bottom=thin)
        base_font = Font(name="微软雅黑", size=11)
        header_font = Font(name="微软雅黑", size=11, bold=True)
        header_fill = PatternFill("solid", fgColor="D9D9D9")
        ws.append(headers)
        for cell in ws[1]:
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            cell.border = border
        for row in rows:
            ws.append(row)
        for row_cells in ws.iter_rows(min_row=2):
            for cell in row_cells:
                cell.font = base_font
                cell.alignment = Alignment(vertical="center", wrap_text=True)
                cell.border = border
        # 列宽按内容自适应（中文按2字符计），上限60
        for col_idx in range(1, len(headers) + 1):
            max_len = 0
            for row_cells in ws.iter_rows(min_row=1, min_col=col_idx, max_col=col_idx):
                text = str(row_cells[0].value or "")
                for line in text.split("\n"):
                    width = sum(2 if ord(ch) > 127 else 1 for ch in line)
                    max_len = max(max_len, width)
            ws.column_dimensions[get_column_letter(col_idx)].width = min(max(max_len + 4, 8), 60)
        ws.freeze_panes = "A2"

        buffer = BytesIO()
        wb.save(buffer)
        filename = quote("测试用例导出.xlsx")
        response = HttpResponse(
            buffer.getvalue(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        response["Content-Disposition"] = f"attachment; filename*=UTF-8''{filename}"
        return response
    except Exception as e:
        logger.error(f"导出测试用例失败: {str(e)}", exc_info=True)
        return JsonResponse({
            'status': 'failed',
            'message': f'导出失败: {str(e)}'
        }, status=500)


def generate_test_case(request):
    """根据需求自动生成测试用例（转发到 ai_service）"""
    print(request.body)
    return generate_test_case_view(request)
