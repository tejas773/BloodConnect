from datetime import timedelta
import logging

from django.conf import settings
from django.contrib.auth.models import User
from django.core.mail import EmailMessage
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from .matching import match_and_rank_donors
from .models import DonorProfile, Notification

logger = logging.getLogger(__name__)


def send_safe_email(subject, body, recipient_email):
    """
    Send a single-recipient email using environment-configured Django mailers.

    Never raises exceptions so email/SMTP issues cannot break core application flows.
    Returns True if sent, False if skipped or failed.
    """
    email_addr = (recipient_email or '').strip()
    if not email_addr:
        return False

    try:
        message = EmailMessage(
            subject=subject,
            body=body,
            from_email=getattr(settings, 'DEFAULT_FROM_EMAIL', 'noreply@bloodconnect.local'),
            to=[email_addr],
        )
        sent_count = message.send()
        return bool(sent_count)
    except Exception:
        logger.exception('Failed to send email notification to %s (subject=%s)', email_addr, subject)
        return False


def create_notification(recipient, notification_type, title, message, link_url='', event_key=''):
    """
    Create a single in-app notification for a specific user.

    When event_key is supplied, duplicate notifications for the same (recipient, event_key)
    are prevented cleanly at both the application and database levels.
    """
    if not recipient:
        return None

    clean_key = (event_key or '').strip()
    if clean_key:
        existing = Notification.objects.filter(recipient=recipient, event_key=clean_key).first()
        if existing:
            return existing
        try:
            with transaction.atomic():
                return Notification.objects.create(
                    recipient=recipient,
                    notification_type=notification_type,
                    title=title,
                    message=message,
                    link_url=link_url,
                    event_key=clean_key,
                )
        except IntegrityError:
            return Notification.objects.filter(recipient=recipient, event_key=clean_key).first()

    return Notification.objects.create(
        recipient=recipient,
        notification_type=notification_type,
        title=title,
        message=message,
        link_url=link_url,
    )


def create_notification_once(recipient, notification_type, title, message, link_url='', event_key=''):
    """
    Like create_notification, but returns (notification, created) so callers can avoid
    sending duplicate emails for the exact same event.
    """
    if not recipient:
        return None, False

    clean_key = (event_key or '').strip()
    if clean_key:
        existing = Notification.objects.filter(recipient=recipient, event_key=clean_key).first()
        if existing:
            return existing, False
        try:
            with transaction.atomic():
                notif = Notification.objects.create(
                    recipient=recipient,
                    notification_type=notification_type,
                    title=title,
                    message=message,
                    link_url=link_url,
                    event_key=clean_key,
                )
            return notif, True
        except IntegrityError:
            return Notification.objects.filter(recipient=recipient, event_key=clean_key).first(), False

    notif = Notification.objects.create(
        recipient=recipient,
        notification_type=notification_type,
        title=title,
        message=message,
        link_url=link_url,
    )
    return notif, True


def notify_admins(notification_type, title, message, link_url='', event_key_prefix=''):
    """Notify all active staff/admin users (duplicate-safe when event_key_prefix is given)."""
    admins = User.objects.filter(is_staff=True, is_active=True)
    if event_key_prefix:
        for admin_user in admins:
            create_notification(
                recipient=admin_user,
                notification_type=notification_type,
                title=title,
                message=message,
                link_url=link_url,
                event_key=f'{event_key_prefix}:admin:{admin_user.pk}',
            )
        return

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


def notify_super_admins(notification_type, title, message, link_url='', event_key_prefix=''):
    """Notify all active super administrators (e.g., organization approvals)."""
    super_admins = User.objects.filter(is_superuser=True, is_active=True)
    if event_key_prefix:
        for admin_user in super_admins:
            create_notification(
                recipient=admin_user,
                notification_type=notification_type,
                title=title,
                message=message,
                link_url=link_url,
                event_key=f'{event_key_prefix}:superadmin:{admin_user.pk}',
            )
        return

    notifications = [
        Notification(
            recipient=admin_user,
            notification_type=notification_type,
            title=title,
            message=message,
            link_url=link_url,
        )
        for admin_user in super_admins
    ]
    if notifications:
        Notification.objects.bulk_create(notifications)


