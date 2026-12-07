from django.urls import path

from auxo.timeoff import views

urlpatterns = [
    path("time-off/me", views.MyTimeOffView.as_view()),
    path("time-off/team", views.TeamTimeOffView.as_view()),
    path("time-off/daily", views.DailyTimeOffView.as_view()),
    path("time-off/entries", views.EntryCreateView.as_view()),
    path("time-off/entries/<uuid:entry_id>/cancel", views.EntryCancelView.as_view()),
    path("time-off/makeups", views.MakeupCreateView.as_view()),
    path("time-off/makeups/<uuid:makeup_id>/cancel", views.MakeupCancelView.as_view()),
    path("time-off/makeups/<uuid:makeup_id>/evidence", views.MakeupEvidenceView.as_view()),
]
