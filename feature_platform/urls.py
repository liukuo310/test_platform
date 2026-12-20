from django.urls import path
from feature_platform import views

urlpatterns = [
    path('feature_platform_main/', views.feature_platform_view, name='feature_platform_view'),
    path('api/update_user_level/', views.update_user_level, name='update_user_level'),
    path('api/update_user_points/', views.update_user_points, name='update_user_points'),
    path('api/update_user_status/', views.update_user_status, name='update_user_status'),
    path('api/batch_operation/', views.batch_operation, name='batch_operation'),

    # AI 助手：识别变更清单 + 确认回执（均为模拟执行，不真实改数据）
    path('api/ai_assistant_models/', views.ai_assistant_models, name='ai_assistant_models'),
    path('api/ai_assistant_parse/', views.ai_assistant_parse, name='ai_assistant_parse'),
    path('api/ai_assistant_confirm/', views.ai_assistant_confirm, name='ai_assistant_confirm'),
]
