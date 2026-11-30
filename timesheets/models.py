from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models

from .hours import format_hours


class TimeEntry(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="time_entries")
    project = models.ForeignKey("clients.Project", on_delete=models.PROTECT, related_name="time_entries")
    date = models.DateField()
    minutes = models.PositiveIntegerField()
    notes = models.TextField(blank=True)
    invoice_line = models.ForeignKey(
        "invoices.InvoiceLine",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="time_entries",
    )

    class Meta:
        verbose_name_plural = "time entries"
        ordering = ["date"]
        constraints = [
            models.UniqueConstraint(fields=["user", "project", "date"], name="timeentry_unique_user_project_date"),
        ]

    def __str__(self):
        return f"{self.date} {self.project}: {format_hours(self.minutes)}"

    def clean(self):
        # What's in the database decides whether these hours can change at all.
        if self.pk is not None:
            original = TimeEntry.objects.select_related("user").filter(pk=self.pk).first()
            if original is not None:
                original.check_editable()

        errors = {}
        if self.minutes is not None and self.minutes < 1:
            errors["minutes"] = "Hours must be more than 0:00."

        if self.user_id is not None and self.project_id is not None:
            if not self.project.is_unarchived:
                errors["project"] = "This project is archived."
            elif not self.user.accessible_projects().filter(pk=self.project_id).exists():
                errors["project"] = f"{self.user} isn't assigned to this project."

        if errors:
            raise ValidationError(errors)

    def check_editable(self) -> None:
        """Invoiced hours can't change, and neither can hours on a project its user can't track time on anymore."""
        if self.invoice_line_id is not None:
            raise ValidationError("These hours are invoiced, so they can't change.")
        if not self.user.trackable_projects().filter(pk=self.project_id).exists():
            raise ValidationError("These hours are on an archived or unassigned project, so they can't change.")
