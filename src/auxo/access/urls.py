from django.urls import path

from auxo.access import views

urlpatterns = [
    path("users/<uuid:user_id>/role-assignments", views.UserRoleAssignmentsView.as_view()),
    path("role-assignments/<uuid:assignment_id>", views.RoleAssignmentDetailView.as_view()),
]
