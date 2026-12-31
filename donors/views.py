from datetime import timedelta
from functools import wraps
import csv
import os
from pathlib import Path

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Count, Max, Q, Sum
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from .analytics import build_admin_analytics, resolve_date_range, sanitize_csv_cell
from .certificates import (
    generate_donation_certificate_pdf,
    get_authorized_organization_name,
    issue_certificate_number,
    mask_donor_name,
    safe_certificate_filename,
)
from .forms import (
    BloodBankDonationForm,
    BloodBankProfileUpdateForm,
    BloodBankRegistrationForm,
    BloodInventoryForm,
    BloodInventoryUsageForm,
    BloodRequestForm,
    ContactRequestForm,
    DonationRecordForm,
    DonorProfileForm,
    DonorSearchForm,
    HospitalDonationForm,
    HospitalProfileUpdateForm,
    HospitalRegistrationForm,
    UserLoginForm,
    UserProfileUpdateForm,
    UserRegistrationForm,
)
from .matching import match_and_rank_donors
from .models import (
    BloodBankProfile,
    BloodInventory,
    BloodInventoryLog,
    BloodRequest,
    ContactRequest,
    DonationAuditLog,
    DonationRecord,
    DonorProfile,
    EXPIRING_SOON_DAYS,
    HospitalProfile,
    LOW_STOCK_THRESHOLD,
    Notification,
)
from .notifications import (
    create_notification,
    notify_admins,
    notify_blood_request_status_change,
    notify_contact_request_response,
    notify_super_admins,
    send_emergency_blood_alerts,
)
from .storage import get_private_media_root


def admin_required(view_func):
    """Require an authenticated staff/admin user; return 403 otherwise."""
    @wraps(view_func)
    @login_required
    def _wrapped(request, *args, **kwargs):
        if not request.user.is_staff:
            return render(request, '403.html', status=403)
        return view_func(request, *args, **kwargs)
    return _wrapped


def super_admin_required(view_func):
    """Require an authenticated superuser; return 403 for everyone else including regular staff."""
    @wraps(view_func)
    @login_required
    def _wrapped(request, *args, **kwargs):
        if not request.user.is_superuser:
            return render(request, '403.html', status=403)
        return view_func(request, *args, **kwargs)
    return _wrapped


def approved_hospital_required(view_func):
    """Require an authenticated user owning an Approved HospitalProfile."""
    @wraps(view_func)
    @login_required
    def _wrapped(request, *args, **kwargs):
        hospital = HospitalProfile.objects.filter(user=request.user).first()
        if not hospital:
            return render(request, '403.html', status=403)
        if not hospital.is_approved:
            return render(request, 'organizations/access_restricted.html', {
                'org': hospital,
                'org_type_label': 'Hospital',
                'org_name': hospital.hospital_name,
                'status_url_name': 'hospital_status',
            }, status=403)
        request.hospital_profile = hospital
        return view_func(request, *args, **kwargs)
    return _wrapped


def approved_blood_bank_required(view_func):
    """Require an authenticated user owning an Approved BloodBankProfile."""
    @wraps(view_func)
    @login_required
    def _wrapped(request, *args, **kwargs):
        blood_bank = BloodBankProfile.objects.filter(user=request.user).first()
        if not blood_bank:
            return render(request, '403.html', status=403)
        if not blood_bank.is_approved:
            return render(request, 'organizations/access_restricted.html', {
                'org': blood_bank,
                'org_type_label': 'Independent Licensed Blood Bank',
                'org_name': blood_bank.blood_bank_name,
                'status_url_name': 'blood_bank_status',
            }, status=403)
        request.blood_bank_profile = blood_bank
        return view_func(request, *args, **kwargs)
    return _wrapped


def home(request):
    """Render the BloodConnect homepage with reusable section data."""
    steps = [
        {
            'number': 'Step 01',
            'icon': 'bi-person-plus-fill',
            'title': 'Register as a Donor',
            'description': 'Create your donor profile with your blood group, city, and availability status so people in need can reach you.',
        },
        {
            'number': 'Step 02',
            'icon': 'bi-search-heart-fill',
            'title': 'Search for Available Donors',
            'description': 'Quickly browse and filter compatible blood donors by blood group and location during urgent needs.',
        },
        {
            'number': 'Step 03',
            'icon': 'bi-heart-pulse-fill',
            'title': 'Connect & Coordinate Donation',
            'description': 'Reach out safely to coordinate the blood donation and help save a precious life on time.',
        },
    ]

    features = [
        {
            'icon': 'bi-search',
            'title': 'Easy Donor Search',
            'description': 'Find matching blood groups quickly through a clean, simple, and beginner-friendly interface.',
        },
        {
            'icon': 'bi-lightning-charge',
            'title': 'Quick Blood Requests',
            'description': 'Reach potential donors without delay during medical emergencies when every minute counts.',
        },
        {
            'icon': 'bi-geo-alt',
            'title': 'Location-Based Search',
            'description': 'Focus on nearby donors by city or area to make donation coordination faster and practical.',
        },
        {
            'icon': 'bi-shield-check',
            'title': 'Secure Donor Information',
            'description': 'Keep donor profiles organized and handled responsibly with privacy and trust in mind.',
        },
    ]

    blood_groups = [
        {
            'code': 'A+',
            'tag': 'Common Group',
            'donate_to': 'A+, AB+',
            'receive_from': 'A+, A-, O+, O-',
        },
        {
            'code': 'A-',
            'tag': 'Rare Group',
            'donate_to': 'A+, A-, AB+, AB-',
            'receive_from': 'A-, O-',
        },
        {
            'code': 'B+',
            'tag': 'Common Group',
            'donate_to': 'B+, AB+',
            'receive_from': 'B+, B-, O+, O-',
        },
        {
            'code': 'B-',
            'tag': 'Rare Group',
            'donate_to': 'B+, B-, AB+, AB-',
            'receive_from': 'B-, O-',
        },
        {
            'code': 'AB+',
            'tag': 'Universal Recipient',
            'donate_to': 'AB+',
            'receive_from': 'All blood groups (A+, A-, B+, B-, AB+, AB-, O+, O-)',
        },
        {
            'code': 'AB-',
            'tag': 'Rarest Group',
            'donate_to': 'AB+, AB-',
            'receive_from': 'A-, B-, AB-, O-',
        },
        {
            'code': 'O+',
            'tag': 'Most Common',
            'donate_to': 'O+, A+, B+, AB+',
            'receive_from': 'O+, O-',
        },
        {
            'code': 'O-',
            'tag': 'Universal Donor',
            'donate_to': 'All blood groups (A+, A-, B+, B-, AB+, AB-, O+, O-)',
            'receive_from': 'O-',
        },
    ]

    context = {
        'steps': steps,
        'features': features,
        'blood_groups': blood_groups,
    }
    return render(request, 'home.html', context)


# =========================================================================
# PHASE 1: USER AUTHENTICATION & ACCOUNT MANAGEMENT
# =========================================================================

def register_view(request):
    """Register a new user account with unique email and hashed password."""
    if request.user.is_authenticated:
        return redirect('dashboard')

    if request.method == 'POST':
        form = UserRegistrationForm(request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, 'Account created successfully! Please log in to continue.')
            return redirect('login')
        messages.error(request, 'Please fix the errors below to complete registration.')
    else:
        form = UserRegistrationForm()

    return render(request, 'auth/register.html', {'form': form})


def login_view(request):
    """Authenticate an existing user using Django's built-in auth system."""
    if request.user.is_authenticated:
        return redirect('dashboard')

    next_url = request.GET.get('next') or request.POST.get('next') or ''

    if request.method == 'POST':
        form = UserLoginForm(request, data=request.POST)
        if form.is_valid():
            user = form.get_user()
            login(request, user)
            messages.success(request, f'Welcome back, {user.first_name or user.username}!')
            if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
                return redirect(next_url)
            return redirect('dashboard')
        messages.error(request, 'Invalid username or password. Please try again.')
    else:
        form = UserLoginForm()

    return render(request, 'auth/login.html', {'form': form, 'next': next_url})


@require_POST
def logout_view(request):
    """Secure POST-only logout protected by CSRF token."""
    logout(request)
    messages.info(request, 'You have been logged out safely.')
    return redirect('home')


@login_required
def dashboard_view(request):
    """Personal dashboard showing account summary, donor status, and received contact requests."""
    donor_profile = DonorProfile.objects.filter(user=request.user).first()
    received_requests = (
        ContactRequest.objects.filter(donor=donor_profile).select_related('requester')
        if donor_profile
        else ContactRequest.objects.none()
    )
    my_blood_requests = BloodRequest.objects.filter(requester=request.user)
    my_contact_requests = ContactRequest.objects.filter(requester=request.user)
    hospital_profile = HospitalProfile.objects.filter(user=request.user).first()
    blood_bank_profile = BloodBankProfile.objects.filter(user=request.user).first()

    context = {
        'donor_profile': donor_profile,
        'hospital_profile': hospital_profile,
        'blood_bank_profile': blood_bank_profile,
        'total_verified_donations': (
            donor_profile.donations.filter(verification_status='Verified').count()
            if donor_profile
            else 0
        ),
        'last_verified_donation_date': (
            donor_profile.last_verified_donation_date if donor_profile else None
        ),
        'next_donation_reminder_date': (
            donor_profile.next_donation_reminder_date if donor_profile else None
        ),
        'reminder_interval_days': getattr(settings, 'DONATION_REMINDER_INTERVAL_DAYS', 90),
        'received_requests': received_requests,
        'pending_received_count': received_requests.filter(status='Pending').count(),
        'my_pending_count': (
            my_blood_requests.filter(status='Pending').count()
            + my_contact_requests.filter(status='Pending').count()
        ),
        'my_accepted_count': (
            my_blood_requests.filter(status='Accepted').count()
            + my_contact_requests.filter(status='Accepted').count()
        ),
    }
    return render(request, 'dashboard.html', context)


@login_required
def profile_manage_view(request):
    """Allow the logged-in user to view and update their account details."""
    if request.method == 'POST':
        form = UserProfileUpdateForm(request.POST, instance=request.user)
        if form.is_valid():
            form.save()
            messages.success(request, 'Your account profile has been updated.')
            return redirect('profile_manage')
        messages.error(request, 'Please correct the errors below.')
    else:
        form = UserProfileUpdateForm(instance=request.user)

    return render(request, 'auth/profile.html', {'form': form})


# =========================================================================
# PHASE 2 & 3: DONOR REGISTRATION, PROFILE VIEW & AVAILABILITY MANAGEMENT
# =========================================================================

