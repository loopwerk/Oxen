from django.db.models import Prefetch
from django.http import HttpResponse
from django.utils.http import content_disposition_header
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.generics import RetrieveUpdateAPIView
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from clients.models import Client, Project
from invoices.models import Invoice, InvoiceLine
from settings.models import Company
from timesheets.models import TimeEntry
from users.models import User
from users.passkeys import annotate_has_passkey

from . import params
from .negotiation import IgnoreAcceptHeader
from .permissions import IsAdmin, IsAdminOrReadOnly, KeyScope
from .serializers import (
    ClientSerializer,
    CompanySerializer,
    InvoiceFromHoursSerializer,
    InvoiceSerializer,
    InvoiceUpdateSerializer,
    MarkPaidSerializer,
    MeSerializer,
    ProjectSerializer,
    ProjectSummarySerializer,
    ProjectUpdateSerializer,
    TimeEntrySerializer,
    TimeEntryUpdateSerializer,
    UserSerializer,
    UserUpdateSerializer,
)

ADMIN_PERMISSION_CLASSES = [IsAuthenticated, KeyScope, IsAdmin]
UPDATE_ACTIONS = ("update", "partial_update")


def _is_schema(view) -> bool:
    """drf-spectacular is drawing up the docs: there's no real user."""
    return getattr(view, "swagger_fake_view", False)


class CreateListRetrieveUpdateViewSet(
    mixins.CreateModelMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.UpdateModelMixin,
    viewsets.GenericViewSet,
):
    pass


@extend_schema_view(
    list=extend_schema(
        parameters=[
            params.parameter("user", params.INT, "Only this user's hours."),
            params.parameter("project", params.INT, "Only the hours on this project."),
            params.parameter("client", params.INT, "Only the hours for this client."),
            params.parameter("date_after", params.DATE, "Only the hours on or after this date."),
            params.parameter("date_before", params.DATE, "Only the hours on or before this date."),
            params.parameter("invoiced", params.BOOL, "Only invoiced hours, or only uninvoiced ones."),
        ]
    )
)
class TimeEntryViewSet(viewsets.ModelViewSet):
    """
    Tracked hours: minutes per user, project and day. Users who aren't admins only have their own.
    Invoiced hours, and hours on an archived or unassigned project, can't change.
    """

    def get_queryset(self):
        if _is_schema(self):
            return TimeEntry.objects.none()

        entries = TimeEntry.objects.select_related("invoice_line").order_by("date", "pk")
        if not self.request.user.is_admin:
            entries = entries.filter(user=self.request.user)
        if self.action != "list":
            return entries

        request = self.request
        if (user := params.int_param(request, "user")) is not None:
            entries = entries.filter(user=user)
        if (project := params.int_param(request, "project")) is not None:
            entries = entries.filter(project=project)
        if (client := params.int_param(request, "client")) is not None:
            entries = entries.filter(project__client=client)
        if (date_after := params.date_param(request, "date_after")) is not None:
            entries = entries.filter(date__gte=date_after)
        if (date_before := params.date_param(request, "date_before")) is not None:
            entries = entries.filter(date__lte=date_before)
        if (invoiced := params.bool_param(request, "invoiced")) is not None:
            entries = entries.filter(invoice_line__isnull=not invoiced)
        return entries

    def get_serializer_class(self):
        return TimeEntryUpdateSerializer if self.action in UPDATE_ACTIONS else TimeEntrySerializer

    def perform_destroy(self, instance):
        instance.check_editable()
        instance.delete()


class ProjectViewSet(CreateListRetrieveUpdateViewSet):
    """
    Projects. Users who aren't admins only see the projects they're assigned to, without hourly rates.
    Only admins can change them.
    """

    permission_classes = [IsAuthenticated, KeyScope, IsAdminOrReadOnly]

    def get_queryset(self):
        if _is_schema(self):
            return Project.objects.none()

        return self.request.user.accessible_projects().select_related("client").order_by("client__name", "name")

    def get_serializer_class(self):
        if not _is_schema(self) and not self.request.user.is_admin:
            return ProjectSummarySerializer
        return ProjectUpdateSerializer if self.action in UPDATE_ACTIONS else ProjectSerializer


