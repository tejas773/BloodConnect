from datetime import timedelta
import uuid

from django.conf import settings
from django.contrib.auth.models import User
from django.core.validators import MaxValueValidator, MinValueValidator, RegexValidator
from django.db import models
from django.utils import timezone

from .storage import (
    blood_bank_document_upload_path,
    get_private_document_storage,
    hospital_document_upload_path,
    validate_organization_document,
)


class DonorProfile(models.Model):
    """Stores private blood donor details linked one-to-one with a Django User."""

    BLOOD_GROUP_CHOICES = [
        ('A+', 'A+'),
        ('A-', 'A-'),
        ('B+', 'B+'),
        ('B-', 'B-'),
        ('AB+', 'AB+'),
        ('AB-', 'AB-'),
        ('O+', 'O+'),
        ('O-', 'O-'),
    ]

    GENDER_CHOICES = [
        ('Male', 'Male'),
        ('Female', 'Female'),
        ('Other', 'Other'),
        ('Prefer not to say', 'Prefer not to say'),
    ]

    phone_validator = RegexValidator(
        regex=r'^\+?\d{10,15}$',
        message='Enter a valid phone number containing 10 to 15 digits (optional leading +).',
    )

    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        related_name='donor_profile',
        help_text='Each registered user can have only one donor profile.',
    )
    full_name = models.CharField(max_length=120)
    date_of_birth = models.DateField(null=True, blank=True)
    age = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(18), MaxValueValidator(65)],
        help_text='Eligible donor age is between 18 and 65 years.',
    )
    gender = models.CharField(max_length=20, choices=GENDER_CHOICES, blank=True, default='')
    weight_kg = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(30), MaxValueValidator(250)],
        help_text='Weight in kilograms (optional for existing records).',
    )
    height_cm = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(100), MaxValueValidator(250)],
        help_text='Height in centimeters (optional).',
    )
    blood_group = models.CharField(max_length=3, choices=BLOOD_GROUP_CHOICES)
    phone_number = models.CharField(max_length=15, validators=[phone_validator])
    city = models.CharField(max_length=100)
    state = models.CharField(max_length=100)
    last_donation_date = models.DateField(null=True, blank=True)
    last_haemoglobin = models.DecimalField(
        max_digits=4,
        decimal_places=1,
        null=True,
        blank=True,
        validators=[MinValueValidator(5), MaxValueValidator(22)],
        help_text='Last known haemoglobin level in g/dL (optional).',
    )
    medical_history = models.TextField(blank=True, default='')
    current_medication = models.TextField(blank=True, default='')
    recent_illness = models.BooleanField(
        null=True,
        blank=True,
        default=None,
        verbose_name='Recent Illness Declaration',
    )
    previous_blood_transfusion = models.BooleanField(
        null=True,
        blank=True,
        default=None,
        verbose_name='Previous Blood Transfusion',
    )
    is_available = models.BooleanField(default=True, verbose_name='Availability Status')
    is_verified = models.BooleanField(default=False, verbose_name='Verification Status')
    reminder_notifications_enabled = models.BooleanField(
        default=True,
        verbose_name='Donation Reminder Notifications',
    )
    registration_date = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Donor Profile'
        verbose_name_plural = 'Donor Profiles'
        ordering = ['-registration_date']

    @property
    def last_verified_donation_date(self):
        latest = (
            self.donations.filter(verification_status='Verified')
            .order_by('-donation_date')
            .values_list('donation_date', flat=True)
            .first()
        )
        return latest

    @property
    def next_donation_reminder_date(self):
        last_date = self.last_verified_donation_date
        if not last_date:
            return None
        interval_days = getattr(settings, 'DONATION_REMINDER_INTERVAL_DAYS', 90)
        return last_date + timedelta(days=interval_days)

    def __str__(self):
        return f'{self.full_name} ({self.blood_group}) - {self.city}'


def _generate_unique_code(prefix):
    year = timezone.localdate().year
    token = uuid.uuid4().hex[:6].upper()
    return f'{prefix}-{year}-{token}'


