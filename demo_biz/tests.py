# -*- coding: utf-8 -*-
"""模拟业务的接口测试用例

用 Django 测试框架编写：每个用例跑在独立事务里并自动回滚，
不会污染 test_platform 开发库。运行方式见 demo_biz/README.md。

用例编号规则 API-<业务模块>-<序号>，与接口测试平台的用例标签体系对应。
"""
from decimal import Decimal

from django.test import TestCase

from demo_biz.models import AuthToken, DemoUser, Order, Payment, Product, Wallet, WalletFlow, Withdraw
from demo_biz.services import register, seed_products

USER_PWD = "test123456"
ADMIN_PWD = "admin123456"


class BaseAPITestCase(TestCase):
    """公共前置：准备商品、普通用户、管理员，并提供带令牌的请求方法"""

    def setUp(self):
        seed_products()
        self.user = register("test001", USER_PWD, nickname="测试用户", phone="13800001111")
        Wallet.objects.filter(user=self.user).update(balance=Decimal("1000.00"))
        self.admin = register("admin001", ADMIN_PWD, nickname="管理员")
        DemoUser.objects.filter(id=self.admin.id).update(role=DemoUser.ROLE_ADMIN)
        Wallet.objects.filter(user=self.admin).update(balance=Decimal("5000.00"))
        self.user_token = self.login("test001", USER_PWD)
        self.admin_token = self.login("admin001", ADMIN_PWD)

    # ---- 请求辅助 ----
    def login(self, username, password):
        resp = self.client.post("/demo_biz/api/user/login/",
                                data={"username": username, "password": password}, content_type="application/json")
        self.assertEqual(resp.status_code, 200, f"登录失败：{resp.content}")
        return resp.json()["data"]["token"]

    def api_post(self, url, data=None, token=None):
        import json as _json
        headers = {}
        if token:
            headers["HTTP_TOKEN"] = token
        return self.client.post(url, data=_json.dumps(data or {}), content_type="application/json", **headers)

    def api_get(self, url, token=None, **params):
        query = "&".join(f"{k}={v}" for k, v in params.items())
        full = f"{url}?{query}" if query else url
        headers = {"HTTP_TOKEN": token} if token else {}
        return self.client.get(full, **headers)

    # ---- 断言辅助 ----
    def assert_code(self, resp, code, msg=""):
        """断言响应体业务码。接口会把业务码映射为对应 HTTP 语义，
        需要精确校验 HTTP 状态的用例另行单独断言。"""
        payload = resp.json()
        self.assertIn(resp.status_code, (200, 400, 401, 403, 404, 409),
                      f"HTTP 状态异常：{resp.status_code} {resp.content}")
        self.assertEqual(payload["code"], code,
                         f"{msg} 期望 code={code}，实际 code={payload['code']}，message={payload['message']}")
        return payload

    def product(self, name="会员月卡"):
        return Product.objects.get(name=name)

    def order_no(self, product=None, quantity=1):
        resp = self.api_post("/demo_biz/api/order/create/",
                             {"product_id": (product or self.product()).id, "quantity": quantity}, self.user_token)
        return self.assert_code(resp, 0)["data"]["order_no"]


# ============================================================
# 登录模块
# ============================================================

