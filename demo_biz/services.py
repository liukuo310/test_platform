# -*- coding: utf-8 -*-
"""模拟业务核心逻辑

所有金额运算使用 Decimal，涉及多表写入的操作放在事务里，
余额扣减使用行锁（select_for_update）避免并发扣成负数。
"""
import hashlib
import secrets
import uuid
from datetime import timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from demo_biz.models import (
    AuthToken, DemoUser, Order, Payment, Product, Wallet, WalletFlow, Withdraw,
)

# 业务规则常量，测试代码据此构造边界用例
TOKEN_EXPIRE_HOURS = 24
PASSWORD_MAX_FAIL_BEFORE_LOCK = 5
MIN_RECHARGE_AMOUNT = Decimal("0.01")
MAX_RECHARGE_AMOUNT = Decimal("50000.00")
DAILY_RECHARGE_LIMIT = Decimal("20000.00")     # 同一账号单日累计充值上限
MIN_ORDER_QUANTITY = 1
MAX_ORDER_QUANTITY = 99
MIN_WITHDRAW_AMOUNT = Decimal("1.00")
MAX_WITHDRAW_AMOUNT = Decimal("20000.00")
WITHDRAW_FEE_RATE = Decimal("0.006")          # 提现手续费 0.6%
MAX_FREEZE_TIMES = 3                           # 同一用户进行中提现单上限


class BizError(Exception):
    """业务异常：带错误码与提示语，接口层直接转成响应体"""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def make_no(prefix):
    """生成业务单号：前缀 + 时间戳 + 随机串"""
    return f"{prefix}{timezone.now().strftime('%Y%m%d%H%M%S')}{secrets.token_hex(4)}".upper()


# ============================================================
# 登录鉴权
# ============================================================

def register(username, password, nickname="", phone="", email=""):
    if not username or not password:
        raise BizError(40001, "用户名和密码不能为空")
    if len(username) < 3 or len(username) > 20:
        raise BizError(40002, "用户名长度需在 3-20 位之间")
    if len(password) < 6:
        raise BizError(40003, "密码长度不能少于 6 位")
    if DemoUser.objects.filter(username=username).exists():
        raise BizError(40901, "用户名已存在")

    with transaction.atomic():
        user = DemoUser.objects.create(
            username=username, password=hash_password(password),
            nickname=nickname or username, phone=phone, email=email,
        )
        Wallet.objects.create(user=user)
    return user


def login(username, password):
    """校验账号并签发令牌。账号被锁定时拒绝登录"""
    user = DemoUser.objects.filter(username=username).first()
    if not user or user.password != hash_password(password or ""):
        raise BizError(40101, "用户名或密码错误")
    if user.status == DemoUser.STATUS_LOCKED:
        raise BizError(40301, f"账号已锁定，请联系管理员解锁（连续失败满 {PASSWORD_MAX_FAIL_BEFORE_LOCK} 次）")

    token = secrets.token_hex(16)
    with transaction.atomic():
        AuthToken.objects.create(
            user=user, token=token,
            expire_time=timezone.now() + timedelta(hours=TOKEN_EXPIRE_HOURS),
        )
        user.token = token
        user.login_count += 1
        user.save(update_fields=["token", "login_count", "update_time"])
    return {"token": token, "user": user.to_dict(),
            "expire_in": TOKEN_EXPIRE_HOURS * 3600}


def logout(user):
    if user:
        AuthToken.objects.filter(user=user, is_valid=True).update(is_valid=False)
        DemoUser.objects.filter(id=user.id).update(token="")


def auth_by_token(token):
    """按令牌取用户，返回 (user, 错误码)。令牌缺失/无效/过期分别返回不同错误码"""
    if not token:
        return None, BizError(40102, "缺少登录令牌")
    record = AuthToken.objects.filter(token=token, is_valid=True).select_related("user").first()
    if not record:
        return None, BizError(40103, "登录令牌无效，请重新登录")
    if record.expired:
        return None, BizError(40104, "登录已过期，请重新登录")
    return record.user, None


# ============================================================
# 钱包
# ============================================================

def _money(value):
    """金额规范化到 2 位小数；非数字视为金额格式错误"""
    try:
        amount = Decimal(str(0 if value in (None, "") else value))
    except InvalidOperation:
        raise BizError(40004, "金额格式不合法")
    return amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _change_balance(user, direction, amount, biz_type, biz_no=None, remark=""):
    """加减余额并记流水；biz_no 重复视为重复请求"""
    if biz_no and WalletFlow.objects.filter(biz_no=biz_no).exists():
        raise BizError(40902, "请求已处理，请勿重复提交")

    wallet = Wallet.objects.select_for_update().get(user=user)
    amount = _money(amount)
    if direction == WalletFlow.DIRECTION_OUT and wallet.balance < amount:
        raise BizError(40005, "余额不足")

    wallet.balance = wallet.balance + (amount if direction == WalletFlow.DIRECTION_IN else -amount)
    wallet.version += 1
    wallet.save(update_fields=["balance", "version", "update_time"])
    WalletFlow.objects.create(
        user=user, direction=direction, biz_type=biz_type, amount=amount,
        balance_after=wallet.balance, biz_no=biz_no, remark=remark,
    )
    return wallet