@login_required
def donor_register_view(request):
    """Separate donor registration form; prevents duplicate donor profiles."""
    if DonorProfile.objects.filter(user=request.user).exists():
        messages.info(request, 'You are already registered as a donor. You can view or edit your profile here.')
        return redirect('donor_profile')

    initial_name = request.user.get_full_name().strip()
    if request.method == 'POST':
        form = DonorProfileForm(request.POST)
        if form.is_valid():
            donor = form.save(commit=False)
            donor.user = request.user
            donor.is_verified = False  # Only authorized admins can verify donors
            try:
                donor.save()
            except IntegrityError:
                messages.info(request, 'A donor profile already exists for your account.')
                return redirect('donor_profile')
            messages.success(request, 'Thank you! Your donor profile has been created. Admin verification is pending.')
            return redirect('donor_profile')
        messages.error(request, 'Please fix the errors below before submitting your donor profile.')
    else:
        form = DonorProfileForm(initial={'full_name': initial_name})

    return render(request, 'donors/donor_form.html', {
        'form': form,
        'is_edit': False,
    })


@login_required
def donor_profile_view(request):
    """Display only the logged-in user's private donor profile."""
    donor_profile = DonorProfile.objects.filter(user=request.user).first()
    if not donor_profile:
        messages.info(request, 'You have not registered as a donor yet. Complete the form below to join.')
        return redirect('donor_register')

    return render(request, 'donors/donor_profile.html', {
        'donor_profile': donor_profile,
    })


@login_required
def donor_edit_view(request):
    """Allow the logged-in user to edit only their own donor profile."""
    donor_profile = DonorProfile.objects.filter(user=request.user).first()
    if not donor_profile:
        messages.info(request, 'Please register as a donor first before editing a donor profile.')
        return redirect('donor_register')

    if request.method == 'POST':
        form = DonorProfileForm(request.POST, instance=donor_profile)
        if form.is_valid():
            form.save()
            messages.success(request, 'Your donor profile has been updated successfully.')
            return redirect('donor_profile')
        messages.error(request, 'Please correct the errors below.')
    else:
        form = DonorProfileForm(instance=donor_profile)

    return render(request, 'donors/donor_form.html', {
        'form': form,
        'is_edit': True,
        'donor_profile': donor_profile,
    })


@login_required
@require_POST
def donor_toggle_availability_view(request):
    """Quickly toggle the logged-in donor's availability status (CSRF protected)."""
    donor_profile = DonorProfile.objects.filter(user=request.user).first()
    if not donor_profile:
        messages.info(request, 'Please register as a donor first.')
        return redirect('donor_register')

    donor_profile.is_available = not donor_profile.is_available
    donor_profile.save(update_fields=['is_available'])

    status_label = 'Available' if donor_profile.is_available else 'Unavailable'
    messages.success(request, f'Your donor availability status is now set to {status_label}.')

    next_url = request.POST.get('next', '')
    if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
        return redirect(next_url)
    return redirect('donor_profile')


# =========================================================================
# PHASE 4: DONOR SEARCH, FILTERING & PUBLIC DONOR PROFILE
# =========================================================================

def donor_search_view(request):
    """Smart donor matching: exact blood group, ranked by exact city, nearby city, and same state."""
    # Only select public-safe fields (never fetch phone_number, email, or private medical fields)
    base_queryset = DonorProfile.objects.filter(
        is_verified=True,
        is_available=True,
    ).only(
        'id',
        'full_name',
        'blood_group',
        'city',
        'state',
        'is_available',
        'is_verified',
        'registration_date',
    )

    has_query_params = bool(request.GET)
    has_filters = False
    unavailable_notice = False
    ranked_donors = []

    if has_query_params:
        form = DonorSearchForm(request.GET)
        if form.is_valid():
            blood_group = form.cleaned_data.get('blood_group') or ''
            city = form.cleaned_data.get('city') or ''
            state = form.cleaned_data.get('state') or ''
            availability = form.cleaned_data.get('availability') or 'available'

            has_filters = bool(blood_group or city or state or availability != 'available')

            if availability == 'unavailable':
                # Privacy/safety rule: never publicly show unavailable donors
                unavailable_notice = True
                ranked_donors = []
            else:
                ranked_donors = match_and_rank_donors(
                    base_queryset,
                    blood_group=blood_group,
                    city=city,
                    state=state,
                )
        else:
            has_filters = True
            ranked_donors = []
    else:
        form = DonorSearchForm(initial={'availability': 'available'})
        ranked_donors = match_and_rank_donors(base_queryset)

    # Preserve filter query parameters across pagination links
    query_params = request.GET.copy()
    query_params.pop('page', None)

    paginator = Paginator(ranked_donors, 9)
    page_obj = paginator.get_page(request.GET.get('page'))

    context = {
        'form': form,
        'donors': page_obj,
        'page_obj': page_obj,
        'result_count': len(ranked_donors),
        'has_filters': has_filters,
        'unavailable_notice': unavailable_notice,
        'query_string': query_params.urlencode(),
    }
    return render(request, 'donors/donor_search.html', context)


def public_donor_detail_view(request, pk):
    """Show a public-safe donor profile only if verified and available."""
    donor = get_object_or_404(
        DonorProfile.objects.only(
            'id',
            'full_name',
            'blood_group',
            'city',
            'state',
            'is_available',
            'is_verified',
            'registration_date',
        ),
        pk=pk,
        is_verified=True,
        is_available=True,
    )
    return render(request, 'donors/donor_detail.html', {'donor': donor})


# =========================================================================
# PHASE 5: BLOOD REQUEST & CONTACT REQUEST MANAGEMENT SYSTEM
# =========================================================================

@login_required
def blood_request_create_view(request):
    """Allow logged-in users to submit a new blood request with unique ID."""
    if request.method == 'POST':
        form = BloodRequestForm(request.POST)
        if form.is_valid():
            blood_req = form.save(commit=False)
            blood_req.requester = request.user
            blood_req.status = 'Pending'
            blood_req.save()
            notify_admins(
                notification_type='blood_request_new',
                title=f'[{blood_req.urgency}] New Blood Request ({blood_req.request_id})',
                message=f'{blood_req.patient_name} ({blood_req.relationship}) needs {blood_req.units_required} unit(s) of {blood_req.blood_group} ({blood_req.blood_component}) at {blood_req.hospital_name}, {blood_req.city}.',
                link_url=reverse('admin_blood_requests'),
                event_key_prefix=f'blood_req_new:{blood_req.pk}',
            )
            if blood_req.urgency == 'Emergency':
                alert_stats = send_emergency_blood_alerts(blood_req)
                messages.success(
                    request,
                    f'Emergency blood request submitted! Request ID: {blood_req.request_id}. '
                    f'Alerted {alert_stats["notifications_created"]} matching verified donor(s).',
                )
            else:
                messages.success(
                    request,
                    f'Blood request submitted successfully! Your Request ID is {blood_req.request_id}.',
                )
            return redirect('blood_request_detail', pk=blood_req.pk)
        messages.error(request, 'Please fix the errors below before submitting your blood request.')
    else:
        form = BloodRequestForm()

    return render(request, 'requests/blood_request_form.html', {'form': form})


@login_required
def blood_request_detail_view(request, pk):
    """Only the user who created the blood request can view its private details."""
    blood_req = get_object_or_404(BloodRequest, pk=pk, requester=request.user)
    linked_contacts = blood_req.contact_requests.select_related('donor')
    return render(request, 'requests/blood_request_detail.html', {
        'blood_req': blood_req,
        'linked_contacts': linked_contacts,
    })


@login_required
@require_POST
def blood_request_cancel_view(request, pk):
    """Allow requester to cancel their own pending blood request (CSRF protected)."""
    blood_req = get_object_or_404(BloodRequest, pk=pk, requester=request.user)
    if blood_req.status != 'Pending':
        messages.warning(request, 'Only pending blood requests can be cancelled.')
        return redirect('blood_request_detail', pk=blood_req.pk)

    blood_req.status = 'Cancelled'
    blood_req.save(update_fields=['status', 'updated_at'])
    notify_blood_request_status_change(blood_req, 'Pending', 'Cancelled')
    messages.info(request, f'Blood request {blood_req.request_id} has been cancelled.')
    return redirect('blood_request_detail', pk=blood_req.pk)


@login_required
def contact_request_create_view(request, donor_pk):
    """Send a consent-based contact request to a verified & available donor."""
    donor = get_object_or_404(
        DonorProfile.objects.only('id', 'user_id', 'full_name', 'blood_group', 'city', 'state', 'is_available', 'is_verified'),
        pk=donor_pk,
        is_verified=True,
        is_available=True,
    )

    if donor.user_id == request.user.id:
        messages.warning(request, 'You cannot send a contact request to your own donor profile.')
        return redirect('donor_search')

    existing_pending = ContactRequest.objects.filter(
        requester=request.user,
        donor=donor,
        status='Pending',
    ).first()
    if existing_pending:
        messages.info(
            request,
            f'You already have a pending contact request ({existing_pending.request_id}) with {donor.full_name}.',
        )
        return redirect('contact_request_detail', pk=existing_pending.pk)

    if request.method == 'POST':
        form = ContactRequestForm(request.POST, user=request.user, donor=donor)
        if form.is_valid():
            contact_req = form.save(commit=False)
            contact_req.requester = request.user
            contact_req.donor = donor
            contact_req.status = 'Pending'
            try:
                contact_req.save()
            except IntegrityError:
                messages.warning(request, 'You already have a pending contact request with this donor.')
                return redirect('my_requests')
            create_notification(
                recipient=donor.user,
                notification_type='contact_request_new',
                title=f'New Contact Request ({contact_req.request_id})',
                message=f'{request.user.get_full_name() or request.user.username} requested contact for {contact_req.required_blood_group} at {contact_req.hospital_name}, {contact_req.city}.',
                link_url=reverse('contact_request_detail', args=[contact_req.pk]),
            )
            messages.success(
                request,
                f'Contact request {contact_req.request_id} sent to {donor.full_name}. Their contact info will be shared only if they accept.',
            )
            return redirect('contact_request_detail', pk=contact_req.pk)
        messages.error(request, 'Please correct the errors below before sending your request.')
    else:
        form = ContactRequestForm(user=request.user, donor=donor)

    return render(request, 'requests/contact_request_form.html', {
        'form': form,
        'donor': donor,
    })


@login_required
def contact_request_detail_view(request, pk):
    """Only the requester or the target donor can access a contact request."""
    contact_req = get_object_or_404(
        ContactRequest.objects.select_related('requester', 'donor', 'donor__user', 'blood_request'),
        Q(requester=request.user) | Q(donor__user=request.user),
        pk=pk,
    )
    is_requester = contact_req.requester_id == request.user.id
    is_donor = contact_req.donor.user_id == request.user.id
    show_shared_contact = contact_req.status == 'Accepted'

    context = {
        'contact_req': contact_req,
        'is_requester': is_requester,
        'is_donor': is_donor,
        'show_shared_contact': show_shared_contact,
    }
    return render(request, 'requests/contact_request_detail.html', context)