class BloodRequest(models.Model):
    """Stores a blood requirement request submitted by a logged-in user."""

    STATUS_CHOICES = [
        ('Pending', 'Pending'),
        ('Accepted', 'Accepted'),
        ('Rejected', 'Rejected'),
        ('Completed', 'Completed'),
        ('Cancelled', 'Cancelled'),
    ]

    RELATIONSHIP_CHOICES = [
        ('Self', 'Self'),
        ('Father', 'Father'),
        ('Mother', 'Mother'),
        ('Brother', 'Brother'),
        ('Sister', 'Sister'),
        ('Spouse', 'Spouse'),
        ('Child', 'Child'),
        ('Other', 'Other'),
    ]

    GENDER_CHOICES = [
        ('Male', 'Male'),
        ('Female', 'Female'),
        ('Other', 'Other'),
        ('Prefer not to say', 'Prefer not to say'),
    ]

    COMPONENT_CHOICES = [
        ('Whole Blood', 'Whole Blood'),
        ('PRBC', 'PRBC'),
        ('Platelets', 'Platelets'),
        ('Plasma', 'Plasma'),
    ]

    URGENCY_CHOICES = [
        ('Normal', 'Normal'),
        ('Urgent', 'Urgent'),
        ('Emergency', 'Emergency'),
    ]

    request_id = models.CharField(max_length=20, unique=True, editable=False)
    requester = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='blood_requests',
    )
    relationship = models.CharField(
        max_length=20,
        choices=RELATIONSHIP_CHOICES,
        default='Self',
    )
    patient_name = models.CharField(max_length=120)
    patient_age = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(0), MaxValueValidator(120)],
    )
    patient_gender = models.CharField(
        max_length=20,
        choices=GENDER_CHOICES,
        blank=True,
        default='',
    )
    blood_group = models.CharField(max_length=3, choices=DonorProfile.BLOOD_GROUP_CHOICES)
    blood_component = models.CharField(
        max_length=20,
        choices=COMPONENT_CHOICES,
        default='Whole Blood',
    )
    urgency = models.CharField(
        max_length=12,
        choices=URGENCY_CHOICES,
        default='Normal',
    )
    hospital_name = models.CharField(max_length=180)
    city = models.CharField(max_length=100)
    state = models.CharField(max_length=100)
    units_required = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(20)],
        help_text='Number of blood units needed (1 to 20).',
    )
    required_date = models.DateField()
    contact_number = models.CharField(
        max_length=15,
        validators=[DonorProfile.phone_validator],
    )
    additional_info = models.TextField(blank=True, default='')
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default='Pending')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Blood Request'
        verbose_name_plural = 'Blood Requests'
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        if not self.request_id:
            code = _generate_unique_code('BC')
            while BloodRequest.objects.filter(request_id=code).exists():
                code = _generate_unique_code('BC')
            self.request_id = code
        super().save(*args, **kwargs)

    @property
    def status_badge_class(self):
        return {
            'Pending': 'bg-warning text-dark',
            'Accepted': 'bg-success',
            'Rejected': 'bg-danger',
            'Completed': 'bg-primary',
            'Cancelled': 'bg-secondary',
        }.get(self.status, 'bg-secondary')

    @property
    def urgency_badge_class(self):
        return {
            'Normal': 'bg-info-subtle text-info-emphasis',
            'Urgent': 'bg-warning-subtle text-warning-emphasis',
            'Emergency': 'bg-danger',
        }.get(self.urgency, 'bg-secondary')

    def __str__(self):
        return f'{self.request_id} – {self.patient_name} ({self.blood_group})'


