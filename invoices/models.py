import re
from collections.abc import Iterable, Sequence
from datetime import date, timedelta
from decimal import Decimal
from functools import cached_property
from typing import TYPE_CHECKING, Any, NamedTuple

from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models import Exists, Max, OuterRef, Q, QuerySet, Sum
from django.template.loader import render_to_string
from django.utils import timezone
lazy from weasyprint import HTML

from config.choices import currency_choices
from settings.models import Company
from timesheets.models import TimeEntry

from .money import round_money

if TYPE_CHECKING:
    from clients.models import Client, Project

NUMBER_FORMAT = re.compile(r"^\d{4}-\d{4}$")


class HourLine(NamedTuple):
    """An invoice line with a project's hours: saving the invoice counts them."""

    project: Project
    description: str
    unit_price: Decimal


class Invoice(models.Model):
    client = models.ForeignKey("clients.Client", on_delete=models.PROTECT, related_name="invoices")
    number = models.CharField(max_length=50, unique=True)
    issue_date = models.DateField()
    due_date = models.DateField()
    paid_on = models.DateField(null=True, blank=True)
    subject = models.CharField(max_length=255, blank=True)
    currency = models.CharField(max_length=3, choices=currency_choices)
    tax_rate = models.DecimalField(max_digits=5, decimal_places=2, default=0, verbose_name="Tax rate (%)")

    class Meta:
        ordering = ["-issue_date", "-number"]

    def __str__(self):
        return self.number

    def clean(self):
        if not self._state.adding:
            original = Invoice.objects.filter(pk=self.pk).values_list("number", flat=True).first()
            if original is not None and self.number != original:
                raise ValidationError({"number": "An invoice's number can't change."})
            return

        if self.client_id is not None and self.client.archived:
            raise ValidationError("An archived client can't get new invoices.")

        # Only the very first invoice gets to pick its number. After that, numbers are assigned automatically.
        if self.number and Invoice.objects.exists():
            raise ValidationError({"number": "Invoice numbers are assigned automatically."})
        year = self.issue_date.year if self.issue_date else None
        if self.number and year and (not NUMBER_FORMAT.match(self.number) or self.number[:4] != str(year)):
            raise ValidationError({"number": f"Use the format {year}-0001, with the year of the issue date."})

    def save(self, *args, **kwargs):
        if not self.number:
            self.number = next_invoice_number(self.issue_date.year)
        super().save(*args, **kwargs)

    @staticmethod
    def defaults_for(client: Client, subject: str = "", issue_date: date | None = None) -> dict[str, Any]:
        """What a new invoice for this client starts with: issued today, due after the client's payment terms."""
        issue_date = issue_date or timezone.localdate()
        return {
            "issue_date": issue_date,
            "due_date": issue_date + timedelta(days=client.terms_days),
            "subject": subject,
            "currency": client.currency,
            "tax_rate": client.tax_rate,
        }

    @property
    def status(self):
        if self.paid_on:
            return "paid"
        if timezone.localdate() > self.due_date:
            return "overdue"
        return "open"

    @staticmethod
    def status_filters():
        """A filter per status, derived the same way as `status`."""
        today = timezone.localdate()
        return {
            "open": Q(paid_on__isnull=True, due_date__gte=today),
            "overdue": Q(paid_on__isnull=True, due_date__lt=today),
            "paid": Q(paid_on__isnull=False),
        }

    @cached_property
    def subtotal(self):
        return round_money(sum((line.amount for line in self.lines.all()), Decimal(0)), self.currency)

    @cached_property
    def tax(self):
        return round_money(self.subtotal * self.tax_rate / 100, self.currency)

    @cached_property
    def total(self):
        return self.subtotal + self.tax

    @property
    def tracked_minutes(self) -> int:
        """The tracked hours on this invoice, which become uninvoiced again when it's deleted."""
        return TimeEntry.objects.filter(invoice_line__invoice=self).aggregate(minutes=Sum("minutes", default=0))[
            "minutes"
        ]

    def save_with_lines(self, lines: Sequence[InvoiceLine]) -> None:
        """
        Saves the invoice with these lines, in this order. Its lines that aren't among them are deleted:
        a deleted line from tracked hours releases them, as their link to it is set to NULL.
        """
        if not lines:
            raise ValidationError("An invoice needs at least one line.")

        with transaction.atomic():
            self.save()
            self.lines.exclude(pk__in=[line.pk for line in lines if line.pk is not None]).delete()
            for position, line in enumerate(lines, start=1):
                line.invoice = self
                line.position = position
                line.save()

    def save_from_hours(
        self, entries: QuerySet[TimeEntry], hour_lines: Iterable[HourLine], extra_lines: Iterable[InvoiceLine]
    ) -> None:
        """
        Saves a new invoice with a line per project's hours among these entries, which are linked to it,
        then the extra lines. A project without hours among the entries gets no line.
        """
        with transaction.atomic():
            self.save()
            position = 0
            for hour_line in hour_lines:
                # Counted again and locked, so a line always matches the hours linked to it.
                # Only the entries: their query joins the projects, which would otherwise be locked too.
                project_entries = list(entries.filter(project=hour_line.project).select_for_update(of=("self",)))
                if not project_entries:
                    continue

                position += 1
                line = self.lines.create(
                    position=position,
                    description=hour_line.description,
                    minutes=sum(entry.minutes for entry in project_entries),
                    unit_price=hour_line.unit_price,
                )
                TimeEntry.objects.filter(pk__in=[entry.pk for entry in project_entries]).update(invoice_line=line)

            for extra_line in extra_lines:
                position += 1
                extra_line.invoice = self
                extra_line.position = position
                extra_line.save()

            if not position:
                raise ValidationError("An invoice needs at least one line.")

    def mark_paid(self, paid_on: date) -> None:
        self.paid_on = paid_on
        self.save(update_fields=["paid_on"])

    def mark_unpaid(self) -> None:
        self.paid_on = None
        self.save(update_fields=["paid_on"])

    def render_pdf(self) -> bytes:
        company = Company.load()
        context = {
            "invoice": self,
            "client": self.client,
            "company": company,
            "terms_days": (self.due_date - self.issue_date).days,
            "show_client_country": self.client.address_country != company.address_country,
        }
        return HTML(string=render_to_string("invoices/pdf.html", context)).write_pdf()

    def pdf_filename(self) -> str:
        return f"INVOICE_{self.number}_{Company.load().name}.pdf"


