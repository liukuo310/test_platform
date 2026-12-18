# demo_biz 模拟业务被测系统

本应用是**给测试平台练手用的假业务系统**，不是平台自身功能。它把测试里最常见的几类业务——登录鉴权、用户系统、钱包充值、下单、余额支付、提现审核——做成了真实可请求的 HTTP 接口，并配了一套接口自动化测试代码，用来验证「接口测试平台 / 用例覆盖率评估」这些功能本身好不好用。

- 挂载前缀：`/demo_biz/`
- 响应体统一：`{"code": 0, "message": "ok", "data": {...}}`，`code=0` 表示成功
- 业务错误码为 5 位（4xxxx），同时映射到对应 HTTP 状态（400 参数类 / 401 鉴权类 / 403 权限类 / 404 不存在 / 409 冲突），断言时两种口径都能校验
- 鉴权：请求头 `token: <登录返回的 token>`，也兼容 `Authorization: Bearer <token>`

## 快速开始

```bash
# 1. 建表（新克隆仓库时执行一次）
python manage.py migrate demo_biz

# 2. 灌演示数据（可重复执行，不会产生脏数据）
curl -X POST http://127.0.0.1:8000/demo_biz/api/seed/

# 3. 跑接口自动化测试（87 个用例，跑在独立事务里并自动回滚，不污染开发库）
python manage.py test demo_biz
```

演示账号（执行 seed 后可用）：

| 账号 | 密码 | 角色 | 初始余额 |
| --- | --- | --- | --- |
| `test001` | `test123456` | 普通用户 | 1000.00 |
| `admin001` | `admin123456` | 管理员 | 5000.00 |

演示商品：会员月卡 30.00（库存 100）、会员季卡 88.00（库存 50）、限量礼盒 1999.00（库存 3）、已下架商品 9.90（用于测下架拦截）。

## 接口清单

下表中路径均省略前缀 `/demo_biz/`。

### 辅助

| 方法 | 路径 | 入参 | 说明 |
| --- | --- | --- | --- |
| GET | `api/health/` | 无 | 健康检查 |
| POST | `api/seed/` | 无 | 初始化演示商品与账号，可重复执行 |

### 登录注册

| 方法 | 路径 | 需 token | 入参 | 说明 |
| --- | --- | --- | --- | --- |
| POST | `api/user/register/` | 否 | `username` `password`，可选 `nickname` `phone` `email` | 注册并自动开钱包；用户名重复 40901 |
| POST | `api/user/login/` | 否 | `username` `password` | 返回 `token` 与用户信息；连错 5 次锁定账号 |
| POST | `api/user/logout/` | 是 | 无 | 令牌失效 |
| GET | `api/user/profile/` | 是 | 无 | 当前登录用户信息 |

### 用户系统

| 方法 | 路径 | 权限 | 入参 | 说明 |
| --- | --- | --- | --- | --- |
| GET | `api/user/detail/` | 本人或管理员 | `user_id` | 查他人返回 40305 |
| POST | `api/user/update/` | 本人 | `nickname` / `phone` / `email` 任选 | 手机号需 11 位数字，邮箱需含 `@`；不带字段 40022 |
| POST | `api/user/password/` | 本人 | `old_password` `new_password` | 改密后原有令牌全部失效 |
| GET | `api/user/list/` | 管理员 | `keyword` `status` `page` `page_size` | 普通用户访问 40304 |
| POST | `api/user/status/` | 管理员 | `user_id` `status`（`active`/`locked`） | 操作自己返回 40026 |

### 钱包

| 方法 | 路径 | 入参 | 说明 |
| --- | --- | --- | --- |
| GET | `api/wallet/balance/` | 无 | 返回 `balance`（可用）、`frozen`（冻结）、`total` |
| POST | `api/wallet/recharge/` | `amount`，可选 `pay_no` `remark` | 单笔 0.01～50000；`pay_no` 相同视为重复提交 40902，不会二次加钱 |
| GET | `api/wallet/flows/` | `direction` `biz_type` `page` `page_size` | 资金流水 |

### 商品与订单

| 方法 | 路径 | 权限 | 入参 | 说明 |
| --- | --- | --- | --- | --- |
| GET | `api/product/list/` | 否 | `status` `keyword` `page` `page_size` | 商品列表 |
| POST | `api/order/create/` | 用户 | `product_id` `quantity`，可选 `remark` | 下单锁库存不扣款；数量 1～99；下架 40015、库存不足 40016 |
| GET | `api/order/detail/` | 本人 | `order_no` | 查他人订单 40306 |
| GET | `api/order/list/` | 用户 | `status` `page` `page_size` | `pending` / `paid` / `cancelled` |
| POST | `api/order/cancel/` | 本人 | `order_no` | 取消并回补库存；已取消 40019，已支付 40020 |

### 支付

| 方法 | 路径 | 入参 | 说明 |
| --- | --- | --- | --- |
| POST | `api/payment/pay/` | `order_no`，可选 `pay_no` | 余额支付。幂等优先于状态判断：同 `pay_no` 重发返回 40902；无幂等号的重复支付返回 40017；付他人订单 40302；余额不足 40005 且订单状态不变 |
| GET | `api/payment/list/` | `page` `page_size` | 支付记录 |

### 提现

