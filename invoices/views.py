from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import QuerySet, Sum
from django.http import HttpResponse, HttpResponseRedirect, QueryDict
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.http import content_disposition_header
from django.views import View
from django.views.decorators.clickjacking import xframe_options_sameorigin

from clients.models import Client
from timesheets.models import TimeEntry
from users.decorators import admin_required

from .forms import (
    ChooseClientForm,
    EditLineFormSet,
    ExtraLineFormSet,
    HourLineFormSet,
    HoursSelectionForm,
    InvoiceForm,
    InvoiceLineFormSet,
    MarkPaidForm,
)
from .models import HourLine, Invoice, next_invoice_number


def _new_invoice_form(client: Client, subject: str = "") -> InvoiceForm:
    # Only the very first invoice shows its number, so it can pick another one.
    number = next_invoice_number(timezone.localdate().year)
    return InvoiceForm(
        instance=Invoice(client=client), initial={**Invoice.defaults_for(client, subject), "number": number}
    )


def _back_to_choose_hours(client: Client, query: QueryDict) -> HttpResponseRedirect:
    """Step 2 again, with what was picked there, so it can show what's wrong with it."""
    url = reverse("invoices:choose-hours", kwargs={"client_id": client.pk})
    return redirect(f"{url}?{query.urlencode()}")


def _minutes_per_project(entries: QuerySet[TimeEntry]) -> dict[str, int]:
    """Keyed by project id as a string, the way a posted form value is."""
    totals = entries.order_by().values_list("project").annotate(Sum("minutes"))
    return {str(project): minutes for project, minutes in totals}


@method_decorator(admin_required, name="dispatch")
class InvoiceListView(View):
    """All invoices, or with ?status=open, overdue or paid, only those."""

    def get(self, request, *args, **kwargs):
        invoices = Invoice.objects.select_related("client").prefetch_related("lines")
        filters = Invoice.status_filters()
        status = request.GET.get("status")
        if status in filters:
            invoices = invoices.filter(filters[status])
        else:
            status = None
        clients = Client.objects.count()
        context = {"invoices": invoices, "clients": clients, "status": status}
        return TemplateResponse(request, "invoices/index.html", context)


@method_decorator(admin_required, name="dispatch")
class ChooseClientView(View):
    """New invoice, step 1: pick the client, and whether the invoice is from hours or free-form."""

    def get(self, request, *args, **kwargs):
        if "client" not in request.GET:
            return TemplateResponse(request, "invoices/choose_client.html", {"form": ChooseClientForm()})

        form = ChooseClientForm(data=request.GET)
        if form.is_valid():
            client = form.cleaned_data["client"]
            if request.GET.get("type") == "free-form":
                return redirect("invoices:create", client_id=client.pk)
            return redirect("invoices:choose-hours", client_id=client.pk)

        return TemplateResponse(request, "invoices/choose_client.html", {"form": form})


@method_decorator(admin_required, name="dispatch")
class InvoiceCreateView(View):
    """New invoice, step 2: a free-form invoice with lines of a quantity and a unit price."""

    def get(self, request, client_id, *args, **kwargs):
        client = get_object_or_404(Client, pk=client_id, archived=False)
        context = {"client": client, "form": _new_invoice_form(client), "formset": InvoiceLineFormSet()}
        return TemplateResponse(request, "invoices/invoice_form.html", context)

    def post(self, request, client_id, *args, **kwargs):
        client = get_object_or_404(Client, pk=client_id, archived=False)
        form = InvoiceForm(data=request.POST, instance=Invoice(client=client))
        formset = InvoiceLineFormSet(data=request.POST)

        if all([form.is_valid(), formset.is_valid()]):
            invoice = form.save(commit=False)
            invoice.save_with_lines(formset.save(commit=False))
            return redirect("invoices:detail", pk=invoice.pk)

        context = {"client": client, "form": form, "formset": formset}
        return TemplateResponse(request, "invoices/invoice_form.html", context)


