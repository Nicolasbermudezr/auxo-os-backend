from django.urls import path

from auxo.intake import views

P = "intake/requests"

urlpatterns = [
    path(P, views.RequestsView.as_view()),
    path(f"{P}/<uuid:request_id>", views.RequestDetailView.as_view()),
    path(f"{P}/<uuid:request_id>/transition", views.TransitionView.as_view()),
    path(f"{P}/<uuid:request_id>/evidence/file", views.FileEvidenceView.as_view()),
    path(f"{P}/<uuid:request_id>/evidence/google", views.GoogleEvidenceView.as_view()),
    path(f"{P}/<uuid:request_id>/tasks", views.TasksView.as_view()),
    path(f"{P}/<uuid:request_id>/tasks/link", views.LinkTaskView.as_view()),
    path(f"{P}/<uuid:request_id>/tasks/<uuid:task_id>", views.TaskLinkView.as_view()),
    path(f"{P}/evidence/<uuid:evidence_id>", views.EvidenceView.as_view()),
]
