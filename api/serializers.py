import copy
from datetime import date
from typing import Any

from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils import timezone
from rest_framework import serializers
from rest_framework.serializers import as_serializer_error

from clients.models import Client, Project
from invoices.models import HourLine, Invoice, InvoiceLine
from invoices.periods import periods
from settings.models import Company
from timesheets.models import TimeEntry
from users.models import User
from users.passkeys import has_passkey


class ModelCleanSerializer(serializers.ModelSerializer):
    """
    Checks the model's rules with full_clean(), which DRF never calls, so the API checks the same rules as the site.
    DRF turns its ValidationError into a 400.
    For a new instance it leaves out the model fields the serializer can't write, like a ModelForm: they're
    filled in later. A changed instance is checked whole.
    """

    def validate(self, attrs):
        attrs = super().validate(attrs)
        self.instance_with(attrs).full_clean(exclude=self.clean_exclude(attrs))
        return attrs

    def instance_with(self, attrs):
        """The instance as it would be saved. A copy, so a rejected change leaves the original alone."""
        model = self.Meta.model
        instance = copy.copy(self.instance) if self.instance is not None else model()
        fields = {field.name for field in model._meta.concrete_fields}
        for name, value in attrs.items():
            if name in fields:
                setattr(instance, name, value)
        return instance

    def clean_exclude(self, attrs) -> set[str]:
        if self.instance is not None:
            return set()
        writable = {field.source for field in self._writable_fields}
        return {field.name for field in self.Meta.model._meta.concrete_fields if field.name not in writable}


# Time entries


class TimeEntrySerializer(ModelCleanSerializer):
    user = serializers.PrimaryKeyRelatedField(
        queryset=User.objects.all(),
        default=serializers.CurrentUserDefault(),
        help_text="Whose hours these are. Defaults to you; only admins can track time for someone else.",
    )
    invoice = serializers.IntegerField(
        source="invoice_line.invoice_id",
        read_only=True,
        allow_null=True,
        help_text="The invoice these hours are on. Invoiced hours can't change.",
    )

    class Meta:
        model = TimeEntry
        fields = ["id", "user", "project", "date", "minutes", "notes", "invoice"]
        extra_kwargs = {"minutes": {"min_value": 1}}

    def validate_user(self, user):
        request_user = self.context["request"].user
        if user != request_user and not request_user.is_admin:
            raise serializers.ValidationError("You can only track your own time.")
        return user


class TimeEntryUpdateSerializer(TimeEntrySerializer):
    user = serializers.PrimaryKeyRelatedField(read_only=True)

    def update(self, instance, validated_data):
        # Only the changed fields, so an entry that was invoiced in the meantime isn't unlinked again.
        for name, value in validated_data.items():
            setattr(instance, name, value)
        instance.save(update_fields=list(validated_data))
        return instance


# Clients and projects


class ClientSerializer(ModelCleanSerializer):
    class Meta:
        model = Client
        fields = [
            "id",
            "name",
            "address_line_1",
            "address_line_2",
            "address_postal_code",
            "address_city",
            "address_country",
            "vat_number",
            "currency",
            "tax_rate",
            "terms_days",
            "archived",
        ]
        extra_kwargs = {
            name: {"required": False, "help_text": "Defaults to your company's."}
            for name in ["address_country", "currency", "tax_rate", "terms_days"]
        }

    def validate(self, attrs):
        if self.instance is None:
            attrs = {**Client.company_defaults(), **attrs}
        return super().validate(attrs)


class ProjectSerializer(ModelCleanSerializer):
    client_name = serializers.CharField(source="client.name", read_only=True)

    class Meta:
        model = Project
        fields = ["id", "name", "client", "client_name", "hourly_rate", "archived"]
        extra_kwargs = {"client": {"queryset": Client.objects.filter(archived=False)}}


class ProjectUpdateSerializer(ProjectSerializer):
    class Meta(ProjectSerializer.Meta):
        read_only_fields = ["client"]
        extra_kwargs: dict[str, Any] = {}


class ProjectSummarySerializer(serializers.ModelSerializer):
    """A project as users who aren't admins see it: without its hourly rate."""

    client_name = serializers.CharField(source="client.name", read_only=True)

    class Meta:
        model = Project
        fields = ["id", "name", "client", "client_name", "archived"]
        read_only_fields = fields


# Invoices


class InvoiceLineSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(
        required=False,
        help_text="An existing line's id, to keep or change it. Lines that are left out are deleted.",
    )
    amount = serializers.DecimalField(max_digits=None, decimal_places=None, read_only=True)
    tracked = serializers.SerializerMethodField(help_text="From tracked hours: its minutes can't change.")

    class Meta:
        model = InvoiceLine
        fields = ["id", "description", "minutes", "quantity", "unit_price", "amount", "tracked"]
        extra_kwargs = {
            "description": {"required": False},
            "unit_price": {"required": False},
            "minutes": {"help_text": "Hours, in minutes. A line has either minutes or a quantity."},
        }

    def get_tracked(self, line) -> bool:
        tracked = getattr(line, "tracked", None)
        return line.time_entries.exists() if tracked is None else tracked


class InvoiceSerializer(ModelCleanSerializer):
    client_name = serializers.CharField(source="client.name", read_only=True)
    status = serializers.ChoiceField(choices=["open", "overdue", "paid"], read_only=True)
    subtotal = serializers.DecimalField(max_digits=None, decimal_places=None, read_only=True)
    tax = serializers.DecimalField(max_digits=None, decimal_places=None, read_only=True)
    total = serializers.DecimalField(max_digits=None, decimal_places=None, read_only=True)
    lines = InvoiceLineSerializer(many=True)

    class Meta:
        model = Invoice
        fields = [
            "id",
            "number",
            "client",
            "client_name",
            "issue_date",
            "due_date",
            "paid_on",
            "status",
            "subject",
            "currency",
            "tax_rate",
            "subtotal",
            "tax",
            "total",
            "lines",
        ]
        read_only_fields = ["paid_on"]
        extra_kwargs = {
            "client": {"queryset": Client.objects.filter(archived=False)},
            "number": {
                "required": False,
                "help_text": "Only for the very first invoice. After that, numbers are assigned automatically.",
            },
            "issue_date": {"required": False, "help_text": "Defaults to today."},
            "due_date": {
                "required": False,
                "help_text": "Defaults to the client's payment terms after the issue date.",
            },
            "currency": {"required": False, "help_text": "Defaults to the client's."},
            "tax_rate": {"required": False, "help_text": "Defaults to the client's."},
        }

    def validate(self, attrs):
        if self.instance is None:
            client = attrs["client"]
            attrs = {**Invoice.defaults_for(client, issue_date=attrs.get("issue_date")), **attrs}
        if "lines" in attrs:
            attrs["lines"] = self.build_lines(attrs["lines"], "lines")
        return super().validate(attrs)

    def clean_exclude(self, attrs):
        exclude = super().clean_exclude(attrs)
        if not attrs.get("number"):
            exclude.add("number")  # Assigned when it's saved.
        return exclude

    def build_lines(self, lines_data, field_name: str) -> list[InvoiceLine]:
        """The lines as they'd be saved, each checked against the line's rules."""
        existing = {line.pk: line for line in self.instance.lines.all()} if self.instance is not None else {}
        lines: list[InvoiceLine] = []
        errors: list[dict] = []
        seen = set()
        for data in lines_data:
            data = dict(data)
            line_id = data.pop("id", None)
            if line_id is None:
                line = InvoiceLine(**data)
            elif line_id in existing and line_id not in seen:
                seen.add(line_id)
                line = copy.copy(existing[line_id])
                for name, value in data.items():
                    setattr(line, name, value)
            else:
                errors.append({"id": [f"This invoice has no line {line_id}, or it's given twice."]})
                continue

            try:
                line.full_clean(exclude=["invoice", "position"])
            except DjangoValidationError as error:
                errors.append(as_serializer_error(error))
            else:
                errors.append({})
            lines.append(line)

        if any(errors):
            raise serializers.ValidationError({field_name: errors})
        return lines

    def create(self, validated_data):
        lines = validated_data.pop("lines")
        invoice = Invoice(**validated_data)
        invoice.save_with_lines(lines)
        return invoice

    def update(self, invoice, validated_data):
        lines = validated_data.pop("lines", None)
        for name, value in validated_data.items():
            setattr(invoice, name, value)
        if lines is None:
            invoice.save()
        else:
            invoice.save_with_lines(lines)
        return invoice


class InvoiceUpdateSerializer(InvoiceSerializer):
    lines = InvoiceLineSerializer(many=True, required=False)

    class Meta(InvoiceSerializer.Meta):
        read_only_fields = ["number", "client", "paid_on"]
        extra_kwargs: dict[str, Any] = {}


class HourLineSerializer(serializers.Serializer):
    project = serializers.PrimaryKeyRelatedField(queryset=Project.objects.all())
    description = serializers.CharField()
    unit_price = serializers.DecimalField(max_digits=10, decimal_places=2)