def recharge(user, amount, pay_no=None, remark=""):
    amount = _money(amount)
    if amount < MIN_RECHARGE_AMOUNT:
        raise BizError(40004, f"充值金额需大于 {MIN_RECHARGE_AMOUNT} 元")
    if amount > MAX_RECHARGE_AMOUNT:
        raise BizError(40006, f"单笔充值不能超过 {MAX_RECHARGE_AMOUNT} 元")

    # 单日上限按当日已入账的充值流水累计，防止绕过单笔上限拆分充值
    day_start = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
    today = WalletFlow.objects.filter(
        user=user, direction=WalletFlow.DIRECTION_IN, biz_type="recharge",
        create_time__gte=day_start, create_time__lt=day_start + timedelta(days=1),
    ).aggregate(total=Sum("amount"))["total"] or Decimal("0.00")
    if today + amount > DAILY_RECHARGE_LIMIT:
        raise BizError(40028, f"当日累计充值不能超过 {DAILY_RECHARGE_LIMIT} 元，已充 {today} 元")

    with transaction.atomic():
        wallet = _change_balance(user, WalletFlow.DIRECTION_IN, amount, "recharge",
                                 biz_no=pay_no or make_no("RC"), remark=remark)
    return {"balance": str(wallet.balance), "frozen": str(wallet.frozen)}


def withdraw_apply(user, amount, account):
    """申请提现：校验额度与账号，冻结余额"""
    amount = _money(amount)
    if not account:
        raise BizError(40007, "收款账号不能为空")
    if amount < MIN_WITHDRAW_AMOUNT:
        raise BizError(40008, f"单笔提现不能低于 {MIN_WITHDRAW_AMOUNT} 元")
    if amount > MAX_WITHDRAW_AMOUNT:
        raise BizError(40009, f"单笔提现不能超过 {MAX_WITHDRAW_AMOUNT} 元")
    if Withdraw.objects.filter(user=user, status=Withdraw.PENDING).count() >= MAX_FREEZE_TIMES:
        raise BizError(40010, f"进行中的提现单已达 {MAX_FREEZE_TIMES} 笔，请等待审核")

    fee = (amount * WITHDRAW_FEE_RATE).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    actual = amount - fee
    with transaction.atomic():
        wallet = Wallet.objects.select_for_update().get(user=user)
        if wallet.balance < amount:
            raise BizError(40005, "可提现余额不足")
        wallet.balance = wallet.balance - amount
        wallet.frozen = wallet.frozen + amount
        wallet.version += 1
        wallet.save(update_fields=["balance", "frozen", "version", "update_time"])
        record = Withdraw.objects.create(
            withdraw_no=make_no("WD"), user=user, amount=amount, fee=fee,
            actual_amount=actual, account=account,
        )
    return record.to_dict()


def withdraw_audit(withdraw_no, approve, reason=""):
    """审核提现：通过则扣冻结、记支出流水；驳回则把金额解冻回余额"""
    if approve not in (True, False):
        raise BizError(40011, "审核结果参数不正确")
    with transaction.atomic():
        record = Withdraw.objects.select_for_update().filter(withdraw_no=withdraw_no).first()
        if not record:
            raise BizError(40401, "提现单不存在")
        if record.status != Withdraw.PENDING:
            raise BizError(40012, f"该提现单已处理（当前状态：{record.get_status_display()}）")

        wallet = Wallet.objects.select_for_update().get(user=record.user)
        if approve:
            wallet.frozen = wallet.frozen - record.amount
            wallet.version += 1
            wallet.save(update_fields=["frozen", "version", "update_time"])
            WalletFlow.objects.create(
                user=record.user, direction=WalletFlow.DIRECTION_OUT, biz_type="withdraw",
                amount=record.amount, balance_after=wallet.balance,
                biz_no=record.withdraw_no, remark=f"提现到账，手续费 {record.fee} 元",
            )
            record.status = Withdraw.APPROVED
        else:
            wallet.frozen = wallet.frozen - record.amount
            wallet.balance = wallet.balance + record.amount
            wallet.version += 1
            wallet.save(update_fields=["frozen", "balance", "version", "update_time"])
            WalletFlow.objects.create(
                user=record.user, direction=WalletFlow.DIRECTION_IN, biz_type="refund",
                amount=record.amount, balance_after=wallet.balance,
                biz_no=record.withdraw_no + "RT", remark="提现已驳回，金额已退回",
            )
            record.status = Withdraw.REJECTED
            record.reject_reason = reason or "不符合提现条件"
        record.audit_time = timezone.now()
        record.save(update_fields=["status", "reject_reason", "audit_time"])
    return record.to_dict()


