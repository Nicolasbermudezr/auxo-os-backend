from django.urls import path

from auxo.billing import views

urlpatterns = [
    path("billing/quickbooks", views.QuickBooksStatusView.as_view()),
    path("billing/quickbooks/connect", views.QuickBooksConnectView.as_view()),
    path("billing/quickbooks/callback", views.QuickBooksCallbackView.as_view()),
    path("billing/quickbooks/disconnect", views.QuickBooksDisconnectView.as_view()),
    path("billing/projects/<uuid:project_id>/rates", views.ProjectRatesView.as_view()),
    path("billing/projects/<uuid:project_id>/audit", views.ProjectAuditView.as_view()),
    path("billing/projects/<uuid:project_id>/breakdowns", views.ProjectBreakdownsView.as_view()),
    path("billing/breakdowns/<uuid:breakdown_id>", views.BreakdownDetailView.as_view()),
    path("billing/breakdowns/<uuid:breakdown_id>/lines", views.BreakdownLinesView.as_view()),
    path("billing/breakdowns/<uuid:breakdown_id>/cancel", views.BreakdownCancelView.as_view()),
    path("billing/breakdowns/<uuid:breakdown_id>/invoice", views.BreakdownInvoiceView.as_view()),
    path("billing/breakdowns/<uuid:breakdown_id>/sync", views.BreakdownSyncView.as_view()),
    path("billing/lines/<uuid:line_id>", views.BreakdownLineView.as_view()),
]
