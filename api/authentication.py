from rest_framework.authentication import TokenAuthentication
from rest_framework.exceptions import AuthenticationFailed

from .models import ApiKey


class ApiKeyAuthentication(TokenAuthentication):
    """An API key in the Authorization header: `Authorization: Bearer oxen_...`."""

    keyword = "Bearer"

    def authenticate_credentials(self, key):
        api_key = ApiKey.objects.for_raw_key(key)
        if api_key is None or not api_key.user.is_active:
            raise AuthenticationFailed("Invalid API key.")

        api_key.mark_used()
        return api_key.user, api_key
