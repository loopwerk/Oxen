from django.urls import path
from drf_spectacular.views import SpectacularAPIView, SpectacularRedocView, SpectacularSwaggerView
from rest_framework.routers import SimpleRouter

from . import views

app_name = "api"

router = SimpleRouter()
router.register("time-entries", views.TimeEntryViewSet, basename="time-entry")
router.register("projects", views.ProjectViewSet, basename="project")
router.register("clients", views.ClientViewSet, basename="client")
router.register("invoices", views.InvoiceViewSet, basename="invoice")
router.register("users", views.UserViewSet, basename="user")

urlpatterns = [
    path("users/me/", views.MeView.as_view(), name="me"),
    path("company/", views.CompanyView.as_view(), name="company"),
    path("schema/", SpectacularAPIView.as_view(), name="schema"),
    path("docs/", SpectacularSwaggerView.as_view(url_name="api:schema"), name="docs"),
    path("redoc/", SpectacularRedocView.as_view(url_name="api:schema"), name="redoc"),
    *router.urls,
]
