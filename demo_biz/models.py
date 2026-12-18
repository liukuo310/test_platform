# -*- coding: utf-8 -*-
"""模拟业务数据模型：用户、钱包与流水、商品、订单、支付单、提现单

设计目标是给接口测试提供可验证的分支：参数校验、鉴权、状态机、
幂等、余额与库存边界、金额精度。金额统一用 Decimal 避免浮点误差。
"""
from decimal import Decimal

from django.db import models


class DemoUser(models.Model):
    """业务用户。status 用于验证被禁用账号无法访问业务接口"""

    STATUS_ACTIVE = "active"
    STATUS_LOCKED = "locked"
    STATUS_CHOICES = [
        (STATUS_ACTIVE, "正常"),
        (STATUS_LOCKED, "已锁定"),
    ]
    ROLE_USER = "user"
    ROLE_ADMIN = "admin"
    ROLE_CHOICES = [
        (ROLE_USER, "普通用户"),
        (ROLE_ADMIN, "管理员"),
    ]

    username = models.CharField("用户名", max_length=40, unique=True)
    password = models.CharField("密码", max_length=128)
    nickname = models.CharField("昵称", max_length=40, blank=True, default="")
    phone = models.CharField("手机号", max_length=20, blank=True, default="")
    email = models.CharField("邮箱", max_length=120, blank=True, default="")
    role = models.CharField("角色", max_length=10, choices=ROLE_CHOICES, default=ROLE_USER)
    status = models.CharField("状态", max_length=10, choices=STATUS_CHOICES, default=STATUS_ACTIVE)
    token = models.CharField("登录令牌", max_length=64, blank=True, default="", db_index=True)
    login_count = models.IntegerField("登录次数", default=0)
    create_time = models.DateTimeField("创建时间", auto_now_add=True)
    update_time = models.DateTimeField("更新时间", auto_now=True)

    def __str__(self):
        return f"{self.id}-{self.username}"

    def to_dict(self):
        return {
            "user_id": self.id,
            "username": self.username,
            "nickname": self.nickname,
            "phone": self.phone,
            "email": self.email,
            "role": self.role,
            "status": self.status,
            "login_count": self.login_count,
            "create_time": self.create_time.strftime("%Y-%m-%d %H:%M:%S"),
        }


class AuthToken(models.Model):
    """登录令牌。带过期时间，用于验证令牌过期与登出后不可用"""

    user = models.ForeignKey(DemoUser, verbose_name="用户", on_delete=models.CASCADE, related_name="tokens")
    token = models.CharField("令牌", max_length=64, unique=True, db_index=True)
    expire_time = models.DateTimeField("过期时间")
    is_valid = models.BooleanField("是否有效", default=True)
    create_time = models.DateTimeField("创建时间", auto_now_add=True)

    @property
    def expired(self):
        from django.utils import timezone
        return self.expire_time < timezone.now()


class Wallet(models.Model):
    """钱包。balance 为可用余额，frozen 为提现冻结金额"""

    user = models.OneToOneField(DemoUser, verbose_name="用户", on_delete=models.CASCADE, related_name="wallet")
    balance = models.DecimalField("可用余额", max_digits=14, decimal_places=2, default=Decimal("0.00"))
    frozen = models.DecimalField("冻结金额", max_digits=14, decimal_places=2, default=Decimal("0.00"))
    version = models.IntegerField("乐观锁版本", default=0)
    update_time = models.DateTimeField("更新时间", auto_now=True)


class WalletFlow(models.Model):
    """资金流水。biz_no 唯一，用于验证充值等写操作的幂等性"""

    DIRECTION_IN = "in"
    DIRECTION_OUT = "out"
    DIRECTION_CHOICES = [
        (DIRECTION_IN, "收入"),
        (DIRECTION_OUT, "支出"),
    ]
    BIZ_CHOICES = [
        ("recharge", "充值"),
        ("pay", "消费"),
        ("refund", "退款"),
        ("withdraw", "提现"),
    ]

    user = models.ForeignKey(DemoUser, verbose_name="用户", on_delete=models.CASCADE, related_name="flows")
    direction = models.CharField("收支方向", max_length=5, choices=DIRECTION_CHOICES)
    biz_type = models.CharField("业务类型", max_length=20, choices=BIZ_CHOICES)
    amount = models.DecimalField("变动金额", max_digits=14, decimal_places=2)
    balance_after = models.DecimalField("变动后余额", max_digits=14, decimal_places=2)
    biz_no = models.CharField("业务单号", max_length=64, unique=True, null=True, blank=True)
    remark = models.CharField("备注", max_length=200, blank=True, default="")
    create_time = models.DateTimeField("创建时间", auto_now_add=True)