class InvoiceFromHoursSerializer(InvoiceSerializer):
    lines = InvoiceLineSerializer(many=True, read_only=True)
    period = serializers.ChoiceField(
        choices=list(periods(date.today())),
        write_only=True,
        help_text="Which uninvoiced hours.",
    )
    projects = serializers.PrimaryKeyRelatedField(
        many=True,
        queryset=Project.objects.all(),
        write_only=True,
        help_text="The client's projects whose hours go on the invoice: a line each.",
    )
    hour_lines = HourLineSerializer(
        many=True,
        required=False,
        write_only=True,
        help_text="A project's line, to set its description and hourly rate. Otherwise it gets its name and rate.",
    )
    extra_lines = InvoiceLineSerializer(
        many=True, required=False, write_only=True, help_text="Lines after the ones with hours."
    )

    class Meta(InvoiceSerializer.Meta):
        fields = [*InvoiceSerializer.Meta.fields, "period", "projects", "hour_lines", "extra_lines"]

    def validate(self, attrs):
        client = attrs["client"]
        period = periods(timezone.localdate())[attrs["period"]]
        projects = attrs["projects"]

        uninvoiced = set(client.uninvoiced_projects())
        if not projects or any(project not in uninvoiced for project in projects):
            raise serializers.ValidationError({"projects": "Pick projects of this client with uninvoiced hours."})

        entries = client.uninvoiced_entries(period, projects)
        if not entries.exists():
            raise serializers.ValidationError("There are no uninvoiced hours for these projects in that period.")

        given = {line["project"]: line for line in attrs.get("hour_lines", [])}
        if any(project not in projects for project in given):
            raise serializers.ValidationError({"hour_lines": "Only give lines for the projects in `projects`."})

        hour_lines = []
        for project in projects:
            if project in given:
                line = given[project]
                hour_lines.append(HourLine(project, line["description"], line["unit_price"]))
            elif project.hourly_rate is None:
                raise serializers.ValidationError(
                    {"hour_lines": f"{project} has no hourly rate, so give its line a unit_price."}
                )
            else:
                hour_lines.append(HourLine(project, project.name, project.hourly_rate))

        attrs["hour_lines"] = hour_lines
        attrs["extra_lines"] = self.build_lines(attrs.get("extra_lines", []), "extra_lines")
        attrs["entries"] = entries
        attrs.setdefault("subject", period.subject)
        return super().validate(attrs)

    def create(self, validated_data):
        entries = validated_data.pop("entries")
        hour_lines = validated_data.pop("hour_lines")
        extra_lines = validated_data.pop("extra_lines")
        del validated_data["period"], validated_data["projects"]
        invoice = Invoice(**validated_data)
        invoice.save_from_hours(entries, hour_lines, extra_lines)
        return invoice


class MarkPaidSerializer(serializers.Serializer):
    paid_on = serializers.DateField(default=timezone.localdate, help_text="Defaults to today.")


# Users and the company


class UserSerializer(ModelCleanSerializer):
    projects = serializers.PrimaryKeyRelatedField(
        many=True,
        queryset=Project.objects.unarchived(),
        required=False,
        help_text="The projects this user can track time on. Admins have access to every project.",
    )
    has_passkey = serializers.SerializerMethodField(
        help_text="Without one, the user can't log in yet: an admin passes on their setup link, from the site."
    )

    class Meta:
        model = User
        fields = ["id", "username", "name", "is_admin", "is_active", "has_passkey", "projects"]
        read_only_fields = ["is_active"]

    def validate_username(self, username):
        return User.normalize_username(username)

    def get_has_passkey(self, user) -> bool:
        annotated = getattr(user, "has_passkey", None)
        return has_passkey(user) if annotated is None else annotated

    def create(self, validated_data):
        user = User.objects.create_user(
            username=validated_data["username"],
            name=validated_data.get("name", ""),
            is_admin=validated_data.get("is_admin", False),
        )
        user.set_projects(validated_data.get("projects", []))
        return user

    def update(self, user, validated_data):
        projects = validated_data.pop("projects", None)
        user = super().update(user, validated_data)
        if projects is not None:
            user.set_projects(projects)
        return user


class UserUpdateSerializer(UserSerializer):
    class Meta(UserSerializer.Meta):
        read_only_fields = ["username"]


class MeSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ["id", "username", "name", "is_admin"]
        read_only_fields = ["username", "is_admin"]


class CompanySerializer(ModelCleanSerializer):
    class Meta:
        model = Company
        fields = [
            "name",
            "address_line_1",
            "address_line_2",
            "address_postal_code",
            "address_city",
            "address_country",
            "vat_number",
            "company_details",
            "default_currency",
            "default_tax_rate",
            "default_terms_days",
        ]
