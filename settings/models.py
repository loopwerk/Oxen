import base64
import io
from xml.etree import ElementTree

from django.core.exceptions import ValidationError
from django.db import models
from PIL import Image

from config.choices import country_choices, currency_choices

MAX_LOGO_SIZE = 1024 * 1024
PILLOW_TYPES = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}
SVG_TAGS = {"svg", "{http://www.w3.org/2000/svg}svg"}


def _raster_type(data):
    try:
        with Image.open(io.BytesIO(data)) as image:
            image.verify()
            return PILLOW_TYPES.get(image.format or "")
    except OSError, SyntaxError, ValueError, Image.DecompressionBombError:
        return None


def _is_svg(data):
    try:
        return ElementTree.fromstring(data).tag in SVG_TAGS
    except ElementTree.ParseError:
        return False


def detect_logo_type(data: bytes) -> str:
    """The MIME type of a logo, judged by its content. Raises a ValidationError if it's not a logo we accept."""
    if len(data) > MAX_LOGO_SIZE:
        raise ValidationError("The logo can be at most 1 MB.")
    mime_type = _raster_type(data) or ("image/svg+xml" if _is_svg(data) else None)
    if not mime_type:
        raise ValidationError("Upload a PNG, JPEG, WebP or SVG image.")
    return mime_type


class SingletonModel(models.Model):
    """A model that only ever has one row, with pk 1."""

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def load(cls):
        obj, _ = cls._default_manager.get_or_create(pk=1)
        return obj


class Company(SingletonModel):
    name = models.CharField(max_length=255)
    logo_data = models.BinaryField(null=True, blank=True)
    logo_type = models.CharField(max_length=50, blank=True)
    address_line_1 = models.CharField(max_length=255, verbose_name="Line 1")
    address_line_2 = models.CharField(max_length=255, blank=True, verbose_name="Line 2")
    address_postal_code = models.CharField(max_length=10, verbose_name="Postal Code")
    address_city = models.CharField(max_length=255, verbose_name="City")
    address_country = models.CharField(max_length=2, choices=country_choices, verbose_name="Country")
    vat_number = models.CharField(max_length=50, blank=True)
    company_details = models.TextField(blank=True, verbose_name="Registration and bank details")
    default_currency = models.CharField(max_length=3, choices=currency_choices)
    default_tax_rate = models.DecimalField(max_digits=5, decimal_places=2, default=0, verbose_name="Tax rate (%)")
    default_terms_days = models.PositiveSmallIntegerField(default=30)

    class Meta:
        verbose_name_plural = "company"

    def __str__(self):
        return self.name or "Company"

    def set_logo(self, data: bytes) -> None:
        self.logo_type = detect_logo_type(data)
        self.logo_data = data

    def remove_logo(self) -> None:
        self.logo_data, self.logo_type = None, ""

    @property
    def logo_data_uri(self):
        if not self.logo_data:
            return ""
        return f"data:{self.logo_type};base64,{base64.b64encode(bytes(self.logo_data)).decode()}"


class UpdateCheck(SingletonModel):
    latest_version = models.CharField(max_length=50, blank=True)
    checked_at = models.DateTimeField(null=True, blank=True)
    dismissed_version = models.CharField(max_length=50, blank=True)

    def __str__(self):
        return self.latest_version or "Update check"
