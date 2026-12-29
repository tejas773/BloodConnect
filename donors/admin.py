from django.contrib import admin
from django.urls import reverse

from .models import BloodRequest, ContactRequest, DonationRecord, DonorProfile, Notification
from .notifications import create_notification


@admin.register(DonorProfile)
class DonorProfileAdmin(admin.ModelAdmin):
    """Admin interface where only authorized admins can verify donors."""

    list_display = (
        'full_name',
        'user',
        'blood_group',
        'age',
        'city',
        'state',
        'is_available',
        'is_verified',
        'registration_date',
    )
    list_filter = ('blood_group', 'is_available', 'is_verified', 'state')
    search_fields = ('full_name', 'user__username', 'user__email', 'city', 'state', 'phone_number')
    readonly_fields = ('registration_date',)
    actions = ('mark_as_verified', 'mark_as_unverified')

    @admin.action(description='Mark selected donors as Verified', permissions=['change'])
    def mark_as_verified(self, request, queryset):
        for donor in queryset.select_related('user'):
            if not donor.is_verified:
                donor.is_verified = True
                donor.save(update_fields=['is_verified'])
                create_notification(
                    recipient=donor.user,
                    notification_type='donor_verification',
                    title='Donor Profile Verified',
                    message='Congratulations! Your BloodConnect donor profile has been verified by an administrator.',
                    link_url=reverse('donor_profile'),
                )
        self.message_user(request, 'Selected donor profile(s) marked as verified.')

    @admin.action(description='Mark selected donors as Unverified', permissions=['change'])
    def mark_as_unverified(self, request, queryset):
        for donor in queryset.select_related('user'):
            if donor.is_verified:
                donor.is_verified = False
                donor.save(update_fields=['is_verified'])
                create_notification(
                    recipient=donor.user,
                    notification_type='donor_verification',
                    title='Donor Verification Updated',
                    message='Your donor profile verification status was set to Pending by an administrator.',
                    link_url=reverse('donor_profile'),
                )
        self.message_user(request, 'Selected donor profile(s) marked as unverified.')


@admin.register(BloodRequest)
class BloodRequestAdmin(admin.ModelAdmin):
    list_display = (
        'request_id',
        'patient_name',
        'requester',
        'blood_group',
        'units_required',
        'hospital_name',
        'city',
        'required_date',
        'status',
        'created_at',
    )
    list_filter = ('status', 'blood_group', 'state', 'required_date')
    search_fields = ('request_id', 'patient_name', 'hospital_name', 'city', 'requester__username')
    readonly_fields = ('request_id', 'created_at', 'updated_at')
    actions = ('mark_completed',)

    @admin.action(description='Mark selected blood requests as Completed', permissions=['change'])
    def mark_completed(self, request, queryset):
        for blood_req in queryset.select_related('requester'):
            if blood_req.status != 'Completed':
                blood_req.status = 'Completed'
                blood_req.save(update_fields=['status', 'updated_at'])
                create_notification(
                    recipient=blood_req.requester,
                    notification_type='blood_request_status',
                    title=f'Blood Request {blood_req.request_id} Completed',
                    message=f'Your blood request for {blood_req.patient_name} has been marked as Completed.',
                    link_url=reverse('blood_request_detail', args=[blood_req.pk]),
                )
        self.message_user(request, 'Selected blood request(s) marked as completed.')


@admin.register(ContactRequest)
class ContactRequestAdmin(admin.ModelAdmin):
    list_display = (
        'request_id',
        'requester',
        'donor',
        'required_blood_group',
        'hospital_name',
        'city',
        'status',
        'created_at',
        'responded_at',
    )
    list_filter = ('status', 'required_blood_group', 'created_at')
    search_fields = ('request_id', 'requester__username', 'donor__full_name', 'patient_name', 'hospital_name', 'city')
    readonly_fields = ('request_id', 'created_at', 'responded_at')


@admin.register(DonationRecord)
class DonationRecordAdmin(admin.ModelAdmin):
    list_display = ('donor', 'donation_date', 'hospital_or_centre', 'units_donated', 'status', 'recorded_by', 'created_at')
    list_filter = ('status', 'donor__blood_group', 'donation_date')
    search_fields = ('donor__full_name', 'hospital_or_centre', 'notes')
    readonly_fields = ('created_at',)


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    list_display = ('title', 'recipient', 'notification_type', 'is_read', 'created_at')
    list_filter = ('notification_type', 'is_read', 'created_at')
    search_fields = ('title', 'message', 'recipient__username')
    readonly_fields = ('created_at',)