# ============================================================
# 商品与订单
# ============================================================

def create_order(user, product_id, quantity, remark=""):
    """下单：校验商品可售、数量合法并扣库存；未支付不扣余额"""
    try:
        quantity = int(quantity)
    except (TypeError, ValueError):
        raise BizError(40013, "购买数量必须是整数")
    if quantity < MIN_ORDER_QUANTITY or quantity > MAX_ORDER_QUANTITY:
        raise BizError(40014, f"购买数量需在 {MIN_ORDER_QUANTITY}-{MAX_ORDER_QUANTITY} 之间")

    with transaction.atomic():
        product = Product.objects.select_for_update().filter(id=product_id).first()
        if not product:
            raise BizError(40402, "商品不存在")
        if product.status != Product.ON:
            raise BizError(40015, "商品已下架")
        if product.stock < quantity:
            raise BizError(40016, f"库存不足，当前剩余 {product.stock}")

        product.stock -= quantity
        product.save(update_fields=["stock"])
        order = Order.objects.create(
            order_no=make_no("OD"), user=user, product=product, quantity=quantity,
            unit_price=product.price, total_amount=_money(product.price * quantity), remark=remark,
        )
    return order.to_dict()


def pay_order(user, order_no, pay_no=None):
    """余额支付：金额须与订单一致，重复支付与非本人订单均拦截"""
    with transaction.atomic():
        order = Order.objects.select_for_update().filter(order_no=order_no).first()
        if not order:
            raise BizError(40403, "订单不存在")
        if order.user_id != user.id:
            raise BizError(40302, "不能支付他人的订单")

        # 幂等优先于状态判断：携带同一支付单号的重发请求应识别为重复提交
        biz_no = pay_no or make_no("PY")
        if Payment.objects.filter(pay_no=biz_no).exists():
            raise BizError(40902, "请求已处理，请勿重复提交")

        if order.status == Order.PAID:
            raise BizError(40017, "订单已支付，请勿重复支付")
        if order.status != Order.PENDING:
            raise BizError(40018, f"订单当前状态不可支付（{order.get_status_display()}）")

        wallet = Wallet.objects.select_for_update().get(user=user)
        if wallet.balance < order.total_amount:
            raise BizError(40005, "余额不足，请先充值")

        wallet.balance = wallet.balance - order.total_amount
        wallet.version += 1
        wallet.save(update_fields=["balance", "version", "update_time"])
        WalletFlow.objects.create(
            user=user, direction=WalletFlow.DIRECTION_OUT, biz_type="pay",
            amount=order.total_amount, balance_after=wallet.balance,
            biz_no=biz_no, remark=f"支付订单 {order.order_no}",
        )
        Payment.objects.create(pay_no=biz_no, order=order, user=user, amount=order.total_amount)

        order.status = Order.PAID
        order.pay_time = timezone.now()
        order.save(update_fields=["status", "pay_time"])
        order.product.sales += order.quantity
        order.product.save(update_fields=["sales"])
    return order.to_dict()


def cancel_order(user, order_no):
    """取消待支付订单并回补库存"""
    with transaction.atomic():
        order = Order.objects.select_for_update().filter(order_no=order_no).first()
        if not order:
            raise BizError(40403, "订单不存在")
        if order.user_id != user.id:
            raise BizError(40303, "不能操作他人的订单")
        if order.status == Order.CANCELLED:
            raise BizError(40019, "订单已取消")
        if order.status != Order.PENDING:
            raise BizError(40020, f"只有待支付订单可以取消（当前：{order.get_status_display()}）")

        order.status = Order.CANCELLED
        order.save(update_fields=["status"])
        product = Product.objects.select_for_update().get(id=order.product_id)
        product.stock += order.quantity
        product.save(update_fields=["stock"])
    return order.to_dict()


def hash_password(raw):
    return hashlib.sha256(f"demo_biz::{raw}".encode("utf-8")).hexdigest()


def seed_products():
    """初始化演示商品，供接口测试前置准备"""
    seed = [
        ("会员月卡", "30.00", 100, Product.ON),
        ("会员季卡", "88.00", 50, Product.ON),
        ("限量礼盒", "1999.00", 3, Product.ON),
        ("已下架商品", "9.90", 10, Product.OFF),
    ]
    created = []
    for name, price, stock, status in seed:
        product, _ = Product.objects.update_or_create(
            name=name, defaults={"price": Decimal(price), "stock": stock, "status": status},
        )
        created.append(product)
    return created
