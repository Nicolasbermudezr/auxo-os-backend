from django.urls import path

from auxo.delivery import views

urlpatterns = [
    path("clients", views.ClientListCreateView.as_view()),
    path("projects", views.ProjectListCreateView.as_view()),
    path("projects/<uuid:project_id>", views.ProjectDetailView.as_view()),
    path("projects/<uuid:project_id>/features", views.ProjectFeaturesView.as_view()),
    path("projects/<uuid:project_id>/board/features", views.ProjectBoardFeaturesView.as_view()),
    path("projects/<uuid:project_id>/tasks", views.ProjectTasksView.as_view()),
    path("projects/<uuid:project_id>/tasks/import", views.ProjectTaskImportView.as_view()),
    path("tasks/<uuid:task_id>", views.TaskDetailView.as_view()),
    path("tasks/<uuid:task_id>/move", views.TaskMoveView.as_view()),
    path("tasks/<uuid:task_id>/time-logs", views.TaskTimeLogsView.as_view()),
    path("time-logs/<uuid:log_id>", views.TimeLogDetailView.as_view()),
    path("features/<uuid:feature_id>", views.FeatureDetailView.as_view()),
    path("features/<uuid:feature_id>/transitions", views.FeatureTransitionView.as_view()),
    path("features/<uuid:feature_id>/history", views.FeatureHistoryView.as_view()),
]
