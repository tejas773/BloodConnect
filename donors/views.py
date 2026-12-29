from functools import wraps

from django.contrib import messages
from django.contrib.auth import login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.db import IntegrityError
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from .forms import (
    BloodRequestForm,
    ContactRequestForm,
    DonationRecordForm,
    DonorProfileForm,
    DonorSearchForm,
    UserLoginForm,
    UserProfileUpdateForm,
    UserRegistrationForm,
)
from .models import BloodRequest, ContactRequest, DonationRecord, DonorProfile, Notification
from .notifications import create_notification, notify_admins


def admin_required(view_func):
    """Require an authenticated staff/admin user; return 403 otherwise."""
    @wraps(view_func)
    @login_required
    def _wrapped(request, *args, **kwargs):
        if not request.user.is_staff:
            return render(request, '403.html', status=403)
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

    context = {
        'donor_profile': donor_profile,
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
    """Search and filter verified & available donors without exposing private contact data."""
    # Only select public-safe fields (never fetch phone_number or user.email for public cards)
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
                donors = DonorProfile.objects.none()
                unavailable_notice = True
            else:
                donors = base_queryset
                if blood_group:
                    donors = donors.filter(blood_group=blood_group)
                if city:
                    donors = donors.filter(city__icontains=city)
                if state:
                    donors = donors.filter(state__icontains=state)
        else:
            donors = DonorProfile.objects.none()
            has_filters = True
    else:
        form = DonorSearchForm(initial={'availability': 'available'})
        donors = base_queryset

    context = {
        'form': form,
        'donors': donors,
        'result_count': donors.count(),
        'has_filters': has_filters,
        'unavailable_notice': unavailable_notice,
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
                title=f'New Blood Request ({blood_req.request_id})',
                message=f'{blood_req.patient_name} needs {blood_req.units_required} unit(s) of {blood_req.blood_group} at {blood_req.hospital_name}, {blood_req.city}.',
                link_url=reverse('admin_blood_requests'),
            )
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
        create_notification(
            recipient=contact_req.requester,
            notification_type='contact_request_accepted',
            title=f'Contact Request Accepted ({contact_req.request_id})',
            message=f'{contact_req.donor.full_name} accepted your request. You can now view shared contact details safely.',
            link_url=reverse('contact_request_detail', args=[contact_req.pk]),
        )
        messages.success(
            request,
            f'You accepted request {contact_req.request_id}. Contact details are now securely shared with the requester.',
        )
    elif action == 'reject':
        contact_req.status = 'Rejected'
        contact_req.responded_at = timezone.now()
        contact_req.save(update_fields=['status', 'responded_at'])
        create_notification(
            recipient=contact_req.requester,
            notification_type='contact_request_rejected',
            title=f'Contact Request Rejected ({contact_req.request_id})',
            message=f'{contact_req.donor.full_name} declined your request. Please search for another available donor.',
            link_url=reverse('contact_request_detail', args=[contact_req.pk]),
        )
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
    """Display the logged-in donor's own recorded blood donation history."""
    donor_profile = DonorProfile.objects.filter(user=request.user).first()
    if donor_profile:
        donations = DonationRecord.objects.filter(donor=donor_profile).select_related('donor', 'blood_request')
        completed_count = donations.filter(status='Completed').count()
        total_units = sum(d.units_donated for d in donations.filter(status='Completed'))
    else:
        donations = DonationRecord.objects.none()
        completed_count = 0
        total_units = 0

    return render(request, 'donors/donation_history.html', {
        'donor_profile': donor_profile,
        'donations': donations,
        'completed_count': completed_count,
        'total_units': total_units,
    })


# =========================================================================
# PHASE 7: IN-APP NOTIFICATION SYSTEM
# =========================================================================

@login_required
def notifications_list_view(request):
    """List all notifications strictly belonging to the logged-in user."""
    notifications = Notification.objects.filter(recipient=request.user)
    unread_count = notifications.filter(is_read=False).count()
    return render(request, 'notifications/list.html', {
        'notifications': notifications,
        'unread_count': unread_count,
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
        create_notification(
            recipient=blood_req.requester,
            notification_type='blood_request_status',
            title=f'Blood Request {blood_req.request_id} Updated',
            message=f'Your blood request for {blood_req.patient_name} changed from {old_status} to {new_status}.',
            link_url=reverse('blood_request_detail', args=[blood_req.pk]),
        )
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


@admin_required
def admin_donations_view(request):
    """Record new donation records and manage existing donation history."""
    if request.method == 'POST':
        form = DonationRecordForm(request.POST)
        if form.is_valid():
            record = form.save(commit=False)
            record.recorded_by = request.user
            record.save()
            create_notification(
                recipient=record.donor.user,
                notification_type='donation_update',
                title=f'Donation Record Added ({record.status})',
                message=f'A donation record at {record.hospital_or_centre} on {record.donation_date.strftime("%d %b %Y")} has been logged with status {record.status}.',
                link_url=reverse('donation_history'),
            )
            messages.success(request, f'Donation record for {record.donor.full_name} saved ({record.status}).')
            return redirect('admin_donations')
        messages.error(request, 'Please fix the errors in the donation record form.')
    else:
        form = DonationRecordForm()

    query = request.GET.get('q', '').strip()
    status = request.GET.get('status', '').strip()
    donations = DonationRecord.objects.select_related('donor', 'blood_request', 'recorded_by')
    if query:
        donations = donations.filter(
            Q(donor__full_name__icontains=query)
            | Q(hospital_or_centre__icontains=query)
        )
    if status:
        donations = donations.filter(status=status)

    return render(request, 'admin_dashboard/donations.html', {
        'form': form,
        'donations': donations,
        'status_choices': DonationRecord.STATUS_CHOICES,
        'query': query,
        'selected_status': status,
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

    record.status = new_status
    record.save()  # Triggers last_donation_date sync if Completed
    create_notification(
        recipient=record.donor.user,
        notification_type='donation_update',
        title=f'Donation Status Updated: {new_status}',
        message=f'Your donation record at {record.hospital_or_centre} ({record.donation_date.strftime("%d %b %Y")}) is now {new_status}.',
        link_url=reverse('donation_history'),
    )
    messages.success(request, f'Donation record marked as {new_status}.')
    return redirect('admin_donations')