class LoginAPITest(BaseAPITestCase):
    """登录、注册、令牌校验"""

    def test_api_login_001_登录成功返回令牌(self):
        resp = self.api_post("/demo_biz/api/user/login/", {"username": "test001", "password": USER_PWD})
        data = self.assert_code(resp, 0, "登录成功")["data"]
        self.assertTrue(data["token"])
        self.assertEqual(data["user"]["username"], "test001")
        self.assertEqual(data["expire_in"], 24 * 3600)

    def test_api_login_002_密码错误(self):
        resp = self.api_post("/demo_biz/api/user/login/", {"username": "test001", "password": "wrong123"})
        self.assert_code(resp, 40101, "密码错误")

    def test_api_login_003_用户不存在(self):
        resp = self.api_post("/demo_biz/api/user/login/", {"username": "nobody", "password": "abc123"})
        self.assert_code(resp, 40101, "用户不存在应返回同一错误码，避免账号枚举")

    def test_api_login_004_账号被锁定拒绝登录(self):
        DemoUser.objects.filter(id=self.user.id).update(status=DemoUser.STATUS_LOCKED)
        resp = self.api_post("/demo_biz/api/user/login/", {"username": "test001", "password": USER_PWD})
        self.assert_code(resp, 40301, "锁定账号")

    def test_api_login_005_空参数(self):
        self.assert_code(self.api_post("/demo_biz/api/user/login/", {}), 40101, "空参数")

    def test_api_login_006_登录次数累加(self):
        before = DemoUser.objects.get(id=self.user.id).login_count
        self.login("test001", USER_PWD)
        self.assertEqual(DemoUser.objects.get(id=self.user.id).login_count, before + 1)

    def test_api_login_007_方法不允许(self):
        resp = self.client.get("/demo_biz/api/user/login/", HTTP_TOKEN=self.user_token)
        self.assertEqual(resp.status_code, 405)

    def test_api_register_101_注册成功并初始化钱包(self):
        resp = self.api_post("/demo_biz/api/user/register/",
                             {"username": "newuser01", "password": "pwd123456", "nickname": "新用户"})
        data = self.assert_code(resp, 0, "注册成功")["data"]
        self.assertEqual(data["role"], "user")
        wallet = Wallet.objects.get(user_id=data["user_id"])
        self.assertEqual(wallet.balance, Decimal("0.00"))

    def test_api_register_102_用户名重复(self):
        self.assert_code(self.api_post("/demo_biz/api/user/register/",
                                       {"username": "test001", "password": "pwd123456"}), 40901, "重复用户名")

    def test_api_register_103_用户名过短(self):
        self.assert_code(self.api_post("/demo_biz/api/user/register/",
                                       {"username": "ab", "password": "pwd123456"}), 40002, "用户名过短")

    def test_api_register_104_密码过短(self):
        self.assert_code(self.api_post("/demo_biz/api/user/register/",
                                       {"username": "newuser02", "password": "123"}), 40003, "密码过短")

    def test_api_register_105_必填为空(self):
        self.assert_code(self.api_post("/demo_biz/api/user/register/", {"username": "", "password": ""}),
                         40001, "必填为空")

    def test_api_token_201_无令牌访问被拒(self):
        resp = self.api_get("/demo_biz/api/user/profile/")
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(resp.json()["code"], 40102)

    def test_api_token_202_令牌无效被拒(self):
        resp = self.api_get("/demo_biz/api/user/profile/", token="deadbeefdeadbeef")
        self.assertEqual(resp.json()["code"], 40103)

    def test_api_token_203_令牌过期被拒(self):
        from django.utils import timezone
        AuthToken.objects.filter(user=self.user).update(expire_time=timezone.now())
        resp = self.api_get("/demo_biz/api/user/profile/", token=self.user_token)
        self.assertEqual(resp.json()["code"], 40104)

    def test_api_token_204_登出后令牌失效(self):
        self.assert_code(self.api_post("/demo_biz/api/user/logout/", {}, self.user_token), 0, "登出")
        resp = self.api_get("/demo_biz/api/user/profile/", token=self.user_token)
        self.assertEqual(resp.json()["code"], 40103)

    def test_api_token_205_支持Bearer格式(self):
        resp = self.client.get("/demo_biz/api/user/profile/", HTTP_AUTHORIZATION=f"Bearer {self.user_token}")
        self.assert_code(resp, 0, "Bearer 令牌")

    def test_api_token_206_登录次数超限挤掉最早令牌(self):
        """同一账号最多保留 2 个有效令牌，第 3 次登录后最早那个被挤下线"""
        t2 = self.login("test001", USER_PWD)
        t3 = self.login("test001", USER_PWD)
        self.assertEqual(self.api_get("/demo_biz/api/user/profile/", token=self.user_token).json()["code"],
                         40103, "最早登录的令牌应已被挤下线")
        self.assert_code(self.api_get("/demo_biz/api/user/profile/", token=t2), 0, "较新令牌仍可用")
        self.assert_code(self.api_get("/demo_biz/api/user/profile/", token=t3), 0, "最新令牌仍可用")


# ============================================================
# 用户系统模块
# ============================================================