| 方法 | 路径 | 权限 | 入参 | 说明 |
| --- | --- | --- | --- | --- |
| POST | `api/withdraw/apply/` | 用户 | `amount` `account` | 单笔 1～20000，手续费 0.6%，进行中最多 3 笔；申请即冻结余额 |
| GET | `api/withdraw/list/` | 本人 | `status` `page` `page_size` | 提现记录 |
| GET | `api/withdraw/detail/` | 本人 | `withdraw_no` | 查他人 40307 |
| POST | `api/withdraw/audit/` | 管理员 | `withdraw_no` `approve`（布尔）`reason` | 通过扣冻结，驳回解冻退回余额；重复审核 40012 |

## 错误码

| 码 | 含义 | 码 | 含义 |
| --- | --- | --- | --- |
| 40001 | 用户名或密码为空 | 40101 | 用户名或密码错误 |
| 40002 | 用户名长度需 3-20 位 | 40102 | 缺少登录令牌 |
| 40003 | 密码少于 6 位 | 40103 | 令牌无效 |
| 40004 | 金额不合法 / 低于充值下限 | 40104 | 登录已过期 |
| 40005 | 余额不足 | 40105 | 原密码不正确 |
| 40006 | 超过单笔充值上限 | 40301 | 账号已锁定 |
| 40007 | 收款账号为空 | 40302 | 不能支付他人订单 |
| 40008 | 低于提现下限 | 40303 | 不能操作他人订单 |
| 40009 | 超过提现上限 | 40304 | 需要管理员权限 |
| 40010 | 进行中提现单已达上限 | 40305 | 只能查询本人信息 |
| 40011 | 审核结果参数不正确 | 40306 | 不能查看他人订单 |
| 40012 | 该单已审核 | 40307 | 不能查看他人提现单 |
| 40013 | 购买数量必须为整数 | 40401 | 提现单不存在 |
| 40014 | 购买数量越界 | 40402 | 商品不存在 |
| 40015 | 商品已下架 | 40403 | 订单不存在 |
| 40016 | 库存不足 | 40404 | 用户不存在 |
| 40017 | 订单已支付 | 40901 | 用户名已存在 |
| 40018 | 当前状态不可支付 | 40902 | 重复提交（幂等拦截） |
| 40019 | 订单已取消 | 40021 | 字段超长 |
| 40020 | 非待支付不可取消 | 40022 | 没有需要修改的字段 |
| 40023 | 手机号格式错误 | 40024 | 邮箱格式错误 |
| 40025 | 状态值非法 | 40026 | 不能操作自己的账号 |

## 接口自动化测试

`demo_biz/tests.py`，使用 Django 自带测试框架（无需额外依赖），共 87 个用例：

| 测试类 | 覆盖 | 场景要点 |
| --- | --- | --- |
| `LoginAPITest` | 登录注册 | 正常登录、密码错误、账号锁定与解锁、令牌缺失/无效/过期、登出后令牌失效 |
| `UserAPITest` | 用户系统 | 注册校验、重名、资料修改与格式校验、越权查看、改密后令牌失效、管理员列表与锁定 |
| `WalletAPITest` | 钱包 | 余额查询、正常与边界充值、金额格式非法、超上限、单号幂等不重复加钱、流水筛选 |
| `OrderAPITest` | 订单 | 正常下单、数量非法与越界、下架商品、库存与超库存、订单不存在、取消回补库存、越权取消 |
| `PaymentAPITest` | 支付 | 正常支付扣款与销量增加、重复支付、支付单号幂等、余额不足状态不变、付他人订单、订单不存在、已取消不可付 |
| `WithdrawAPITest` | 提现 | 正常申请与手续费计算、余额不足、上下限、冻结金额正确、进行中笔数上限、审核通过与驳回、非管理员审核、重复审核、查他人 |
| `MiscAPITest` | 通用 | 健康检查、鉴权中间链路、分页参数、HTTP 方法与错误码映射 |

用例命名规则 `test_api_<模块>_<序号>_<中文场景>`，模块号段：1 登录、2 用户、3 钱包充值、4/5 订单、6 支付、7 提现、8 通用。

## 在接口测试平台里怎么用

1. 打开 `http://127.0.0.1:8000/api_platform/`，新建接口时地址填 `http://127.0.0.1:8000/demo_biz/...`。
2. 先请求一次 `POST /demo_biz/api/seed/`，再用 `POST /demo_biz/api/user/login/` 取 `token`，把 token 配成请求头 `token`。
3. 建议录入顺序（能自然串成链路）：登录 → 查余额 → 充值 → 商品列表 → 下单 → 支付 → 提现申请 → 管理员审核。
4. 断言建议同时校验响应体 `code` 与 HTTP 状态：业务失败时 `code` 为 4xxxx，HTTP 状态为 400/401/403/404/409。
5. 覆盖率评估场景：把这些用例在用例管理页导出成表格，再连同任一 PR 地址提交给「代码覆盖率分析 / 代码覆盖率评估」，即可验证评估链路是否合理。

## 设计说明

- 金额一律 `Decimal` + `ROUND_HALF_UP`，避免浮点误差。
- 余额扣减使用 `select_for_update()` 行锁 + `transaction.atomic()`，防止并发扣成负数。
- 幂等依赖唯一键：`WalletFlow.biz_no`、`Payment.pay_no`、`Order.order_no`、`Withdraw.withdraw_no`。
- 状态机：订单 `pending → paid / cancelled`；提现 `pending → approved / rejected`，终态不可再变更。
- 数据表均以 `demo_` 前缀命名，与平台自身业务表完全隔离，可随时用 `python manage.py migrate demo_biz zero` 整体移除。
