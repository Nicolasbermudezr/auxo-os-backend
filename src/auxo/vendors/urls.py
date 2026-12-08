from django.urls import path

from auxo.vendors import views

urlpatterns = [
    path("vendors", views.VendorsOverviewView.as_view()),
    path("vendors/<uuid:vendor_id>", views.VendorDetailView.as_view()),
    path("vendors/brex/sync", views.BrexSyncView.as_view()),
    path("vendors/brex/webhook", views.BrexWebhookView.as_view()),
]
