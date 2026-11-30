from django import forms

from .models import MAX_LOGO_SIZE, Company, detect_logo_type


class CompanyForm(forms.ModelForm):
    logo = forms.FileField(
        required=False,
        help_text="PNG, JPEG, WebP or SVG, at most 1 MB.",
        widget=forms.FileInput(attrs={"accept": "image/png,image/jpeg,image/webp,image/svg+xml"}),
    )

    remove_logo = forms.BooleanField(required=False, label="Remove the current logo")

    field_order = ["name", "logo", "remove_logo"]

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
        labels = {
            "name": "Company name",
            "vat_number": "VAT number",
            "default_tax_rate": "Default tax rate (%)",
            "default_terms_days": "Default payment terms (days)",
        }
        help_texts = {
            "company_details": "Shown under your address on invoices.",
        }
        widgets = {
            "company_details": forms.Textarea(
                attrs={"rows": 4, "placeholder": "Company number: 12345678\nBank: Example Bank\nAccount: 0123456789"}
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.instance.logo_data:
            del self.fields["remove_logo"]

    def clean_logo(self):
        upload = self.cleaned_data["logo"]
        if not upload:
            return None
        # Checked before reading it, so a huge file isn't read at all.
        if upload.size > MAX_LOGO_SIZE:
            raise forms.ValidationError("The logo can be at most 1 MB.")

        data = upload.read()
        detect_logo_type(data)
        return data

    def save(self, commit=True):
        company = super().save(commit=False)
        if self.cleaned_data.get("logo"):
            company.set_logo(self.cleaned_data["logo"])
        elif self.cleaned_data.get("remove_logo"):
            company.remove_logo()
        if commit:
            company.save()
        return company


class ApiKeyForm(forms.Form):
    name = forms.CharField(max_length=100, help_text="What it's for, such as the script or tool that uses it.")
    access = forms.ChoiceField(
        choices=[("read_only", "Read-only"), ("full", "Full access")],
        initial="read_only",
        widget=forms.RadioSelect,
    )
