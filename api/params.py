"""Query parameters for filtering lists. A parameter that's given but invalid is a 400, not silently ignored."""

from datetime import date

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter
from rest_framework.exceptions import ValidationError

BOOLEANS = {"true": True, "false": False}


def int_param(request, name: str) -> int | None:
    value = request.query_params.get(name)
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        raise ValidationError({name: "Use a whole number."}) from None


def date_param(request, name: str) -> date | None:
    value = request.query_params.get(name)
    if value is None:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValidationError({name: "Use a date like 2026-01-31."}) from None


def bool_param(request, name: str) -> bool | None:
    value = request.query_params.get(name)
    if value is None:
        return None
    if value not in BOOLEANS:
        raise ValidationError({name: "Use true or false."})
    return BOOLEANS[value]


def parameter(name: str, type, description: str) -> OpenApiParameter:
    """A query parameter, for the docs."""
    return OpenApiParameter(name, type, OpenApiParameter.QUERY, description=description)


INT = OpenApiTypes.INT
DATE = OpenApiTypes.DATE
BOOL = OpenApiTypes.BOOL
