# -*- coding: utf-8 -*-
"""模拟业务接口层

统一响应体：{"code": 0, "message": "ok", "data": {...}}
code 为 0 表示成功，非 0 为业务错误码；鉴权从 header 的 token 字段取令牌。
便于接口测试平台做参数化与断言。
"""
import json
from decimal import Decimal

from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from demo_biz import services
from demo_biz.models import DemoUser, Order, Payment, Product, Wallet, WalletFlow, Withdraw

DEFAULT_PAGE_SIZE = 10
MAX_PAGE_SIZE = 100


def ok(data=None, message="ok"):
    return JsonResponse({"code": 0, "message": message, "data": data if data is not None else {}})


def fail(code, message, http_status=200):
    return JsonResponse({"code": code, "message": message, "data": {}}, status=http_status)


def biz_fail(exc):
    """业务异常转响应：4xx 错误码保留 HTTP 语义便于断言"""
    http_status = int(str(exc.code)[:3]) if str(exc.code).startswith(("4", "5")) else 200
    return fail(exc.code, exc.message, http_status if 400 <= http_status < 600 else 200)


def body(request):
    """解析请求体，兼容 JSON 与表单"""
    if request.body:
        try:
            data = json.loads(request.body)
            return data if isinstance(data, dict) else {}
        except (ValueError, TypeError):
            return {}
    return {k: v for k, v in request.POST.items()}


def get_token(request):
    token = request.headers.get("token") or request.GET.get("token") or ""
    if not token:
        auth = request.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            token = auth[7:]
    return token.strip()


def need_auth(request, admin_only=False):
    """鉴权并返回 (user, 失败响应)"""
    user, err = services.auth_by_token(get_token(request))
    if err:
        return None, biz_fail(err)
    if admin_only and user.role != DemoUser.ROLE_ADMIN:
        return None, fail(40304, "需要管理员权限", 403)
    return user, None


def page_params(request):
    try:
        page = max(int(request.GET.get("page", 1)), 1)
    except (TypeError, ValueError):
        page = 1
    try:
        size = min(max(int(request.GET.get("page_size", DEFAULT_PAGE_SIZE)), 1), MAX_PAGE_SIZE)
    except (TypeError, ValueError):
        size = DEFAULT_PAGE_SIZE
    return page, size


def paged(queryset, page, size, serializer):
    total = queryset.count()
    rows = [serializer(o) for o in queryset[(page - 1) * size: page * size]]
    return {"total": total, "page": page, "page_size": size, "list": rows}


# ============================================================
# 辅助接口
# ============================================================

@csrf_exempt
@require_http_methods(["GET"])
def health(request):
    """健康检查"""
    return ok({"service": "demo_biz", "status": "up"})


@csrf_exempt
@require_http_methods(["POST"])
def seed_data(request):
    """初始化演示数据：4 个商品 + 1 个管理员 + 1 个普通用户（含初始余额）"""
    data = body(request)
    products = services.seed_products()
    admin = _ensure_user("admin001", "admin123456", "管理员", DemoUser.ROLE_ADMIN, "5000.00")
    user = _ensure_user(data.get("username") or "test001", data.get("password") or "test123456",
                        "测试用户", DemoUser.ROLE_USER, str(data.get("balance") or "1000.00"))
    return ok({
        "products": [p.to_dict() for p in products],
        "admin": {"username": admin.username, "password": data.get("password") or "admin123456"},
        "user": {"username": user.username, "password": data.get("password") or "test123456"},
    }, "演示数据已就绪")


def _ensure_user(username, password, nickname, role, balance):
    user = DemoUser.objects.filter(username=username).first()
    if not user:
        user = services.register(username, password, nickname=nickname)
        DemoUser.objects.filter(id=user.id).update(role=role)
        user.refresh_from_db()
    wallet, _ = Wallet.objects.get_or_create(user=user)
    target = Decimal(str(balance))
    if wallet.balance < target:
        services.recharge(user, target - wallet.balance, remark="初始化余额")
    return user


# ============================================================
# 登录注册
# ============================================================