class Product(models.Model):
    """商品。stock 用于验证库存不足与并发扣减"""

    ON = "on"
    OFF = "off"
    STATUS_CHOICES = [
        (ON, "上架"),
        (OFF, "下架"),
    ]

    name = models.CharField("商品名", max_length=80)
    price = models.DecimalField("单价", max_digits=12, decimal_places=2)
    stock = models.IntegerField("库存", default=0)
    sales = models.IntegerField("销量", default=0)
    status = models.CharField("状态", max_length=5, choices=STATUS_CHOICES, default=ON)
    create_time = models.DateTimeField("创建时间", auto_now_add=True)

    def to_dict(self):
        return {
            "product_id": self.id,
            "name": self.name,
            "price": str(self.price),
            "stock": self.stock,
            "sales": self.sales,
            "status": self.status,
        }


class Order(models.Model):
    """订单。状态机：待支付 → 已支付 → 已完成，待支付可取消"""

    PENDING = "pending"
    PAID = "paid"
    FINISHED = "finished"
    CANCELLED = "cancelled"
    STATUS_CHOICES = [
        (PENDING, "待支付"),
        (PAID, "已支付"),
        (FINISHED, "已完成"),
        (CANCELLED, "已取消"),
    ]

    order_no = models.CharField("订单号", max_length=32, unique=True)
    user = models.ForeignKey(DemoUser, verbose_name="用户", on_delete=models.CASCADE, related_name="orders")
    product = models.ForeignKey(Product, verbose_name="商品", on_delete=models.PROTECT, related_name="orders")
    quantity = models.IntegerField("数量", default=1)
    unit_price = models.DecimalField("下单单价", max_digits=12, decimal_places=2)
    total_amount = models.DecimalField("订单总额", max_digits=14, decimal_places=2)
    status = models.CharField("状态", max_length=10, choices=STATUS_CHOICES, default=PENDING)
    remark = models.CharField("备注", max_length=200, blank=True, default="")
    create_time = models.DateTimeField("创建时间", auto_now_add=True)
    pay_time = models.DateTimeField("支付时间", null=True, blank=True)

    def to_dict(self):
        return {
            "order_no": self.order_no,
            "user_id": self.user_id,
            "product_id": self.product_id,
            "product_name": self.product.name,
            "quantity": self.quantity,
            "unit_price": str(self.unit_price),
            "total_amount": str(self.total_amount),
            "status": self.status,
            "remark": self.remark,
            "create_time": self.create_time.strftime("%Y-%m-%d %H:%M:%S"),
            "pay_time": self.pay_time.strftime("%Y-%m-%d %H:%M:%S") if self.pay_time else None,
        }


class Payment(models.Model):
    """支付单。pay_no 唯一，用于验证重复支付被拦截"""

    SUCCESS = "success"
    FAIL = "fail"
    STATUS_CHOICES = [
        (SUCCESS, "成功"),
        (FAIL, "失败"),
    ]

    pay_no = models.CharField("支付单号", max_length=64, unique=True)
    order = models.ForeignKey(Order, verbose_name="订单", on_delete=models.PROTECT, related_name="payments")
    user = models.ForeignKey(DemoUser, verbose_name="用户", on_delete=models.CASCADE, related_name="payments")
    amount = models.DecimalField("支付金额", max_digits=14, decimal_places=2)
    status = models.CharField("状态", max_length=10, choices=STATUS_CHOICES, default=SUCCESS)
    channel = models.CharField("支付渠道", max_length=20, default="balance")
    create_time = models.DateTimeField("创建时间", auto_now_add=True)


class Withdraw(models.Model):
    """提现单。状态机：待审核 → 已通过 / 已驳回；金额含手续费"""

    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    STATUS_CHOICES = [
        (PENDING, "待审核"),
        (APPROVED, "已通过"),
        (REJECTED, "已驳回"),
    ]

    withdraw_no = models.CharField("提现单号", max_length=32, unique=True)
    user = models.ForeignKey(DemoUser, verbose_name="用户", on_delete=models.CASCADE, related_name="withdraws")
    amount = models.DecimalField("提现金额", max_digits=14, decimal_places=2)
    fee = models.DecimalField("手续费", max_digits=14, decimal_places=2, default=Decimal("0.00"))
    actual_amount = models.DecimalField("到账金额", max_digits=14, decimal_places=2)
    account = models.CharField("收款账号", max_length=80)
    status = models.CharField("状态", max_length=10, choices=STATUS_CHOICES, default=PENDING)
    reject_reason = models.CharField("驳回原因", max_length=200, blank=True, default="")
    create_time = models.DateTimeField("创建时间", auto_now_add=True)
    audit_time = models.DateTimeField("审核时间", null=True, blank=True)

    def to_dict(self):
        return {
            "withdraw_no": self.withdraw_no,
            "user_id": self.user_id,
            "amount": str(self.amount),
            "fee": str(self.fee),
            "actual_amount": str(self.actual_amount),
            "account": self.account,
            "status": self.status,
            "reject_reason": self.reject_reason,
            "create_time": self.create_time.strftime("%Y-%m-%d %H:%M:%S"),
        }