class UserAPITest(BaseAPITestCase):
    """资料查询、修改、改密、后台管理"""

    def test_api_user_301_查询本人信息(self):
        data = self.assert_code(self.api_get("/demo_biz/api/user/profile/", self.user_token), 0)["data"]
        self.assertEqual(data["username"], "test001")
        self.assertEqual(data["balance"], "1000.00")
        self.assertNotIn("password", data, "响应不能泄露密码")

    def test_api_user_302_查他人被拒(self):
        resp = self.api_get("/demo_biz/api/user/detail/", self.user_token, user_id=self.admin.id)
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(resp.json()["code"], 40305)

    def test_api_user_303_管理员可查他人(self):
        data = self.assert_code(self.api_get("/demo_biz/api/user/detail/", self.admin_token,
                                            user_id=self.user.id), 0)["data"]
        self.assertEqual(data["username"], "test001")
        self.assertEqual(data["frozen"], "0.00")

    def test_api_user_304_用户不存在返回404(self):
        resp = self.api_get("/demo_biz/api/user/detail/", self.admin_token, user_id=999999)
        self.assertEqual(resp.status_code, 404)
        self.assertEqual(resp.json()["code"], 40404)

    def test_api_user_305_修改资料(self):
        data = self.assert_code(self.api_post("/demo_biz/api/user/update/",
                                              {"nickname": "新昵称", "email": "a@b.com"}, self.user_token),
                                0, "修改资料")["data"]
        self.assertEqual(data["nickname"], "新昵称")
        self.assertEqual(data["email"], "a@b.com")

    def test_api_user_306_无修改字段(self):
        self.assert_code(self.api_post("/demo_biz/api/user/update/", {}, self.user_token), 40022, "空更新")

    def test_api_user_307_手机号格式错误(self):
        self.assert_code(self.api_post("/demo_biz/api/user/update/", {"phone": "123"}, self.user_token),
                         40023, "手机号格式")

    def test_api_user_308_邮箱格式错误(self):
        self.assert_code(self.api_post("/demo_biz/api/user/update/", {"email": "abc"}, self.user_token),
                         40024, "邮箱格式")

    def test_api_user_309_字段超长(self):
        self.assert_code(self.api_post("/demo_biz/api/user/update/", {"nickname": "长" * 50}, self.user_token),
                         40021, "字段超长")

    def test_api_user_310_改密需校验原密码(self):
        self.assert_code(self.api_post("/demo_biz/api/user/password/",
                                       {"old_password": "wrong123", "new_password": "new123456"},
                                       self.user_token), 40105, "原密码错误")

    def test_api_user_311_新密码过短(self):
        self.assert_code(self.api_post("/demo_biz/api/user/password/",
                                       {"old_password": USER_PWD, "new_password": "123"}, self.user_token),
                         40003, "新密码过短")

    def test_api_user_312_改密成功后旧令牌失效(self):
        self.assert_code(self.api_post("/demo_biz/api/user/password/",
                                       {"old_password": USER_PWD, "new_password": "new123456"},
                                       self.user_token), 0, "改密")
        self.assertEqual(self.api_get("/demo_biz/api/user/profile/", token=self.user_token).json()["code"], 40103)
        self.assert_code(self.api_post("/demo_biz/api/user/login/",
                                       {"username": "test001", "password": "new123456"}), 0, "新密码可登录")

    def test_api_user_313_用户列表需管理员(self):
        resp = self.api_get("/demo_biz/api/user/list/", self.user_token)
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(resp.json()["code"], 40304)

    def test_api_user_314_用户列表分页与筛选(self):
        for i in range(3):
            register(f"user00{i}", USER_PWD)
        data = self.assert_code(self.api_get("/demo_biz/api/user/list/", self.admin_token,
                                            page=1, page_size=2), 0)["data"]
        self.assertEqual(data["page_size"], 2)
        self.assertEqual(len(data["list"]), 2)
        self.assertGreaterEqual(data["total"], 5)

        filtered = self.assert_code(self.api_get("/demo_biz/api/user/list/", self.admin_token,
                                                 keyword="user00"), 0)["data"]
        self.assertTrue(all("user00" in u["username"] for u in filtered["list"]))

    def test_api_user_315_管理员锁定解锁用户(self):
        target = DemoUser.objects.get(username="test001")
        self.assert_code(self.api_post("/demo_biz/api/user/status/",
                                       {"user_id": target.id, "status": "locked"}, self.admin_token),
                         0, "锁定")
        self.assert_code(self.api_post("/demo_biz/api/user/login/",
                                       {"username": "test001", "password": USER_PWD}), 40301, "锁定后不可登录")
        self.assert_code(self.api_post("/demo_biz/api/user/status/",
                                       {"user_id": target.id, "status": "active"}, self.admin_token), 0, "解锁")
        self.assert_code(self.api_post("/demo_biz/api/user/login/",
                                       {"username": "test001", "password": USER_PWD}), 0, "解锁后可登录")

    def test_api_user_316_状态值非法(self):
        self.assert_code(self.api_post("/demo_biz/api/user/status/",
                                       {"user_id": self.user.id, "status": "delete"}, self.admin_token),
                         40025, "非法状态值")

    def test_api_user_317_不能操作自己账号(self):
        self.assert_code(self.api_post("/demo_biz/api/user/status/",
                                       {"user_id": self.admin.id, "status": "locked"}, self.admin_token),
                         40026, "不能锁自己")