@login_required
@require_POST
def contact_request_cancel_view(request, pk):
    """Allow requester to cancel their own pending contact request."""
    contact_req = get_object_or_404(ContactRequest, pk=pk, requester=request.user)
    if contact_req.status != 'Pending':
        messages.warning(request, 'Only pending contact requests can be cancelled.')
        return redirect('contact_request_detail', pk=contact_req.pk)

    contact_req.status = 'Cancelled'
    contact_req.save(update_fields=['status'])
    messages.info(request, f'Contact request {contact_req.request_id} has been cancelled.')
    return redirect('contact_request_detail', pk=contact_req.pk)


@login_required
@require_POST
def contact_request_respond_view(request, pk):
    """Allow ONLY the target donor to accept or reject a pending contact request."""
    contact_req = get_object_or_404(ContactRequest, pk=pk, donor__user=request.user)
    if contact_req.status != 'Pending':
        messages.warning(request, 'This contact request has already been processed.')
        return redirect('contact_request_detail', pk=contact_req.pk)

    action = request.POST.get('action', '').strip().lower()
    if action == 'accept':
        contact_req.status = 'Accepted'
        contact_req.responded_at = timezone.now()
        contact_req.save(update_fields=['status', 'responded_at'])
        notify_contact_request_response(contact_req)
        messages.success(
            request,
            f'You accepted request {contact_req.request_id}. Contact details are now securely shared with the requester.',
        )
    elif action == 'reject':
        contact_req.status = 'Rejected'
        contact_req.responded_at = timezone.now()
        contact_req.save(update_fields=['status', 'responded_at'])
        notify_contact_request_response(contact_req)
        messages.info(
            request,
            f'You rejected request {contact_req.request_id}. Your private contact details remain hidden.',
        )
    else:
        messages.error(request, 'Invalid response action.')

    next_url = request.POST.get('next', '')
    if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
        return redirect(next_url)
    return redirect('contact_request_detail', pk=contact_req.pk)


@login_required
def my_requests_dashboard_view(request):
    """User request dashboard showing ONLY the logged-in user's own requests."""
    blood_requests = BloodRequest.objects.filter(requester=request.user)
    contact_requests = ContactRequest.objects.filter(requester=request.user).select_related('donor')

    context = {
        'blood_requests': blood_requests,
        'contact_requests': contact_requests,
        'pending_count': (
            blood_requests.filter(status='Pending').count()
            + contact_requests.filter(status='Pending').count()
        ),
        'accepted_count': (
            blood_requests.filter(status='Accepted').count()
            + contact_requests.filter(status='Accepted').count()
        ),
        'rejected_count': (
            blood_requests.filter(status='Rejected').count()
            + contact_requests.filter(status='Rejected').count()
        ),
        'completed_count': blood_requests.filter(status='Completed').count(),
    }
    return render(request, 'requests/my_requests.html', context)


# =========================================================================
# PHASE 6: DONATION HISTORY (DONOR VIEW)
# =========================================================================

@login_required
def donation_history_view(request):
    """Display the logged-in donor's own recorded blood donation history (read-only for donors)."""
    donor_profile = DonorProfile.objects.filter(user=request.user).first()
    if donor_profile:
        donations = DonationRecord.objects.filter(donor=donor_profile).select_related(
            'donor', 'blood_request', 'verified_by',
        )
        completed_count = donations.filter(status='Completed').count()
        total_verified_donations = donations.filter(verification_status='Verified').count()
        last_verified_donation_date = donor_profile.last_verified_donation_date
        next_donation_reminder_date = donor_profile.next_donation_reminder_date
        total_units = sum(d.units_donated for d in donations.filter(status='Completed'))
    else:
        donations = DonationRecord.objects.none()
        completed_count = 0
        total_verified_donations = 0
        last_verified_donation_date = None
        next_donation_reminder_date = None
        total_units = 0

    return render(request, 'donors/donation_history.html', {
        'donor_profile': donor_profile,
        'donations': donations,
        'completed_count': completed_count,
        'total_verified_donations': total_verified_donations,
        'last_verified_donation_date': last_verified_donation_date,
        'next_donation_reminder_date': next_donation_reminder_date,
        'reminder_interval_days': getattr(settings, 'DONATION_REMINDER_INTERVAL_DAYS', 90),
        'total_units': total_units,
    })


@login_required
@require_POST
def donor_reminder_preferences_view(request):
    """Allow a donor to opt in or opt out of informational donation reminder notifications."""
    donor = get_object_or_404(DonorProfile, user=request.user)
    enabled = request.POST.get('reminder_notifications_enabled') in ('on', 'true', 'True', '1')
    donor.reminder_notifications_enabled = enabled
    donor.save(update_fields=['reminder_notifications_enabled'])
    if enabled:
        messages.success(request, 'Donation reminder notifications enabled.')
    else:
        messages.info(request, 'Donation reminder notifications disabled.')
    next_url = request.POST.get('next', '')
    if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
        return redirect(next_url)
    return redirect('donation_history')


# =========================================================================
# PHASE 7: IN-APP NOTIFICATION SYSTEM
# =========================================================================

@login_required
def notifications_list_view(request):
    """List and filter notifications strictly belonging to the logged-in user."""
    all_notifications = Notification.objects.filter(recipient=request.user)
    unread_count = all_notifications.filter(is_read=False).count()
    read_count = all_notifications.filter(is_read=True).count()
    emergency_count = all_notifications.filter(notification_type='emergency_blood_alert').count()

    selected_filter = request.GET.get('filter', 'all').strip().lower()
    if selected_filter == 'unread':
        notifications = all_notifications.filter(is_read=False)
    elif selected_filter == 'read':
        notifications = all_notifications.filter(is_read=True)
    elif selected_filter == 'emergency':
        notifications = all_notifications.filter(notification_type='emergency_blood_alert')
    else:
        selected_filter = 'all'
        notifications = all_notifications

    return render(request, 'notifications/list.html', {
        'notifications': notifications,
        'unread_count': unread_count,
        'read_count': read_count,
        'emergency_count': emergency_count,
        'total_count': all_notifications.count(),
        'selected_filter': selected_filter,
    })


@login_required
@require_POST
def notification_mark_read_view(request, pk):
    """Mark a single notification as read (owner only, CSRF protected)."""
    notif = get_object_or_404(Notification, pk=pk, recipient=request.user)
    if not notif.is_read:
        notif.is_read = True
        notif.save(update_fields=['is_read'])
    next_url = request.POST.get('next', '')
    if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
        return redirect(next_url)
    return redirect('notifications_list')


@login_required
@require_POST
def notifications_mark_all_read_view(request):
    """Mark all unread notifications for the logged-in user as read."""
    updated = Notification.objects.filter(recipient=request.user, is_read=False).update(is_read=True)
    if updated:
        messages.success(request, f'{updated} notification(s) marked as read.')
    else:
        messages.info(request, 'All notifications are already read.')
    return redirect('notifications_list')


# =========================================================================
# PHASE 8: CUSTOM ADMIN DASHBOARD (STAFF / AUTHORIZED ADMINS ONLY)
# =========================================================================

@admin_required
def admin_dashboard_view(request):
    """Custom admin dashboard powered by real SQLite database statistics."""
    context = {
        'total_users': User.objects.count(),
        'total_donors': DonorProfile.objects.count(),
        'verified_donors': DonorProfile.objects.filter(is_verified=True).count(),
        'active_donors': DonorProfile.objects.filter(is_available=True).count(),
        'total_blood_requests': BloodRequest.objects.count(),
        'pending_blood_requests': BloodRequest.objects.filter(status='Pending').count(),
        'completed_blood_requests': BloodRequest.objects.filter(status='Completed').count(),
        'total_contact_requests': ContactRequest.objects.count(),
        'total_completed_donations': DonationRecord.objects.filter(status='Completed').count(),
        'total_verified_donations': DonationRecord.objects.filter(verification_status='Verified').count(),
        'pending_verification_donations': DonationRecord.objects.filter(verification_status='Pending').count(),
        'total_hospitals': HospitalProfile.objects.count(),
        'pending_hospitals': HospitalProfile.objects.filter(verification_status='Pending').count(),
        'total_blood_banks': BloodBankProfile.objects.count(),
        'pending_blood_banks': BloodBankProfile.objects.filter(verification_status='Pending').count(),
        'recent_donors': DonorProfile.objects.select_related('user')[:5],
        'recent_requests': BloodRequest.objects.select_related('requester')[:5],
    }
    return render(request, 'admin_dashboard/overview.html', context)


@admin_required
def admin_users_view(request):
    """Search and filter registered users."""
    query = request.GET.get('q', '').strip()
    role = request.GET.get('role', '').strip()

    users = User.objects.select_related('donor_profile').order_by('-date_joined')
    if query:
        users = users.filter(
            Q(username__icontains=query)
            | Q(first_name__icontains=query)
            | Q(last_name__icontains=query)
            | Q(email__icontains=query)
        )
    if role == 'staff':
        users = users.filter(is_staff=True)
    elif role == 'regular':
        users = users.filter(is_staff=False)

    return render(request, 'admin_dashboard/users.html', {
        'users': users,
        'query': query,
        'role': role,
    })


@admin_required
def admin_donors_view(request):
    """Manage, verify, activate/deactivate, search and filter donor profiles."""
    query = request.GET.get('q', '').strip()
    blood_group = request.GET.get('blood_group', '').strip()
    verified = request.GET.get('verified', '').strip()
    availability = request.GET.get('availability', '').strip()

    donors = DonorProfile.objects.select_related('user')
    if query:
        donors = donors.filter(
            Q(full_name__icontains=query)
            | Q(city__icontains=query)
            | Q(state__icontains=query)
            | Q(user__email__icontains=query)
        )
    if blood_group:
        donors = donors.filter(blood_group=blood_group)
    if verified == 'yes':
        donors = donors.filter(is_verified=True)
    elif verified == 'no':
        donors = donors.filter(is_verified=False)
    if availability == 'active':
        donors = donors.filter(is_available=True)
    elif availability == 'inactive':
        donors = donors.filter(is_available=False)

    return render(request, 'admin_dashboard/donors.html', {
        'donors': donors,
        'blood_groups': DonorProfile.BLOOD_GROUP_CHOICES,
        'query': query,
        'selected_blood_group': blood_group,
        'verified': verified,
        'availability': availability,
    })


