"""
Intentional no-op email backend for deployments without SMTP credentials.

In-app notifications continue to work normally in PostgreSQL while outbound
email delivery is safely disabled:
- Never opens network/SMTP connections.
- Never writes recipient addresses or message bodies to logs or disk.
- Returns 0 messages sent so callers report accurate delivery counts.

To enable real emails later, set:
    EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend
along with EMAIL_HOST, EMAIL_PORT, EMAIL_HOST_USER, EMAIL_HOST_PASSWORD,
and DEFAULT_FROM_EMAIL in the environment.
"""

from django.core.mail.backends.base import BaseEmailBackend


class DisabledEmailBackend(BaseEmailBackend):
    """Safely disables outbound email without raising errors or leaking PII."""

    def send_messages(self, email_messages):
        return 0