# ============================================================
# 钱包模块
# ============================================================

class WalletAPITest(BaseAPITestCase):
    """余额、充值、流水"""

    def test_api_wallet_401_查询余额(self):
        data = self.assert_code(self.api_get("/demo_biz/api/wallet/balance/", self.user_token), 0)["data"]
        self.assertEqual(data["balance"], "1000.00")
        self.assertEqual(data["total"], "1000.00")

    def test_api_wallet_402_充值成功(self):
        data = self.assert_code(self.api_post("/demo_biz/api/wallet/recharge/",
                                              {"amount": 200, "remark": "测试充值"}, self.user_token),
                                0, "充值")["data"]
        self.assertEqual(data["balance"], "1200.00")

    def test_api_wallet_403_充值金额小数精度(self):
        data = self.assert_code(self.api_post("/demo_biz/api/wallet/recharge/",
                                              {"amount": "0.005"}, self.user_token), 0, "小额充值")["data"]
        self.assertEqual(data["balance"], "1000.01", "金额应四舍五入到 2 位")

    def test_api_wallet_404_金额为零或负数(self):
        for amount in (0, -100):
            self.assert_code(self.api_post("/demo_biz/api/wallet/recharge/",
                                           {"amount": amount}, self.user_token), 40004, f"金额 {amount}")

    def test_api_wallet_405_超过单笔上限(self):
        self.assert_code(self.api_post("/demo_biz/api/wallet/recharge/", {"amount": 60000}, self.user_token),
                         40006, "超过单笔上限")

    def test_api_wallet_406_金额格式非法(self):
        self.assert_code(self.api_post("/demo_biz/api/wallet/recharge/", {"amount": "abc"}, self.user_token),
                         40004, "金额格式")

    def test_api_wallet_407_相同单号幂等(self):
        body = {"amount": 300, "pay_no": "PAY-IDEMPOTENT-001"}
        self.assert_code(self.api_post("/demo_biz/api/wallet/recharge/", body, self.user_token), 0, "首次充值")
        self.assert_code(self.api_post("/demo_biz/api/wallet/recharge/", body, self.user_token),
                         40902, "重复提交被拦截")
        self.assertEqual(Wallet.objects.get(user=self.user).balance, Decimal("1300.00"), "重复请求不能加钱")

    def test_api_wallet_408_缺少令牌(self):
        self.assertEqual(self.api_post("/demo_biz/api/wallet/recharge/", {"amount": 100}).status_code, 401)

    def test_api_wallet_409_流水记录与筛选(self):
        self.api_post("/demo_biz/api/wallet/recharge/", {"amount": 100}, self.user_token)
        data = self.assert_code(self.api_get("/demo_biz/api/wallet/flows/", self.user_token,
                                            biz_type="recharge"), 0)["data"]
        self.assertEqual(len(data["list"]), 1)
        flow = data["list"][0]
        self.assertEqual(flow["direction"], "in")
        self.assertEqual(flow["amount"], "100.00")
        self.assertEqual(flow["balance_after"], "1100.00")

    def test_api_wallet_410_流水只含本人(self):
        self.api_post("/demo_biz/api/wallet/recharge/", {"amount": 50}, self.admin_token)
        data = self.assert_code(self.api_get("/demo_biz/api/wallet/flows/", self.user_token), 0)["data"]
        self.assertEqual(data["total"], 0, "不应看到他人流水")