@admin_required
@require_POST
def admin_donor_action_view(request, pk):
    """Admin action to verify/unverify or activate/deactivate a donor profile."""
    donor = get_object_or_404(DonorProfile.objects.select_related('user'), pk=pk)
    action = request.POST.get('action', '').strip().lower()

    if action == 'verify':
        donor.is_verified = True
        donor.save(update_fields=['is_verified'])
        create_notification(
            recipient=donor.user,
            notification_type='donor_verification',
            title='Donor Profile Verified',
            message='Congratulations! Your BloodConnect donor profile has been verified by an administrator.',
            link_url=reverse('donor_profile'),
        )
        messages.success(request, f'{donor.full_name} has been marked as Verified.')
    elif action == 'unverify':
        donor.is_verified = False
        donor.save(update_fields=['is_verified'])
        create_notification(
            recipient=donor.user,
            notification_type='donor_verification',
            title='Donor Verification Updated',
            message='Your donor profile verification status was updated to Pending by an administrator.',
            link_url=reverse('donor_profile'),
        )
        messages.info(request, f'{donor.full_name} has been marked as Unverified.')
    elif action == 'activate':
        donor.is_available = True
        donor.save(update_fields=['is_available'])
        messages.success(request, f'{donor.full_name} is now Active / Available.')
    elif action == 'deactivate':
        donor.is_available = False
        donor.save(update_fields=['is_available'])
        messages.info(request, f'{donor.full_name} is now Deactivated / Unavailable.')
    else:
        messages.error(request, 'Invalid donor action.')

    return redirect('admin_donors')


@admin_required
def admin_blood_requests_view(request):
    """Search, filter, and manage all blood requests."""
    query = request.GET.get('q', '').strip()
    blood_group = request.GET.get('blood_group', '').strip()
    status = request.GET.get('status', '').strip()

    blood_requests = BloodRequest.objects.select_related('requester')
    if query:
        blood_requests = blood_requests.filter(
            Q(request_id__icontains=query)
            | Q(patient_name__icontains=query)
            | Q(hospital_name__icontains=query)
            | Q(city__icontains=query)
            | Q(requester__username__icontains=query)
        )
    if blood_group:
        blood_requests = blood_requests.filter(blood_group=blood_group)
    if status:
        blood_requests = blood_requests.filter(status=status)

    return render(request, 'admin_dashboard/blood_requests.html', {
        'blood_requests': blood_requests,
        'blood_groups': DonorProfile.BLOOD_GROUP_CHOICES,
        'status_choices': BloodRequest.STATUS_CHOICES,
        'query': query,
        'selected_blood_group': blood_group,
        'selected_status': status,
    })


@admin_required
@require_POST
def admin_blood_request_status_view(request, pk):
    """Update a blood request status and notify the requester."""
    blood_req = get_object_or_404(BloodRequest.objects.select_related('requester'), pk=pk)
    new_status = request.POST.get('status', '').strip()
    valid_statuses = {choice[0] for choice in BloodRequest.STATUS_CHOICES}

    if new_status not in valid_statuses:
        messages.error(request, 'Invalid blood request status.')
        return redirect('admin_blood_requests')

    old_status = blood_req.status
    if new_status != old_status:
        blood_req.status = new_status
        blood_req.save(update_fields=['status', 'updated_at'])
        notify_blood_request_status_change(blood_req, old_status, new_status)
        messages.success(request, f'Request {blood_req.request_id} status updated to {new_status}.')
    else:
        messages.info(request, f'Request {blood_req.request_id} is already {new_status}.')

    return redirect('admin_blood_requests')


@admin_required
def admin_contact_requests_view(request):
    """Audit and search all contact requests."""
    query = request.GET.get('q', '').strip()
    status = request.GET.get('status', '').strip()

    contact_requests = ContactRequest.objects.select_related('requester', 'donor')
    if query:
        contact_requests = contact_requests.filter(
            Q(request_id__icontains=query)
            | Q(patient_name__icontains=query)
            | Q(requester__username__icontains=query)
            | Q(donor__full_name__icontains=query)
            | Q(hospital_name__icontains=query)
            | Q(city__icontains=query)
        )
    if status:
        contact_requests = contact_requests.filter(status=status)

    return render(request, 'admin_dashboard/contact_requests.html', {
        'contact_requests': contact_requests,
        'status_choices': ContactRequest.STATUS_CHOICES,
        'query': query,
        'selected_status': status,
    })


def _apply_donation_verification(request, record, redirect_name):
    """Shared verification/rejection handler with audit trail and duplicate-safe notification."""
    action = request.POST.get('action', '').strip().lower()
    reason = request.POST.get('rejection_reason', '').strip()[:255]

    if action == 'verify':
        if record.status == 'Cancelled':
            messages.error(request, 'Cancelled donations cannot be verified.')
            return redirect(redirect_name)
        if record.donation_date > timezone.localdate():
            messages.error(request, 'Future-dated donations cannot be verified.')
            return redirect(redirect_name)
        record.verification_status = 'Verified'
        record.rejection_reason = ''
        record.verified_by = request.user
        record.verified_at = timezone.now()
        if record.status == 'Scheduled':
            record.status = 'Completed'
        record.save()
        DonationAuditLog.objects.create(
            donation=record,
            action='Verified',
            performed_by=request.user,
            details=f'Verified by {request.user.username}',
        )
        create_notification(
            recipient=record.donor.user,
            notification_type='donation_update',
            title='Donation Record Verified',
            message=(
                f'Your {record.blood_component} donation at {record.hospital_or_centre} '
                f'({record.donation_date.strftime("%d %b %Y")}) has been verified.'
            ),
            link_url=reverse('donation_history'),
            event_key=f'donation_verify:{record.pk}:Verified',
        )
        messages.success(request, f'Donation record for {record.donor.full_name} marked as Verified.')
    elif action == 'reject':
        record.verification_status = 'Rejected'
        record.rejection_reason = reason
        record.verified_by = request.user
        record.verified_at = timezone.now()
        record.save()
        DonationAuditLog.objects.create(
            donation=record,
            action='Rejected',
            performed_by=request.user,
            details=f'Rejected by {request.user.username}' + (f': {reason}' if reason else ''),
        )
        create_notification(
            recipient=record.donor.user,
            notification_type='donation_update',
            title='Donation Record Rejected',
            message=(
                f'Your donation record at {record.hospital_or_centre} '
                f'({record.donation_date.strftime("%d %b %Y")}) was rejected.'
                + (f' Reason: {reason}' if reason else '')
            ),
            link_url=reverse('donation_history'),
            event_key=f'donation_verify:{record.pk}:Rejected',
        )
        messages.warning(request, f'Donation record for {record.donor.full_name} marked as Rejected.')
    else:
        messages.error(request, 'Invalid verification action.')
    return redirect(redirect_name)


@admin_required
def admin_donations_view(request):
    """Record new donation records and manage existing donation history."""
    if request.method == 'POST':
        form = DonationRecordForm(request.POST)
        if form.is_valid():
            try:
                with transaction.atomic():
                    record = form.save(commit=False)
                    record.recorded_by = request.user
                    record.save()
            except IntegrityError:
                messages.error(request, 'Duplicate donation record for this donor, date, component, and centre.')
            else:
                DonationAuditLog.objects.create(
                    donation=record,
                    action='Created',
                    performed_by=request.user,
                    details=f'Created by admin {request.user.username} ({record.status})',
                )
                create_notification(
                    recipient=record.donor.user,
                    notification_type='donation_update',
                    title=f'Donation Record Added ({record.status})',
                    message=f'A donation record at {record.hospital_or_centre} on {record.donation_date.strftime("%d %b %Y")} has been logged with status {record.status}.',
                    link_url=reverse('donation_history'),
                )
                messages.success(request, f'Donation record for {record.donor.full_name} saved ({record.status}).')
                return redirect('admin_donations')
        else:
            messages.error(request, 'Please fix the errors in the donation record form.')
    else:
        form = DonationRecordForm()

    query = request.GET.get('q', '').strip()
    status = request.GET.get('status', '').strip()
    verification = request.GET.get('verification', '').strip()
    all_donations = DonationRecord.objects.select_related('donor', 'blood_request', 'recorded_by', 'verified_by')
    donations = all_donations
    if query:
        donations = donations.filter(
            Q(donor__full_name__icontains=query)
            | Q(hospital_or_centre__icontains=query)
        )
    if status:
        donations = donations.filter(status=status)
    if verification in {'Pending', 'Verified', 'Rejected'}:
        donations = donations.filter(verification_status=verification)

    return render(request, 'admin_dashboard/donations.html', {
        'form': form,
        'donations': donations,
        'status_choices': DonationRecord.STATUS_CHOICES,
        'verification_choices': DonationRecord.VERIFICATION_STATUS_CHOICES,
        'total_verified_donations': all_donations.filter(verification_status='Verified').count(),
        'pending_verification_donations': all_donations.filter(verification_status='Pending').count(),
        'rejected_donations': all_donations.filter(verification_status='Rejected').count(),
        'total_completed_donations': all_donations.filter(status='Completed').count(),
        'query': query,
        'selected_status': status,
        'selected_verification': verification,
    })


@admin_required
@require_POST
def admin_donation_status_view(request, pk):
    """Update a donation record status (Completed / Cancelled) safely."""
    record = get_object_or_404(DonationRecord.objects.select_related('donor', 'donor__user'), pk=pk)
    new_status = request.POST.get('status', '').strip()
    valid_statuses = {choice[0] for choice in DonationRecord.STATUS_CHOICES}

    if new_status not in valid_statuses:
        messages.error(request, 'Invalid donation status.')
        return redirect('admin_donations')

    if new_status == 'Completed' and record.donation_date > timezone.localdate():
        messages.error(request, 'Future-dated donations cannot be marked Completed.')
        return redirect('admin_donations')

    old_status = record.status
    record.status = new_status
    record.save()  # Triggers last_donation_date sync if Completed
    DonationAuditLog.objects.create(
        donation=record,
        action='Status Changed',
        performed_by=request.user,
        details=f'{old_status} -> {new_status}',
    )
    create_notification(
        recipient=record.donor.user,
        notification_type='donation_update',
        title=f'Donation Status Updated: {new_status}',
        message=f'Your donation record at {record.hospital_or_centre} ({record.donation_date.strftime("%d %b %Y")}) is now {new_status}.',
        link_url=reverse('donation_history'),
    )
    messages.success(request, f'Donation record marked as {new_status}.')
    return redirect('admin_donations')


@super_admin_required
@require_POST
def admin_donation_verify_view(request, pk):
    """Only superadmins can verify/reject ANY organization's donation record."""
    record = get_object_or_404(DonationRecord.objects.select_related('donor', 'donor__user'), pk=pk)
    return _apply_donation_verification(request, record, 'admin_donations')


# =========================================================================
# STAGE 4: HOSPITALS & INDEPENDENT LICENSED BLOOD BANKS
# =========================================================================

def _resolve_organization_model(org_type):
    if org_type == 'hospital':
        return HospitalProfile, 'hospital_name', 'supporting_document', 'hospital_status', 'Hospital'
    if org_type == 'blood-bank':
        return BloodBankProfile, 'blood_bank_name', 'license_document', 'blood_bank_status', 'Blood Bank'
    raise Http404('Unknown organization type.')


