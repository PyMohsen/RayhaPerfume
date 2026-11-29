from django.urls import path
from . import views

app_name = 'orders'

urlpatterns = [
    path('checkout/', views.checkout_view, name='checkout'),
    path('create/', views.create_order_view, name='create'),
    path('coupon/apply/', views.apply_coupon_view, name='apply_coupon'),
    path('coupon/remove/', views.remove_coupon_view, name='remove_coupon'),
    path('payment/callback/', views.payment_callback_view, name='payment_callback'),
    path('payment/failure/', views.payment_failure_view, name='payment_failure'),
    path('payment/result/<str:order_number>/', views.payment_result_view, name='payment_result'),
    path('snapppay/eligible/', views.snapppay_eligible_view, name='snapppay_eligible'),
    path('snapppay/mock-gateway/', views.snapppay_mock_gateway_view, name='snapppay_mock_gateway'),
    path('<str:order_number>/torobpay/retry/', views.retry_torobpay_verification_view, name='torobpay_retry'),
    path('<str:order_number>/snapppay/retry/', views.retry_snapppay_verification_view, name='snapppay_retry'),
    path('<str:order_number>/cancel/', views.cancel_order_view, name='cancel'),
    path('<str:order_number>/return/', views.request_return_view, name='request_return'),
    path('<str:order_number>/cancel-return/', views.cancel_return_request_view, name='cancel_return'),
    path('<str:order_number>/', views.order_detail_view, name='detail'),
]