def send_emergency_blood_alerts(blood_req):
    """
    Identify matching verified & available donors for an Emergency blood request using
    the existing smart matching logic (exact blood group only; exact city -> nearby city
    -> same state). Sends privacy-safe in-app alerts and individual emails without
    duplicating notifications or exposing patient medical details.
    """
    if not blood_req or blood_req.urgency != 'Emergency':
        return {'matched_count': 0, 'notifications_created': 0, 'emails_sent': 0}

    eligible_donors = (
        DonorProfile.objects.filter(
            is_verified=True,
            is_available=True,
        )
        .exclude(user=blood_req.requester)
        .select_related('user')
    )

    ranked_donors = match_and_rank_donors(
        eligible_donors,
        blood_group=blood_req.blood_group,
        city=blood_req.city,
        state=blood_req.state,
    )

    notifications_created = 0
    emails_sent = 0
    dashboard_url = reverse('dashboard')

    for donor in ranked_donors:
        match_label = donor.match_label or 'Matching Area'
        event_key = f'emergency_alert:{blood_req.pk}:donor:{donor.pk}'
        title = f'Emergency {blood_req.blood_group} Request ({match_label})'
        # Strictly privacy-safe: NO patient name, age, gender, phone, or medical notes!
        message = (
            f'Emergency request {blood_req.request_id}: {blood_req.units_required} unit(s) of '
            f'{blood_req.blood_group} ({blood_req.blood_component}) needed at '
            f'{blood_req.hospital_name}, {blood_req.city}, {blood_req.state} '
            f'by {blood_req.required_date.strftime("%d %b %Y")}. '
            f'Match area: {match_label}. Contact details are never shared without donor consent.'
        )

        _notif, created = create_notification_once(
            recipient=donor.user,
            notification_type='emergency_blood_alert',
            title=title,
            message=message,
            link_url=dashboard_url,
            event_key=event_key,
        )
        if created:
            notifications_created += 1
            email_body = (
                f'Hello {donor.full_name},\n\n'
                f'An Emergency blood request matches your verified blood group ({blood_req.blood_group}) '
                f'in your region ({match_label}).\n\n'
                f'Request ID: {blood_req.request_id}\n'
                f'Required Blood Group: {blood_req.blood_group}\n'
                f'Component: {blood_req.blood_component}\n'
                f'Units Needed: {blood_req.units_required}\n'
                f'Hospital: {blood_req.hospital_name}\n'
                f'Location: {blood_req.city}, {blood_req.state}\n'
                f'Required By: {blood_req.required_date.strftime("%d %b %Y")}\n\n'
                f'Privacy Notice: Your phone number and email address have NOT been shared with the requester. '
                f'Patient private medical details are protected.\n\n'
                f'If you are able to help, please log in to BloodConnect to manage your availability or respond to any contact request.\n'
                f'— BloodConnect Team'
            )
            if send_safe_email(f'[BloodConnect Emergency] {blood_req.blood_group} Needed in {blood_req.city}', email_body, donor.user.email):
                emails_sent += 1

    return {
        'matched_count': len(ranked_donors),
        'notifications_created': notifications_created,
        'emails_sent': emails_sent,
    }


def notify_contact_request_response(contact_req):
    """
    Send duplicate-safe in-app notifications and emails when a contact request is
    Accepted or Rejected. Never exposes unconsented phone numbers or emails in emails.
    """
    if contact_req.status not in ('Accepted', 'Rejected'):
        return

    status = contact_req.status
    notif_type = 'contact_request_accepted' if status == 'Accepted' else 'contact_request_rejected'
    detail_url = reverse('contact_request_detail', args=[contact_req.pk])

    if status == 'Accepted':
        req_title = f'Contact Request Accepted ({contact_req.request_id})'
        req_message = (
            f'{contact_req.donor.full_name} accepted your request. '
            f'Log in to BloodConnect to view consented contact details safely.'
        )
        req_email_body = (
            f'Hello {contact_req.requester.first_name or contact_req.requester.username},\n\n'
            f'Your contact request ({contact_req.request_id}) for {contact_req.required_blood_group} '
            f'has been ACCEPTED by {contact_req.donor.full_name}.\n\n'
            f'For privacy and security, please log in to BloodConnect to view the consented contact details.\n'
            f'— BloodConnect Team'
        )
        donor_title = f'You Accepted Contact Request ({contact_req.request_id})'
        donor_message = (
            f'You accepted contact request {contact_req.request_id} for '
            f'{contact_req.required_blood_group} in {contact_req.city}.'
        )
        donor_email_body = (
            f'Hello {contact_req.donor.full_name},\n\n'
            f'This confirms you ACCEPTED contact request {contact_req.request_id} '
            f'({contact_req.required_blood_group}, {contact_req.hospital_name}, {contact_req.city}).\n'
            f'Your consented contact details are now visible only to the authenticated requester inside BloodConnect.\n'
            f'— BloodConnect Team'
        )
    else:
        req_title = f'Contact Request Rejected ({contact_req.request_id})'
        req_message = (
            f'{contact_req.donor.full_name} declined your request. '
            f'Please search for another available verified donor.'
        )
        req_email_body = (
            f'Hello {contact_req.requester.first_name or contact_req.requester.username},\n\n'
            f'Your contact request ({contact_req.request_id}) for {contact_req.required_blood_group} '
            f'was declined by the donor. Their private contact information remains protected.\n\n'
            f'Please visit BloodConnect to search for other verified and available donors.\n'
            f'— BloodConnect Team'
        )
        donor_title = f'You Rejected Contact Request ({contact_req.request_id})'
        donor_message = (
            f'You declined contact request {contact_req.request_id}. '
            f'Your contact information remains private.'
        )
        donor_email_body = (
            f'Hello {contact_req.donor.full_name},\n\n'
            f'This confirms you REJECTED contact request {contact_req.request_id}.\n'
            f'Your phone number and email address were NOT shared.\n'
            f'— BloodConnect Team'
        )

    _r_notif, r_created = create_notification_once(
        recipient=contact_req.requester,
        notification_type=notif_type,
        title=req_title,
        message=req_message,
        link_url=detail_url,
        event_key=f'contact_response_req:{contact_req.pk}:{status}',
    )
    if r_created:
        send_safe_email(f'[BloodConnect] {req_title}', req_email_body, contact_req.requester.email)

    _d_notif, d_created = create_notification_once(
        recipient=contact_req.donor.user,
        notification_type=notif_type,
        title=donor_title,
        message=donor_message,
        link_url=detail_url,
        event_key=f'contact_response_donor:{contact_req.pk}:{status}',
    )
    if d_created:
        send_safe_email(f'[BloodConnect] {donor_title}', donor_email_body, contact_req.donor.user.email)