def organizations_portal_view(request):
    """Landing page explaining the two separate organization types."""
    hospital_profile = None
    blood_bank_profile = None
    if request.user.is_authenticated:
        hospital_profile = HospitalProfile.objects.filter(user=request.user).first()
        blood_bank_profile = BloodBankProfile.objects.filter(user=request.user).first()
    return render(request, 'organizations/portal.html', {
        'hospital_profile': hospital_profile,
        'blood_bank_profile': blood_bank_profile,
    })


@login_required
def hospital_register_view(request):
    """Register a hospital profile linked to the logged-in user (separate from blood banks)."""
    existing_hospital = HospitalProfile.objects.filter(user=request.user).first()
    if existing_hospital:
        messages.info(request, 'Your account already has a hospital registration.')
        return redirect('hospital_status')

    if BloodBankProfile.objects.filter(user=request.user).exists():
        messages.warning(
            request,
            'This account is already registered as an independent blood bank. Use a separate account for a hospital.',
        )
        return redirect('blood_bank_status')

    if request.method == 'POST':
        form = HospitalRegistrationForm(request.POST, request.FILES)
        if form.is_valid():
            try:
                hospital = form.save(commit=False)
                hospital.user = request.user
                hospital.verification_status = 'Pending'
                hospital.rejection_reason = ''
                hospital.verified_by = None
                hospital.verified_at = None
                hospital.save()
            except IntegrityError:
                messages.error(
                    request,
                    'A hospital with these details or account already exists. Please verify your information.',
                )
            else:
                notify_super_admins(
                    notification_type='organization_registration',
                    title='New Hospital Registration Pending',
                    message=f'{hospital.hospital_name} ({hospital.hospital_type}, {hospital.city}) submitted a registration for approval.',
                    link_url=reverse('admin_organizations'),
                )
                messages.success(
                    request,
                    'Hospital registration submitted! Status is Pending review by a super administrator.',
                )
                return redirect('hospital_status')
        else:
            messages.error(request, 'Please correct the errors below before submitting.')
    else:
        form = HospitalRegistrationForm(initial={'official_email': request.user.email})

    return render(request, 'organizations/hospital_register.html', {'form': form})


@login_required
def hospital_status_view(request):
    """Show verification status strictly to the hospital owner."""
    hospital = HospitalProfile.objects.filter(user=request.user).first()
    if not hospital:
        messages.info(request, 'Submit a hospital registration to track its verification status.')
        return redirect('hospital_register')
    return render(request, 'organizations/status.html', {
        'org': hospital,
        'org_type_label': 'Hospital',
        'org_name': hospital.hospital_name,
        'org_identifier_label': 'Registration Number',
        'org_identifier_value': hospital.registration_number,
        'dashboard_url_name': 'hospital_dashboard',
    })


def _build_prefilled_donation_form(request, form_class):
    """
    Build a Record Donation form optionally prefilled from this organization's own
    accepted ContactRequest (?contact_request=<pk>). Never creates or verifies a donation.
    """
    cr_pk = request.GET.get('contact_request', '').strip()
    prefilled_cr = None
    initial = {}

    if cr_pk.isdigit():
        prefilled_cr = (
            ContactRequest.objects.select_related('donor', 'blood_request')
            .filter(
                pk=int(cr_pk),
                requester=request.user,
                status='Accepted',
            )
            .first()
        )
        if prefilled_cr:
            initial = {
                'donor': prefilled_cr.donor_id,
                'donation_date': timezone.localdate(),
                'status': 'Completed',
                'units_donated': 1,
                'blood_component': 'Whole Blood',
                'notes': f'Coordinated via contact request {prefilled_cr.request_id}',
            }
            br = prefilled_cr.blood_request
            if br and br.requester_id == request.user.id and br.status in ('Pending', 'Accepted'):
                initial['blood_request'] = br.pk
                initial['blood_component'] = br.blood_component

    return form_class(user=request.user, initial=initial), prefilled_cr


@approved_hospital_required
def hospital_dashboard_view(request):
    """Dedicated dashboard for an approved Hospital — scoped strictly to its own records."""
    hospital = request.hospital_profile
    status_filter = request.GET.get('status', '').strip()
    valid_statuses = {choice[0] for choice in BloodRequest.STATUS_CHOICES}

    all_requests = BloodRequest.objects.filter(requester=request.user).only(
        'id',
        'request_id',
        'patient_name',
        'relationship',
        'blood_group',
        'blood_component',
        'urgency',
        'units_required',
        'required_date',
        'city',
        'state',
        'status',
        'created_at',
    )
    filtered_requests = all_requests.filter(status=status_filter) if status_filter in valid_statuses else all_requests

    contact_requests = ContactRequest.objects.filter(requester=request.user).select_related('donor').only(
        'id',
        'request_id',
        'patient_name',
        'required_blood_group',
        'city',
        'status',
        'created_at',
        'donor__id',
        'donor__full_name',
        'donor__blood_group',
        'donor__city',
        'donor__state',
    )

    hospital_donations = DonationRecord.objects.filter(recorded_by=request.user).select_related('donor', 'verified_by')
    donation_form, prefilled_contact_request = _build_prefilled_donation_form(request, HospitalDonationForm)

    context = {
        'hospital': hospital,
        'blood_requests': filtered_requests,
        'contact_requests': contact_requests,
        'hospital_donations': hospital_donations,
        'donation_form': donation_form,
        'prefilled_contact_request': prefilled_contact_request,
        'selected_status': status_filter if status_filter in valid_statuses else '',
        'status_choices': BloodRequest.STATUS_CHOICES,
        'total_requests': all_requests.count(),
        'pending_requests': all_requests.filter(status='Pending').count(),
        'accepted_requests': all_requests.filter(status='Accepted').count(),
        'completed_requests': all_requests.filter(status='Completed').count(),
        'cancelled_requests': all_requests.filter(status='Cancelled').count(),
        'total_contact_requests': contact_requests.count(),
        'pending_contact_requests': contact_requests.filter(status='Pending').count(),
        'accepted_contact_requests': contact_requests.filter(status='Accepted').count(),
    }
    return render(request, 'organizations/hospital_dashboard.html', context)


@approved_hospital_required
@require_POST
def hospital_request_status_view(request, pk):
    """Allow an approved hospital to update status of ONLY its own blood requests."""
    blood_req = get_object_or_404(BloodRequest, pk=pk, requester=request.user)
    new_status = request.POST.get('status', '').strip()
    valid_statuses = {choice[0] for choice in BloodRequest.STATUS_CHOICES}

    if new_status not in valid_statuses:
        messages.error(request, 'Invalid blood request status.')
        return redirect('hospital_dashboard')

    old_status = blood_req.status
    if old_status != new_status:
        blood_req.status = new_status
        blood_req.save(update_fields=['status', 'updated_at'])
        notify_blood_request_status_change(blood_req, old_status, new_status)
        messages.success(request, f'Request {blood_req.request_id} status updated to {new_status}.')
    return redirect('hospital_dashboard')


@approved_hospital_required
@require_POST
def hospital_donation_create_view(request):
    """Allow an approved hospital to record a donation owned by its own facility."""
    hospital = request.hospital_profile
    form = HospitalDonationForm(request.POST, user=request.user)
    if form.is_valid():
        try:
            with transaction.atomic():
                record = form.save(commit=False)
                record.recorded_by = request.user
                record.hospital_or_centre = hospital.hospital_name
                record.verification_status = 'Pending'
                record.save()
        except IntegrityError:
            messages.error(request, 'Duplicate donation record for this donor, date, component, and hospital.')
        else:
            DonationAuditLog.objects.create(
                donation=record,
                action='Created',
                performed_by=request.user,
                details=f'Recorded by hospital {hospital.hospital_name}',
            )
            create_notification(
                recipient=record.donor.user,
                notification_type='donation_update',
                title=f'Donation Record Added ({record.status})',
                message=(
                    f'A {record.blood_component} donation record at {hospital.hospital_name} '
                    f'on {record.donation_date.strftime("%d %b %Y")} is pending verification.'
                ),
                link_url=reverse('donation_history'),
            )
            messages.success(request, f'Donation record for {record.donor.full_name} saved (Pending verification).')
    else:
        first_err = next(iter(form.errors.values()))[0] if form.errors else 'Invalid donation record details.'
        messages.error(request, f'Could not save donation record: {first_err}')
    return redirect('hospital_dashboard')


@approved_hospital_required
@require_POST
def hospital_donation_verify_view(request, pk):
    """Allow an approved hospital to verify/reject ONLY its own recorded donations."""
    record = get_object_or_404(
        DonationRecord.objects.select_related('donor', 'donor__user'),
        pk=pk,
        recorded_by=request.user,
    )
    return _apply_donation_verification(request, record, 'hospital_dashboard')


@approved_hospital_required
def hospital_profile_manage_view(request):
    """Allow an approved hospital to edit safe contact/address details only."""
    hospital = request.hospital_profile
    if request.method == 'POST':
        form = HospitalProfileUpdateForm(request.POST, instance=hospital)
        if form.is_valid():
            form.save()
            messages.success(request, 'Hospital contact profile updated successfully.')
            return redirect('hospital_profile_manage')
        messages.error(request, 'Please correct the errors below.')
    else:
        form = HospitalProfileUpdateForm(instance=hospital)

    return render(request, 'organizations/hospital_profile_edit.html', {
        'hospital': hospital,
        'form': form,
    })


@login_required
def blood_bank_register_view(request):
    """Register an independent licensed blood bank linked to the logged-in user."""
    existing_bb = BloodBankProfile.objects.filter(user=request.user).first()
    if existing_bb:
        messages.info(request, 'Your account already has a blood bank registration.')
        return redirect('blood_bank_status')

    if HospitalProfile.objects.filter(user=request.user).exists():
        messages.warning(
            request,
            'This account is already registered as a hospital. Use a separate account for an independent licensed blood bank.',
        )
        return redirect('hospital_status')

    if request.method == 'POST':
        form = BloodBankRegistrationForm(request.POST, request.FILES)
        if form.is_valid():
            try:
                blood_bank = form.save(commit=False)
                blood_bank.user = request.user
                blood_bank.verification_status = 'Pending'
                blood_bank.rejection_reason = ''
                blood_bank.verified_by = None
                blood_bank.verified_at = None
                blood_bank.save()
            except IntegrityError:
                messages.error(
                    request,
                    'A blood bank with these details or account already exists. Please verify your information.',
                )
            else:
                notify_super_admins(
                    notification_type='organization_registration',
                    title='New Blood Bank Registration Pending',
                    message=f'{blood_bank.blood_bank_name} ({blood_bank.license_number}, {blood_bank.city}) submitted a license registration for approval.',
                    link_url=reverse('admin_organizations'),
                )
                messages.success(
                    request,
                    'Blood bank registration submitted! Status is Pending review by a super administrator.',
                )
                return redirect('blood_bank_status')
        else:
            messages.error(request, 'Please correct the errors below before submitting.')
    else:
        form = BloodBankRegistrationForm(initial={'official_email': request.user.email})

    return render(request, 'organizations/blood_bank_register.html', {'form': form})


