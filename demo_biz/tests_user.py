# -*- coding: utf-8 -*-
"""用户系统改动验证：手机号与邮箱唯一性

配合 PR「用户系统：资料手机号与邮箱唯一性校验」使用，
运行方式与用例编号规则同 tests.py。
"""
from demo_biz.models import DemoUser
from demo_biz.tests import BaseAPITestCase


class UserContactUniqueAPITest(BaseAPITestCase):
    """资料唯一性校验"""

    def setUp(self):
        super().setUp()
        DemoUser.objects.filter(id=self.admin.id).update(phone="13900002222", email="admin@example.com")

    def update(self, payload):
        return self.api_post("/demo_biz/api/user/update/", payload, self.user_token)

    def test_api_user_320_手机号未被占用可设置(self):
        data = self.assert_code(self.update({"phone": "13711112222"}), 0, "手机号唯一")["data"]
        self.assertEqual(data["phone"], "13711112222")

    def test_api_user_321_手机号被他人占用被拒(self):
        self.assert_code(self.update({"phone": "13900002222"}), 40903, "手机号已被他人在用")

    def test_api_user_322_邮箱被他人占用被拒(self):
        self.assert_code(self.update({"email": "admin@example.com"}), 40904, "邮箱已被他人在用")

    def test_api_user_323_本人重复提交原值不受影响(self):
        self.assert_code(self.update({"phone": "13800001111"}), 0, "本人原值可重复提交")

    def test_api_user_324_手机号唯一不豁免管理员(self):
        resp = self.api_post("/demo_biz/api/user/update/", {"phone": "13800001111"}, self.admin_token)
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()["code"], 40903, "管理员同样受唯一性约束")
