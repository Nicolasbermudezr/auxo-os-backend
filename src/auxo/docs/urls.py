from django.urls import path

from auxo.docs import views

urlpatterns = [
    path("docs/overview", views.OverviewView.as_view()),
    path("docs/projects/<uuid:project_id>", views.ProjectDocsView.as_view()),
    path("docs/projects/<uuid:project_id>/pages", views.PagesView.as_view()),
    path("docs/projects/<uuid:project_id>/links", views.LinksView.as_view()),
    path("docs/pages/<uuid:page_id>", views.PageView.as_view()),
    path("docs/pages/<uuid:page_id>/versions", views.VersionsView.as_view()),
    path("docs/pages/<uuid:page_id>/versions/<uuid:version_id>", views.VersionView.as_view()),
    path("docs/pages/<uuid:page_id>/restore", views.RestoreView.as_view()),
    path("docs/pages/<uuid:page_id>/publish", views.PublishView.as_view()),
    path("docs/links/<uuid:link_id>", views.LinkView.as_view()),
    path("docs/links/<uuid:link_id>/export", views.LinkExportView.as_view()),
    path("docs/drive", views.DriveStatusView.as_view()),
    path("docs/drive/connect", views.DriveConnectView.as_view()),
    path("docs/drive/callback", views.DriveCallbackView.as_view()),
    path("docs/drive/picker", views.PickerView.as_view()),
]