# ============================================================
# 商品与订单模块
# ============================================================

class OrderAPITest(BaseAPITestCase):
    """商品、下单、取消"""

    def test_api_order_501_商品列表(self):
        data = self.assert_code(self.api_get("/demo_biz/api/product/list/"), 0)["data"]
        self.assertEqual(data["total"], 4)

    def test_api_order_502_按状态筛选商品(self):
        data = self.assert_code(self.api_get("/demo_biz/api/product/list/", status="off"), 0)["data"]
        self.assertEqual([p["name"] for p in data["list"]], ["已下架商品"])

    def test_api_order_503_下单成功扣库存(self):
        product = self.product("会员季卡")
        data = self.assert_code(self.api_post("/demo_biz/api/order/create/",
                                             {"product_id": product.id, "quantity": 2}, self.user_token),
                                0, "下单")["data"]
        self.assertEqual(data["status"], "pending")
        self.assertEqual(data["total_amount"], "176.00", "88 × 2")
        product.refresh_from_db()
        self.assertEqual(product.stock, 48)
        self.assertEqual(Wallet.objects.get(user=self.user).balance, Decimal("1000.00"), "下单不应扣款")

    def test_api_order_504_商品不存在(self):
        self.assert_code(self.api_post("/demo_biz/api/order/create/",
                                       {"product_id": 999999, "quantity": 1}, self.user_token),
                         40402, "商品不存在")

    def test_api_order_505_商品已下架(self):
        product = self.product("已下架商品")
        self.assert_code(self.api_post("/demo_biz/api/order/create/",
                                       {"product_id": product.id, "quantity": 1}, self.user_token),
                         40015, "下架商品")

    def test_api_order_506_库存不足(self):
        product = self.product("限量礼盒")
        self.assert_code(self.api_post("/demo_biz/api/order/create/",
                                       {"product_id": product.id, "quantity": 5}, self.user_token),
                         40016, "库存不足")

    def test_api_order_507_数量边界值(self):
        product = self.product()
        self.assert_code(self.api_post("/demo_biz/api/order/create/",
                                       {"product_id": product.id, "quantity": 0}, self.user_token),
                         40014, "数量为 0")
        self.assert_code(self.api_post("/demo_biz/api/order/create/",
                                       {"product_id": product.id, "quantity": 100}, self.user_token),
                         40014, "数量超上限")
        self.assert_code(self.api_post("/demo_biz/api/order/create/",
                                       {"product_id": product.id, "quantity": "abc"}, self.user_token),
                         40013, "数量非整数")

    def test_api_order_508_下单需登录(self):
        self.assertEqual(self.api_post("/demo_biz/api/order/create/",
                                       {"product_id": self.product().id, "quantity": 1}).status_code, 401)

    def test_api_order_509_订单详情与越权(self):
        order_no = self.order_no()
        self.assert_code(self.api_get("/demo_biz/api/order/detail/", self.user_token, order_no=order_no), 0, "本人查看")
        other = register("other001", USER_PWD)
        resp = self.api_get("/demo_biz/api/order/detail/", self.login("other001", USER_PWD), order_no=order_no)
        self.assertEqual(resp.status_code, 403)
        self.assert_code(self.api_get("/demo_biz/api/order/detail/", self.admin_token, order_no=order_no),
                         0, "管理员可查看")

    def test_api_order_510_订单详情不存在(self):
        self.assertEqual(self.api_get("/demo_biz/api/order/detail/", self.user_token,
                                      order_no="NOEXIST").status_code, 404)

    def test_api_order_511_取消订单回补库存(self):
        product = self.product()
        before = product.stock
        order_no = self.order_no(product, 3)
        product.refresh_from_db()
        self.assertEqual(product.stock, before - 3)
        self.assert_code(self.api_post("/demo_biz/api/order/cancel/", {"order_no": order_no}, self.user_token),
                         0, "取消订单")
        product.refresh_from_db()
        self.assertEqual(product.stock, before, "取消后库存应回补")

    def test_api_order_512_重复取消(self):
        order_no = self.order_no()
        self.api_post("/demo_biz/api/order/cancel/", {"order_no": order_no}, self.user_token)
        self.assert_code(self.api_post("/demo_biz/api/order/cancel/", {"order_no": order_no}, self.user_token),
                         40019, "重复取消")

    def test_api_order_513_已支付订单不能取消(self):
        order_no = self.order_no()
        self.api_post("/demo_biz/api/payment/pay/", {"order_no": order_no}, self.user_token)
        self.assert_code(self.api_post("/demo_biz/api/order/cancel/", {"order_no": order_no}, self.user_token),
                         40020, "已支付不可取消")

    def test_api_order_514_订单列表按状态筛选(self):
        self.order_no()
        done = self.order_no(self.product("会员季卡"))
        self.api_post("/demo_biz/api/payment/pay/", {"order_no": done}, self.user_token)
        data = self.assert_code(self.api_get("/demo_biz/api/order/list/", self.user_token, status="paid"), 0)["data"]
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["list"][0]["order_no"], done)

    def test_api_order_515_订单列表只看本人(self):
        self.order_no()
        other_token = self.login(*(lambda u: (u, USER_PWD))(register("other002", USER_PWD).username))
        data = self.assert_code(self.api_get("/demo_biz/api/order/list/", other_token), 0)["data"]
        self.assertEqual(data["total"], 0)


