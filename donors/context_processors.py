from .models import Notification


def notification_counts(request):
    """Provide live unread notification count to every template for logged-in users."""
    if request.user.is_authenticated:
        count = Notification.objects.filter(recipient=request.user, is_read=False).count()
    else:
        count = 0
    return {'unread_notifications_count': count}