def next_invoice_number(year):
    """Invoice numbers are YYYY-NNNN: the next sequence number within the year, starting at 0001."""
    last = Invoice.objects.filter(number__startswith=f"{year}-").aggregate(Max("number"))["number__max"]
    sequence = int(last.split("-")[1]) + 1 if last else 1
    return f"{year}-{sequence:04d}"


class InvoiceLineQuerySet(models.QuerySet["InvoiceLine"]):
    def marking_tracked(self):
        """With `tracked` set on the lines from tracked hours."""
        return self.annotate(tracked=Exists(TimeEntry.objects.filter(invoice_line=OuterRef("pk"))))


class InvoiceLine(models.Model):
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name="lines")
    position = models.PositiveSmallIntegerField()
    description = models.TextField()
    minutes = models.IntegerField(null=True, blank=True)
    quantity = models.DecimalField(null=True, blank=True, max_digits=10, decimal_places=2)
    unit_price = models.DecimalField(max_digits=10, decimal_places=2)

    objects = InvoiceLineQuerySet.as_manager()

    class Meta:
        ordering = ["position"]
        constraints = [
            models.CheckConstraint(
                condition=Q(minutes__isnull=False, quantity__isnull=True)
                | Q(minutes__isnull=True, quantity__isnull=False),
                name="invoiceline_minutes_or_quantity",
                violation_error_message="A line has either hours or a quantity.",
            ),
        ]

    def __str__(self):
        return self.description

    def clean(self):
        # A line from tracked hours gets its hours from the time entries.
        if self.pk is not None and self.time_entries.exists():
            original = InvoiceLine.objects.get(pk=self.pk)
            if self.minutes != original.minutes:
                raise ValidationError({"minutes": "A line from tracked hours gets its hours from them."})

    @property
    def amount(self):
        if self.minutes is not None:
            return round_money(self.minutes * self.unit_price / 60, self.invoice.currency)
        assert self.quantity is not None  # The check constraint requires minutes or a quantity.
        return round_money(self.quantity * self.unit_price, self.invoice.currency)
