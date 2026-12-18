"""test_platform URL Configuration

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/4.1/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.urls import path, include


urlpatterns = [
    path('admin/', admin.site.urls),
    path('test_plat/', include('plat.urls')),
    path('performance/', include('performance.urls'), name="客户端性能测试平台"),
    path('api_platform/', include('api_platform.urls'), name="接口测试平台"),
    path('test_case/', include('case_platform.urls'), name="用例测试平台"),
    path('feature_platform/', include('feature_platform.urls'), name="功能测试平台"),
    path('demo_biz/', include('demo_biz.urls'), name="模拟业务被测系统")
]