@csrf_exempt
@require_http_methods(["POST"])
def register(request):
    """注册新用户并初始化钱包"""
    data = body(request)
    try:
        user = services.register(data.get("username"), data.get("password"),
                                 data.get("nickname", ""), data.get("phone", ""), data.get("email", ""))
    except services.BizError as e:
        return biz_fail(e)
    return ok(user.to_dict(), "注册成功")


@csrf_exempt
@require_http_methods(["POST"])
def login(request):
    """账号密码登录，返回令牌"""
    data = body(request)
    try:
        result = services.login(data.get("username"), data.get("password"))
    except services.BizError as e:
        return biz_fail(e)
    return ok(result, "登录成功")


@csrf_exempt
@require_http_methods(["POST"])
def logout(request):
    """退出登录，令牌失效"""
    user, err = need_auth(request)
    if err:
        return err
    services.logout(user)
    return ok(message="已退出登录")


@csrf_exempt
@require_http_methods(["GET"])
def profile(request):
    """当前登录用户信息"""
    user, err = need_auth(request)
    if err:
        return err
    wallet = Wallet.objects.filter(user=user).first()
    info = user.to_dict()
    info["balance"] = str(wallet.balance) if wallet else "0.00"
    return ok(info)


# ============================================================
# 用户系统
# ============================================================

@csrf_exempt
@require_http_methods(["GET"])
def user_detail(request):
    """查询用户详情，支持查自己或管理员查他人"""
    user, err = need_auth(request)
    if err:
        return err
    target_id = request.GET.get("user_id") or user.id
    if str(target_id) != str(user.id) and user.role != DemoUser.ROLE_ADMIN:
        return fail(40305, "只能查询本人信息", 403)
    target = DemoUser.objects.filter(id=target_id).first()
    if not target:
        return fail(40404, "用户不存在", 404)
    wallet = Wallet.objects.filter(user=target).first()
    info = target.to_dict()
    info["balance"] = str(wallet.balance) if wallet else "0.00"
    info["frozen"] = str(wallet.frozen) if wallet else "0.00"
    return ok(info)


@csrf_exempt
@require_http_methods(["POST"])
def user_update(request):
    """修改个人资料（昵称/手机号/邮箱）"""
    user, err = need_auth(request)
    if err:
        return err
    data = body(request)
    fields = []
    for field, limit in (("nickname", 40), ("phone", 20), ("email", 120)):
        if field in data:
            value = str(data.get(field) or "")
            if len(value) > limit:
                return fail(40021, f"{field} 长度不能超过 {limit} 位", 400)
            setattr(user, field, value)
            fields.append(field)
    if not fields:
        return fail(40022, "没有需要修改的字段", 400)
    if "phone" in fields and user.phone and not (user.phone.isdigit() and len(user.phone) == 11):
        return fail(40023, "手机号需为 11 位数字", 400)
    if "email" in fields and user.email and "@" not in user.email:
        return fail(40024, "邮箱格式不正确", 400)
    # 手机号与邮箱在平台内唯一，占用他人标识直接拒绝
    if "phone" in fields and user.phone:
        if DemoUser.objects.exclude(id=user.id).filter(phone=user.phone).exists():
            return fail(40903, "该手机号已被其他账号使用", 409)
    if "email" in fields and user.email:
        if DemoUser.objects.exclude(id=user.id).filter(email=user.email).exists():
            return fail(40904, "该邮箱已被其他账号使用", 409)
    user.save(update_fields=fields + ["update_time"])
    return ok(user.to_dict(), "资料已更新")


@csrf_exempt
@require_http_methods(["POST"])
def change_password(request):
    """修改密码，改密后原有令牌失效"""
    user, err = need_auth(request)
    if err:
        return err
    data = body(request)
    if services.hash_password(data.get("old_password") or "") != user.password:
        return fail(40105, "原密码不正确", 400)
    new_password = data.get("new_password") or ""
    if len(new_password) < 6:
        return fail(40003, "新密码长度不能少于 6 位", 400)
    user.password = services.hash_password(new_password)
    user.save(update_fields=["password", "update_time"])
    services.logout(user)
    return ok(message="密码已修改，请重新登录")


