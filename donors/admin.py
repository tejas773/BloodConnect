from django.contrib import admin
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html

from .models import (
    BloodBankProfile,
    BloodInventory,
    BloodInventoryLog,
    BloodRequest,
    ContactRequest,
    DonationAuditLog,
    DonationRecord,
    DonorProfile,
    HospitalProfile,
    Notification,
)
from .notifications import create_notification, notify_blood_request_status_change


@admin.register(DonorProfile)
class DonorProfileAdmin(admin.ModelAdmin):
    """Admin interface where only authorized admins can verify donors."""

    list_display = (
        'full_name',
        'user',
        'blood_group',
        'age',
        'gender',
        'weight_kg',
        'city',
        'state',
        'recent_illness',
        'previous_blood_transfusion',
        'is_available',
        'is_verified',
        'registration_date',
    )
    list_filter = ('blood_group', 'is_available', 'is_verified', 'recent_illness', 'previous_blood_transfusion', 'state')
    search_fields = ('full_name', 'user__username', 'user__email', 'city', 'state', 'phone_number')
    readonly_fields = ('registration_date',)
    fieldsets = (
        ('Account & Identity', {
            'fields': ('user', 'full_name', 'date_of_birth', 'age', 'gender', 'blood_group'),
        }),
        ('Contact & Location', {
            'fields': ('phone_number', 'city', 'state'),
        }),
        ('Private Medical Details (Medical Staff Review Only)', {
            'fields': (
                'weight_kg',
                'height_cm',
                'last_donation_date',
                'last_haemoglobin',
                'medical_history',
                'current_medication',
                'recent_illness',
                'previous_blood_transfusion',
            ),
            'description': 'Final donor eligibility must always be decided by authorized medical staff.',
        }),
        ('Status & Verification', {
            'fields': ('is_available', 'is_verified', 'registration_date'),
        }),
    )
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
        'relationship',
        'requester',
        'blood_group',
        'blood_component',
        'urgency',
        'units_required',
        'hospital_name',
        'city',
        'required_date',
        'status',
        'created_at',
    )
    list_filter = ('status', 'urgency', 'blood_component', 'relationship', 'blood_group', 'state', 'required_date')
    search_fields = ('request_id', 'patient_name', 'hospital_name', 'city', 'requester__username')
    readonly_fields = ('request_id', 'created_at', 'updated_at')
    actions = ('mark_completed',)

    @admin.action(description='Mark selected blood requests as Completed', permissions=['change'])
    def mark_completed(self, request, queryset):
        for blood_req in queryset.select_related('requester'):
            if blood_req.status != 'Completed':
                old_status = blood_req.status
                blood_req.status = 'Completed'
                blood_req.save(update_fields=['status', 'updated_at'])
                notify_blood_request_status_change(blood_req, old_status, 'Completed')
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
    list_display = (
        'donor',
        'blood_component',
        'donation_date',
        'hospital_or_centre',
        'units_donated',
        'status',
        'verification_status',
        'verified_by',
        'recorded_by',
        'created_at',
    )
    list_filter = ('status', 'verification_status', 'blood_component', 'donor__blood_group', 'donation_date')
    search_fields = ('donor__full_name', 'hospital_or_centre', 'notes')
    readonly_fields = ('verified_by', 'verified_at', 'created_at', 'updated_at')
    actions = ('mark_verified', 'mark_rejected')

    def get_actions(self, request):
        actions = super().get_actions(request)
        if not request.user.is_superuser:
            actions.pop('mark_verified', None)
            actions.pop('mark_rejected', None)
        return actions

    @admin.action(description='Verify selected donation record(s)')
    def mark_verified(self, request, queryset):
        if not request.user.is_superuser:
            self.message_user(request, 'Only super administrators can verify donations here.', level='error')
            return
        now = timezone.now()
        for record in queryset.select_related('donor', 'donor__user'):
            record.verification_status = 'Verified'
            record.rejection_reason = ''
            record.verified_by = request.user
            record.verified_at = now
            record.save()
            DonationAuditLog.objects.create(
                donation=record,
                action='Verified',
                performed_by=request.user,
                details='Verified via Django Admin',
            )
            create_notification(
                recipient=record.donor.user,
                notification_type='donation_update',
                title='Donation Record Verified',
                message=f'Your donation at {record.hospital_or_centre} ({record.donation_date.strftime("%d %b %Y")}) has been verified.',
                link_url=reverse('donation_history'),
                event_key=f'donation_verify:{record.pk}:Verified',
            )
        self.message_user(request, 'Selected donation record(s) marked as Verified.')

    @admin.action(description='Reject selected donation record(s)')
    def mark_rejected(self, request, queryset):
        if not request.user.is_superuser:
            self.message_user(request, 'Only super administrators can reject donations here.', level='error')
            return
        now = timezone.now()
        for record in queryset.select_related('donor', 'donor__user'):
            record.verification_status = 'Rejected'
            record.verified_by = request.user
            record.verified_at = now
            record.save()
            DonationAuditLog.objects.create(
                donation=record,
                action='Rejected',
                performed_by=request.user,
                details='Rejected via Django Admin',
            )
            create_notification(
                recipient=record.donor.user,
                notification_type='donation_update',
                title='Donation Record Rejected',
                message=f'Your donation record at {record.hospital_or_centre} ({record.donation_date.strftime("%d %b %Y")}) was rejected.',
                link_url=reverse('donation_history'),
                event_key=f'donation_verify:{record.pk}:Rejected',
            )
        self.message_user(request, 'Selected donation record(s) marked as Rejected.')


