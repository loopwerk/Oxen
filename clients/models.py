from collections.abc import Iterable
from decimal import Decimal
from typing import Any

from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q, QuerySet, Sum

from config.choices import country_choices, currency_choices
from invoices.periods import Period
from settings.models import Company
from timesheets.models import TimeEntry

from .stats import hour_totals, invoiced_amounts, uninvoiced_amount


class Client(models.Model):
    name = models.CharField(max_length=255)
    address_line_1 = models.CharField(max_length=255, verbose_name="Line 1")
    address_line_2 = models.CharField(max_length=255, blank=True, verbose_name="Line 2")
    address_postal_code = models.CharField(max_length=10, verbose_name="Postal Code")
    address_city = models.CharField(max_length=255, verbose_name="City")
    address_country = models.CharField(max_length=2, choices=country_choices, verbose_name="Country")
    vat_number = models.CharField(max_length=50, blank=True)
    currency = models.CharField(max_length=3, choices=currency_choices)
    tax_rate = models.DecimalField(max_digits=5, decimal_places=2, default=0, verbose_name="Tax rate (%)")
    terms_days = models.PositiveSmallIntegerField()
    archived = models.BooleanField(default=False)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name

    @staticmethod
    def company_defaults() -> dict[str, Any]:
        company = Company.load()
        return {
            "address_country": company.address_country,
            "currency": company.default_currency,
            "tax_rate": company.default_tax_rate,
            "terms_days": company.default_terms_days,
        }

    def archive(self) -> None:
        self.archived = True
        self.save(update_fields=["archived"])

    def unarchive(self) -> None:
        self.archived = False
        self.save(update_fields=["archived"])

    def uninvoiced_entries(
        self, period: Period | None = None, projects: Iterable[Project] | None = None
    ) -> QuerySet[TimeEntry]:
        """The hours that can go on an invoice: not invoiced yet, on a project that isn't archived."""
        entries = TimeEntry.objects.filter(project__client=self, project__archived=False, invoice_line__isnull=True)
        if period is not None:
            entries = entries.filter(period.q())
        if projects is not None:
            entries = entries.filter(project__in=projects)
        return entries

    def uninvoiced_projects(self) -> QuerySet[Project]:
        """The projects with hours that can go on an invoice."""
        return self.projects.filter(pk__in=self.uninvoiced_entries().values("project"))

    def uninvoiced_minutes(self, periods: dict[str, Period]) -> dict[str, int]:
        """The uninvoiced minutes in each period, for all projects, by the period's key."""
        return self.uninvoiced_entries().aggregate(
            **{key: Sum("minutes", filter=period.q(), default=0) for key, period in periods.items()}
        )

    def stats(self) -> dict[str, Any]:
        entries = TimeEntry.objects.filter(project__client=self)
        projects = self.projects.annotate(
            uninvoiced=Sum("time_entries__minutes", filter=Q(time_entries__invoice_line__isnull=True), default=0)
        )

        # Without any rate there's no amount to show, only hours.
        rated = [(p.uninvoiced, p.hourly_rate) for p in projects if p.hourly_rate is not None]
        amount = None
        if rated:
            amount = sum((uninvoiced_amount(minutes, rate, self.currency) for minutes, rate in rated), Decimal(0))

        return {
            "currency": self.currency,
            "hours": hour_totals(entries),
            "invoiced_amounts": invoiced_amounts(entries),
            "uninvoiced_amount": amount,
            "unrated_projects": [p for p in projects if p.hourly_rate is None and p.uninvoiced],
            "can_invoice": not self.archived and any(p.uninvoiced and not p.archived for p in projects),
        }


class ProjectQuerySet(models.QuerySet["Project"]):
    def unarchived(self) -> ProjectQuerySet:
        """The projects that aren't archived, of clients that aren't archived: the ones to track time on."""
        return self.filter(archived=False, client__archived=False)


class Project(models.Model):
    name = models.CharField(max_length=255)
    client = models.ForeignKey(Client, on_delete=models.PROTECT, related_name="projects")
    hourly_rate = models.DecimalField(null=True, blank=True, max_digits=10, decimal_places=2)
    archived = models.BooleanField(default=False)

    objects = ProjectQuerySet.as_manager()

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name

    def clean(self):
        if self._state.adding and self.client_id is not None and self.client.archived:
            raise ValidationError("An archived client can't get new projects.")

    @property
    def is_unarchived(self) -> bool:
        return not self.archived and not self.client.archived

    def archive(self) -> None:
        self.archived = True
        self.save(update_fields=["archived"])

    def unarchive(self) -> None:
        self.archived = False
        self.save(update_fields=["archived"])

    def stats(self) -> dict[str, Any]:
        currency = self.client.currency
        entries = self.time_entries.all()
        hours = hour_totals(entries)
        return {
            "currency": currency,
            "hours": hours,
            "invoiced_amounts": invoiced_amounts(entries),
            "uninvoiced_amount": (
                uninvoiced_amount(hours["uninvoiced"], self.hourly_rate, currency)
                if self.hourly_rate is not None
                else None
            ),
            "can_invoice": bool(hours["uninvoiced"]) and self.is_unarchived,
        }