@login_required
def blood_bank_status_view(request):
    """Show verification status strictly to the blood bank owner."""
    blood_bank = BloodBankProfile.objects.filter(user=request.user).first()
    if not blood_bank:
        messages.info(request, 'Submit a licensed blood bank registration to track its verification status.')
        return redirect('blood_bank_register')
    return render(request, 'organizations/status.html', {
        'org': blood_bank,
        'org_type_label': 'Independent Licensed Blood Bank',
        'org_name': blood_bank.blood_bank_name,
        'org_identifier_label': 'License Number',
        'org_identifier_value': blood_bank.license_number,
        'dashboard_url_name': 'blood_bank_dashboard',
    })


@approved_blood_bank_required
def blood_bank_dashboard_view(request):
    """Dedicated dashboard for an approved Independent Licensed Blood Bank — real DB stats only."""
    blood_bank = request.blood_bank_profile

    my_requests = BloodRequest.objects.filter(requester=request.user).only(
        'id',
        'request_id',
        'patient_name',
        'blood_group',
        'blood_component',
        'urgency',
        'units_required',
        'required_date',
        'status',
        'created_at',
    )
    contact_requests = ContactRequest.objects.filter(requester=request.user).select_related('donor').only(
        'id',
        'request_id',
        'patient_name',
        'required_blood_group',
        'city',
        'status',
        'created_at',
        'donor__id',
        'donor__full_name',
        'donor__blood_group',
        'donor__city',
        'donor__state',
    )
    donations = DonationRecord.objects.filter(recorded_by=request.user).select_related('donor').only(
        'id',
        'blood_component',
        'donation_date',
        'hospital_or_centre',
        'units_donated',
        'status',
        'verification_status',
        'created_at',
        'donor__id',
        'donor__full_name',
        'donor__blood_group',
        'donor__city',
    )

    # Real verified & available donor counts by blood group (never fabricated blood-bag stock)
    raw_counts = {
        row['blood_group']: row['total']
        for row in DonorProfile.objects.filter(is_verified=True, is_available=True)
        .values('blood_group')
        .annotate(total=Count('id'))
    }
    donor_availability_by_group = [
        {
            'blood_group': bg,
            'donor_count': raw_counts.get(bg, 0),
        }
        for bg, _label in DonorProfile.BLOOD_GROUP_CHOICES
    ]

    completed_units = (
        donations.filter(status='Completed').aggregate(total=Sum('units_donated'))['total'] or 0
    )

    today = timezone.localdate()
    bb_inventory = BloodInventory.objects.filter(blood_bank=blood_bank)
    inventory_total_units = (
        bb_inventory.filter(status='Available', expiry_date__gte=today)
        .aggregate(total=Sum('available_units'))['total'] or 0
    )
    inventory_last_updated = bb_inventory.aggregate(last=Max('updated_at'))['last']

    donation_form, prefilled_contact_request = _build_prefilled_donation_form(request, BloodBankDonationForm)

    context = {
        'blood_bank': blood_bank,
        'blood_requests': my_requests,
        'contact_requests': contact_requests,
        'donations': donations,
        'donation_form': donation_form,
        'prefilled_contact_request': prefilled_contact_request,
        'donor_availability_by_group': donor_availability_by_group,
        'total_available_donors': sum(item['donor_count'] for item in donor_availability_by_group),
        'inventory_total_units': inventory_total_units,
        'inventory_last_updated': inventory_last_updated,
        'total_requests': my_requests.count(),
        'pending_requests': my_requests.filter(status='Pending').count(),
        'completed_requests': my_requests.filter(status='Completed').count(),
        'total_contact_requests': contact_requests.count(),
        'accepted_contact_requests': contact_requests.filter(status='Accepted').count(),
        'total_donations': donations.count(),
        'completed_donations': donations.filter(status='Completed').count(),
        'completed_units': completed_units,
        'donation_status_choices': DonationRecord.STATUS_CHOICES,
    }
    return render(request, 'organizations/blood_bank_dashboard.html', context)


@approved_blood_bank_required
@require_POST
def blood_bank_donation_create_view(request):
    """Allow an approved blood bank to record a real donation owned by its account."""
    blood_bank = request.blood_bank_profile
    form = BloodBankDonationForm(request.POST, user=request.user)
    if form.is_valid():
        try:
            with transaction.atomic():
                record = form.save(commit=False)
                record.recorded_by = request.user
                record.hospital_or_centre = blood_bank.blood_bank_name
                record.verification_status = 'Pending'
                record.save()
        except IntegrityError:
            messages.error(request, 'Duplicate donation record for this donor, date, component, and blood bank.')
        else:
            DonationAuditLog.objects.create(
                donation=record,
                action='Created',
                performed_by=request.user,
                details=f'Recorded by blood bank {blood_bank.blood_bank_name}',
            )
            create_notification(
                recipient=record.donor.user,
                notification_type='donation_update',
                title=f'Donation Record Added ({record.status})',
                message=(
                    f'A {record.blood_component} donation record at {blood_bank.blood_bank_name} on '
                    f'{record.donation_date.strftime("%d %b %Y")} was logged with status {record.status}.'
                ),
                link_url=reverse('donation_history'),
            )
            messages.success(request, f'Donation record for {record.donor.full_name} saved ({record.status}).')
    else:
        first_err = next(iter(form.errors.values()))[0] if form.errors else 'Invalid donation record details.'
        messages.error(request, f'Could not save donation record: {first_err}')
    return redirect('blood_bank_dashboard')


@approved_blood_bank_required
@require_POST
def blood_bank_donation_status_view(request, pk):
    """Allow an approved blood bank to update status of ONLY its own donation records."""
    record = get_object_or_404(
        DonationRecord.objects.select_related('donor', 'donor__user'),
        pk=pk,
        recorded_by=request.user,
    )
    new_status = request.POST.get('status', '').strip()
    valid_statuses = {choice[0] for choice in DonationRecord.STATUS_CHOICES}

    if new_status not in valid_statuses:
        messages.error(request, 'Invalid donation status.')
        return redirect('blood_bank_dashboard')

    if new_status == 'Completed' and record.donation_date > timezone.localdate():
        messages.error(request, 'Future-dated donations cannot be marked Completed.')
        return redirect('blood_bank_dashboard')

    old_status = record.status
    record.status = new_status
    record.save()
    DonationAuditLog.objects.create(
        donation=record,
        action='Status Changed',
        performed_by=request.user,
        details=f'{old_status} -> {new_status}',
    )
    create_notification(
        recipient=record.donor.user,
        notification_type='donation_update',
        title=f'Donation Status Updated: {new_status}',
        message=(
            f'Your donation record at {record.hospital_or_centre} '
            f'({record.donation_date.strftime("%d %b %Y")}) is now {new_status}.'
        ),
        link_url=reverse('donation_history'),
    )
    messages.success(request, f'Donation record updated to {new_status}.')
    return redirect('blood_bank_dashboard')


@approved_blood_bank_required
@require_POST
def blood_bank_donation_verify_view(request, pk):
    """Allow an approved blood bank to verify/reject ONLY its own recorded donations."""
    record = get_object_or_404(
        DonationRecord.objects.select_related('donor', 'donor__user'),
        pk=pk,
        recorded_by=request.user,
    )
    return _apply_donation_verification(request, record, 'blood_bank_dashboard')


@approved_blood_bank_required
def blood_bank_profile_manage_view(request):
    """Allow an approved blood bank to edit safe contact/address/registration details only."""
    blood_bank = request.blood_bank_profile
    if request.method == 'POST':
        form = BloodBankProfileUpdateForm(request.POST, instance=blood_bank)
        if form.is_valid():
            form.save()
            messages.success(request, 'Blood bank profile updated successfully.')
            return redirect('blood_bank_profile_manage')
        messages.error(request, 'Please correct the errors below.')
    else:
        form = BloodBankProfileUpdateForm(instance=blood_bank)

    return render(request, 'organizations/blood_bank_profile_edit.html', {
        'blood_bank': blood_bank,
        'form': form,
    })


@admin_required
def admin_organizations_view(request):
    """Admin management console for Hospitals and Independent Licensed Blood Banks."""
    status_filter = request.GET.get('status', '').strip()
    query = request.GET.get('q', '').strip()

    hospitals = HospitalProfile.objects.select_related('user', 'verified_by')
    blood_banks = BloodBankProfile.objects.select_related('user', 'verified_by')

    valid_statuses = {'Pending', 'Approved', 'Rejected'}
    if status_filter in valid_statuses:
        hospitals = hospitals.filter(verification_status=status_filter)
        blood_banks = blood_banks.filter(verification_status=status_filter)

    if query:
        hospitals = hospitals.filter(
            Q(hospital_name__icontains=query)
            | Q(registration_number__icontains=query)
            | Q(city__icontains=query)
            | Q(official_email__icontains=query)
        )
        blood_banks = blood_banks.filter(
            Q(blood_bank_name__icontains=query)
            | Q(license_number__icontains=query)
            | Q(city__icontains=query)
            | Q(official_email__icontains=query)
        )

    return render(request, 'admin_dashboard/organizations.html', {
        'hospitals': hospitals,
        'blood_banks': blood_banks,
        'query': query,
        'selected_status': status_filter,
        'status_choices': ['Pending', 'Approved', 'Rejected'],
    })


@super_admin_required
@require_POST
def admin_organization_verify_view(request, org_type, pk):
    """Only super administrators can approve or reject hospitals and blood banks."""
    model, name_field, _doc_field, status_url_name, type_label = _resolve_organization_model(org_type)
    org = get_object_or_404(model.objects.select_related('user'), pk=pk)

    action = request.POST.get('action', '').strip().lower()
    reason = request.POST.get('rejection_reason', '').strip()

    if action == 'approve':
        org.verification_status = 'Approved'
        org.rejection_reason = ''
        org.verified_by = request.user
        org.verified_at = timezone.now()
        org.save(update_fields=['verification_status', 'rejection_reason', 'verified_by', 'verified_at', 'updated_at'])
        create_notification(
            recipient=org.user,
            notification_type='organization_verification',
            title=f'{type_label} Registration Approved',
            message=f'Your registration for {getattr(org, name_field)} has been approved. Your organization dashboard is now active.',
            link_url=reverse(status_url_name),
        )
        messages.success(request, f'{getattr(org, name_field)} has been Approved.')
    elif action == 'reject':
        org.verification_status = 'Rejected'
        org.rejection_reason = reason
        org.verified_by = request.user
        org.verified_at = timezone.now()
        org.save(update_fields=['verification_status', 'rejection_reason', 'verified_by', 'verified_at', 'updated_at'])
        note_suffix = f' Reason: {reason}' if reason else ''
        create_notification(
            recipient=org.user,
            notification_type='organization_verification',
            title=f'{type_label} Registration Rejected',
            message=f'Your registration for {getattr(org, name_field)} was rejected by a super administrator.{note_suffix}',
            link_url=reverse(status_url_name),
        )
        messages.warning(request, f'{getattr(org, name_field)} has been Rejected.')
    else:
        messages.error(request, 'Invalid verification action.')

    return redirect('admin_organizations')