class ContactRequest(models.Model):
    """Consent-based request from a logged-in user to contact a verified donor."""

    STATUS_CHOICES = [
        ('Pending', 'Pending'),
        ('Accepted', 'Accepted'),
        ('Rejected', 'Rejected'),
        ('Cancelled', 'Cancelled'),
    ]

    request_id = models.CharField(max_length=20, unique=True, editable=False)
    requester = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='sent_contact_requests',
    )
    donor = models.ForeignKey(
        DonorProfile,
        on_delete=models.CASCADE,
        related_name='received_contact_requests',
    )
    blood_request = models.ForeignKey(
        BloodRequest,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='contact_requests',
    )
    patient_name = models.CharField(max_length=120)
    required_blood_group = models.CharField(max_length=3, choices=DonorProfile.BLOOD_GROUP_CHOICES)
    hospital_name = models.CharField(max_length=180)
    city = models.CharField(max_length=100)
    message = models.TextField(blank=True, default='')
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default='Pending')
    created_at = models.DateTimeField(auto_now_add=True)
    responded_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = 'Contact Request'
        verbose_name_plural = 'Contact Requests'
        ordering = ['-created_at']
        constraints = [
            models.UniqueConstraint(
                fields=['requester', 'donor'],
                condition=models.Q(status='Pending'),
                name='unique_pending_contact_request',
            )
        ]

    def save(self, *args, **kwargs):
        if not self.request_id:
            code = _generate_unique_code('CR')
            while ContactRequest.objects.filter(request_id=code).exists():
                code = _generate_unique_code('CR')
            self.request_id = code
        super().save(*args, **kwargs)

    @property
    def status_badge_class(self):
        return {
            'Pending': 'bg-warning text-dark',
            'Accepted': 'bg-success',
            'Rejected': 'bg-danger',
            'Cancelled': 'bg-secondary',
        }.get(self.status, 'bg-secondary')

    def __str__(self):
        return f'{self.request_id} – {self.requester.username} -> {self.donor.full_name} ({self.status})'


class DonationRecord(models.Model):
    """Tracks actual blood donations separately from accepted contact requests."""

    STATUS_CHOICES = [
        ('Scheduled', 'Scheduled'),
        ('Completed', 'Completed'),
        ('Cancelled', 'Cancelled'),
    ]

    VERIFICATION_STATUS_CHOICES = [
        ('Pending', 'Pending'),
        ('Verified', 'Verified'),
        ('Rejected', 'Rejected'),
    ]

    donor = models.ForeignKey(
        DonorProfile,
        on_delete=models.CASCADE,
        related_name='donations',
    )
    blood_request = models.ForeignKey(
        BloodRequest,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='donations',
    )
    blood_component = models.CharField(
        max_length=20,
        choices=BloodRequest.COMPONENT_CHOICES,
        default='Whole Blood',
    )
    donation_date = models.DateField()
    hospital_or_centre = models.CharField(max_length=180)
    units_donated = models.PositiveSmallIntegerField(
        default=1,
        validators=[MinValueValidator(1), MaxValueValidator(2)],
    )
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default='Scheduled')
    verification_status = models.CharField(
        max_length=12,
        choices=VERIFICATION_STATUS_CHOICES,
        default='Pending',
        db_index=True,
    )
    verified_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='verified_donations',
    )
    verified_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.CharField(max_length=255, blank=True, default='')
    notes = models.TextField(blank=True, default='')
    recorded_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='recorded_donations',
    )
    certificate_number = models.CharField(
        max_length=24,
        unique=True,
        null=True,
        blank=True,
        editable=False,
    )
    certificate_issued_at = models.DateTimeField(null=True, blank=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Donation Record'
        verbose_name_plural = 'Donation Records'
        ordering = ['-donation_date', '-created_at']
        constraints = [
            models.UniqueConstraint(
                fields=['donor', 'donation_date', 'blood_component', 'hospital_or_centre'],
                name='unique_donor_donation_event',
            ),
        ]

    @property
    def blood_group(self):
        return self.donor.blood_group

    @property
    def status_badge_class(self):
        return {
            'Scheduled': 'bg-warning text-dark',
            'Completed': 'bg-success',
            'Cancelled': 'bg-secondary',
        }.get(self.status, 'bg-secondary')

    @property
    def verification_badge_class(self):
        return {
            'Pending': 'bg-warning text-dark',
            'Verified': 'bg-success',
            'Rejected': 'bg-danger',
        }.get(self.verification_status, 'bg-secondary')

    @property
    def has_certificate(self):
        return bool(self.certificate_number)

    @property
    def can_issue_certificate(self):
        return self.verification_status == 'Verified' and self.status != 'Cancelled'

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        # Keep donor's last_donation_date in sync ONLY when a donation is verified and not cancelled
        if self.verification_status == 'Verified' and self.status != 'Cancelled':
            if self.donor.last_donation_date is None or self.donation_date > self.donor.last_donation_date:
                self.donor.last_donation_date = self.donation_date
                self.donor.save(update_fields=['last_donation_date'])

    def __str__(self):
        return f'{self.donor.full_name} ({self.donor.blood_group}) – {self.donation_date} [{self.status} / {self.verification_status}]'


class DonationAuditLog(models.Model):
    """Immutable audit trail for important donation record creations, updates, and verification decisions."""

    ACTION_CHOICES = [
        ('Created', 'Created'),
        ('Updated', 'Updated'),
        ('Status Changed', 'Status Changed'),
        ('Verified', 'Verified'),
        ('Rejected', 'Rejected'),
    ]

    donation = models.ForeignKey(
        DonationRecord,
        on_delete=models.CASCADE,
        related_name='audit_logs',
    )
    action = models.CharField(max_length=24, choices=ACTION_CHOICES)
    performed_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='donation_audit_actions',
    )
    details = models.CharField(max_length=255, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Donation Audit Log'
        verbose_name_plural = 'Donation Audit Logs'
        ordering = ['-created_at']

    def __str__(self):
        return f'Donation #{self.donation_id} – {self.action} ({self.created_at:%Y-%m-%d})'


class CertificateSequence(models.Model):
    """Atomic per-year counter guaranteeing unique sequential certificate numbers (BC-YYYY-NNNNNN)."""

    year = models.PositiveSmallIntegerField(unique=True)
    last_number = models.PositiveIntegerField(default=0)

    class Meta:
        verbose_name = 'Certificate Sequence'
        verbose_name_plural = 'Certificate Sequences'

    def __str__(self):
        return f'{self.year}: {self.last_number:06d}'


class Notification(models.Model):
    """In-app notifications for users, donors, and administrators."""

    TYPE_CHOICES = [
        ('blood_request_new', 'New Blood Request'),
        ('emergency_blood_alert', 'Emergency Blood Alert'),
        ('contact_request_new', 'New Contact Request'),
        ('contact_request_accepted', 'Contact Request Accepted'),
        ('contact_request_rejected', 'Contact Request Rejected'),
        ('blood_request_status', 'Blood Request Status Updated'),
        ('donor_verification', 'Donor Verification Updated'),
        ('donation_update', 'Donation Record Updated'),
        ('donation_reminder', 'Donation Eligibility Reminder'),
        ('organization_registration', 'New Organization Registration'),
        ('organization_verification', 'Organization Verification Updated'),
    ]

    recipient = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='notifications',
    )
    notification_type = models.CharField(max_length=32, choices=TYPE_CHOICES)
    title = models.CharField(max_length=140)
    message = models.TextField()
    link_url = models.CharField(max_length=255, blank=True, default='')
    event_key = models.CharField(max_length=120, blank=True, default='', db_index=True)
    is_read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Notification'
        verbose_name_plural = 'Notifications'
        ordering = ['-created_at']
        constraints = [
            models.UniqueConstraint(
                fields=['recipient', 'event_key'],
                condition=~models.Q(event_key=''),
                name='unique_notification_recipient_event_key',
            ),
        ]

    def __str__(self):
        state = 'Read' if self.is_read else 'Unread'
        return f'{self.title} -> {self.recipient.username} ({state})'


