# -*- coding: utf-8 -*-
"""提现模块改动验证：单日累计提现上限

配合 PR「提现：新增单日累计提现上限」使用，运行方式同 tests.py。
"""
from decimal import Decimal

from demo_biz.models import Wallet, Withdraw
from demo_biz.tests import ADMIN_PWD, USER_PWD, BaseAPITestCase
from demo_biz.services import register


class WithdrawDailyLimitAPITest(BaseAPITestCase):
    """单日累计提现上限 10000 元"""

    def setUp(self):
        super().setUp()
        self.rich = register("rich001", USER_PWD)
        self.rich_token = self.login("rich001", USER_PWD)
        Wallet.objects.filter(user=self.rich).update(balance=Decimal("50000.00"))

    def apply(self, amount, token=None, account="6225000000000000"):
        return self.api_post("/demo_biz/api/withdraw/apply/",
                             {"amount": amount, "account": account}, token or self.rich_token)

    def test_api_withdraw_360_累计未超限可申请(self):
        self.assert_code(self.apply(5000), 0, "第一笔")
        self.assert_code(self.apply(5000, account="6225000000000001"), 0, "累计正好到上限")

    def test_api_withdraw_361_累计超单日被拒(self):
        self.assert_code(self.apply(8000), 0, "第一笔")
        resp = self.apply(3000, account="6225000000000001")
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["code"], 40031, "累计超过 10000")

    def test_api_withdraw_362_超限不冻结余额(self):
        self.assert_code(self.apply(8000), 0, "第一笔")
        self.assert_code(self.apply(3000, account="6225000000000001"), 40031, "超限")
        wallet = Wallet.objects.get(user=self.rich)
        self.assertEqual(wallet.balance, Decimal("42000.00"), "仅第一笔被冻结")
        self.assertEqual(wallet.frozen, Decimal("8000.00"))

    def test_api_withdraw_363_驳回后额度自动释放(self):
        first = self.assert_code(self.apply(9000), 0, "第一笔")["data"]["withdraw_no"]
        self.assert_code(self.apply(2000, account="6225000000000001"), 40031, "累计超限")
        audit_token = self.login("admin001", ADMIN_PWD)
        self.assert_code(self.api_post("/demo_biz/api/withdraw/audit/",
                                       {"withdraw_no": first, "approve": False, "reason": "测试驳回"},
                                       audit_token), 0, "驳回第一笔")
        self.assert_code(self.apply(9000, account="6225000000000002"), 0, "驳回后额度应释放")

    def test_api_withdraw_364_待审核单同样占用额度(self):
        self.assert_code(self.apply(9000), 0, "第一笔保持待审核")
        self.assert_code(self.apply(2000, account="6225000000000001"), 40031, "待审核应占用当日额度")
        self.assertEqual(Withdraw.objects.filter(user=self.rich, status=Withdraw.PENDING).count(), 1)

    def test_api_withdraw_365_额度按账号独立计算(self):
        self.assert_code(self.apply(9000), 0, "账号 A 已申请 9000")
        admin_token = self.login("admin001", ADMIN_PWD)
        self.assert_code(self.apply(2000, token=admin_token, account="6225000000000009"),
                         0, "账号 B 不受账号 A 影响")