@super_admin_required
def admin_organization_document_view(request, org_type, pk):
    """Stream private organization verification documents exclusively to super administrators."""
    model, _name_field, doc_field, _status_url_name, _type_label = _resolve_organization_model(org_type)
    org = get_object_or_404(model, pk=pk)
    file_field = getattr(org, doc_field)

    if not file_field or not file_field.name:
        raise Http404('Document not found.')

    private_root = get_private_media_root().resolve()
    try:
        file_path = Path(file_field.path).resolve()
        file_path.relative_to(private_root)
    except (ValueError, NotImplementedError, OSError):
        raise Http404('Document path is invalid.')

    if not file_path.is_file():
        raise Http404('Document file does not exist.')

    filename = os.path.basename(file_path.name)
    response = FileResponse(open(file_path, 'rb'), as_attachment=True, filename=filename)
    response['X-Content-Type-Options'] = 'nosniff'
    response['Cache-Control'] = 'no-store'
    return response


# =========================================================================
# STAGE 6: BLOOD INVENTORY MANAGEMENT (APPROVED BLOOD BANKS & SUPER ADMIN)
# =========================================================================

def _compute_inventory_summary(items_qs):
    """Compute honest, non-expired blood inventory metrics from real DB records."""
    today = timezone.localdate()
    soon_cutoff = today + timedelta(days=EXPIRING_SOON_DAYS)

    group_totals = {bg: 0 for bg, _label in DonorProfile.BLOOD_GROUP_CHOICES}
    component_totals = {comp: 0 for comp, _label in BloodRequest.COMPONENT_CHOICES}

    total_available_units = 0
    expired_entries_count = 0
    expiring_soon_count = 0
    low_stock_entries_count = 0

    for item in items_qs:
        if item.expiry_date < today or item.status == 'Expired':
            expired_entries_count += 1
            continue
        if item.status == 'Available' and item.available_units > 0:
            total_available_units += item.available_units
            group_totals[item.blood_group] = group_totals.get(item.blood_group, 0) + item.available_units
            component_totals[item.blood_component] = component_totals.get(item.blood_component, 0) + item.available_units
            if item.available_units <= LOW_STOCK_THRESHOLD:
                low_stock_entries_count += 1
            if item.expiry_date <= soon_cutoff:
                expiring_soon_count += 1

    blood_group_summary = []
    out_of_stock_groups_count = 0
    for bg, _label in DonorProfile.BLOOD_GROUP_CHOICES:
        units = group_totals[bg]
        if units == 0:
            state = 'Out of Stock'
            badge_class = 'bg-secondary-subtle text-secondary'
            out_of_stock_groups_count += 1
        elif units <= LOW_STOCK_THRESHOLD:
            state = 'Low Stock'
            badge_class = 'bg-warning-subtle text-warning-emphasis'
        else:
            state = 'In Stock'
            badge_class = 'bg-success-subtle text-success'
        blood_group_summary.append({
            'blood_group': bg,
            'units': units,
            'state': state,
            'badge_class': badge_class,
        })

    component_summary = [
        {'component': comp, 'units': units}
        for comp, units in component_totals.items()
    ]

    last_updated_at = items_qs.aggregate(last=Max('updated_at'))['last']

    return {
        'total_available_units': total_available_units,
        'blood_group_summary': blood_group_summary,
        'component_summary': component_summary,
        'expired_entries_count': expired_entries_count,
        'expiring_soon_count': expiring_soon_count,
        'low_stock_entries_count': low_stock_entries_count,
        'out_of_stock_groups_count': out_of_stock_groups_count,
        'last_updated_at': last_updated_at,
        'low_stock_threshold': LOW_STOCK_THRESHOLD,
        'expiring_soon_days': EXPIRING_SOON_DAYS,
    }


@approved_blood_bank_required
def blood_bank_inventory_view(request):
    """Inventory dashboard strictly for the logged-in approved Blood Bank."""
    blood_bank = request.blood_bank_profile
    today = timezone.localdate()
    soon_cutoff = today + timedelta(days=EXPIRING_SOON_DAYS)

    all_items = BloodInventory.objects.filter(blood_bank=blood_bank)
    summary = _compute_inventory_summary(all_items)

    # GET filtering
    selected_group = request.GET.get('blood_group', '').strip()
    selected_component = request.GET.get('blood_component', '').strip()
    selected_state = request.GET.get('stock_state', '').strip()

    valid_groups = {bg for bg, _l in DonorProfile.BLOOD_GROUP_CHOICES}
    valid_components = {c for c, _l in BloodRequest.COMPONENT_CHOICES}

    items = all_items
    if selected_group in valid_groups:
        items = items.filter(blood_group=selected_group)
    else:
        selected_group = ''

    if selected_component in valid_components:
        items = items.filter(blood_component=selected_component)
    else:
        selected_component = ''

    if selected_state == 'active':
        items = items.filter(status='Available', expiry_date__gte=today, available_units__gt=0)
    elif selected_state == 'low':
        items = items.filter(
            status='Available',
            expiry_date__gte=today,
            available_units__gt=0,
            available_units__lte=LOW_STOCK_THRESHOLD,
        )
    elif selected_state == 'expiring':
        items = items.filter(
            status='Available',
            available_units__gt=0,
            expiry_date__gte=today,
            expiry_date__lte=soon_cutoff,
        )
    elif selected_state == 'expired':
        items = items.filter(Q(expiry_date__lt=today) | Q(status='Expired'))
    elif selected_state == 'depleted':
        items = items.filter(available_units=0)
    else:
        selected_state = ''

    recent_logs = BloodInventoryLog.objects.filter(blood_bank=blood_bank).select_related('performed_by')[:10]

    context = {
        'blood_bank': blood_bank,
        'items': items,
        'inventory_form': BloodInventoryForm(is_create=True),
        'usage_form': BloodInventoryUsageForm(),
        'recent_logs': recent_logs,
        'blood_groups': DonorProfile.BLOOD_GROUP_CHOICES,
        'components': BloodRequest.COMPONENT_CHOICES,
        'selected_group': selected_group,
        'selected_component': selected_component,
        'selected_state': selected_state,
        **summary,
    }
    return render(request, 'organizations/blood_bank_inventory.html', context)


@approved_blood_bank_required
@require_POST
def blood_bank_inventory_create_view(request):
    """Add a new blood inventory entry owned by the logged-in approved Blood Bank."""
    blood_bank = request.blood_bank_profile
    form = BloodInventoryForm(request.POST, is_create=True)
    if form.is_valid():
        with transaction.atomic():
            item = form.save(commit=False)
            item.blood_bank = blood_bank
            item.save()
            BloodInventoryLog.objects.create(
                blood_bank=blood_bank,
                inventory_item=item,
                blood_group=item.blood_group,
                blood_component=item.blood_component,
                action='Added',
                units_changed=item.available_units,
                previous_units=0,
                new_units=item.available_units,
                reason=item.notes or 'Initial stock entry',
                performed_by=request.user,
            )
        messages.success(
            request,
            f'Added {item.available_units} unit(s) of {item.blood_group} ({item.blood_component}).',
        )
    else:
        first_err = next(iter(form.errors.values()))[0] if form.errors else 'Invalid inventory entry.'
        messages.error(request, f'Could not add inventory: {first_err}')
    return redirect('blood_bank_inventory')


@approved_blood_bank_required
def blood_bank_inventory_update_view(request, pk):
    """Edit an existing inventory entry strictly belonging to this Blood Bank."""
    blood_bank = request.blood_bank_profile
    item = get_object_or_404(BloodInventory, pk=pk, blood_bank=blood_bank)
    prev_units = item.available_units
    prev_status = item.status

    if request.method == 'POST':
        form = BloodInventoryForm(request.POST, instance=item, is_create=False)
        if form.is_valid():
            with transaction.atomic():
                updated = form.save(commit=False)
                if updated.available_units == 0 and updated.status == 'Available':
                    updated.status = 'Depleted'
                updated.save()
                delta = updated.available_units - prev_units
                action = 'Expired' if (updated.status == 'Expired' and prev_status != 'Expired') else 'Updated'
                BloodInventoryLog.objects.create(
                    blood_bank=blood_bank,
                    inventory_item=updated,
                    blood_group=updated.blood_group,
                    blood_component=updated.blood_component,
                    action=action,
                    units_changed=delta,
                    previous_units=prev_units,
                    new_units=updated.available_units,
                    reason=updated.notes or f'Status: {updated.status}',
                    performed_by=request.user,
                )
            messages.success(request, f'Inventory entry ({updated.blood_group} {updated.blood_component}) updated.')
            return redirect('blood_bank_inventory')
        messages.error(request, 'Please correct the errors below.')
    else:
        form = BloodInventoryForm(instance=item, is_create=False)

    return render(request, 'organizations/blood_bank_inventory_edit.html', {
        'blood_bank': blood_bank,
        'item': item,
        'form': form,
    })


@approved_blood_bank_required
@require_POST
def blood_bank_inventory_use_view(request, pk):
    """Record stock usage atomically, preventing negative stock and expired/quarantined usage."""
    blood_bank = request.blood_bank_profile
    form = BloodInventoryUsageForm(request.POST)
    if not form.is_valid():
        first_err = next(iter(form.errors.values()))[0] if form.errors else 'Invalid usage details.'
        messages.error(request, first_err)
        return redirect('blood_bank_inventory')

    units_used = form.cleaned_data['units_used']
    reason = form.cleaned_data['reason']

    with transaction.atomic():
        item = get_object_or_404(
            BloodInventory.objects.select_for_update(),
            pk=pk,
            blood_bank=blood_bank,
        )
        if item.is_expired:
            messages.error(request, 'Expired stock cannot be marked as used. Remove or mark it expired instead.')
            return redirect('blood_bank_inventory')
        if item.status != 'Available':
            messages.error(request, f'Stock with status "{item.status}" cannot be issued as available usage.')
            return redirect('blood_bank_inventory')
        if units_used > item.available_units:
            messages.error(
                request,
                f'Cannot use {units_used} unit(s); only {item.available_units} unit(s) available (negative stock blocked).',
            )
            return redirect('blood_bank_inventory')

        prev_units = item.available_units
        item.available_units = prev_units - units_used
        if item.available_units == 0:
            item.status = 'Depleted'
        item.save(update_fields=['available_units', 'status', 'updated_at'])

        BloodInventoryLog.objects.create(
            blood_bank=blood_bank,
            inventory_item=item,
            blood_group=item.blood_group,
            blood_component=item.blood_component,
            action='Used',
            units_changed=-units_used,
            previous_units=prev_units,
            new_units=item.available_units,
            reason=reason,
            performed_by=request.user,
        )

    messages.success(request, f'Recorded usage of {units_used} unit(s) ({item.blood_group} {item.blood_component}).')
    return redirect('blood_bank_inventory')


