# -*- coding: utf-8 -*-
"""商品订单模块改动验证：待支付订单数量上限

配合 PR「商品订单：限制待支付订单数量」使用，运行方式同 tests.py。
"""
from decimal import Decimal

from demo_biz.models import Order, Wallet
from demo_biz.tests import BaseAPITestCase


class OrderPendingLimitAPITest(BaseAPITestCase):
    """同一账号最多 2 笔待支付订单"""

    def create(self, name="会员月卡", quantity=1):
        product = self.product(name)
        return self.api_post("/demo_biz/api/order/create/",
                             {"product_id": product.id, "quantity": quantity}, self.user_token)

    def test_api_order_340_额度内可连续下单(self):
        self.assert_code(self.create(), 0, "第一笔")
        self.assert_code(self.create(), 0, "第二笔")

    def test_api_order_341_超限下单被拒(self):
        self.assert_code(self.create(), 0, "第一笔")
        self.assert_code(self.create(), 0, "第二笔")
        self.assert_code(self.create(), 40029, "第三笔应被拦截")

    def test_api_order_342_超限不扣库存(self):
        self.assert_code(self.create(), 0, "第一笔")
        self.assert_code(self.create(), 0, "第二笔")
        before = self.product("会员月卡").stock
        self.assert_code(self.create(), 40029, "超限")
        self.assertEqual(self.product("会员月卡").stock, before, "被拦截的请求不应扣库存")

    def test_api_order_343_取消后可继续下单(self):
        self.assert_code(self.create(), 0, "第一笔")
        self.assert_code(self.create(), 0, "第二笔")
        no = Order.objects.filter(user=self.user).first().order_no
        self.assert_code(self.api_post("/demo_biz/api/order/cancel/", {"order_no": no}, self.user_token), 0, "取消")
        self.assert_code(self.create(), 0, "腾出额度后可下单")

    def test_api_order_344_已支付订单不占额度(self):
        no1 = self.order_no(self.product())
        self.assert_code(self.api_post("/demo_biz/api/payment/pay/", {"order_no": no1}, self.user_token), 0, "支付")
        self.assert_code(self.create(), 0, "第二笔")
        self.assert_code(self.create(), 0, "已支付不占额度，仍可下单")

    def test_api_order_345_额度按账号独立计算(self):
        self.assert_code(self.create(), 0, "账号 A 第一笔")
        self.assert_code(self.create(), 0, "账号 A 第二笔")
        self.assert_code(self.create(), 40029, "账号 A 超限")
        other = self.api_post("/demo_biz/api/order/create/",
                              {"product_id": self.product().id, "quantity": 1}, self.admin_token)
        self.assert_code(other, 0, "账号 B 不受影响")
