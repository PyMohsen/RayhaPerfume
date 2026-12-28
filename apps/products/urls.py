from django.urls import path
from . import views

app_name = 'products'

urlpatterns = [
    path('', views.product_list_view, name='list'),
    path('search/', views.search_view, name='search'),
    path('api/live-search/', views.live_search_api, name='live_search'),
    path('api/torob/', views.torob_products_api, name='torob_api'),
    path('wishlist/', views.wishlist_view, name='wishlist'),
    path('wishlist/toggle/', views.toggle_wishlist_view, name='toggle_wishlist'),

    # Filter by category. Use str to support Persian slugs.
    path('gender/<str:slug>/', views.products_by_gender_view, name='by_gender'),
    path('nature/<str:slug>/', views.products_by_nature_view, name='by_nature'),
    path('taste/<str:slug>/', views.products_by_taste_view, name='by_taste'),

    # Reviews.
    path('<str:slug>/reviews/add/', views.add_review_view, name='add_review'),
    path('reviews/<int:review_id>/like/', views.toggle_review_like_view, name='toggle_review_like'),

    # Keep the product detail route last.
    path('<str:slug>/', views.product_detail_view, name='detail'),
]
