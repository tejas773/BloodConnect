import uuid

from django.contrib.auth.models import User
from django.core.validators import MaxValueValidator, MinValueValidator, RegexValidator
from django.db import models
from django.utils import timezone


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
    age = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(18), MaxValueValidator(65)],
        help_text='Eligible donor age is between 18 and 65 years.',
    )
    blood_group = models.CharField(max_length=3, choices=BLOOD_GROUP_CHOICES)
    phone_number = models.CharField(max_length=15, validators=[phone_validator])
    city = models.CharField(max_length=100)
    state = models.CharField(max_length=100)
    last_donation_date = models.DateField(null=True, blank=True)
    is_available = models.BooleanField(default=True, verbose_name='Availability Status')
    is_verified = models.BooleanField(default=False, verbose_name='Verification Status')
    registration_date = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Donor Profile'
        verbose_name_plural = 'Donor Profiles'
        ordering = ['-registration_date']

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

    request_id = models.CharField(max_length=20, unique=True, editable=False)
    requester = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='blood_requests',
    )
    patient_name = models.CharField(max_length=120)
    blood_group = models.CharField(max_length=3, choices=DonorProfile.BLOOD_GROUP_CHOICES)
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
    donation_date = models.DateField()
    hospital_or_centre = models.CharField(max_length=180)
    units_donated = models.PositiveSmallIntegerField(
        default=1,
        validators=[MinValueValidator(1), MaxValueValidator(2)],
    )
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default='Scheduled')
    notes = models.TextField(blank=True, default='')
    recorded_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='recorded_donations',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Donation Record'
        verbose_name_plural = 'Donation Records'
        ordering = ['-donation_date', '-created_at']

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

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        # Keep donor's last_donation_date in sync when a donation is genuinely completed
        if self.status == 'Completed':
            if self.donor.last_donation_date is None or self.donation_date > self.donor.last_donation_date:
                self.donor.last_donation_date = self.donation_date
                self.donor.save(update_fields=['last_donation_date'])

    def __str__(self):
        return f'{self.donor.full_name} ({self.donor.blood_group}) – {self.donation_date} [{self.status}]'


class Notification(models.Model):
    """In-app notifications for users, donors, and administrators."""

    TYPE_CHOICES = [
        ('blood_request_new', 'New Blood Request'),
        ('contact_request_new', 'New Contact Request'),
        ('contact_request_accepted', 'Contact Request Accepted'),
        ('contact_request_rejected', 'Contact Request Rejected'),
        ('blood_request_status', 'Blood Request Status Updated'),
        ('donor_verification', 'Donor Verification Updated'),
        ('donation_update', 'Donation Record Updated'),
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
    is_read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Notification'
        verbose_name_plural = 'Notifications'
        ordering = ['-created_at']

    def __str__(self):
        state = 'Read' if self.is_read else 'Unread'
        return f'{self.title} -> {self.recipient.username} ({state})'
