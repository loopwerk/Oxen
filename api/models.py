import hashlib
import secrets
from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone

KEY_PREFIX = "oxen_"
SHOWN_LENGTH = 12


def _hash_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode()).hexdigest()


class ApiKeyManager(models.Manager["ApiKey"]):
    def create_key(self, user, name: str, read_only: bool) -> tuple[ApiKey, str]:
        raw_key = KEY_PREFIX + secrets.token_urlsafe(32)
        api_key = self.create(
            user=user,
            name=name,
            read_only=read_only,
            prefix=raw_key[:SHOWN_LENGTH],
            key_hash=_hash_key(raw_key),
        )
        return api_key, raw_key

    def for_raw_key(self, raw_key: str) -> ApiKey | None:
        return self.select_related("user").filter(key_hash=_hash_key(raw_key)).first()


class ApiKey(models.Model):
    """Access to the API, with the permissions of the user who made it. A read-only key can only read."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="api_keys")
    name = models.CharField(max_length=100)
    prefix = models.CharField(max_length=SHOWN_LENGTH)
    key_hash = models.CharField(max_length=64, unique=True)
    read_only = models.BooleanField()
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, blank=True)

    objects = ApiKeyManager()

    class Meta:
        verbose_name = "API key"
        ordering = ["-created_at"]

    def __str__(self):
        return self.name

    def mark_used(self) -> None:
        # Update last_used_at at most once every minute
        now = timezone.now()
        if self.last_used_at and now - self.last_used_at < timedelta(minutes=1):
            return
        ApiKey.objects.filter(pk=self.pk).update(last_used_at=now)
        self.last_used_at = now
