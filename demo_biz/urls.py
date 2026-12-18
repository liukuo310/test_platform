from django.urls import path

from demo_biz import views

urlpatterns = [
    # 辅助
    path('api/health/', views.health, name='demo_health'),
    path('api/seed/', views.seed_data, name='demo_seed'),

    # 登录注册
    path('api/user/register/', views.register, name='demo_register'),
    path('api/user/login/', views.login, name='demo_login'),
    path('api/user/logout/', views.logout, name='demo_logout'),
    path('api/user/profile/', views.profile, name='demo_profile'),

    # 用户系统
    path('api/user/detail/', views.user_detail, name='demo_user_detail'),
    path('api/user/update/', views.user_update, name='demo_user_update'),
    path('api/user/password/', views.change_password, name='demo_change_password'),
    path('api/user/list/', views.user_list, name='demo_user_list'),
    path('api/user/status/', views.user_status, name='demo_user_status'),

    # 钱包
    path('api/wallet/balance/', views.wallet_balance, name='demo_wallet_balance'),
    path('api/wallet/recharge/', views.wallet_recharge, name='demo_wallet_recharge'),
    path('api/wallet/flows/', views.wallet_flows, name='demo_wallet_flows'),

    # 商品与订单
    path('api/product/list/', views.product_list, name='demo_product_list'),
    path('api/order/create/', views.order_create, name='demo_order_create'),
    path('api/order/detail/', views.order_detail, name='demo_order_detail'),
    path('api/order/list/', views.order_list, name='demo_order_list'),
    path('api/order/cancel/', views.order_cancel, name='demo_order_cancel'),

    # 支付
    path('api/payment/pay/', views.payment_pay, name='demo_payment_pay'),
    path('api/payment/list/', views.payment_list, name='demo_payment_list'),

    # 提现
    path('api/withdraw/apply/', views.withdraw_apply, name='demo_withdraw_apply'),
    path('api/withdraw/list/', views.withdraw_list, name='demo_withdraw_list'),
    path('api/withdraw/detail/', views.withdraw_detail, name='demo_withdraw_detail'),
    path('api/withdraw/audit/', views.withdraw_audit, name='demo_withdraw_audit'),
]