@approved_blood_bank_required
@require_POST
def blood_bank_inventory_delete_view(request, pk):
    """Remove an incorrect or expired entry while preserving an immutable history log."""
    blood_bank = request.blood_bank_profile
    reason = request.POST.get('reason', '').strip() or 'Removed incorrect or expired entry'

    with transaction.atomic():
        item = get_object_or_404(BloodInventory, pk=pk, blood_bank=blood_bank)
        BloodInventoryLog.objects.create(
            blood_bank=blood_bank,
            inventory_item=None,
            blood_group=item.blood_group,
            blood_component=item.blood_component,
            action='Removed',
            units_changed=-item.available_units,
            previous_units=item.available_units,
            new_units=0,
            reason=reason[:255],
            performed_by=request.user,
        )
        label = f'{item.blood_group} {item.blood_component}'
        item.delete()

    messages.warning(request, f'Removed inventory entry ({label}). Action logged in inventory history.')
    return redirect('blood_bank_inventory')


@approved_blood_bank_required
def blood_bank_inventory_history_view(request):
    """Complete immutable transaction history strictly belonging to this Blood Bank."""
    blood_bank = request.blood_bank_profile
    logs = BloodInventoryLog.objects.filter(blood_bank=blood_bank).select_related('performed_by')
    paginator = Paginator(logs, 25)
    page_obj = paginator.get_page(request.GET.get('page'))
    return render(request, 'organizations/blood_bank_inventory_history.html', {
        'blood_bank': blood_bank,
        'logs': page_obj,
        'page_obj': page_obj,
    })


@super_admin_required
def admin_inventory_view(request):
    """Super-admin monitoring view across all blood bank inventory records and logs."""
    blood_group = request.GET.get('blood_group', '').strip()
    blood_component = request.GET.get('blood_component', '').strip()
    blood_bank_id = request.GET.get('blood_bank', '').strip()

    items = BloodInventory.objects.select_related('blood_bank')
    logs = BloodInventoryLog.objects.select_related('blood_bank', 'performed_by')[:25]

    if blood_group:
        items = items.filter(blood_group=blood_group)
    if blood_component:
        items = items.filter(blood_component=blood_component)
    if blood_bank_id.isdigit():
        items = items.filter(blood_bank_id=int(blood_bank_id))

    summary = _compute_inventory_summary(items)
    return render(request, 'admin_dashboard/inventory.html', {
        'items': items,
        'logs': logs,
        'blood_banks': BloodBankProfile.objects.order_by('blood_bank_name'),
        'blood_groups': DonorProfile.BLOOD_GROUP_CHOICES,
        'components': BloodRequest.COMPONENT_CHOICES,
        'selected_group': blood_group,
        'selected_component': blood_component,
        'selected_blood_bank': blood_bank_id,
        **summary,
    })


# =========================================================================
# STAGE 9: PDF DONATION CERTIFICATES & PUBLIC VERIFICATION
# =========================================================================

def _user_can_access_donation_certificate(user, record):
    """
    Authorize PDF certificate access:
      - Superadmins can access all verified certificates.
      - Donors can access certificates for their own verified donations.
      - Approved Hospital / Blood Bank staff can access ONLY records they recorded.
    """
    if not user.is_authenticated:
        return False
    if user.is_superuser:
        return True
    if record.donor.user_id == user.id:
        return True
    if record.recorded_by_id == user.id:
        has_approved_hosp = HospitalProfile.objects.filter(
            user=user, verification_status='Approved',
        ).exists()
        has_approved_bb = BloodBankProfile.objects.filter(
            user=user, verification_status='Approved',
        ).exists()
        return has_approved_hosp or has_approved_bb
    return False


@login_required
def donation_certificate_download_view(request, pk):
    """Generate and download a PDF donation certificate on demand for verified records only."""
    record = get_object_or_404(
        DonationRecord.objects.select_related('donor', 'donor__user', 'verified_by'),
        pk=pk,
    )

    if not _user_can_access_donation_certificate(request.user, record):
        return render(request, '403.html', status=403)

    if record.verification_status != 'Verified' or record.status == 'Cancelled':
        messages.error(request, 'Certificates can only be downloaded for non-cancelled verified donation records.')
        return render(request, '403.html', status=403)

    record = issue_certificate_number(record.pk)
    pdf_bytes = generate_donation_certificate_pdf(record)
    filename = safe_certificate_filename(record.certificate_number)

    response = HttpResponse(pdf_bytes, content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    response['X-Content-Type-Options'] = 'nosniff'
    response['Cache-Control'] = 'no-store'
    return response


def certificate_verify_view(request):
    """
    Public certificate verification page.

    Never exposes donor phone number, email, address, medical history, internal DB IDs,
    or unauthenticated PDF downloads.
    """
    raw_query = request.GET.get('certificate_number', '').strip().upper()
    searched = bool(raw_query)
    result = None

    if searched and len(raw_query) <= 24:
        record = (
            DonationRecord.objects.select_related('donor', 'verified_by')
            .filter(certificate_number__iexact=raw_query, verification_status='Verified')
            .exclude(status='Cancelled')
            .first()
        )
        if record:
            result = {
                'certificate_number': record.certificate_number,
                'masked_donor_name': mask_donor_name(record.donor.full_name),
                'blood_group': record.donor.blood_group,
                'blood_component': record.blood_component,
                'donation_date': record.donation_date,
                'issuing_organization': get_authorized_organization_name(record),
                'issued_at': record.certificate_issued_at,
                'status': 'Valid & Verified',
            }

    return render(request, 'donors/certificate_verify.html', {
        'certificate_number': raw_query,
        'searched': searched,
        'result': result,
    })


# =========================================================================
# STAGE 10: SUPER ADMIN ANALYTICS DASHBOARD & CSV EXPORT
# =========================================================================

@super_admin_required
def admin_analytics_view(request):
    """System-wide real-time analytics dashboard strictly restricted to superadmins."""
    period, start_date, end_date, range_label = resolve_date_range(
        period=request.GET.get('period', '12m'),
        start_str=request.GET.get('start', ''),
        end_str=request.GET.get('end', ''),
    )
    data = build_admin_analytics(
        start_date=start_date,
        end_date=end_date,
        org_page=request.GET.get('org_page', 1),
        city_page=request.GET.get('city_page', 1),
    )

    query_params = request.GET.copy()
    query_params.pop('org_page', None)
    query_params.pop('city_page', None)

    context = {
        'period': period,
        'start_date': start_date,
        'end_date': end_date,
        'range_label': range_label,
        'filter_query': query_params.urlencode(),
        **data,
    }
    return render(request, 'admin_dashboard/analytics.html', context)


@super_admin_required
def admin_analytics_export_csv_view(request):
    """
    Export aggregate analytics reports as CSV (strictly superadmin only).

    Never exports private medical details, donor/patient names, emails, phones,
    passwords, or sensitive personal information.
    """
    report = request.GET.get('report', 'summary').strip().lower()
    period, start_date, end_date, range_label = resolve_date_range(
        period=request.GET.get('period', '12m'),
        start_str=request.GET.get('start', ''),
        end_str=request.GET.get('end', ''),
    )
    data = build_admin_analytics(start_date=start_date, end_date=end_date)

    allowed_reports = {'summary', 'blood_groups', 'monthly', 'inventory', 'cities', 'organizations'}
    if report not in allowed_reports:
        report = 'summary'

    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="bloodconnect_analytics_{report}_{period}.csv"'
    response['X-Content-Type-Options'] = 'nosniff'
    response['Cache-Control'] = 'no-store'

    writer = csv.writer(response)
    if report == 'summary':
        writer.writerow(['Metric', 'Value', 'Date Range'])
        for key, value in data['summary'].items():
            writer.writerow([sanitize_csv_cell(key.replace('_', ' ').title()), sanitize_csv_cell(value), sanitize_csv_cell(range_label)])
    elif report == 'blood_groups':
        writer.writerow(['Blood Group', 'Total Donors', 'Available Donors', 'Pending Requests', 'Range Demand Requests', 'Approved Inventory Units'])
        for row in data['blood_group_rows']:
            writer.writerow([
                sanitize_csv_cell(row['blood_group']),
                row['total_donors'],
                row['available_donors'],
                row['pending_requests'],
                row['demand_requests'],
                row['inventory_units'],
            ])
    elif report == 'monthly':
        writer.writerow(['Month', 'Donor Registrations', 'Blood Requests', 'Fulfilled Requests', 'Verified Donations'])
        for row in data['monthly_rows']:
            writer.writerow([
                sanitize_csv_cell(row['month_key']),
                row['donor_registrations'],
                row['blood_requests'],
                row['fulfilled_requests'],
                row['successful_donations'],
            ])
    elif report == 'inventory':
        writer.writerow(['Blood Group', 'Available Units (Approved Banks, Non-Expired)'])
        for row in data['inventory_by_group']:
            writer.writerow([sanitize_csv_cell(row['blood_group']), row['units']])
        writer.writerow([])
        writer.writerow(['Component', 'Available Units (Approved Banks, Non-Expired)'])
        for row in data['inventory_by_component']:
            writer.writerow([sanitize_csv_cell(row['component']), row['units']])
    elif report == 'cities':
        writer.writerow(['City', 'State', 'Total Requests', 'Pending', 'Fulfilled', 'Emergency'])
        for row in data['city_demand_all']:
            writer.writerow([
                sanitize_csv_cell(row['city']),
                sanitize_csv_cell(row['state']),
                row['total_requests'],
                row['pending_requests'],
                row['fulfilled_requests'],
                row['emergency_requests'],
            ])
    elif report == 'organizations':
        writer.writerow(['Hospital / Blood Bank', 'Total Records', 'Verified Records', 'Pending Verification', 'Verified Units'])
        for row in data['org_donations_all']:
            writer.writerow([
                sanitize_csv_cell(row['hospital_or_centre']),
                row['total_records'],
                row['verified_records'],
                row['pending_records'],
                row['verified_units'] or 0,
            ])

    return response