@method_decorator(admin_required, name="dispatch")
class ChooseHoursView(View):
    """New invoice from hours, step 2: pick the period and the projects."""

    def get(self, request, client_id, *args, **kwargs):
        client = get_object_or_404(Client, pk=client_id, archived=False)
        if "period" not in request.GET:
            form = HoursSelectionForm(client=client, initial={"period": "all"})
            # Coming from a project page, only that project is ticked.
            projects = form.uninvoiced_projects
            project_id = request.GET.get("project", "")
            chosen = list(projects.filter(pk=project_id)) if project_id.isdigit() else []
            form.initial["projects"] = chosen or list(projects)
            return TemplateResponse(request, "invoices/choose_hours.html", {"client": client, "form": form})

        form = HoursSelectionForm(data=request.GET, client=client)
        if form.is_valid():
            url = reverse("invoices:create-from-hours", kwargs={"client_id": client.pk})
            return redirect(f"{url}?{request.GET.urlencode()}")

        return TemplateResponse(request, "invoices/choose_hours.html", {"client": client, "form": form})


@method_decorator(admin_required, name="dispatch")
class InvoiceFromHoursView(View):
    """New invoice from hours, step 3: a line per project with its hours and hourly rate, plus any extra lines.

    The period and projects from step 2 stay in the query string, also when the form is posted.
    """

    def get(self, request, client_id, *args, **kwargs):
        client = get_object_or_404(Client, pk=client_id, archived=False)
        selection = HoursSelectionForm(data=request.GET, client=client)
        if not selection.is_valid():
            return _back_to_choose_hours(client, request.GET)

        projects = selection.cleaned_data["projects"]
        minutes = _minutes_per_project(selection.entries())
        hour_formset = HourLineFormSet(
            prefix="hours",
            initial=[
                {"project": project.pk, "description": project.name, "unit_price": project.hourly_rate}
                for project in projects
                if str(project.pk) in minutes
            ],
            form_kwargs={"projects": projects, "minutes": minutes},
        )
        period = selection.periods[selection.cleaned_data["period"]]
        context = {
            "client": client,
            "form": _new_invoice_form(client, subject=period.subject),
            "hour_formset": hour_formset,
            "formset": ExtraLineFormSet(),
        }
        return TemplateResponse(request, "invoices/invoice_form.html", context)

    def post(self, request, client_id, *args, **kwargs):
        client = get_object_or_404(Client, pk=client_id, archived=False)
        selection = HoursSelectionForm(data=request.GET, client=client)
        if not selection.is_valid():
            return _back_to_choose_hours(client, request.GET)

        entries = selection.entries()
        form = InvoiceForm(data=request.POST, instance=Invoice(client=client))
        hour_formset = HourLineFormSet(
            data=request.POST,
            prefix="hours",
            form_kwargs={"projects": selection.cleaned_data["projects"], "minutes": _minutes_per_project(entries)},
        )
        formset = ExtraLineFormSet(data=request.POST)

        if all([form.is_valid(), hour_formset.is_valid(), formset.is_valid()]):
            invoice = form.save(commit=False)
            hour_lines = [
                HourLine(
                    project=hour_form.cleaned_data["project"],
                    description=hour_form.cleaned_data["description"],
                    unit_price=hour_form.cleaned_data["unit_price"],
                )
                for hour_form in hour_formset
            ]
            try:
                invoice.save_from_hours(entries, hour_lines, formset.save(commit=False))
            except ValidationError as error:
                # Such as when someone else invoiced these hours in the meantime.
                form.add_error(None, error)
            else:
                return redirect("invoices:detail", pk=invoice.pk)

        context = {"client": client, "form": form, "hour_formset": hour_formset, "formset": formset}
        return TemplateResponse(request, "invoices/invoice_form.html", context)