class ClientViewSet(CreateListRetrieveUpdateViewSet):
    permission_classes = ADMIN_PERMISSION_CLASSES
    serializer_class = ClientSerializer
    queryset = Client.objects.all()


class InvoiceViewSet(viewsets.ModelViewSet):
    """
    Invoices, free-form or from hours. Deleting an invoice, or one of its lines from tracked hours,
    makes those hours uninvoiced again.
    """

    permission_classes = ADMIN_PERMISSION_CLASSES

    def get_queryset(self):
        return Invoice.objects.select_related("client").prefetch_related(
            Prefetch("lines", queryset=InvoiceLine.objects.marking_tracked())
        )

    def get_serializer_class(self):
        return InvoiceUpdateSerializer if self.action in UPDATE_ACTIONS else InvoiceSerializer

    def invoice_response(self, invoice, status_code=status.HTTP_200_OK):
        return Response(InvoiceSerializer(invoice, context=self.get_serializer_context()).data, status=status_code)

    @extend_schema(request=InvoiceFromHoursSerializer, responses={201: InvoiceSerializer})
    @action(detail=False, methods=["post"], url_path="from-hours")
    def from_hours(self, request, *args, **kwargs):
        """A new invoice with the uninvoiced hours of some of a client's projects, in a period: a line each."""
        serializer = InvoiceFromHoursSerializer(data=request.data, context=self.get_serializer_context())
        serializer.is_valid(raise_exception=True)
        return self.invoice_response(serializer.save(), status.HTTP_201_CREATED)

    @extend_schema(request=MarkPaidSerializer, responses=InvoiceSerializer)
    @action(detail=True, methods=["post"], url_path="mark-paid")
    def mark_paid(self, request, *args, **kwargs):
        invoice = self.get_object()
        serializer = MarkPaidSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        invoice.mark_paid(serializer.validated_data["paid_on"])
        return self.invoice_response(invoice)

    @extend_schema(request=None, responses=InvoiceSerializer)
    @action(detail=True, methods=["post"], url_path="mark-unpaid")
    def mark_unpaid(self, request, *args, **kwargs):
        invoice = self.get_object()
        invoice.mark_unpaid()
        return self.invoice_response(invoice)

    @extend_schema(responses={(200, "application/pdf"): OpenApiTypes.BINARY})
    @action(detail=True, content_negotiation_class=IgnoreAcceptHeader)
    def pdf(self, request, *args, **kwargs):
        invoice = self.get_object()
        response = HttpResponse(invoice.render_pdf(), content_type="application/pdf")
        disposition = content_disposition_header(as_attachment=True, filename=invoice.pdf_filename())
        assert disposition is not None  # Only None without a filename.
        response["Content-Disposition"] = disposition
        return response


class UserViewSet(CreateListRetrieveUpdateViewSet):
    """
    Users. A new user can't log in until they register a passkey, with the setup link an admin gets from the site.
    Change your own details at users/me/.
    """

    permission_classes = ADMIN_PERMISSION_CLASSES

    def get_queryset(self):
        return annotate_has_passkey(User.objects.order_by("username")).prefetch_related("projects")

    def get_serializer_class(self):
        return UserUpdateSerializer if self.action in UPDATE_ACTIONS else UserSerializer

    def update(self, request, *args, **kwargs):
        # Like on the site, so you can't take away your own admin rights.
        if self.get_object() == request.user:
            raise PermissionDenied("Change your own details at users/me/.")
        return super().update(request, *args, **kwargs)


class MeView(RetrieveUpdateAPIView):
    """You: the user the API key belongs to."""

    serializer_class = MeSerializer

    def get_object(self):
        return self.request.user


class CompanyView(RetrieveUpdateAPIView):
    """Your company's details, as they're on your invoices."""

    permission_classes = ADMIN_PERMISSION_CLASSES
    serializer_class = CompanySerializer

    def get_object(self):
        return Company.load()
