"""Helpers for the tests."""

from decimal import Decimal

from django_otp_webauthn.utils import get_credential_model

from clients.models import Client


def make_passkey(user):
    """A registered passkey. The first one also gets the site past onboarding."""
    return get_credential_model().objects.create(
        user=user,
        name="Test",
        confirmed=True,
        credential_id=f"credential-{user.pk}".encode(),
        public_key=b"key",
        aaguid="00000000-0000-0000-0000-000000000000",
    )


def make_client(**fields):
    return Client.objects.create(
        **{
            "name": "Acme",
            "address_line_1": "Main Street 1",
            "address_postal_code": "1234 AB",
            "address_city": "Amsterdam",
            "address_country": "NL",
            "currency": "EUR",
            "tax_rate": Decimal("21.00"),
            "terms_days": 30,
            **fields,
        }
    )
