# -*- coding: utf-8 -*-
"""钱包模块改动验证：单日累计充值上限

配合 PR「钱包充值：新增单日累计充值上限」使用，运行方式同 tests.py。
"""
from decimal import Decimal

from demo_biz.tests import USER_PWD, BaseAPITestCase
from demo_biz.services import register


class WalletDailyLimitAPITest(BaseAPITestCase):
    """单日累计充值上限 20000 元"""

    def setUp(self):
        super().setUp()
        # 用独立账号验证，避免与基线账号的既有流水相互干扰
        self.other = register("wallet001", USER_PWD)
        self.other_token = self.login("wallet001", USER_PWD)

    def recharge(self, amount, token=None):
        return self.api_post("/demo_biz/api/wallet/recharge/", {"amount": amount},
                             token or self.other_token)

    def test_api_wallet_330_累计未超限可充值(self):
        self.assert_code(self.recharge(10000), 0, "第一笔")
        self.assert_code(self.recharge(10000), 0, "累计正好到上限")

    def test_api_wallet_331_累计超单日被拒(self):
        self.assert_code(self.recharge(15000), 0, "第一笔")
        self.assert_code(self.recharge(6000), 40028, "累计超过 20000")

    def test_api_wallet_332_超限后余额不变(self):
        self.assert_code(self.recharge(15000), 0, "第一笔")
        self.assert_code(self.recharge(6000), 40028, "超限")
        data = self.assert_code(self.api_get("/demo_biz/wallet/balance".replace("/wallet", "/api/wallet") + "/",
                                             token=self.other_token), 0)["data"]
        self.assertEqual(Decimal(data["balance"]), Decimal("15000.00"))

    def test_api_wallet_333_超限不产生流水(self):
        self.assert_code(self.recharge(15000), 0, "第一笔")
        self.assert_code(self.recharge(6000), 40028, "超限")
        flows = self.assert_code(self.api_get("/demo_biz/api/wallet/flows/", self.other_token,
                                             biz_type="recharge"), 0)["data"]
        self.assertEqual(flows["total"], 1, "被拦截的请求不应写入流水")

    def test_api_wallet_334_上限按账号独立计算(self):
        """同一笔金额换一个账号仍然可以充值，说明上限按账号而非全局"""
        self.assert_code(self.recharge(15000), 0, "账号 A 已充 15000")
        self.assert_code(self.recharge(15000, token=self.user_token), 0, "账号 B 不受影响")