@method_decorator(admin_required, name="dispatch")
class InvoiceDetailView(View):
    def get(self, request, pk, *args, **kwargs):
        invoice = get_object_or_404(Invoice.objects.select_related("client"), pk=pk)
        context = {
            "invoice": invoice,
            "paid_form": MarkPaidForm(initial={"paid_on": timezone.localdate()}),
            "tracked_minutes": invoice.tracked_minutes,
        }
        return TemplateResponse(request, "invoices/detail.html", context)


@method_decorator(admin_required, name="dispatch")
class InvoiceEditView(View):
    def get(self, request, pk, *args, **kwargs):
        invoice = get_object_or_404(Invoice.objects.select_related("client"), pk=pk)
        context = {
            "invoice": invoice,
            "client": invoice.client,
            "form": InvoiceForm(instance=invoice),
            "formset": EditLineFormSet(queryset=invoice.lines.marking_tracked()),
        }
        return TemplateResponse(request, "invoices/invoice_form.html", context)

    def post(self, request, pk, *args, **kwargs):
        invoice = get_object_or_404(Invoice.objects.select_related("client"), pk=pk)
        form = InvoiceForm(data=request.POST, instance=invoice)
        formset = EditLineFormSet(data=request.POST, queryset=invoice.lines.marking_tracked())

        if all([form.is_valid(), formset.is_valid()]):
            kept = [
                line_form.save(commit=False)
                for line_form in formset.forms
                if line_form not in formset.deleted_forms and (line_form.instance.pk or line_form.has_changed())
            ]
            # The lines that aren't kept are deleted, and a line from tracked hours releases them.
            form.save(commit=False).save_with_lines(kept)
            messages.success(request, f"Invoice {invoice} is saved.")
            return redirect("invoices:detail", pk=invoice.pk)

        context = {"invoice": invoice, "client": invoice.client, "form": form, "formset": formset}
        return TemplateResponse(request, "invoices/invoice_form.html", context)


@method_decorator(admin_required, name="dispatch")
class InvoiceDeleteView(View):
    def post(self, request, pk, *args, **kwargs):
        invoice = get_object_or_404(Invoice, pk=pk)
        # Its lines go with it, which releases their hours.
        invoice.delete()
        messages.success(request, f"Invoice {invoice} is deleted.")
        return redirect("invoices:index")


@method_decorator(admin_required, name="dispatch")
class InvoiceMarkPaidView(View):
    def post(self, request, pk, *args, **kwargs):
        invoice = get_object_or_404(Invoice.objects.select_related("client"), pk=pk)
        paid_form = MarkPaidForm(data=request.POST)
        if paid_form.is_valid():
            invoice.mark_paid(paid_form.cleaned_data["paid_on"])
            return redirect("invoices:detail", pk=invoice.pk)

        return TemplateResponse(request, "invoices/detail.html", {"invoice": invoice, "paid_form": paid_form})


@method_decorator(admin_required, name="dispatch")
class InvoiceMarkUnpaidView(View):
    def post(self, request, pk, *args, **kwargs):
        invoice = get_object_or_404(Invoice, pk=pk)
        invoice.mark_unpaid()
        return redirect("invoices:detail", pk=invoice.pk)


@method_decorator(admin_required, name="dispatch")
@method_decorator(xframe_options_sameorigin, name="dispatch")
class InvoicePdfView(View):
    """The invoice as PDF: shown inline on the invoice page, or downloaded with ?download."""

    def get(self, request, pk, *args, **kwargs):
        invoice = get_object_or_404(Invoice.objects.select_related("client"), pk=pk)
        response = HttpResponse(invoice.render_pdf(), content_type="application/pdf")
        disposition = content_disposition_header(
            as_attachment="download" in request.GET,
            filename=invoice.pdf_filename(),
        )
        assert disposition is not None  # Only None without a filename.
        response["Content-Disposition"] = disposition
        return response