def notify_blood_request_status_change(blood_req, old_status, new_status):
    """Notify the patient/requester via in-app alert + safe email when blood request status changes."""
    if not blood_req or old_status == new_status:
        return

    title = f'Blood Request {blood_req.request_id} Status: {new_status}'
    message = (
        f'Your blood request ({blood_req.request_id}, {blood_req.blood_group} '
        f'{blood_req.blood_component}) changed from {old_status} to {new_status}.'
    )
    detail_url = reverse('blood_request_detail', args=[blood_req.pk])
    event_key = f'blood_req_status:{blood_req.pk}:{old_status}:{new_status}'

    _notif, created = create_notification_once(
        recipient=blood_req.requester,
        notification_type='blood_request_status',
        title=title,
        message=message,
        link_url=detail_url,
        event_key=event_key,
    )
    if created:
        email_body = (
            f'Hello {blood_req.requester.first_name or blood_req.requester.username},\n\n'
            f'Your BloodConnect blood request status has been updated.\n\n'
            f'Request ID: {blood_req.request_id}\n'
            f'Blood Group: {blood_req.blood_group} ({blood_req.blood_component})\n'
            f'Previous Status: {old_status}\n'
            f'New Status: {new_status}\n\n'
            f'Please log in to BloodConnect to view full request details.\n'
            f'— BloodConnect Team'
        )
        send_safe_email(f'[BloodConnect] {title}', email_body, blood_req.requester.email)


def send_upcoming_donation_reminders(today=None):
    """
    Send duplicate-safe informational reminders (in-app + safe email) to active,
    available, verified donors who opted in to reminders and whose next possible
    reminder date falls within the configured lead window.

    Reminders are informational only; final eligibility must always be confirmed
    by qualified medical staff.
    """
    ref_date = today or timezone.localdate()
    interval_days = getattr(settings, 'DONATION_REMINDER_INTERVAL_DAYS', 90)
    lead_days = getattr(settings, 'DONATION_REMINDER_LEAD_DAYS', 7)
    cutoff_date = ref_date + timedelta(days=lead_days)

    donors = DonorProfile.objects.filter(
        is_verified=True,
        is_available=True,
        reminder_notifications_enabled=True,
        user__is_active=True,
    ).select_related('user')

    checked_count = 0
    notifications_created = 0
    emails_sent = 0
    history_url = reverse('donation_history')

    for donor in donors:
        last_verified = donor.last_verified_donation_date
        if not last_verified:
            continue
        checked_count += 1
        reminder_date = last_verified + timedelta(days=interval_days)
        if reminder_date > cutoff_date:
            continue

        event_key = f'donation_reminder:{donor.pk}:{reminder_date.isoformat()}'
        title = 'Upcoming Blood Donation Reminder'
        message = (
            f'Based on your last verified donation ({last_verified.strftime("%d %b %Y")}) '
            f'and the configurable {interval_days}-day reminder interval, your next possible '
            f'donation reminder date is {reminder_date.strftime("%d %b %Y")}. '
            f'This reminder is informational only — final eligibility must always be '
            f'confirmed by qualified medical staff.'
        )

        _notif, created = create_notification_once(
            recipient=donor.user,
            notification_type='donation_reminder',
            title=title,
            message=message,
            link_url=history_url,
            event_key=event_key,
        )
        if created:
            notifications_created += 1
            email_body = (
                f'Hello {donor.full_name},\n\n'
                f'This is a friendly reminder from BloodConnect.\n\n'
                f'Last Verified Donation: {last_verified.strftime("%d %b %Y")}\n'
                f'Configured Reminder Interval: {interval_days} days\n'
                f'Next Reminder Date: {reminder_date.strftime("%d %b %Y")}\n\n'
                f'Important Medical Notice: This reminder is informational only and does NOT '
                f'confirm medical eligibility to donate. Final donor eligibility must always '
                f'be determined by qualified medical staff at the blood centre.\n\n'
                f'You can manage your reminder notification preferences anytime in your BloodConnect dashboard.\n'
                f'— BloodConnect Team'
            )
            if send_safe_email('[BloodConnect] Donation Reminder (Informational)', email_body, donor.user.email):
                emails_sent += 1

    return {
        'checked_count': checked_count,
        'notifications_created': notifications_created,
        'emails_sent': emails_sent,
    }
