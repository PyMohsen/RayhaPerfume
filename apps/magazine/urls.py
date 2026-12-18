"""الگوهای URL بخش مجله عطر رایحا."""

from django.urls import path

from . import views

app_name = 'magazine'

urlpatterns = [
    path('', views.magazine_home_view, name='home'),
    path('articles/', views.article_list_view, name='article_list'),
    path('search/', views.article_search_view, name='search'),
    path('bookmarks/', views.bookmarked_articles_view, name='bookmarks'),

    # Management and editor routes for staff only.
    path('preview/<int:pk>/', views.article_preview_view, name='article_preview'),
    path('api/admin/perfumes/', views.admin_perfume_search_api, name='admin_perfume_search'),
    path('api/admin/upload-image/', views.admin_upload_image_api, name='admin_upload_image'),

    # Categories, tags, and authors. Use str for Persian and English slugs.
    path('category/<str:slug>/', views.category_detail_view, name='category_detail'),
    path('tag/<str:slug>/', views.tag_detail_view, name='tag_detail'),
    path('author/<str:slug>/', views.author_detail_view, name='author_detail'),

    # Article interactions.
    path('<str:slug>/comments/add/', views.add_comment_view, name='add_comment'),
    path('<str:slug>/like/', views.toggle_article_like_view, name='toggle_like'),
    path('<str:slug>/bookmark/', views.toggle_article_bookmark_view, name='toggle_bookmark'),

    # Keep the article detail route last.
    path('<str:slug>/', views.article_detail_view, name='article_detail'),
]