# ============================================================
# 支付模块
# ============================================================

class PaymentAPITest(BaseAPITestCase):
    """余额支付"""

    def test_api_pay_601_支付成功(self):
        product = self.product()
        order_no = self.order_no(product, 2)
        data = self.assert_code(self.api_post("/demo_biz/api/payment/pay/", {"order_no": order_no},
                                             self.user_token), 0, "支付")["data"]
        self.assertEqual(data["status"], "paid")
        self.assertTrue(data["pay_time"])
        self.assertEqual(Wallet.objects.get(user=self.user).balance, Decimal("940.00"), "1000 - 30×2")
        product.refresh_from_db()
        self.assertEqual(product.sales, 2, "支付成功后销量增加")
        self.assertEqual(Order.objects.get(order_no=order_no).status, Order.PAID)

    def test_api_pay_602_重复支付拦截(self):
        order_no = self.order_no()
        self.assert_code(self.api_post("/demo_biz/api/payment/pay/", {"order_no": order_no}, self.user_token),
                         0, "首次支付")
        self.assert_code(self.api_post("/demo_biz/api/payment/pay/", {"order_no": order_no}, self.user_token),
                         40017, "重复支付")
        self.assertEqual(Wallet.objects.get(user=self.user).balance, Decimal("970.00"), "重复支付不应二次扣款")

    def test_api_pay_603_相同支付单号幂等(self):
        order_no = self.order_no()
        body = {"order_no": order_no, "pay_no": "FIXED-PAY-NO-001"}
        self.assert_code(self.api_post("/demo_biz/api/payment/pay/", body, self.user_token), 0, "首次支付")
        self.assert_code(self.api_post("/demo_biz/api/payment/pay/", body, self.user_token), 40902, "重复单号")
        self.assertEqual(Payment.objects.filter(pay_no="FIXED-PAY-NO-001").count(), 1)

    def test_api_pay_604_余额不足(self):
        Wallet.objects.filter(user=self.user).update(balance=Decimal("1.00"))
        order_no = self.order_no(self.product("会员季卡"))
        self.assert_code(self.api_post("/demo_biz/api/payment/pay/", {"order_no": order_no}, self.user_token),
                         40005, "余额不足")
        self.assertEqual(Order.objects.get(order_no=order_no).status, Order.PENDING, "支付失败订单状态不变")

    def test_api_pay_605_不能支付他人订单(self):
        order_no = self.order_no()
        other = register("other003", USER_PWD)
        Wallet.objects.filter(user=other).update(balance=Decimal("9999.00"))
        self.assert_code(self.api_post("/demo_biz/api/payment/pay/", {"order_no": order_no},
                                       self.login("other003", USER_PWD)), 40302, "越权支付")

    def test_api_pay_606_订单不存在(self):
        self.assert_code(self.api_post("/demo_biz/api/payment/pay/", {"order_no": "NOEXIST"}, self.user_token),
                         40403, "订单不存在")

    def test_api_pay_607_已取消订单不能支付(self):
        order_no = self.order_no()
        self.api_post("/demo_biz/api/order/cancel/", {"order_no": order_no}, self.user_token)
        self.assert_code(self.api_post("/demo_biz/api/payment/pay/", {"order_no": order_no}, self.user_token),
                         40018, "已取消订单")

    def test_api_pay_608_支付产生资金流水(self):
        order_no = self.order_no()
        self.api_post("/demo_biz/api/payment/pay/", {"order_no": order_no}, self.user_token)
        flow = WalletFlow.objects.get(user=self.user, biz_type="pay")
        self.assertEqual(flow.direction, "out")
        self.assertEqual(flow.amount, Decimal("30.00"))
        self.assertEqual(flow.balance_after, Decimal("970.00"))

    def test_api_pay_609_支付记录列表(self):
        order_no = self.order_no()
        pay_no = "LIST-PAY-001"
        self.api_post("/demo_biz/api/payment/pay/", {"order_no": order_no, "pay_no": pay_no}, self.user_token)
        data = self.assert_code(self.api_get("/demo_biz/api/payment/list/", self.user_token), 0)["data"]
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["list"][0]["pay_no"], pay_no)