@csrf_exempt
@require_http_methods(["GET"])
def user_list(request):
    """用户列表（管理员）"""
    user, err = need_auth(request, admin_only=True)
    if err:
        return err
    page, size = page_params(request)
    queryset = DemoUser.objects.all().order_by("-id")
    keyword = request.GET.get("keyword")
    if keyword:
        queryset = queryset.filter(username__contains=keyword)
    if request.GET.get("status"):
        queryset = queryset.filter(status=request.GET["status"])
    return ok(paged(queryset, page, size, lambda o: o.to_dict()))


@csrf_exempt
@require_http_methods(["POST"])
def user_status(request):
    """锁定/解锁用户（管理员）"""
    admin, err = need_auth(request, admin_only=True)
    if err:
        return err
    data = body(request)
    target = DemoUser.objects.filter(id=data.get("user_id")).first()
    if not target:
        return fail(40404, "用户不存在", 404)
    status = data.get("status")
    if status not in (DemoUser.STATUS_ACTIVE, DemoUser.STATUS_LOCKED):
        return fail(40025, "状态值只能是 active 或 locked", 400)
    if str(target.id) == str(admin.id):
        return fail(40026, "不能操作自己的账号", 400)
    target.status = status
    target.save(update_fields=["status", "update_time"])
    return ok(target.to_dict(), "账号状态已更新")


# ============================================================
# 钱包
# ============================================================

@csrf_exempt
@require_http_methods(["GET"])
def wallet_balance(request):
    """查询余额"""
    user, err = need_auth(request)
    if err:
        return err
    wallet = Wallet.objects.filter(user=user).first() or Wallet.objects.create(user=user)
    return ok({"balance": str(wallet.balance), "frozen": str(wallet.frozen),
               "total": str(wallet.balance + wallet.frozen)})


@csrf_exempt
@require_http_methods(["POST"])
def wallet_recharge(request):
    """充值，pay_no 相同视为重复提交"""
    user, err = need_auth(request)
    if err:
        return err
    data = body(request)
    try:
        result = services.recharge(user, data.get("amount"), data.get("pay_no"), data.get("remark", ""))
    except services.BizError as e:
        return biz_fail(e)
    except (TypeError, ValueError):
        return fail(40004, "金额格式不正确", 400)
    return ok(result, "充值成功")


@csrf_exempt
@require_http_methods(["GET"])
def wallet_flows(request):
    """资金流水"""
    user, err = need_auth(request)
    if err:
        return err
    page, size = page_params(request)
    queryset = WalletFlow.objects.filter(user=user).order_by("-id")
    if request.GET.get("biz_type"):
        queryset = queryset.filter(biz_type=request.GET["biz_type"])
    if request.GET.get("direction"):
        queryset = queryset.filter(direction=request.GET["direction"])
    return ok(paged(queryset, page, size, lambda o: {
        "flow_id": o.id, "direction": o.direction, "biz_type": o.biz_type,
        "amount": str(o.amount), "balance_after": str(o.balance_after),
        "biz_no": o.biz_no, "remark": o.remark,
        "create_time": o.create_time.strftime("%Y-%m-%d %H:%M:%S"),
    }))


# ============================================================
# 商品与订单
# ============================================================

@csrf_exempt
@require_http_methods(["GET"])
def product_list(request):
    """商品列表"""
    queryset = Product.objects.all().order_by("id")
    if request.GET.get("status"):
        queryset = queryset.filter(status=request.GET["status"])
    if request.GET.get("keyword"):
        queryset = queryset.filter(name__contains=request.GET["keyword"])
    page, size = page_params(request)
    return ok(paged(queryset, page, size, lambda o: o.to_dict()))


@csrf_exempt
@require_http_methods(["POST"])
def order_create(request):
    """创建订单（下单扣库存，不扣款）"""
    user, err = need_auth(request)
    if err:
        return err
    data = body(request)
    try:
        order = services.create_order(user, data.get("product_id"), data.get("quantity", 1),
                                      data.get("remark", ""))
    except services.BizError as e:
        return biz_fail(e)
    return ok(order, "下单成功")