pincode_validator = RegexValidator(
    regex=r'^\d{6}$',
    message='Enter a valid 6-digit pincode.',
)

ORGANIZATION_VERIFICATION_CHOICES = [
    ('Pending', 'Pending'),
    ('Approved', 'Approved'),
    ('Rejected', 'Rejected'),
]


def _verification_badge_class(status):
    return {
        'Pending': 'bg-warning text-dark',
        'Approved': 'bg-success',
        'Rejected': 'bg-danger',
    }.get(status, 'bg-secondary')


class HospitalProfile(models.Model):
    """Separate organization profile for Hospitals (does not assume the hospital operates a blood bank)."""

    HOSPITAL_TYPE_CHOICES = [
        ('Government', 'Government'),
        ('Private', 'Private'),
    ]

    VERIFICATION_STATUS_CHOICES = ORGANIZATION_VERIFICATION_CHOICES

    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        related_name='hospital_profile',
        help_text='Each registered user account can own at most one hospital profile.',
    )
    hospital_name = models.CharField(max_length=180, verbose_name='Official Hospital Name')
    hospital_type = models.CharField(
        max_length=20,
        choices=HOSPITAL_TYPE_CHOICES,
        verbose_name='Hospital Type',
    )
    registration_number = models.CharField(
        max_length=80,
        unique=True,
        verbose_name='Hospital Registration Number',
    )
    official_email = models.EmailField(unique=True, verbose_name='Official Email')
    contact_number = models.CharField(
        max_length=15,
        validators=[DonorProfile.phone_validator],
        verbose_name='Contact Number',
    )
    address = models.TextField(verbose_name='Address')
    city = models.CharField(max_length=100, verbose_name='City')
    state = models.CharField(max_length=100, verbose_name='State')
    pincode = models.CharField(
        max_length=6,
        validators=[pincode_validator],
        verbose_name='Pincode',
    )
    authorized_representative = models.CharField(
        max_length=120,
        verbose_name='Authorized Representative Name',
    )
    supporting_document = models.FileField(
        storage=get_private_document_storage,
        upload_to=hospital_document_upload_path,
        validators=[validate_organization_document],
        verbose_name='Supporting Document',
        help_text='Private upload (PDF, JPG, JPEG, PNG; max 5 MB). Accessible only to super admins.',
    )
    verification_status = models.CharField(
        max_length=12,
        choices=VERIFICATION_STATUS_CHOICES,
        default='Pending',
    )
    rejection_reason = models.TextField(blank=True, default='')
    verified_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='verified_hospitals',
    )
    verified_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Hospital Profile'
        verbose_name_plural = 'Hospital Profiles'
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        if self.registration_number:
            self.registration_number = self.registration_number.strip().upper()
        if self.official_email:
            self.official_email = self.official_email.strip().lower()
        super().save(*args, **kwargs)

    @property
    def verification_badge_class(self):
        return _verification_badge_class(self.verification_status)

    @property
    def is_approved(self):
        return self.verification_status == 'Approved'

    def __str__(self):
        return f'{self.hospital_name} ({self.hospital_type}) - {self.verification_status}'


