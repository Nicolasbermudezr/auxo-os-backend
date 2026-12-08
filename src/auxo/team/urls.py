from django.urls import path

from auxo.team import views

urlpatterns = [
    path("team/me/photo", views.MyPhotoView.as_view()),
    path("team/members", views.MembersView.as_view()),
    path("team/members/<uuid:user_id>", views.MemberDetailView.as_view()),
    path("team/members/<uuid:user_id>/rates", views.MemberRatesView.as_view()),
    path("team/members/<uuid:user_id>/profile", views.MemberProfileView.as_view()),
    path("team/members/<uuid:user_id>/photo", views.MemberPhotoView.as_view()),
    path("team/allocations", views.AllocationsView.as_view()),
    path("team/allocations/<uuid:allocation_id>", views.AllocationDetailView.as_view()),
    path("team/allocations/<uuid:allocation_id>/end", views.AllocationEndView.as_view()),
    path("team/finance", views.FinanceView.as_view()),
    path("team/roles", views.TeamRolesView.as_view()),
    path("team/role-options", views.TeamRoleOptionsView.as_view()),
    path("team/default-margin", views.DefaultMarginView.as_view()),
    path("team/roles/<uuid:role_id>", views.TeamRoleDetailView.as_view()),
    path("team/members/<uuid:user_id>/finance", views.MemberFinanceView.as_view()),
    path("team/client-rates", views.ClientRatesView.as_view()),
    path("team/client-rates/<uuid:client_id>/<uuid:role_id>", views.ClientRateDetailView.as_view()),
    path("team/fx", views.FxView.as_view()),
    path("team/fx/<str:month>", views.FxMonthView.as_view()),
]
