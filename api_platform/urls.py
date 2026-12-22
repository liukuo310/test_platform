from django.urls import path
from api_platform import views
from ai_core.docs import local as local_docs

urlpatterns = [
    path('api_main_view/', views.api_main_view, name="api_main_view"),
    path('case_manage_view/', views.case_manage_view, name='case_manage_view'),
    path('api_manage_view/', views.api_manage_view, name='api_manage_view'),
    path('ci_di/', views.ci_di, name='ci_di'),
    # AI 接口用例生成
    path('ai_api_complete/', views.ai_api_complete_view, name='ai_api_complete'),
    path('generate_api_case/', views.generate_api_case, name='generate_api_case'),
    path('parse_local_docs/', local_docs.parse_local_documents, name='parse_local_docs'),
    path('import_api_cases/', views.import_api_cases, name='import_api_cases'),
    path('create_suggested_api/', views.create_suggested_api, name='create_suggested_api'),
    # 代码覆盖率评估（选用接口用例 + PR 静态评估）
    path('coverage_eval/', views.coverage_eval_view, name='coverage_eval'),
    path('eval_case_options/', views.eval_case_options, name='eval_case_options'),
    path('evaluate_coverage/', views.evaluate_coverage, name='evaluate_coverage'),
    # 原生接口操作
    path("create_api/", views.create_api, name="create_api"),
    path("update_api/", views.update_api, name="update_api"),
    path("query_api/", views.get_api, name="get_api"),
    path("delete_api/", views.delete_api, name="delete_api"),
    path("batch_delete_api/", views.batch_delete_api, name="batch_delete_api"),
    # 使用接口操作
    path("create_using_api/", views.create_using_api, name="create_using_api"),
    path("update_using_api/", views.update_using_api, name="update_using_api"),
    path("query_using_api/", views.query_using_api, name="query_using_api"),
    path("delete_using_api/", views.delete_using_api, name="delete_using_api"),
    # 用例操作
    path("create_case/", views.create_case, name="create_case"),
    path("update_case/", views.update_case, name="update_case"),
    path("query_case/", views.get_case, name="get_case"),
    path("delete_case/", views.delete_case, name="delete_case"),
    path("batch_delete_case/", views.batch_delete_case, name="batch_delete_case"),

    path("create_task/", views.create_task, name="create_cidi"),
    path("update_task/", views.update_task, name="update_task"),
    path("query_task/", views.query_task, name="query_task"),
    path("delete_task/", views.delete_task, name="delete_task"),

    path("run_task/", views.run_task, name="run_task"),
    path("run_test/", views.run_test, name="run_test"),

    # 平台测试接口使用
    path("test/", views.test_get_body, name="login"),
    path("test2/", views.test_case2, name="init"),
    path("test3/", views.home_page, name="home_page"),
    path("test4/", views.send_gift, name="send_gift"),
    path("test5/", views.payment, name="payment"),
    path("test6/", views.withdraw, name="withdraw"),
    path("logout/", views.logout, name="logout"),
    path("refresh_token/", views.refresh_token, name="refresh_token"),
]