class BloodBankProfile(models.Model):
    """Separate organization profile strictly for Independent Licensed Blood Banks."""

    VERIFICATION_STATUS_CHOICES = ORGANIZATION_VERIFICATION_CHOICES

    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        related_name='blood_bank_profile',
        help_text='Each registered user account can own at most one blood bank profile.',
    )
    blood_bank_name = models.CharField(max_length=180, verbose_name='Official Blood Bank Name')
    license_number = models.CharField(
        max_length=80,
        unique=True,
        verbose_name='License Number',
    )
    registration_details = models.TextField(verbose_name='Registration Details')
    official_email = models.EmailField(unique=True, verbose_name='Official Email')
    contact_number = models.CharField(
        max_length=15,
        validators=[DonorProfile.phone_validator],
        verbose_name='Contact Number',
    )
    address = models.TextField(verbose_name='Address')
    city = models.CharField(max_length=100, verbose_name='City')
    state = models.CharField(max_length=100, verbose_name='State')
    pincode = models.CharField(
        max_length=6,
        validators=[pincode_validator],
        verbose_name='Pincode',
    )
    authorized_representative = models.CharField(
        max_length=120,
        verbose_name='Authorized Representative Name',
    )
    license_document = models.FileField(
        storage=get_private_document_storage,
        upload_to=blood_bank_document_upload_path,
        validators=[validate_organization_document],
        verbose_name='License Document',
        help_text='Private upload (PDF, JPG, JPEG, PNG; max 5 MB). Accessible only to super admins.',
    )
    verification_status = models.CharField(
        max_length=12,
        choices=VERIFICATION_STATUS_CHOICES,
        default='Pending',
    )
    rejection_reason = models.TextField(blank=True, default='')
    verified_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='verified_blood_banks',
    )
    verified_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Blood Bank Profile'
        verbose_name_plural = 'Blood Bank Profiles'
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        if self.license_number:
            self.license_number = self.license_number.strip().upper()
        if self.official_email:
            self.official_email = self.official_email.strip().lower()
        super().save(*args, **kwargs)

    @property
    def verification_badge_class(self):
        return _verification_badge_class(self.verification_status)

    @property
    def is_approved(self):
        return self.verification_status == 'Approved'

    def __str__(self):
        return f'{self.blood_bank_name} ({self.license_number}) - {self.verification_status}'


LOW_STOCK_THRESHOLD = 3
EXPIRING_SOON_DAYS = 7