@admin.register(DonationAuditLog)
class DonationAuditLogAdmin(admin.ModelAdmin):
    list_display = ('donation', 'action', 'performed_by', 'details', 'created_at')
    list_filter = ('action', 'created_at')
    readonly_fields = ('donation', 'action', 'performed_by', 'details', 'created_at')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    list_display = ('title', 'recipient', 'notification_type', 'is_read', 'created_at')
    list_filter = ('notification_type', 'is_read', 'created_at')
    search_fields = ('title', 'message', 'recipient__username')
    readonly_fields = ('created_at',)


class _BaseOrganizationAdmin(admin.ModelAdmin):
    """Restricts organization approval, rejection, and private document access to superusers."""

    org_type = ''
    org_name_field = ''
    org_status_url_name = ''

    def get_readonly_fields(self, request, obj=None):
        readonly = list(super().get_readonly_fields(request, obj))
        if not request.user.is_superuser:
            readonly.extend(['verification_status', 'rejection_reason', 'verified_by', 'verified_at'])
        return readonly

    def get_actions(self, request):
        actions = super().get_actions(request)
        if not request.user.is_superuser:
            actions.pop('approve_organizations', None)
            actions.pop('reject_organizations', None)
        return actions

    def has_delete_permission(self, request, obj=None):
        return request.user.is_superuser

    def save_model(self, request, obj, form, change):
        if change and not request.user.is_superuser:
            prev = self.model.objects.get(pk=obj.pk)
            obj.verification_status = prev.verification_status
            obj.rejection_reason = prev.rejection_reason
            obj.verified_by = prev.verified_by
            obj.verified_at = prev.verified_at
        elif request.user.is_superuser and obj.verification_status in ('Approved', 'Rejected'):
            if not obj.verified_by:
                obj.verified_by = request.user
            if not obj.verified_at:
                obj.verified_at = timezone.now()
        super().save_model(request, obj, form, change)

    def private_document_link(self, obj):
        if not obj or not obj.pk:
            return '—'
        url = reverse('admin_organization_document', args=[self.org_type, obj.pk])
        return format_html('<a href="{}" target="_blank">Download Private Document</a>', url)

    private_document_link.short_description = 'Private Document (Super Admin Only)'

    @admin.action(description='Approve selected organization(s)')
    def approve_organizations(self, request, queryset):
        if not request.user.is_superuser:
            self.message_user(request, 'Only super administrators can approve organizations.', level='error')
            return
        now = timezone.now()
        for org in queryset.select_related('user'):
            org.verification_status = 'Approved'
            org.rejection_reason = ''
            org.verified_by = request.user
            org.verified_at = now
            org.save(update_fields=['verification_status', 'rejection_reason', 'verified_by', 'verified_at', 'updated_at'])
            create_notification(
                recipient=org.user,
                notification_type='organization_verification',
                title='Organization Registration Approved',
                message=f'Your registration for {getattr(org, self.org_name_field)} has been approved. Dashboard access is now enabled.',
                link_url=reverse(self.org_status_url_name),
            )
        self.message_user(request, 'Selected organization(s) approved.')

    @admin.action(description='Reject selected organization(s)')
    def reject_organizations(self, request, queryset):
        if not request.user.is_superuser:
            self.message_user(request, 'Only super administrators can reject organizations.', level='error')
            return
        now = timezone.now()
        for org in queryset.select_related('user'):
            org.verification_status = 'Rejected'
            org.verified_by = request.user
            org.verified_at = now
            org.save(update_fields=['verification_status', 'verified_by', 'verified_at', 'updated_at'])
            create_notification(
                recipient=org.user,
                notification_type='organization_verification',
                title='Organization Registration Rejected',
                message=f'Your registration for {getattr(org, self.org_name_field)} was rejected by a super administrator.',
                link_url=reverse(self.org_status_url_name),
            )
        self.message_user(request, 'Selected organization(s) rejected.')


