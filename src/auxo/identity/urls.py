from django.urls import path

from auxo.identity import views

urlpatterns = [
    path("auth/oidc/start", views.OidcStartView.as_view()),
    path("auth/oidc/callback", views.OidcCallbackView.as_view()),
    path("auth/password/login", views.PasswordLoginView.as_view()),  # TEMPORAL, solo local (ADR-014)
    path("auth/refresh", views.TokenRefreshView.as_view()),
    path("auth/logout", views.LogoutView.as_view()),
    path("me", views.MeView.as_view()),
    path("users", views.UserListCreateView.as_view()),
    path("users/<uuid:user_id>", views.UserDetailView.as_view()),
    path("users/<uuid:user_id>/status", views.UserStatusView.as_view()),
]