@csrf_exempt
@require_http_methods(["GET"])
def order_detail(request):
    """订单详情"""
    user, err = need_auth(request)
    if err:
        return err
    order = Order.objects.filter(order_no=request.GET.get("order_no")).select_related("product").first()
    if not order:
        return fail(40403, "订单不存在", 404)
    if order.user_id != user.id and user.role != DemoUser.ROLE_ADMIN:
        return fail(40306, "不能查看他人的订单", 403)
    return ok(order.to_dict())


@csrf_exempt
@require_http_methods(["GET"])
def order_list(request):
    """订单列表"""
    user, err = need_auth(request)
    if err:
        return err
    page, size = page_params(request)
    queryset = Order.objects.filter(user=user).select_related("product").order_by("-id")
    if request.GET.get("status"):
        queryset = queryset.filter(status=request.GET["status"])
    return ok(paged(queryset, page, size, lambda o: o.to_dict()))


@csrf_exempt
@require_http_methods(["POST"])
def order_cancel(request):
    """取消待支付订单"""
    user, err = need_auth(request)
    if err:
        return err
    try:
        order = services.cancel_order(user, body(request).get("order_no"))
    except services.BizError as e:
        return biz_fail(e)
    return ok(order, "订单已取消")


# ============================================================
# 支付
# ============================================================

@csrf_exempt
@require_http_methods(["POST"])
def payment_pay(request):
    """余额支付订单，pay_no 相同视为重复支付"""
    user, err = need_auth(request)
    if err:
        return err
    data = body(request)
    try:
        order = services.pay_order(user, data.get("order_no"), data.get("pay_no"))
    except services.BizError as e:
        return biz_fail(e)
    return ok(order, "支付成功")


@csrf_exempt
@require_http_methods(["GET"])
def payment_list(request):
    """支付记录"""
    user, err = need_auth(request)
    if err:
        return err
    page, size = page_params(request)
    queryset = Payment.objects.filter(user=user).order_by("-id")
    return ok(paged(queryset, page, size, lambda o: {
        "pay_no": o.pay_no, "order_no": o.order.order_no, "amount": str(o.amount),
        "status": o.status, "channel": o.channel,
        "create_time": o.create_time.strftime("%Y-%m-%d %H:%M:%S"),
    }))


# ============================================================
# 提现
# ============================================================

@csrf_exempt
@require_http_methods(["POST"])
def withdraw_apply(request):
    """申请提现，冻结余额"""
    user, err = need_auth(request)
    if err:
        return err
    data = body(request)
    try:
        record = services.withdraw_apply(user, data.get("amount"), data.get("account"))
    except services.BizError as e:
        return biz_fail(e)
    except (TypeError, ValueError):
        return fail(40008, "金额格式不正确", 400)
    return ok(record, "提现申请已提交")


@csrf_exempt
@require_http_methods(["GET"])
def withdraw_list(request):
    """提现记录"""
    user, err = need_auth(request)
    if err:
        return err
    page, size = page_params(request)
    queryset = Withdraw.objects.filter(user=user).order_by("-id")
    if request.GET.get("status"):
        queryset = queryset.filter(status=request.GET["status"])
    return ok(paged(queryset, page, size, lambda o: o.to_dict()))


@csrf_exempt
@require_http_methods(["GET"])
def withdraw_detail(request):
    """提现单详情"""
    user, err = need_auth(request)
    if err:
        return err
    record = Withdraw.objects.filter(withdraw_no=request.GET.get("withdraw_no")).first()
    if not record:
        return fail(40401, "提现单不存在", 404)
    if record.user_id != user.id and user.role != DemoUser.ROLE_ADMIN:
        return fail(40307, "不能查看他人的提现单", 403)
    return ok(record.to_dict())


@csrf_exempt
@require_http_methods(["POST"])
def withdraw_audit(request):
    """审核提现（管理员）：通过扣冻结，驳回退回余额"""
    admin, err = need_auth(request, admin_only=True)
    if err:
        return err
    data = body(request)
    approve = data.get("approve")
    if isinstance(approve, str):
        approve = approve.lower() in ("true", "1", "yes")
    if approve is None:
        return fail(40011, "审核结果参数不正确", 400)
    try:
        record = services.withdraw_audit(data.get("withdraw_no"), bool(approve), data.get("reason", ""))
    except services.BizError as e:
        return biz_fail(e)
    return ok(record, "审核完成")