class BloodInventory(models.Model):
    """Blood stock entry belonging strictly to one approved independent licensed BloodBankProfile."""

    STATUS_CHOICES = [
        ('Available', 'Available'),
        ('Reserved', 'Reserved'),
        ('Quarantined', 'Quarantined'),
        ('Expired', 'Expired'),
        ('Depleted', 'Depleted'),
    ]

    blood_bank = models.ForeignKey(
        BloodBankProfile,
        on_delete=models.CASCADE,
        related_name='inventory_items',
    )
    blood_group = models.CharField(max_length=3, choices=DonorProfile.BLOOD_GROUP_CHOICES)
    blood_component = models.CharField(max_length=20, choices=BloodRequest.COMPONENT_CHOICES)
    available_units = models.PositiveIntegerField(
        validators=[MinValueValidator(0), MaxValueValidator(5000)],
        help_text='Non-negative number of units (0 to 5000).',
    )
    collection_date = models.DateField()
    expiry_date = models.DateField()
    status = models.CharField(max_length=15, choices=STATUS_CHOICES, default='Available')
    notes = models.CharField(max_length=255, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Blood Inventory Entry'
        verbose_name_plural = 'Blood Inventory Entries'
        ordering = ['expiry_date', '-updated_at']
        constraints = [
            models.CheckConstraint(
                condition=models.Q(available_units__gte=0),
                name='blood_inventory_non_negative_units',
            ),
        ]

    @property
    def is_expired(self):
        return self.expiry_date < timezone.localdate() or self.status == 'Expired'

    @property
    def is_expiring_soon(self):
        today = timezone.localdate()
        return (
            not self.is_expired
            and self.available_units > 0
            and self.status == 'Available'
            and self.expiry_date <= today + timedelta(days=EXPIRING_SOON_DAYS)
        )

    @property
    def effective_available_units(self):
        """Automatically excludes expired, quarantined, reserved, and depleted entries."""
        if self.is_expired or self.status != 'Available':
            return 0
        return self.available_units

    @property
    def is_low_stock(self):
        return 0 < self.effective_available_units <= LOW_STOCK_THRESHOLD

    @property
    def effective_status(self):
        if self.expiry_date < timezone.localdate():
            return 'Expired'
        if self.available_units == 0 and self.status not in ('Expired', 'Quarantined'):
            return 'Depleted'
        return self.status

    @property
    def status_badge_class(self):
        return {
            'Available': 'bg-success',
            'Reserved': 'bg-info text-dark',
            'Quarantined': 'bg-warning text-dark',
            'Expired': 'bg-danger',
            'Depleted': 'bg-secondary',
        }.get(self.effective_status, 'bg-secondary')

    def __str__(self):
        return (
            f'{self.blood_bank.blood_bank_name} – {self.blood_group} '
            f'{self.blood_component} ({self.available_units} units, {self.effective_status})'
        )


class BloodInventoryLog(models.Model):
    """Immutable audit/history trail for every inventory addition, update, usage, and removal."""

    ACTION_CHOICES = [
        ('Added', 'Stock Added'),
        ('Updated', 'Stock Updated'),
        ('Used', 'Stock Used'),
        ('Removed', 'Entry Removed'),
        ('Expired', 'Marked Expired'),
    ]

    blood_bank = models.ForeignKey(
        BloodBankProfile,
        on_delete=models.CASCADE,
        related_name='inventory_logs',
    )
    inventory_item = models.ForeignKey(
        BloodInventory,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='logs',
    )
    blood_group = models.CharField(max_length=3, choices=DonorProfile.BLOOD_GROUP_CHOICES)
    blood_component = models.CharField(max_length=20, choices=BloodRequest.COMPONENT_CHOICES)
    action = models.CharField(max_length=16, choices=ACTION_CHOICES)
    units_changed = models.IntegerField()
    previous_units = models.PositiveIntegerField(default=0)
    new_units = models.PositiveIntegerField(default=0)
    reason = models.CharField(max_length=255, blank=True, default='')
    performed_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='inventory_actions',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Blood Inventory Log'
        verbose_name_plural = 'Blood Inventory Logs'
        ordering = ['-created_at']

    def __str__(self):
        return (
            f'{self.blood_bank.blood_bank_name} – {self.action} '
            f'{self.blood_group} {self.blood_component} ({self.units_changed:+d})'
        )