@admin.register(HospitalProfile)
class HospitalProfileAdmin(_BaseOrganizationAdmin):
    org_type = 'hospital'
    org_name_field = 'hospital_name'
    org_status_url_name = 'hospital_status'

    list_display = (
        'hospital_name',
        'hospital_type',
        'registration_number',
        'city',
        'state',
        'verification_status',
        'user',
        'created_at',
    )
    list_filter = ('hospital_type', 'verification_status', 'state')
    search_fields = ('hospital_name', 'registration_number', 'official_email', 'city', 'state', 'user__username')
    readonly_fields = ('private_document_link', 'verified_by', 'verified_at', 'created_at', 'updated_at')
    exclude = ('supporting_document',)
    actions = ('approve_organizations', 'reject_organizations')


@admin.register(BloodBankProfile)
class BloodBankProfileAdmin(_BaseOrganizationAdmin):
    org_type = 'blood-bank'
    org_name_field = 'blood_bank_name'
    org_status_url_name = 'blood_bank_status'

    list_display = (
        'blood_bank_name',
        'license_number',
        'city',
        'state',
        'verification_status',
        'user',
        'created_at',
    )
    list_filter = ('verification_status', 'state')
    search_fields = ('blood_bank_name', 'license_number', 'official_email', 'city', 'state', 'user__username')
    readonly_fields = ('private_document_link', 'verified_by', 'verified_at', 'created_at', 'updated_at')
    exclude = ('license_document',)
    actions = ('approve_organizations', 'reject_organizations')


@admin.register(BloodInventory)
class BloodInventoryAdmin(admin.ModelAdmin):
    """Super-admin monitoring view for blood bank inventory records."""

    list_display = (
        'blood_bank',
        'blood_group',
        'blood_component',
        'available_units',
        'collection_date',
        'expiry_date',
        'status',
        'updated_at',
    )
    list_filter = ('blood_group', 'blood_component', 'status', 'expiry_date')
    search_fields = ('blood_bank__blood_bank_name', 'blood_bank__license_number', 'notes')
    readonly_fields = ('created_at', 'updated_at')

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_add_permission(self, request):
        return request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_delete_permission(self, request, obj=None):
        return request.user.is_superuser


@admin.register(BloodInventoryLog)
class BloodInventoryLogAdmin(admin.ModelAdmin):
    """Immutable audit log — read-only monitoring for super admins only."""

    list_display = (
        'blood_bank',
        'action',
        'blood_group',
        'blood_component',
        'previous_units',
        'units_changed',
        'new_units',
        'performed_by',
        'created_at',
    )
    list_filter = ('action', 'blood_group', 'blood_component', 'created_at')
    search_fields = ('blood_bank__blood_bank_name', 'reason', 'performed_by__username')
    readonly_fields = (
        'blood_bank',
        'inventory_item',
        'blood_group',
        'blood_component',
        'action',
        'units_changed',
        'previous_units',
        'new_units',
        'reason',
        'performed_by',
        'created_at',
    )

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
