# -*- coding: utf-8 -*-
"""支付模块改动验证：支付渠道参数与渠道白名单

配合 PR「支付：支持指定支付渠道并校验渠道白名单」使用，运行方式同 tests.py。
"""
from decimal import Decimal

from demo_biz.models import Order, Payment, Wallet
from demo_biz.tests import BaseAPITestCase


class PaymentChannelAPITest(BaseAPITestCase):
    """支付渠道白名单 balance / alipay / wechat"""

    def pay(self, order_no=None, **kwargs):
        return self.api_post("/demo_biz/api/payment/pay/",
                             {"order_no": order_no or self.order_no(self.product()), **kwargs},
                             self.user_token)

    def test_api_pay_350_默认渠道为余额(self):
        self.assert_code(self.pay(), 0, "默认渠道")
        flow = self.assert_code(self.api_get("/demo_biz/api/wallet/flows/", self.user_token,
                                             biz_type="pay"), 0)["data"]
        self.assertEqual(Decimal(flow["list"][0]["amount"]), Decimal("30.00"), "余额渠道应扣钱包")

    def test_api_pay_351_显式余额渠道(self):
        self.assert_code(self.pay(channel="balance"), 0, "余额渠道")
        self.assertEqual(Payment.objects.order_by("-id").first().channel, "balance")

    def test_api_pay_352_支付宝渠道(self):
        order_no = self.order_no(self.product())
        data = self.assert_code(self.pay(order_no, channel="alipay"), 0, "支付宝渠道")["data"]
        self.assertEqual(data["status"], "paid")
        self.assertEqual(Payment.objects.order_by("-id").first().channel, "alipay")

    def test_api_pay_353_微信渠道(self):
        self.assert_code(self.pay(channel="wechat"), 0, "微信渠道")
        self.assertEqual(Payment.objects.order_by("-id").first().channel, "wechat")

    def test_api_pay_354_不支持渠道被拒(self):
        resp = self.pay(channel="bitcoin")
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["code"], 40030, "渠道白名单外应拒绝")

    def test_api_pay_355_渠道非法不改变订单状态(self):
        order_no = self.order_no(self.product())
        self.assert_code(self.pay(order_no, channel="bitcoin"), 40030, "非法渠道")
        self.assertEqual(Order.objects.get(order_no=order_no).status, Order.PENDING, "订单应仍为待支付")
        self.assertEqual(Wallet.objects.get(user=self.user).balance, Decimal("1000.00"), "非法渠道不应扣款")