# ============================================================
# 提现模块
# ============================================================

class WithdrawAPITest(BaseAPITestCase):
    """提现申请与审核"""

    def apply(self, amount, account="6222020000000000", token=None):
        return self.api_post("/demo_biz/api/withdraw/apply/",
                             {"amount": amount, "account": account}, token or self.user_token)

    def test_api_wd_701_申请成功并冻结(self):
        data = self.assert_code(self.apply(100), 0, "提现申请")["data"]
        self.assertEqual(data["status"], "pending")
        self.assertEqual(data["fee"], "0.60", "100 × 0.6% = 0.60")
        self.assertEqual(data["actual_amount"], "99.40")
        wallet = Wallet.objects.get(user=self.user)
        self.assertEqual(wallet.balance, Decimal("900.00"))
        self.assertEqual(wallet.frozen, Decimal("100.00"))

    def test_api_wd_702_手续费四舍五入(self):
        data = self.assert_code(self.apply(101), 0)["data"]
        self.assertEqual(data["fee"], "0.61", "101 × 0.6% = 0.606 → 0.61")
        self.assertEqual(data["actual_amount"], "100.39")

    def test_api_wd_703_金额低于下限(self):
        self.assert_code(self.apply("0.5"), 40008, "低于下限")

    def test_api_wd_704_金额超上限(self):
        self.assert_code(self.apply(30000), 40009, "超上限")

    def test_api_wd_705_可提现余额不足(self):
        self.assert_code(self.apply(2000), 40005, "余额不足")

    def test_api_wd_706_收款账号必填(self):
        self.assert_code(self.apply(100, account=""), 40007, "账号为空")

    def test_api_wd_707_进行中提现单数量上限(self):
        Wallet.objects.filter(user=self.user).update(balance=Decimal("10000.00"))
        for _ in range(3):
            self.assert_code(self.apply(100), 0, "申请")
        self.assert_code(self.apply(100), 40010, "超过进行中上限")

    def test_api_wd_708_审核通过扣冻结(self):
        withdraw_no = self.assert_code(self.apply(100), 0)["data"]["withdraw_no"]
        admin = self.login("admin001", ADMIN_PWD)
        self.assert_code(self.api_post("/demo_biz/api/withdraw/audit/",
                                       {"withdraw_no": withdraw_no, "approve": True}, admin), 0, "审核通过")
        wallet = Wallet.objects.get(user=self.user)
        self.assertEqual(wallet.balance, Decimal("900.00"))
        self.assertEqual(wallet.frozen, Decimal("0.00"), "通过后冻结金额清零")
        self.assertEqual(Withdraw.objects.get(withdraw_no=withdraw_no).status, Withdraw.APPROVED)

    def test_api_wd_709_审核驳回退回余额(self):
        withdraw_no = self.assert_code(self.apply(100), 0)["data"]["withdraw_no"]
        self.assert_code(self.api_post("/demo_biz/api/withdraw/audit/",
                                       {"withdraw_no": withdraw_no, "approve": False, "reason": "账户信息异常"},
                                       self.admin_token), 0, "审核驳回")
        wallet = Wallet.objects.get(user=self.user)
        self.assertEqual(wallet.balance, Decimal("1000.00"), "驳回后余额恢复")
        self.assertEqual(wallet.frozen, Decimal("0.00"))
        record = Withdraw.objects.get(withdraw_no=withdraw_no)
        self.assertEqual(record.status, Withdraw.REJECTED)
        self.assertEqual(record.reject_reason, "账户信息异常")

    def test_api_wd_710_重复审核拦截(self):
        withdraw_no = self.assert_code(self.apply(100), 0)["data"]["withdraw_no"]
        self.api_post("/demo_biz/api/withdraw/audit/", {"withdraw_no": withdraw_no, "approve": True},
                      self.admin_token)
        self.assert_code(self.api_post("/demo_biz/api/withdraw/audit/",
                                       {"withdraw_no": withdraw_no, "approve": True}, self.admin_token),
                         40012, "重复审核")

    def test_api_wd_711_提现单不存在(self):
        self.assert_code(self.api_post("/demo_biz/api/withdraw/audit/",
                                       {"withdraw_no": "NOEXIST", "approve": True}, self.admin_token),
                         40401, "单号不存在")

    def test_api_wd_712_审核需管理员(self):
        withdraw_no = self.assert_code(self.apply(100), 0)["data"]["withdraw_no"]
        resp = self.api_post("/demo_biz/api/withdraw/audit/",
                             {"withdraw_no": withdraw_no, "approve": True}, self.user_token)
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(resp.json()["code"], 40304)

    def test_api_wd_713_审核结果缺失(self):
        withdraw_no = self.assert_code(self.apply(100), 0)["data"]["withdraw_no"]
        self.assert_code(self.api_post("/demo_biz/api/withdraw/audit/", {"withdraw_no": withdraw_no},
                                       self.admin_token), 40011, "缺审核结果")

    def test_api_wd_714_提现列表筛选(self):
        self.apply(100)
        other_no = self.assert_code(self.apply(200), 0)["data"]["withdraw_no"]
        self.api_post("/demo_biz/api/withdraw/audit/", {"withdraw_no": other_no, "approve": False},
                      self.admin_token)
        data = self.assert_code(self.api_get("/demo_biz/api/withdraw/list/", self.user_token, status="pending"),
                                0)["data"]
        self.assertEqual(data["total"], 1)

    def test_api_wd_715_提现详情越权(self):
        withdraw_no = self.assert_code(self.apply(100), 0)["data"]["withdraw_no"]
        other = register("other004", USER_PWD)
        resp = self.api_get("/demo_biz/api/withdraw/detail/", self.login("other004", USER_PWD),
                            withdraw_no=withdraw_no)
        self.assertEqual(resp.status_code, 403)
        self.assert_code(self.api_get("/demo_biz/api/withdraw/detail/", self.user_token,
                                      withdraw_no=withdraw_no), 0, "本人可查看")

    def test_api_wd_716_驳回后可再次申请(self):
        withdraw_no = self.assert_code(self.apply(100), 0)["data"]["withdraw_no"]
        self.api_post("/demo_biz/api/withdraw/audit/", {"withdraw_no": withdraw_no, "approve": False},
                      self.admin_token)
        self.assert_code(self.apply(150), 0, "驳回后可重新申请")
        self.assertEqual(Withdraw.objects.filter(user=self.user, status=Withdraw.PENDING).count(), 1)


# ============================================================
# 辅助接口
# ============================================================

class MiscAPITest(BaseAPITestCase):
    """健康检查与演示数据初始化"""

    def test_api_misc_801_健康检查(self):
        data = self.assert_code(self.client.get("/demo_biz/api/health/"), 0)["data"]
        self.assertEqual(data["status"], "up")

    def test_api_misc_802_初始化数据可重复调用(self):
        for _ in range(2):
            resp = self.api_post("/demo_biz/api/seed/", {})
            self.assert_code(resp, 0, "初始化")
        self.assertGreaterEqual(Product.objects.count(), 4)

    def test_api_misc_803_未定义的接口返回404(self):
        self.assertEqual(self.client.get("/demo_biz/api/not/exist/").status_code, 404)
