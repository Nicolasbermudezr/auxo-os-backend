from django.urls import path

from auxo.organization import views

urlpatterns = [path("companies", views.CompanyListView.as_view())]
