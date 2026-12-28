from django.urls import path
from case_platform import views
from case_platform import coverage_eval_service
from case_platform import run_case_service
from case_platform import web_case_service
from ai_core.docs import local as local_docs

urlpatterns = [
    path('case_main/', views.test_case_view, name='test_case_view'),
    path('ai_complete/', views.ai_complete_view, name='ai_complete_view'),
    path('batch_import/', views.batch_import_view, name='batch_import_view'),
    path('generate_test_case/', views.generate_test_case, name='generate_test_case'),
    path('parse_local_docs/', local_docs.parse_local_documents, name='parse_local_documents'),

    path('coverage_eval/', coverage_eval_service.case_coverage_eval_view, name='case_coverage_eval_view'),
    path('evaluate_case_coverage/', coverage_eval_service.evaluate_case_coverage, name='evaluate_case_coverage'),

    path('run_case/', run_case_service.run_case_view, name='run_case_view'),
    path('execute_case/', run_case_service.execute_case, name='execute_case'),
    path('web_case_shot/<path:shot_name>', web_case_service.serve_screenshot,
         name='web_case_shot'),

    path('create', views.create_test_case, name='create_test_case'),
    path('delete', views.delete_test_case, name='delete_test_case'),
    path('update', views.update_test_case, name='update_test_case'),
    path('get', views.get_test_case, name='get_test_case'),
    path('filter_options', views.get_filter_options, name='get_filter_options'),
    path('export', views.export_test_case, name='export_test_case'),
    path('batch_delete', views.batch_delete_test_case, name='batch_delete_test_case'),
]
