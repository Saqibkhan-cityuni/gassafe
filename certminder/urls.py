from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import path

from core import views

urlpatterns = [
    path("", views.home, name="home"),
    path("signup/", views.signup, name="signup"),
    path("login/", auth_views.LoginView.as_view(template_name="core/login.html"), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("engineers/join/", views.engineer_signup, name="engineer_signup"),

    path("dashboard/", views.dashboard, name="dashboard"),
    path("properties/new/", views.property_add, name="property_add"),
    path("properties/<int:pk>/", views.property_detail, name="property_detail"),
    path("upload/", views.upload, name="upload"),
    path("review/", views.review, name="review"),
    path("run-now/", views.run_now, name="run_now"),

    path("arthur/connect/", views.arthur_connect, name="arthur_connect"),
    path("arthur/callback/", views.arthur_callback, name="arthur_callback"),
    path("arthur/sync/", views.arthur_sync, name="arthur_sync"),

    path("e/<str:token>/", views.engineer_portal, name="engineer_portal"),
    path("e/<str:token>/job/<int:pk>/complete/", views.engineer_complete, name="engineer_complete"),
    path("l/<str:token>/", views.landlord_action, name="landlord_action"),

    path("admin/", admin.site.urls),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
