from django.contrib.auth.models import User
from .models import Notification


def create_notification(recipient, notification_type, title, message, link_url=''):
    """Create a single in-app notification for a specific user."""
    if not recipient:
        return None
    return Notification.objects.create(
        recipient=recipient,
        notification_type=notification_type,
        title=title,
        message=message,
        link_url=link_url,
    )


def notify_admins(notification_type, title, message, link_url=''):
    """Notify all active staff/admin users."""
    admins = User.objects.filter(is_staff=True, is_active=True)
    notifications = [
        Notification(
            recipient=admin_user,
            notification_type=notification_type,
            title=title,
            message=message,
            link_url=link_url,
        )
        for admin_user in admins
    ]
    if notifications:
        Notification.objects.bulk_create(notifications)
