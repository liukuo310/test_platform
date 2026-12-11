from django.shortcuts import render
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
import json


def feature_platform_view(request):
    """业务功能后台主页"""
    return render(request, 'feature_platform/feature_main.html')


@csrf_exempt
def update_user_level(request):
    """更新用户等级"""
    if request.method == 'POST':
        try:
            data = json.loads(request.body)
            uid = data.get('uid')
            level = data.get('level')

            # TODO: 实现具体的业务逻辑

            return JsonResponse({
                'status': 'success',
                'message': f'用户 {uid} 的等级已更新为 LV{level} '
                           f'表名：user_level， 命令行：UPDATE user_level SET level = {level} WHERE uid = {uid}'
                           f'redis: HSET user_level:{uid} level {level}'
            })
        except Exception as e:
            return JsonResponse({
                'status': 'error',
                'message': f'操作失败：{str(e)}'
            }, status=500)

    return JsonResponse({
        'status': 'error',
        'message': '不支持的请求方法'
    }, status=405)


@csrf_exempt
def update_user_points(request):
    """更新用户积分"""
    if request.method == 'POST':
        try:
            data = json.loads(request.body)
            uid = data.get('uid')
            points = data.get('points')

            # TODO: 实现具体的业务逻辑

            action = '增加' if points > 0 else '减少'
            return JsonResponse({
                'status': 'success',
                'message': f'用户 {uid} 的积分已{action}{abs(points)}点'
                           f'表名：user_points， 命令行：UPDATE user_points SET points = points + {points} WHERE uid = {uid}'
                           f'redis: HSET user_points:{uid} points {points}'
            })
        except Exception as e:
            return JsonResponse({
                'status': 'error',
                'message': f'操作失败：{str(e)}'
            }, status=500)

    return JsonResponse({
        'status': 'error',
        'message': '不支持的请求方法'
    }, status=405)


@csrf_exempt
def update_user_status(request):
    """更新用户状态（封禁/解封）"""
    if request.method == 'POST':
        try:
            data = json.loads(request.body)
            uid = data.get('uid')
            action = data.get('action')
            reason = data.get('reason', '')

            # TODO: 实现具体的业务逻辑

            action_text = '封禁' if action == 'ban' else '解封'
            return JsonResponse({
                'status': 'success',
                'message': f'用户 {uid} 已{action_text}'
                           f'表名：user_status， 命令行：UPDATE user_status SET status = {action} WHERE uid = {uid}'
                           f'redis: HSET user_status:{uid} status {action}'
            })
        except Exception as e:
            return JsonResponse({
                'status': 'error',
                'message': f'操作失败：{str(e)}'
            }, status=500)

    return JsonResponse({
        'status': 'error',
        'message': '不支持的请求方法'
    }, status=405)


@csrf_exempt
def batch_operation(request):
    """批量操作"""
    if request.method == 'POST':
        try:
            data = json.loads(request.body)
            uids = data.get('uids', [])
            action = data.get('action')

            # TODO: 实现具体的业务逻辑

            # 将 UID 列表转换为字符串格式，用于 SQL 和 Redis
            uids_str = ', '.join([str(uid) for uid in uids])
            uids_tuple = f"({uids_str})"

            return JsonResponse({
                'status': 'success',
                'message': f'成功处理 {len(uids)} 个用户\n'
                           f'表名：user_status\n'
                           f'命令行：UPDATE user_status SET status = \'{action}\' WHERE uid IN {uids_tuple}\n'
                           f'redis: 批量执行 HSET user_status:{{uid}} status {action} (对每个uid执行，共{len(uids)}次)'
            })
        except Exception as e:
            return JsonResponse({
                'status': 'error',
                'message': f'操作失败：{str(e)}'
            }, status=500)

    return JsonResponse({
        'status': 'error',
        'message': '不支持的请求方法'
    }, status=405)
