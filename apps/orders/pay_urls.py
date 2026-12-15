from django.urls import path
from . import views

urlpatterns = [
    path('', views.direct_pay_view, name='pay'),
    path('snapppay/eligible/', views.direct_pay_snapppay_eligible_view, name='pay_snapppay_eligible'),
    path('callback/', views.direct_pay_callback_view, name='pay_callback'),
    path('result/<str:tracking_number>/', views.direct_pay_result_view, name='pay_result'),
]

