from django.urls import path

from auxo.fees import views

urlpatterns = [
    path("fees/invoices", views.MyInvoicesView.as_view()),
    path("fees/preview", views.PreviewView.as_view()),
    path("fees/review", views.ReviewListView.as_view()),
    path("fees/invoices/<uuid:invoice_id>", views.InvoiceDetailView.as_view()),
    path("fees/invoices/<uuid:invoice_id>/cancel", views.InvoiceCancelView.as_view()),
    path("fees/invoices/<uuid:invoice_id>/review", views.InvoiceReviewView.as_view()),
    path("fees/invoices/<uuid:invoice_id>/payment", views.InvoicePaymentView.as_view()),
    path("fees/invoices/<uuid:invoice_id>/document", views.InvoiceDocumentView.as_view()),
]
