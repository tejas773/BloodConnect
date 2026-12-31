from datetime import timedelta
import shutil
import tempfile
from unittest.mock import patch

from django.contrib.admin.sites import site as admin_site
from django.contrib.auth.models import User
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.signals import request_finished
from django.db import close_old_connections
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .analytics import resolve_date_range, sanitize_csv_cell
from .certificates import issue_certificate_number, mask_donor_name
from .matching import match_and_rank_donors
from .models import (
    BloodBankProfile,
    BloodInventory,
    BloodInventoryLog,
    BloodRequest,
    CertificateSequence,
    ContactRequest,
    DonationAuditLog,
    DonationRecord,
    DonorProfile,
    HospitalProfile,
    Notification,
)
from .notifications import (
    create_notification_once,
    send_emergency_blood_alerts,
    send_upcoming_donation_reminders,
)


class AuthAndDonorTests(TestCase):
    """Comprehensive tests for authentication, security, and donor profiles."""

    def setUp(self):
        self.user_data = {
            'username': 'aarav',
            'first_name': 'Aarav',
            'last_name': 'Sharma',
            'email': 'aarav@example.com',
            'password1': 'SafePass123!',
            'password2': 'SafePass123!',
        }
        self.donor_data = {
            'full_name': 'Aarav Sharma',
            'age': 24,
            'blood_group': 'O-',
            'phone_number': '+91 98765 43210',
            'city': 'New Delhi',
            'state': 'Delhi',
            'last_donation_date': (timezone.localdate() - timedelta(days=120)).isoformat(),
            'is_available': 'on',
        }

    def test_homepage_still_works(self):
        response = self.client.get(reverse('home'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Donate Blood,')
        self.assertContains(response, 'All Eight Blood Groups')

    def test_user_registration_and_hashed_password(self):
        response = self.client.post(reverse('register'), self.user_data, follow=True)
        self.assertRedirects(response, reverse('login'))
        user = User.objects.get(username='aarav')
        self.assertEqual(user.email, 'aarav@example.com')
        self.assertNotEqual(user.password, 'SafePass123!')
        self.assertTrue(user.check_password('SafePass123!'))

    def test_duplicate_email_prevented_case_insensitive(self):
        self.client.post(reverse('register'), self.user_data)
        duplicate = self.user_data.copy()
        duplicate['username'] = 'aarav2'
        duplicate['email'] = 'AARAV@EXAMPLE.COM'
        response = self.client.post(reverse('register'), duplicate)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'already exists')
        self.assertEqual(User.objects.count(), 1)

    def test_password_mismatch_and_invalid_email_rejected(self):
        bad = self.user_data.copy()
        bad['email'] = 'not-an-email'
        bad['password2'] = 'DifferentPass123!'
        response = self.client.post(reverse('register'), bad)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(User.objects.count(), 0)

    def test_login_dashboard_and_post_logout(self):
        self.client.post(reverse('register'), self.user_data)
        response = self.client.post(reverse('login'), {
            'username': 'aarav',
            'password': 'SafePass123!',
        }, follow=True)
        self.assertRedirects(response, reverse('dashboard'))
        self.assertContains(response, 'Hello, Aarav!')

        # GET logout must be blocked (POST-only CSRF protection)
        self.assertEqual(self.client.get(reverse('logout')).status_code, 405)

        logout_resp = self.client.post(reverse('logout'), follow=True)
        self.assertRedirects(logout_resp, reverse('home'))

    def test_protected_pages_require_login(self):
        for route_name in ('dashboard', 'profile_manage', 'donor_register', 'donor_profile', 'donor_edit'):
            resp = self.client.get(reverse(route_name))
            self.assertEqual(resp.status_code, 302)
            self.assertIn(reverse('login'), resp['Location'])

    def test_account_profile_update_prevents_duplicate_email(self):
        User.objects.create_user(username='other', email='other@example.com', password='SafePass123!')
        user = User.objects.create_user(username='aarav', email='aarav@example.com', password='SafePass123!')
        self.client.force_login(user)

        # Taking another user's email must fail
        resp = self.client.post(reverse('profile_manage'), {
            'first_name': 'Aarav',
            'last_name': 'Verma',
            'email': 'other@example.com',
        })
        self.assertContains(resp, 'already used by another account')

        # Valid update succeeds
        resp = self.client.post(reverse('profile_manage'), {
            'first_name': 'Aarav',
            'last_name': 'Verma',
            'email': 'aarav.new@example.com',
        }, follow=True)
        self.assertRedirects(resp, reverse('profile_manage'))
        user.refresh_from_db()
        self.assertEqual(user.last_name, 'Verma')
        self.assertEqual(user.email, 'aarav.new@example.com')

    def test_donor_registration_validation_edit_and_security(self):
        user = User.objects.create_user(
            username='aarav',
            first_name='Aarav',
            last_name='Sharma',
            email='aarav@example.com',
            password='SafePass123!',
        )
        self.client.force_login(user)

        # Invalid age & future donation date rejected
        bad_donor = self.donor_data.copy()
        bad_donor['age'] = 15
        bad_donor['last_donation_date'] = (timezone.localdate() + timedelta(days=5)).isoformat()
        resp = self.client.post(reverse('donor_register'), bad_donor)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(DonorProfile.objects.count(), 0)

        # Attempt to self-verify via POST must be ignored
        payload = self.donor_data.copy()
        payload['is_verified'] = 'on'
        resp = self.client.post(reverse('donor_register'), payload, follow=True)
        self.assertRedirects(resp, reverse('donor_profile'))

        profile = DonorProfile.objects.get(user=user)
        self.assertEqual(profile.blood_group, 'O-')
        self.assertEqual(profile.phone_number, '+919876543210')
        self.assertTrue(profile.is_available)
        self.assertFalse(profile.is_verified)

        # Duplicate donor registration redirects to existing donor profile
        dup_resp = self.client.get(reverse('donor_register'), follow=True)
        self.assertRedirects(dup_resp, reverse('donor_profile'))
        self.assertEqual(DonorProfile.objects.count(), 1)

        # Edit donor profile (still cannot self-verify)
        edit_payload = payload.copy()
        edit_payload['city'] = 'Mumbai'
        edit_payload['state'] = 'Maharashtra'
        edit_payload['is_verified'] = 'on'
        edit_resp = self.client.post(reverse('donor_edit'), edit_payload, follow=True)
        self.assertRedirects(edit_resp, reverse('donor_profile'))
        profile.refresh_from_db()
        self.assertEqual(profile.city, 'Mumbai')
        self.assertFalse(profile.is_verified)

        # Toggle availability via POST
        self.client.post(reverse('donor_toggle_availability'), follow=True)
        profile.refresh_from_db()
        self.assertFalse(profile.is_available)

        # Regular user cannot access Django Admin verification page
        admin_resp = self.client.get('/admin/donors/donorprofile/')
        self.assertEqual(admin_resp.status_code, 302)
        self.assertIn('/admin/login/', admin_resp['Location'])

    def test_only_admin_can_verify_donor(self):
        admin_user = User.objects.create_superuser(username='admin', email='admin@example.com', password='AdminPass123!')
        user = User.objects.create_user(username='priya', email='priya@example.com', password='SafePass123!')
        profile = DonorProfile.objects.create(
            user=user,
            full_name='Priya Singh',
            age=26,
            blood_group='B+',
            phone_number='9876501234',
            city='Pune',
            state='Maharashtra',
        )
        self.client.force_login(admin_user)
        resp = self.client.post('/admin/donors/donorprofile/', {
            'action': 'mark_as_verified',
            '_selected_action': [profile.pk],
        }, follow=True)
        self.assertEqual(resp.status_code, 200)
        profile.refresh_from_db()
        self.assertTrue(profile.is_verified)


class DonorSearchTests(TestCase):
    """Tests for donor search, combined filters, privacy, and public profile access."""

    def setUp(self):
        # 1. Verified & Available - O- in New Delhi, Delhi
        u1 = User.objects.create_user(username='rohan', email='rohan.private@example.com', password='SafePass123!')
        self.donor_o_neg = DonorProfile.objects.create(
            user=u1,
            full_name='Rohan Verma',
            age=25,
            blood_group='O-',
            phone_number='9111111111',
            city='New Delhi',
            state='Delhi',
            is_available=True,
            is_verified=True,
        )

        # 2. Verified & Available - B+ in Mumbai, Maharashtra
        u2 = User.objects.create_user(username='neha', email='neha.private@example.com', password='SafePass123!')
        self.donor_b_pos = DonorProfile.objects.create(
            user=u2,
            full_name='Neha Kapoor',
            age=28,
            blood_group='B+',
            phone_number='9222222222',
            city='Mumbai',
            state='Maharashtra',
            is_available=True,
            is_verified=True,
        )

        # 3. Verified & Available - O- in Pune, Maharashtra
        u3 = User.objects.create_user(username='kabir', email='kabir.private@example.com', password='SafePass123!')
        self.donor_o_neg_pune = DonorProfile.objects.create(
            user=u3,
            full_name='Kabir Joshi',
            age=30,
            blood_group='O-',
            phone_number='9333333333',
            city='Pune',
            state='Maharashtra',
            is_available=True,
            is_verified=True,
        )

        # 4. Verified but UNAVAILABLE - should NEVER appear publicly
        u4 = User.objects.create_user(username='simran', email='simran.private@example.com', password='SafePass123!')
        self.donor_unavailable = DonorProfile.objects.create(
            user=u4,
            full_name='Simran Kaur',
            age=27,
            blood_group='O-',
            phone_number='9444444444',
            city='New Delhi',
            state='Delhi',
            is_available=False,
            is_verified=True,
        )

        # 5. Available but UNVERIFIED - should NEVER appear publicly
        u5 = User.objects.create_user(username='vikram', email='vikram.private@example.com', password='SafePass123!')
        self.donor_unverified = DonorProfile.objects.create(
            user=u5,
            full_name='Vikram Rao',
            age=29,
            blood_group='B+',
            phone_number='9555555555',
            city='Mumbai',
            state='Maharashtra',
            is_available=True,
            is_verified=False,
        )

    def test_default_search_shows_only_verified_and_available_and_hides_private_info(self):
        resp = self.client.get(reverse('donor_search'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Rohan Verma')
        self.assertContains(resp, 'Neha Kapoor')
        self.assertContains(resp, 'Kabir Joshi')
        # Unavailable & unverified donors MUST be excluded
        self.assertNotContains(resp, 'Simran Kaur')
        self.assertNotContains(resp, 'Vikram Rao')
        # Private phone numbers & emails MUST NOT be exposed
        self.assertNotContains(resp, '9111111111')
        self.assertNotContains(resp, 'rohan.private@example.com')
        self.assertNotContains(resp, '9222222222')
        self.assertNotContains(resp, 'neha.private@example.com')

    def test_search_by_blood_group(self):
        resp = self.client.get(reverse('donor_search'), {'blood_group': 'O-'})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Rohan Verma')
        self.assertContains(resp, 'Kabir Joshi')
        self.assertNotContains(resp, 'Neha Kapoor')
        self.assertNotContains(resp, 'Simran Kaur')

    def test_search_by_city_case_insensitive(self):
        resp = self.client.get(reverse('donor_search'), {'city': 'mumbai'})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Neha Kapoor')
        self.assertNotContains(resp, 'Rohan Verma')
        self.assertNotContains(resp, 'Vikram Rao')

    def test_search_by_state_case_insensitive(self):
        resp = self.client.get(reverse('donor_search'), {'state': 'maharashtra'})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Neha Kapoor')
        self.assertContains(resp, 'Kabir Joshi')
        self.assertNotContains(resp, 'Rohan Verma')
        self.assertNotContains(resp, 'Vikram Rao')

    def test_combined_filters(self):
        resp = self.client.get(reverse('donor_search'), {
            'blood_group': 'O-',
            'city': 'pune',
            'state': 'maharashtra',
            'availability': 'available',
        })
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Kabir Joshi')
        self.assertNotContains(resp, 'Rohan Verma')
        self.assertNotContains(resp, 'Neha Kapoor')
        self.assertNotContains(resp, 'Simran Kaur')

    def test_unavailable_filter_keeps_unavailable_donors_hidden(self):
        resp = self.client.get(reverse('donor_search'), {'availability': 'unavailable'})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Unavailable donors are hidden.')
        self.assertContains(resp, 'No Results Found')
        self.assertNotContains(resp, 'Simran Kaur')

    def test_no_matching_results(self):
        resp = self.client.get(reverse('donor_search'), {'blood_group': 'AB-', 'city': 'Jaipur'})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'No Results Found')

    def test_invalid_search_parameters_handled_safely(self):
        resp = self.client.get(reverse('donor_search'), {'blood_group': 'INVALID', 'city': 'Delhi123!'})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Invalid search parameters')
        self.assertContains(resp, 'No Results Found')

    def test_public_donor_profile_access_and_privacy(self):
        # Verified + available donor profile loads without private contact data
        ok_resp = self.client.get(reverse('donor_detail', args=[self.donor_o_neg.pk]))
        self.assertEqual(ok_resp.status_code, 200)
        self.assertContains(ok_resp, 'Rohan Verma')
        self.assertContains(ok_resp, 'O-')
        self.assertContains(ok_resp, 'New Delhi')
        self.assertContains(ok_resp, 'Verified by Admin')
        self.assertNotContains(ok_resp, '9111111111')
        self.assertNotContains(ok_resp, 'rohan.private@example.com')

        # Unverified donor profile must return 404
        unverified_resp = self.client.get(reverse('donor_detail', args=[self.donor_unverified.pk]))
        self.assertEqual(unverified_resp.status_code, 404)

        # Unavailable donor profile must return 404
        unavailable_resp = self.client.get(reverse('donor_detail', args=[self.donor_unavailable.pk]))
        self.assertEqual(unavailable_resp.status_code, 404)


class RequestManagementTests(TestCase):
    """Tests for Blood Request, Contact Request, donor consent privacy, and authorization."""

    def setUp(self):
        self.requester = User.objects.create_user(
            username='patient_user',
            first_name='Ananya',
            last_name='Gupta',
            email='ananya.private@example.com',
            password='SafePass123!',
        )
        self.donor_user = User.objects.create_user(
            username='donor_user',
            first_name='Rahul',
            last_name='Mehta',
            email='rahul.private@example.com',
            password='SafePass123!',
        )
        self.outsider = User.objects.create_user(
            username='outsider',
            first_name='Stranger',
            last_name='User',
            email='stranger@example.com',
            password='SafePass123!',
        )
        self.donor_profile = DonorProfile.objects.create(
            user=self.donor_user,
            full_name='Rahul Mehta',
            age=26,
            blood_group='O+',
            phone_number='9898989898',
            city='New Delhi',
            state='Delhi',
            is_available=True,
            is_verified=True,
        )
        self.blood_request_data = {
            'relationship': 'Father',
            'patient_name': 'Suresh Gupta',
            'patient_age': 56,
            'patient_gender': 'Male',
            'blood_group': 'O+',
            'blood_component': 'Whole Blood',
            'urgency': 'Urgent',
            'hospital_name': 'AIIMS Delhi',
            'city': 'New Delhi',
            'state': 'Delhi',
            'units_required': 2,
            'required_date': (timezone.localdate() + timedelta(days=2)).isoformat(),
            'contact_number': '9777777777',
            'additional_info': 'Ward 4 emergency requirement',
        }

    def test_submit_view_cancel_blood_request_and_validation(self):
        # Anonymous redirected to login
        self.assertEqual(self.client.get(reverse('blood_request_create')).status_code, 302)

        self.client.force_login(self.requester)

        # Past date rejected
        bad = self.blood_request_data.copy()
        bad['required_date'] = (timezone.localdate() - timedelta(days=1)).isoformat()
        bad_resp = self.client.post(reverse('blood_request_create'), bad)
        self.assertEqual(bad_resp.status_code, 200)
        self.assertEqual(BloodRequest.objects.count(), 0)

        # Valid submission generates unique ID
        resp = self.client.post(reverse('blood_request_create'), self.blood_request_data, follow=True)
        blood_req = BloodRequest.objects.get(requester=self.requester)
        self.assertTrue(blood_req.request_id.startswith('BC-'))
        self.assertEqual(blood_req.status, 'Pending')
        self.assertRedirects(resp, reverse('blood_request_detail', args=[blood_req.pk]))
        self.assertContains(resp, blood_req.request_id)
        self.assertContains(resp, 'Suresh Gupta')

        # Outsider cannot view or cancel requester's blood request
        self.client.force_login(self.outsider)
        self.assertEqual(self.client.get(reverse('blood_request_detail', args=[blood_req.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse('blood_request_cancel', args=[blood_req.pk])).status_code, 404)

        # Owner cancels pending request
        self.client.force_login(self.requester)
        cancel_resp = self.client.post(reverse('blood_request_cancel', args=[blood_req.pk]), follow=True)
        self.assertRedirects(cancel_resp, reverse('blood_request_detail', args=[blood_req.pk]))
        blood_req.refresh_from_db()
        self.assertEqual(blood_req.status, 'Cancelled')

    def test_contact_request_accept_shares_contact_only_after_consent(self):
        # Create a linked blood request first
        self.client.force_login(self.requester)
        self.client.post(reverse('blood_request_create'), self.blood_request_data)
        blood_req = BloodRequest.objects.get(requester=self.requester)

        # Send contact request
        send_resp = self.client.post(
            reverse('contact_request_create', args=[self.donor_profile.pk]),
            {
                'blood_request': blood_req.pk,
                'patient_name': 'Suresh Gupta',
                'required_blood_group': 'O+',
                'hospital_name': 'AIIMS Delhi',
                'city': 'New Delhi',
                'message': 'Urgent need please help.',
            },
            follow=True,
        )
        cr = ContactRequest.objects.get(requester=self.requester, donor=self.donor_profile)
        self.assertTrue(cr.request_id.startswith('CR-'))
        self.assertEqual(cr.status, 'Pending')
        self.assertRedirects(send_resp, reverse('contact_request_detail', args=[cr.pk]))

        # Privacy check WHILE PENDING: donor phone & email MUST NOT appear
        self.assertNotContains(send_resp, '9898989898')
        self.assertNotContains(send_resp, 'rahul.private@example.com')

        # Duplicate pending contact request prevented
        dup_resp = self.client.get(reverse('contact_request_create', args=[self.donor_profile.pk]), follow=True)
        self.assertRedirects(dup_resp, reverse('contact_request_detail', args=[cr.pk]))
        self.assertEqual(ContactRequest.objects.count(), 1)

        # Requester CANNOT accept their own sent request
        self.assertEqual(
            self.client.post(reverse('contact_request_respond', args=[cr.pk]), {'action': 'accept'}).status_code,
            404,
        )

        # Outsider CANNOT view or respond
        self.client.force_login(self.outsider)
        self.assertEqual(self.client.get(reverse('contact_request_detail', args=[cr.pk])).status_code, 404)
        self.assertEqual(
            self.client.post(reverse('contact_request_respond', args=[cr.pk]), {'action': 'accept'}).status_code,
            404,
        )

        # Donor sees received request on dashboard
        self.client.force_login(self.donor_user)
        dash_resp = self.client.get(reverse('dashboard'))
        self.assertEqual(dash_resp.status_code, 200)
        self.assertContains(dash_resp, 'Received Contact Requests')
        self.assertContains(dash_resp, 'Ananya Gupta')
        self.assertContains(dash_resp, 'AIIMS Delhi')

        # Donor accepts request -> contact details now shared with BOTH sides
        accept_resp = self.client.post(
            reverse('contact_request_respond', args=[cr.pk]),
            {'action': 'accept'},
            follow=True,
        )
        cr.refresh_from_db()
        self.assertEqual(cr.status, 'Accepted')
        self.assertIsNotNone(cr.responded_at)
        self.assertContains(accept_resp, 'ananya.private@example.com')
        self.assertContains(accept_resp, '9777777777')

        # Requester now sees donor's phone & email
        self.client.force_login(self.requester)
        req_detail = self.client.get(reverse('contact_request_detail', args=[cr.pk]))
        self.assertContains(req_detail, '9898989898')
        self.assertContains(req_detail, 'rahul.private@example.com')

        # User requests dashboard shows Accepted count
        my_req_resp = self.client.get(reverse('my_requests'))
        self.assertEqual(my_req_resp.status_code, 200)
        self.assertEqual(my_req_resp.context['accepted_count'], 1)
        self.assertEqual(my_req_resp.context['pending_count'], 1)

    def test_reject_contact_request_keeps_donor_contact_hidden(self):
        self.client.force_login(self.requester)
        self.client.post(
            reverse('contact_request_create', args=[self.donor_profile.pk]),
            {
                'patient_name': 'Meera',
                'required_blood_group': 'O+',
                'hospital_name': 'Safdarjung Hospital',
                'city': 'New Delhi',
            },
        )
        cr = ContactRequest.objects.get(requester=self.requester, donor=self.donor_profile)

        # Donor rejects
        self.client.force_login(self.donor_user)
        self.client.post(reverse('contact_request_respond', args=[cr.pk]), {'action': 'reject'})
        cr.refresh_from_db()
        self.assertEqual(cr.status, 'Rejected')

        # Requester sees Rejected status and NO private phone/email
        self.client.force_login(self.requester)
        detail = self.client.get(reverse('contact_request_detail', args=[cr.pk]))
        self.assertContains(detail, 'Rejected')
        self.assertNotContains(detail, '9898989898')
        self.assertNotContains(detail, 'rahul.private@example.com')

        my_req_resp = self.client.get(reverse('my_requests'))
        self.assertEqual(my_req_resp.context['rejected_count'], 1)

    def test_prevent_self_contact_request_and_allow_cancel_pending_contact_request(self):
        # Donor cannot send request to themselves
        self.client.force_login(self.donor_user)
        self_resp = self.client.get(reverse('contact_request_create', args=[self.donor_profile.pk]), follow=True)
        self.assertRedirects(self_resp, reverse('donor_search'))
        self.assertEqual(ContactRequest.objects.count(), 0)

        # Requester can cancel their pending contact request
        self.client.force_login(self.requester)
        self.client.post(
            reverse('contact_request_create', args=[self.donor_profile.pk]),
            {
                'patient_name': 'Ritu',
                'required_blood_group': 'O+',
                'hospital_name': 'Max Hospital',
                'city': 'New Delhi',
            },
        )
        cr = ContactRequest.objects.get(requester=self.requester, donor=self.donor_profile)
        self.client.post(reverse('contact_request_cancel', args=[cr.pk]))
        cr.refresh_from_db()
        self.assertEqual(cr.status, 'Cancelled')


class AdminDonationNotificationTests(TestCase):
    """Tests for Custom Admin Dashboard, Donation History, and Notification System."""

    def setUp(self):
        self.admin = User.objects.create_superuser(
            username='adminuser',
            email='admin@bloodconnect.example',
            password='AdminPass123!',
        )
        self.donor_user = User.objects.create_user(
            username='donor1',
            first_name='Kiran',
            last_name='Patel',
            email='kiran@example.com',
            password='SafePass123!',
        )
        self.requester = User.objects.create_user(
            username='req1',
            first_name='Maya',
            last_name='Nair',
            email='maya@example.com',
            password='SafePass123!',
        )
        self.donor = DonorProfile.objects.create(
            user=self.donor_user,
            full_name='Kiran Patel',
            age=27,
            blood_group='A+',
            phone_number='9811112222',
            city='Ahmedabad',
            state='Gujarat',
            is_available=True,
            is_verified=False,
        )

    def test_admin_dashboard_access_control(self):
        # Anonymous -> redirected to login
        self.assertEqual(self.client.get(reverse('admin_dashboard')).status_code, 302)

        # Regular user -> 403 Forbidden on all admin dashboard pages
        self.client.force_login(self.requester)
        for route_name in (
            'admin_dashboard',
            'admin_users',
            'admin_donors',
            'admin_blood_requests',
            'admin_contact_requests',
            'admin_donations',
        ):
            self.assertEqual(self.client.get(reverse(route_name)).status_code, 403)

        # Admin -> 200 OK with real DB stats
        self.client.force_login(self.admin)
        resp = self.client.get(reverse('admin_dashboard'))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context['total_users'], 3)
        self.assertEqual(resp.context['total_donors'], 1)
        self.assertEqual(resp.context['verified_donors'], 0)

    def test_admin_donor_verify_activate_deactivate_and_notifications(self):
        self.client.force_login(self.admin)

        # Verify donor
        self.client.post(reverse('admin_donor_action', args=[self.donor.pk]), {'action': 'verify'})
        self.donor.refresh_from_db()
        self.assertTrue(self.donor.is_verified)
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.donor_user,
                notification_type='donor_verification',
            ).exists()
        )

        # Deactivate donor
        self.client.post(reverse('admin_donor_action', args=[self.donor.pk]), {'action': 'deactivate'})
        self.donor.refresh_from_db()
        self.assertFalse(self.donor.is_available)

        # Activate donor
        self.client.post(reverse('admin_donor_action', args=[self.donor.pk]), {'action': 'activate'})
        self.donor.refresh_from_db()
        self.assertTrue(self.donor.is_available)

        # Search & filter on admin donors page
        filtered = self.client.get(reverse('admin_donors'), {'q': 'Ahmedabad', 'blood_group': 'A+', 'verified': 'yes'})
        self.assertContains(filtered, 'Kiran Patel')

    def test_all_notification_triggers_and_mark_read(self):
        # Verify donor so contact requests are allowed
        self.donor.is_verified = True
        self.donor.save(update_fields=['is_verified'])

        # 1. New blood request notifies admin
        self.client.force_login(self.requester)
        self.client.post(reverse('blood_request_create'), {
            'relationship': 'Self',
            'patient_name': 'Arjun Nair',
            'patient_age': 31,
            'patient_gender': 'Male',
            'blood_group': 'A+',
            'blood_component': 'Whole Blood',
            'urgency': 'Normal',
            'hospital_name': 'Apollo Hospital',
            'city': 'Ahmedabad',
            'state': 'Gujarat',
            'units_required': 1,
            'required_date': (timezone.localdate() + timedelta(days=1)).isoformat(),
            'contact_number': '9822223333',
        })
        blood_req = BloodRequest.objects.get(requester=self.requester)
        self.assertTrue(
            Notification.objects.filter(recipient=self.admin, notification_type='blood_request_new').exists()
        )

        # 2. New contact request notifies donor
        self.client.post(reverse('contact_request_create', args=[self.donor.pk]), {
            'blood_request': blood_req.pk,
            'patient_name': 'Arjun Nair',
            'required_blood_group': 'A+',
            'hospital_name': 'Apollo Hospital',
            'city': 'Ahmedabad',
        })
        cr = ContactRequest.objects.get(requester=self.requester, donor=self.donor)
        self.assertTrue(
            Notification.objects.filter(recipient=self.donor_user, notification_type='contact_request_new').exists()
        )

        # 3. Donor accepts contact request -> notifies requester & DOES NOT auto-create DonationRecord
        self.client.force_login(self.donor_user)
        self.client.post(reverse('contact_request_respond', args=[cr.pk]), {'action': 'accept'})
        self.assertTrue(
            Notification.objects.filter(recipient=self.requester, notification_type='contact_request_accepted').exists()
        )
        self.assertEqual(DonationRecord.objects.count(), 0)

        # 4. Admin updates blood request status -> notifies requester
        self.client.force_login(self.admin)
        self.client.post(reverse('admin_blood_request_status', args=[blood_req.pk]), {'status': 'Completed'})
        blood_req.refresh_from_db()
        self.assertEqual(blood_req.status, 'Completed')
        self.assertTrue(
            Notification.objects.filter(recipient=self.requester, notification_type='blood_request_status').exists()
        )

        # 5. Unauthorized user cannot mark someone else's notification as read
        req_notif = Notification.objects.filter(recipient=self.requester).first()
        self.client.force_login(self.donor_user)
        self.assertEqual(
            self.client.post(reverse('notification_mark_read', args=[req_notif.pk])).status_code,
            404,
        )

        # 6. Requester checks unread count & marks all as read
        self.client.force_login(self.requester)
        notif_page = self.client.get(reverse('notifications_list'))
        self.assertEqual(notif_page.context['unread_notifications_count'], 2)
        self.client.post(reverse('notifications_mark_all_read'))
        self.assertEqual(Notification.objects.filter(recipient=self.requester, is_read=False).count(), 0)

    def test_donation_history_recorded_by_admin_only(self):
        today = timezone.localdate().isoformat()
        self.client.force_login(self.admin)

        # Record a Scheduled donation first
        self.client.post(reverse('admin_donations'), {
            'donor': self.donor.pk,
            'donation_date': today,
            'hospital_or_centre': 'Red Cross Centre',
            'units_donated': 1,
            'status': 'Scheduled',
            'notes': 'Appointment confirmed',
        })
        record = DonationRecord.objects.get(donor=self.donor)
        self.donor.refresh_from_db()
        self.assertIsNone(self.donor.last_donation_date)

        # Mark donation as Completed (still Pending verification) -> must NOT advance last_donation_date
        self.client.post(reverse('admin_donation_status', args=[record.pk]), {'status': 'Completed'})
        self.donor.refresh_from_db()
        self.assertIsNone(self.donor.last_donation_date)

        # Verify donation as superadmin -> NOW syncs donor.last_donation_date
        self.client.post(reverse('admin_donation_verify', args=[record.pk]), {'action': 'verify'})
        self.donor.refresh_from_db()
        self.assertEqual(self.donor.last_donation_date.isoformat(), today)

        # Donor views their own donation history
        self.client.force_login(self.donor_user)
        history_resp = self.client.get(reverse('donation_history'))
        self.assertEqual(history_resp.status_code, 200)
        self.assertContains(history_resp, 'Red Cross Centre')
        self.assertContains(history_resp, 'Completed')
        self.assertEqual(history_resp.context['completed_count'], 1)
        self.assertEqual(history_resp.context['total_units'], 1)

        # Another user does NOT see Kiran's donation record
        self.client.force_login(self.requester)
        other_resp = self.client.get(reverse('donation_history'))
        self.assertNotContains(other_resp, 'Red Cross Centre')


class BloodRequestStage1Tests(TestCase):
    """Stage 1 tests: Self/Family requests, component, urgency, compatibility & privacy."""

    def setUp(self):
        self.user = User.objects.create_user(
            username='stage1_user',
            first_name='Riya',
            last_name='Desai',
            email='riya.private@example.com',
            password='SafePass123!',
        )
        self.other_user = User.objects.create_user(
            username='stage1_other',
            first_name='Dev',
            last_name='Patel',
            email='dev.other@example.com',
            password='SafePass123!',
        )
        self.verified_donor = DonorProfile.objects.create(
            user=self.other_user,
            full_name='Dev Patel',
            age=29,
            blood_group='B+',
            phone_number='9888877777',
            city='Indore',
            state='Madhya Pradesh',
            is_available=True,
            is_verified=True,
        )
        self.base_payload = {
            'relationship': 'Self',
            'patient_name': 'Riya Desai',
            'patient_age': 24,
            'patient_gender': '',
            'blood_group': 'B+',
            'blood_component': 'Whole Blood',
            'urgency': 'Normal',
            'hospital_name': 'CHL Hospital',
            'city': 'Indore',
            'state': 'Madhya Pradesh',
            'units_required': 1,
            'required_date': (timezone.localdate() + timedelta(days=1)).isoformat(),
            'contact_number': '9812345678',
            'additional_info': '',
        }

    def test_self_blood_request_with_optional_gender_blank(self):
        self.client.force_login(self.user)
        resp = self.client.post(reverse('blood_request_create'), self.base_payload, follow=True)
        req = BloodRequest.objects.get(requester=self.user)
        self.assertEqual(req.relationship, 'Self')
        self.assertEqual(req.patient_age, 24)
        self.assertEqual(req.patient_gender, '')
        self.assertEqual(req.blood_component, 'Whole Blood')
        self.assertEqual(req.urgency, 'Normal')
        self.assertRedirects(resp, reverse('blood_request_detail', args=[req.pk]))
        self.assertContains(resp, 'Self')
        self.assertContains(resp, '24 years')
        self.assertContains(resp, 'Not specified')

    def test_family_member_blood_request(self):
        self.client.force_login(self.user)
        payload = self.base_payload.copy()
        payload.update({
            'relationship': 'Mother',
            'patient_name': 'Sunita Desai',
            'patient_age': 52,
            'patient_gender': 'Female',
            'blood_component': 'Platelets',
            'urgency': 'Emergency',
        })
        resp = self.client.post(reverse('blood_request_create'), payload, follow=True)
        req = BloodRequest.objects.get(requester=self.user)
        self.assertEqual(req.relationship, 'Mother')
        self.assertEqual(req.patient_name, 'Sunita Desai')
        self.assertEqual(req.patient_age, 52)
        self.assertEqual(req.patient_gender, 'Female')
        self.assertEqual(req.blood_component, 'Platelets')
        self.assertEqual(req.urgency, 'Emergency')
        self.assertContains(resp, 'Mother')
        self.assertContains(resp, 'Platelets')
        self.assertContains(resp, 'Emergency')

        # Tracking page displays new details
        track_resp = self.client.get(reverse('my_requests'))
        self.assertContains(track_resp, 'Sunita Desai')
        self.assertContains(track_resp, 'Mother')
        self.assertContains(track_resp, 'Platelets')
        self.assertContains(track_resp, 'Emergency')

    def test_required_field_validation(self):
        self.client.force_login(self.user)

        # Missing patient_age
        bad_missing_age = self.base_payload.copy()
        bad_missing_age.pop('patient_age')
        resp = self.client.post(reverse('blood_request_create'), bad_missing_age)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(BloodRequest.objects.count(), 0)

        # Invalid patient_age, relationship, blood_component, urgency
        bad_values = self.base_payload.copy()
        bad_values.update({
            'patient_age': 150,
            'relationship': 'Neighbor',
            'blood_component': 'UnknownType',
            'urgency': 'CriticalX',
        })
        resp = self.client.post(reverse('blood_request_create'), bad_values)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(BloodRequest.objects.count(), 0)

    def test_all_blood_component_and_urgency_choices(self):
        self.client.force_login(self.user)
        for component in ('Whole Blood', 'PRBC', 'Platelets', 'Plasma'):
            payload = self.base_payload.copy()
            payload['blood_component'] = component
            self.client.post(reverse('blood_request_create'), payload)
        self.assertEqual(
            set(BloodRequest.objects.values_list('blood_component', flat=True)),
            {'Whole Blood', 'PRBC', 'Platelets', 'Plasma'},
        )

        for urgency in ('Normal', 'Urgent', 'Emergency'):
            payload = self.base_payload.copy()
            payload['urgency'] = urgency
            self.client.post(reverse('blood_request_create'), payload)
        self.assertEqual(
            set(BloodRequest.objects.values_list('urgency', flat=True)),
            {'Normal', 'Urgent', 'Emergency'},
        )

    def test_existing_legacy_request_compatibility(self):
        # Simulates a pre-Stage-1 BloodRequest record without age/gender provided
        legacy = BloodRequest.objects.create(
            requester=self.user,
            patient_name='Legacy Patient',
            blood_group='B+',
            hospital_name='City Hospital',
            city='Indore',
            state='Madhya Pradesh',
            units_required=1,
            required_date=timezone.localdate() + timedelta(days=3),
            contact_number='9800000001',
        )
        self.assertEqual(legacy.relationship, 'Self')
        self.assertIsNone(legacy.patient_age)
        self.assertEqual(legacy.patient_gender, '')
        self.assertEqual(legacy.blood_component, 'Whole Blood')
        self.assertEqual(legacy.urgency, 'Normal')

        self.client.force_login(self.user)
        detail = self.client.get(reverse('blood_request_detail', args=[legacy.pk]))
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, 'Legacy Patient')
        self.assertContains(detail, 'Not provided')
        self.assertContains(detail, 'Not specified')

        tracking = self.client.get(reverse('my_requests'))
        self.assertEqual(tracking.status_code, 200)
        self.assertContains(tracking, 'Legacy Patient')

    def test_request_ownership_and_public_privacy(self):
        self.client.force_login(self.user)
        payload = self.base_payload.copy()
        payload.update({
            'relationship': 'Child',
            'patient_name': 'PrivateChildName',
            'patient_age': 7,
            'patient_gender': 'Female',
            'contact_number': '9911223344',
        })
        self.client.post(reverse('blood_request_create'), payload)
        req = BloodRequest.objects.get(requester=self.user)

        # Other user cannot view or cancel
        self.client.force_login(self.other_user)
        self.assertEqual(self.client.get(reverse('blood_request_detail', args=[req.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse('blood_request_cancel', args=[req.pk])).status_code, 404)

        # Public donor search & public donor profile must NOT expose private patient info
        search = self.client.get(reverse('donor_search'))
        profile = self.client.get(reverse('donor_detail', args=[self.verified_donor.pk]))
        for page in (search, profile):
            self.assertNotContains(page, 'PrivateChildName')
            self.assertNotContains(page, '9911223344')
            self.assertNotContains(page, 'riya.private@example.com')


class DonorDetailedStage2Tests(TestCase):
    """Stage 2 tests: Detailed donor fields, validation, medical privacy & legacy compatibility."""

    def setUp(self):
        self.user = User.objects.create_user(
            username='stage2_donor',
            first_name='Meera',
            last_name='Joshi',
            email='meera.private@example.com',
            password='SafePass123!',
        )
        self.other_user = User.objects.create_user(
            username='stage2_other',
            first_name='Ravi',
            last_name='Kumar',
            email='ravi@example.com',
            password='SafePass123!',
        )
        self.detailed_payload = {
            'full_name': 'Meera Joshi',
            'date_of_birth': '1998-05-14',
            'age': 28,
            'gender': 'Female',
            'weight_kg': '58.5',
            'height_cm': 162,
            'blood_group': 'O+',
            'phone_number': '9876511122',
            'city': 'Pune',
            'state': 'Maharashtra',
            'last_donation_date': (timezone.localdate() - timedelta(days=150)).isoformat(),
            'last_haemoglobin': '13.2',
            'medical_history': 'SECRET_ASTHMA_NOTE',
            'current_medication': 'SECRET_INHALER_RX',
            'recent_illness': 'False',
            'previous_blood_transfusion': 'True',
            'is_available': 'on',
        }

    def test_detailed_donor_registration_and_disclaimer(self):
        self.client.force_login(self.user)
        get_resp = self.client.get(reverse('donor_register'))
        self.assertContains(get_resp, 'authorized medical staff')

        resp = self.client.post(reverse('donor_register'), self.detailed_payload, follow=True)
        self.assertRedirects(resp, reverse('donor_profile'))

        donor = DonorProfile.objects.get(user=self.user)
        self.assertEqual(donor.gender, 'Female')
        self.assertEqual(str(donor.weight_kg), '58.50')
        self.assertEqual(donor.height_cm, 162)
        self.assertEqual(str(donor.last_haemoglobin), '13.2')
        self.assertEqual(donor.medical_history, 'SECRET_ASTHMA_NOTE')
        self.assertEqual(donor.current_medication, 'SECRET_INHALER_RX')
        self.assertFalse(donor.recent_illness)
        self.assertTrue(donor.previous_blood_transfusion)
        self.assertFalse(donor.is_verified)

        # Owner can view their own private medical fields & eligibility disclaimer
        self.assertContains(resp, 'SECRET_ASTHMA_NOTE')
        self.assertContains(resp, 'SECRET_INHALER_RX')
        self.assertContains(resp, '13.2 g/dL')
        self.assertContains(resp, 'authorized medical staff')

    def test_medical_info_never_exposed_publicly_or_to_other_users(self):
        donor = DonorProfile.objects.create(
            user=self.user,
            full_name='Meera Joshi',
            date_of_birth=timezone.localdate().replace(year=1998),
            age=28,
            gender='Female',
            weight_kg='58.50',
            height_cm=162,
            blood_group='O+',
            phone_number='9876511122',
            city='Pune',
            state='Maharashtra',
            last_haemoglobin='13.2',
            medical_history='SECRET_ASTHMA_NOTE',
            current_medication='SECRET_INHALER_RX',
            recent_illness=True,
            previous_blood_transfusion=True,
            is_available=True,
            is_verified=True,
        )

        # Check anonymous & other logged-in user on public search + public profile
        for client_user in (None, self.other_user):
            if client_user:
                self.client.force_login(client_user)
            else:
                self.client.logout()

            search_resp = self.client.get(reverse('donor_search'))
            detail_resp = self.client.get(reverse('donor_detail', args=[donor.pk]))
            for page in (search_resp, detail_resp):
                self.assertEqual(page.status_code, 200)
                self.assertContains(page, 'Meera Joshi')
                self.assertNotContains(page, 'SECRET_ASTHMA_NOTE')
                self.assertNotContains(page, 'SECRET_INHALER_RX')
                self.assertNotContains(page, '13.2')
                self.assertNotContains(page, '58.5')
                self.assertNotContains(page, '162')
                self.assertNotContains(page, '9876511122')

    def test_stage2_server_side_validation(self):
        self.client.force_login(self.user)

        # Future DOB
        bad_future_dob = self.detailed_payload.copy()
        bad_future_dob['date_of_birth'] = (timezone.localdate() + timedelta(days=5)).isoformat()
        self.assertEqual(self.client.post(reverse('donor_register'), bad_future_dob).status_code, 200)
        self.assertEqual(DonorProfile.objects.count(), 0)

        # Underage DOB (< 18)
        bad_young_dob = self.detailed_payload.copy()
        bad_young_dob['date_of_birth'] = (timezone.localdate() - timedelta(days=365 * 14)).isoformat()
        self.assertEqual(self.client.post(reverse('donor_register'), bad_young_dob).status_code, 200)
        self.assertEqual(DonorProfile.objects.count(), 0)

        # Invalid weight, height, haemoglobin
        bad_vitals = self.detailed_payload.copy()
        bad_vitals.update({'weight_kg': '20', 'height_cm': 80, 'last_haemoglobin': '2.0'})
        self.assertEqual(self.client.post(reverse('donor_register'), bad_vitals).status_code, 200)
        self.assertEqual(DonorProfile.objects.count(), 0)

    def test_edit_detailed_profile_and_existing_legacy_donor_compatibility(self):
        # Legacy donor record with all Stage 2 optional fields blank/null
        legacy = DonorProfile.objects.create(
            user=self.user,
            full_name='Meera Joshi',
            age=28,
            blood_group='O+',
            phone_number='9876511122',
            city='Pune',
            state='Maharashtra',
            is_available=True,
            is_verified=False,
        )
        self.assertIsNone(legacy.date_of_birth)
        self.assertIsNone(legacy.weight_kg)
        self.assertIsNone(legacy.recent_illness)

        self.client.force_login(self.user)
        profile_resp = self.client.get(reverse('donor_profile'))
        self.assertEqual(profile_resp.status_code, 200)
        self.assertContains(profile_resp, 'Not provided')
        self.assertContains(profile_resp, 'Not declared')

        # Edit profile adds medical details cleanly & preserves is_verified=False
        edit_data = self.detailed_payload.copy()
        edit_data['medical_history'] = 'Updated private history'
        edit_data['is_verified'] = 'on'
        edit_resp = self.client.post(reverse('donor_edit'), edit_data, follow=True)
        self.assertRedirects(edit_resp, reverse('donor_profile'))
        legacy.refresh_from_db()
        self.assertEqual(legacy.medical_history, 'Updated private history')
        self.assertFalse(legacy.is_verified)


class SmartDonorMatchingStage3Tests(TestCase):
    """Tests for Stage 3 smart blood donor matching, ranking, privacy, and pagination."""

    def _create_donor(
        self,
        username,
        full_name,
        blood_group='O+',
        city='Indore',
        state='Madhya Pradesh',
        is_verified=True,
        is_available=True,
        **extra,
    ):
        user = User.objects.create_user(
            username=username,
            email=f'{username}.private@example.com',
            password='SafePass123!',
        )
        return DonorProfile.objects.create(
            user=user,
            full_name=full_name,
            age=26,
            blood_group=blood_group,
            phone_number=f'98{abs(hash(username)) % 100000000:08d}',
            city=city,
            state=state,
            is_verified=is_verified,
            is_available=is_available,
            **extra,
        )

    def test_exact_city_nearby_city_and_same_state_ranking(self):
        same_state = self._create_donor('bhopal_d', 'Bhopal Donor', 'O+', 'Bhopal', 'Madhya Pradesh')
        nearby = self._create_donor('dewas_d', 'Dewas Donor', 'O+', 'Dewas', 'Madhya Pradesh')
        exact = self._create_donor('indore_d', 'Indore Donor', 'O+', 'Indore', 'Madhya Pradesh')
        other_state = self._create_donor('jaipur_d', 'Jaipur Donor', 'O+', 'Jaipur', 'Rajasthan')

        resp = self.client.get(reverse('donor_search'), {'blood_group': 'O+', 'city': 'Indore'})
        self.assertEqual(resp.status_code, 200)

        donors = list(resp.context['donors'])
        self.assertEqual([d.pk for d in donors], [exact.pk, nearby.pk, same_state.pk])
        self.assertEqual([d.match_label for d in donors], [
            'Exact City Match',
            'Nearby City Match',
            'Same State Match',
        ])
        self.assertNotContains(resp, other_state.full_name)
        self.assertContains(resp, 'Exact City Match')
        self.assertContains(resp, 'Nearby City Match')
        self.assertContains(resp, 'Same State Match')

    def test_navi_mumbai_is_nearby_not_exact_for_mumbai(self):
        mumbai = self._create_donor('mumbai_d', 'Mumbai Donor', 'A+', 'Mumbai', 'Maharashtra')
        navi = self._create_donor('navi_d', 'Navi Mumbai Donor', 'A+', 'Navi Mumbai', 'Maharashtra')
        pune = self._create_donor('pune_d', 'Pune Donor', 'A+', 'Pune', 'Maharashtra')

        resp = self.client.get(reverse('donor_search'), {'blood_group': 'A+', 'city': 'Mumbai'})
        self.assertEqual(resp.status_code, 200)
        donors = list(resp.context['donors'])
        self.assertEqual([d.pk for d in donors], [mumbai.pk, navi.pk, pune.pk])
        self.assertEqual(donors[0].match_label, 'Exact City Match')
        self.assertEqual(donors[1].match_label, 'Nearby City Match')
        self.assertEqual(donors[2].match_label, 'Same State Match')

    def test_exact_blood_group_matching_only(self):
        o_neg = self._create_donor('oneg_d', 'Universal O Neg', 'O-', 'Indore', 'Madhya Pradesh')
        ab_pos = self._create_donor('abpos_d', 'AB Pos Donor', 'AB+', 'Indore', 'Madhya Pradesh')
        a_pos = self._create_donor('apos_d', 'A Pos Donor', 'A+', 'Indore', 'Madhya Pradesh')

        resp = self.client.get(reverse('donor_search'), {'blood_group': 'AB+', 'city': 'Indore'})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, ab_pos.full_name)
        self.assertNotContains(resp, o_neg.full_name)
        self.assertNotContains(resp, a_pos.full_name)

    def test_verified_and_available_priority_and_public_exclusion(self):
        unverified = self._create_donor(
            'unver_d', 'Unverified Donor', 'B+', 'Indore', 'Madhya Pradesh',
            is_verified=False, is_available=True,
        )
        unavailable = self._create_donor(
            'unavail_d', 'Unavailable Donor', 'B+', 'Indore', 'Madhya Pradesh',
            is_verified=True, is_available=False,
        )
        verified_avail = self._create_donor(
            'ver_d', 'Verified Avail Donor', 'B+', 'Indore', 'Madhya Pradesh',
            is_verified=True, is_available=True,
        )

        # Helper ranking puts verified+available first, then verified+unavailable, then unverified
        ranked = match_and_rank_donors(DonorProfile.objects.all(), blood_group='B+', city='Indore')
        self.assertEqual([d.pk for d in ranked], [verified_avail.pk, unavailable.pk, unverified.pk])

        # Public search MUST strictly exclude unverified & unavailable donors
        resp = self.client.get(reverse('donor_search'), {'blood_group': 'B+', 'city': 'Indore'})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, verified_avail.full_name)
        self.assertNotContains(resp, unverified.full_name)
        self.assertNotContains(resp, unavailable.full_name)

    def test_privacy_protection_on_smart_search(self):
        donor = self._create_donor(
            'priv_d',
            'Private Safe Donor',
            'O+',
            'Indore',
            'Madhya Pradesh',
            date_of_birth=timezone.localdate() - timedelta(days=365 * 28),
            weight_kg='64.5',
            height_cm=172,
            last_haemoglobin='14.2',
            medical_history='STAGE3_SECRET_HISTORY',
            current_medication='STAGE3_SECRET_MED',
        )
        resp = self.client.get(reverse('donor_search'), {'blood_group': 'O+', 'city': 'Indore'})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, donor.full_name)
        self.assertContains(resp, reverse('donor_detail', args=[donor.pk]))
        self.assertContains(resp, reverse('contact_request_create', args=[donor.pk]))
        self.assertNotContains(resp, donor.phone_number)
        self.assertNotContains(resp, donor.user.email)
        self.assertNotContains(resp, 'STAGE3_SECRET_HISTORY')
        self.assertNotContains(resp, 'STAGE3_SECRET_MED')
        self.assertNotContains(resp, '64.5')
        self.assertNotContains(resp, '172')
        self.assertNotContains(resp, '14.2')

    def test_empty_search_results_handled_gracefully(self):
        self._create_donor('only_apos', 'Only A Pos', 'A+', 'Indore', 'Madhya Pradesh')
        resp = self.client.get(reverse('donor_search'), {'blood_group': 'AB-', 'city': 'Indore'})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context['result_count'], 0)
        self.assertContains(resp, 'No Results Found')

    def test_pagination_and_filter_persistence(self):
        for i in range(12):
            self._create_donor(f'pg_donor_{i}', f'Paged Donor {i:02d}', 'O+', 'Indore', 'Madhya Pradesh')

        page1 = self.client.get(reverse('donor_search'), {'blood_group': 'O+', 'city': 'Indore'})
        self.assertEqual(page1.status_code, 200)
        self.assertEqual(page1.context['result_count'], 12)
        self.assertEqual(len(page1.context['donors']), 9)
        self.assertTrue(page1.context['page_obj'].has_next())
        self.assertContains(page1, 'Showing page <strong>1</strong> of <strong>2</strong>')
        self.assertContains(page1, 'blood_group=O%2B')
        self.assertContains(page1, 'city=Indore')
        self.assertContains(page1, 'page=2')

        page2 = self.client.get(
            reverse('donor_search'),
            {'blood_group': 'O+', 'city': 'Indore', 'page': 2},
        )
        self.assertEqual(page2.status_code, 200)
        self.assertEqual(len(page2.context['donors']), 3)
        self.assertTrue(page2.context['page_obj'].has_previous())
        self.assertContains(page2, 'Showing page <strong>2</strong> of <strong>2</strong>')


class OrganizationRegistrationStage4Tests(TestCase):
    """Tests for Stage 4 Hospital & Independent Licensed Blood Bank registration, security, and verification."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._temp_private_media = tempfile.mkdtemp(prefix='bc_private_media_')
        cls._media_override = override_settings(PRIVATE_MEDIA_ROOT=cls._temp_private_media)
        cls._media_override.enable()

    @classmethod
    def tearDownClass(cls):
        cls._media_override.disable()
        shutil.rmtree(cls._temp_private_media, ignore_errors=True)
        super().tearDownClass()

    def setUp(self):
        self.hosp_user = User.objects.create_user(
            username='city_hospital',
            email='hosp.owner@example.com',
            password='SafePass123!',
        )
        self.hosp_user_2 = User.objects.create_user(
            username='metro_hospital',
            email='hosp2.owner@example.com',
            password='SafePass123!',
        )
        self.bb_user = User.objects.create_user(
            username='life_bloodbank',
            email='bb.owner@example.com',
            password='SafePass123!',
        )
        self.staff_user = User.objects.create_user(
            username='normal_staff',
            email='staff@example.com',
            password='SafePass123!',
            is_staff=True,
            is_superuser=False,
        )
        self.superuser = User.objects.create_superuser(
            username='super_admin',
            email='superadmin@example.com',
            password='SafePass123!',
        )

    def _valid_pdf(self, name='certificate.pdf'):
        return SimpleUploadedFile(name, b'%PDF-1.4\n%fake-valid-pdf-header\n%%EOF', content_type='application/pdf')

    def _valid_png(self, name='license.png'):
        return SimpleUploadedFile(name, b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR', content_type='image/png')

    def _hospital_payload(self, **overrides):
        data = {
            'hospital_name': 'City Care Hospital',
            'hospital_type': 'Private',
            'registration_number': 'HOSP-MP-2026-101',
            'official_email': 'contact@citycare.org',
            'contact_number': '9876543210',
            'address': '12 MG Road, Sector 4',
            'city': 'Indore',
            'state': 'Madhya Pradesh',
            'pincode': '452001',
            'authorized_representative': 'Dr. Anita Sharma',
            'supporting_document': self._valid_pdf(),
        }
        data.update(overrides)
        return data

    def _blood_bank_payload(self, **overrides):
        data = {
            'blood_bank_name': 'Lifeline Regional Blood Bank',
            'license_number': 'BB-LIC-MP-2026-77',
            'registration_details': 'Licensed by State Food and Drug Administration, valid till Dec 2028.',
            'official_email': 'license@lifelinebb.org',
            'contact_number': '9812345678',
            'address': '44AB Road, Vijay Nagar',
            'city': 'Indore',
            'state': 'Madhya Pradesh',
            'pincode': '452010',
            'authorized_representative': 'Mr. Rajesh Verma',
            'license_document': self._valid_png(),
            'is_licensed_confirmation': 'on',
        }
        data.update(overrides)
        return data

    def test_hospital_registration_defaults_pending_and_notifies_superadmin(self):
        self.client.force_login(self.hosp_user)
        payload = self._hospital_payload(verification_status='Approved')  # Attempt self-approval
        resp = self.client.post(reverse('hospital_register'), payload, follow=True)
        self.assertRedirects(resp, reverse('hospital_status'))
        self.assertContains(resp, 'Pending')

        hospital = HospitalProfile.objects.get(user=self.hosp_user)
        self.assertEqual(hospital.verification_status, 'Pending')
        self.assertEqual(hospital.hospital_type, 'Private')
        self.assertTrue(hospital.supporting_document.name.startswith('hospitals/'))
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.superuser,
                notification_type='organization_registration',
            ).exists()
        )
        # Regular staff must NOT get super-admin organization approval notification
        self.assertFalse(
            Notification.objects.filter(
                recipient=self.staff_user,
                notification_type='organization_registration',
            ).exists()
        )

    def test_blood_bank_registration_requires_license_and_confirmation(self):
        self.client.force_login(self.bb_user)

        # Unlicensed placeholder must be rejected
        bad_lic = self._blood_bank_payload(license_number='UNLICENSED')
        resp = self.client.post(reverse('blood_bank_register'), bad_lic)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(BloodBankProfile.objects.count(), 0)

        # Missing confirmation checkbox must be rejected
        no_confirm = self._blood_bank_payload()
        no_confirm.pop('is_licensed_confirmation')
        resp = self.client.post(reverse('blood_bank_register'), no_confirm)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(BloodBankProfile.objects.count(), 0)

        # Valid licensed blood bank succeeds with Pending status
        ok_resp = self.client.post(reverse('blood_bank_register'), self._blood_bank_payload(), follow=True)
        self.assertRedirects(ok_resp, reverse('blood_bank_status'))
        bb = BloodBankProfile.objects.get(user=self.bb_user)
        self.assertEqual(bb.verification_status, 'Pending')
        self.assertTrue(bb.license_document.name.startswith('blood_banks/'))

    def test_duplicate_and_cross_type_prevention(self):
        self.client.force_login(self.hosp_user)
        self.client.post(reverse('hospital_register'), self._hospital_payload())
        self.assertEqual(HospitalProfile.objects.count(), 1)

        # Same user cannot register a second hospital
        dup_owner = self.client.get(reverse('hospital_register'))
        self.assertRedirects(dup_owner, reverse('hospital_status'))

        # Same hospital user cannot register as an independent blood bank
        cross_resp = self.client.get(reverse('blood_bank_register'))
        self.assertRedirects(cross_resp, reverse('hospital_status'))

        # Another user cannot reuse same registration number or official email
        self.client.force_login(self.hosp_user_2)
        dup_reg = self.client.post(
            reverse('hospital_register'),
            self._hospital_payload(registration_number='hosp-mp-2026-101', official_email='other@metro.org'),
        )
        self.assertEqual(dup_reg.status_code, 200)
        self.assertContains(dup_reg, 'registration number is already registered')

        dup_email = self.client.post(
            reverse('hospital_register'),
            self._hospital_payload(registration_number='HOSP-MP-2026-999', official_email='CONTACT@CITYCARE.ORG'),
        )
        self.assertEqual(dup_email.status_code, 200)
        self.assertContains(dup_email, 'official email is already registered')
        self.assertEqual(HospitalProfile.objects.count(), 1)

    def test_document_upload_security_validation(self):
        self.client.force_login(self.hosp_user)

        # Disallowed extension
        bad_ext = SimpleUploadedFile('malware.exe', b'MZ\x90\x00', content_type='application/octet-stream')
        resp = self.client.post(reverse('hospital_register'), self._hospital_payload(supporting_document=bad_ext))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Only PDF, JPG, JPEG, and PNG')

        # Disguised fake PDF (wrong magic bytes)
        fake_pdf = SimpleUploadedFile('fake.pdf', b'<script>alert(1)</script>', content_type='application/pdf')
        resp = self.client.post(reverse('hospital_register'), self._hospital_payload(supporting_document=fake_pdf))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Invalid .PDF file content')

        # Oversized PDF (> 5 MB)
        big_pdf = SimpleUploadedFile('huge.pdf', b'%PDF-' + (b'0' * (5 * 1024 * 1024 + 10)), content_type='application/pdf')
        resp = self.client.post(reverse('hospital_register'), self._hospital_payload(supporting_document=big_pdf))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'must not exceed 5 MB')

        # Invalid pincode
        resp = self.client.post(reverse('hospital_register'), self._hospital_payload(pincode='123'))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(HospitalProfile.objects.count(), 0)

    def test_permissions_private_documents_and_superadmin_approval_flow(self):
        # Register both hospital and blood bank
        self.client.force_login(self.hosp_user)
        self.client.post(reverse('hospital_register'), self._hospital_payload())
        hospital = HospitalProfile.objects.get(user=self.hosp_user)

        self.client.force_login(self.bb_user)
        self.client.post(reverse('blood_bank_register'), self._blood_bank_payload())
        bb = BloodBankProfile.objects.get(user=self.bb_user)

        # Pending owners are denied dashboard access (403)
        self.client.force_login(self.hosp_user)
        self.assertEqual(self.client.get(reverse('hospital_dashboard')).status_code, 403)
        self.assertEqual(self.client.get(reverse('blood_bank_dashboard')).status_code, 403)

        # Owner cannot download raw private document endpoint either
        doc_url = reverse('admin_organization_document', args=['hospital', hospital.pk])
        self.assertEqual(self.client.get(doc_url).status_code, 403)

        # Non-superuser staff CANNOT approve/reject OR download private documents
        self.client.force_login(self.staff_user)
        self.assertEqual(self.client.get(reverse('admin_organizations')).status_code, 200)
        self.assertEqual(self.client.get(doc_url).status_code, 403)
        verify_url = reverse('admin_organization_verify', args=['hospital', hospital.pk])
        self.assertEqual(self.client.post(verify_url, {'action': 'approve'}).status_code, 403)
        hospital.refresh_from_db()
        self.assertEqual(hospital.verification_status, 'Pending')

        # Superuser can download private document safely with nosniff & no-store headers
        self.client.force_login(self.superuser)
        dl_resp = self.client.get(doc_url)
        self.assertEqual(dl_resp.status_code, 200)
        self.assertEqual(dl_resp['X-Content-Type-Options'], 'nosniff')
        self.assertEqual(dl_resp['Cache-Control'], 'no-store')
        self.assertIn('attachment;', dl_resp['Content-Disposition'])
        # Consume streaming FileResponse: Django's closing_iterator_wrapper already
        # disconnects/reconnects close_old_connections while closing the response.
        # Only close manually if an exception prevented iteration from closing it.
        try:
            content = b''.join(dl_resp.streaming_content)
            self.assertTrue(content.startswith(b'%PDF-1.4'))
        finally:
            if not dl_resp.closed:
                request_finished.disconnect(close_old_connections)
                try:
                    dl_resp.close()
                finally:
                    request_finished.connect(close_old_connections)

        # Superuser approves hospital -> unlocks hospital dashboard & notifies owner
        self.assertRedirects(
            self.client.post(verify_url, {'action': 'approve'}),
            reverse('admin_organizations'),
        )
        hospital.refresh_from_db()
        self.assertEqual(hospital.verification_status, 'Approved')
        self.assertEqual(hospital.verified_by, self.superuser)

        self.client.force_login(self.hosp_user)
        self.assertEqual(self.client.get(reverse('hospital_dashboard')).status_code, 200)
        # Blood bank dashboard remains forbidden for hospital owner
        self.assertEqual(self.client.get(reverse('blood_bank_dashboard')).status_code, 403)

        # Superuser rejects blood bank with reason -> dashboard stays restricted
        self.client.force_login(self.superuser)
        bb_verify_url = reverse('admin_organization_verify', args=['blood-bank', bb.pk])
        self.client.post(bb_verify_url, {'action': 'reject', 'rejection_reason': 'Expired license copy'})
        bb.refresh_from_db()
        self.assertEqual(bb.verification_status, 'Rejected')
        self.assertEqual(bb.rejection_reason, 'Expired license copy')

        self.client.force_login(self.bb_user)
        status_resp = self.client.get(reverse('blood_bank_status'))
        self.assertContains(status_resp, 'Rejected')
        self.assertContains(status_resp, 'Expired license copy')
        self.assertEqual(self.client.get(reverse('blood_bank_dashboard')).status_code, 403)

    def test_django_admin_restricts_actions_and_fields_to_superusers(self):
        rf = RequestFactory()
        hosp_admin = admin_site._registry[HospitalProfile]

        staff_req = rf.get('/admin/')
        staff_req.user = self.staff_user
        self.assertNotIn('approve_organizations', hosp_admin.get_actions(staff_req))
        self.assertNotIn('reject_organizations', hosp_admin.get_actions(staff_req))
        self.assertIn('verification_status', hosp_admin.get_readonly_fields(staff_req))

        super_req = rf.get('/admin/')
        super_req.user = self.superuser
        self.assertIn('approve_organizations', hosp_admin.get_actions(super_req))
        self.assertIn('reject_organizations', hosp_admin.get_actions(super_req))
        self.assertNotIn('verification_status', hosp_admin.get_readonly_fields(super_req))

    def test_existing_user_dashboard_and_donor_search_still_work(self):
        self.assertEqual(self.client.get(reverse('donor_search')).status_code, 200)
        self.client.force_login(self.hosp_user)
        dash = self.client.get(reverse('dashboard'))
        self.assertEqual(dash.status_code, 200)
        self.assertContains(dash, 'Organizations')


class OrganizationDashboardsStage5Tests(TestCase):
    """Tests for Stage 5 separate Hospital & Blood Bank dashboards, isolation, real stats, and profile edits."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._temp_private_media = tempfile.mkdtemp(prefix='bc_stage5_media_')
        cls._media_override = override_settings(PRIVATE_MEDIA_ROOT=cls._temp_private_media)
        cls._media_override.enable()

    @classmethod
    def tearDownClass(cls):
        cls._media_override.disable()
        shutil.rmtree(cls._temp_private_media, ignore_errors=True)
        super().tearDownClass()

    def _pdf(self, name='doc.pdf'):
        return SimpleUploadedFile(name, b'%PDF-1.4\n%%EOF', content_type='application/pdf')

    def setUp(self):
        self.hosp_user = User.objects.create_user(username='st5_hosp', email='st5.h@example.com', password='SafePass123!')
        self.pending_hosp_user = User.objects.create_user(username='st5_phosp', email='st5.ph@example.com', password='SafePass123!')
        self.bb_user = User.objects.create_user(username='st5_bb', email='st5.bb@example.com', password='SafePass123!')
        self.other_user = User.objects.create_user(username='st5_other', email='st5.o@example.com', password='SafePass123!')
        self.donor_user = User.objects.create_user(username='st5_donor', email='st5.d@example.com', password='SafePass123!')
        self.unver_donor_user = User.objects.create_user(username='st5_udonor', email='st5.ud@example.com', password='SafePass123!')

        self.hospital = HospitalProfile.objects.create(
            user=self.hosp_user,
            hospital_name='Apex Care Hospital',
            hospital_type='Private',
            registration_number='HOSP-ST5-001',
            official_email='apex@example.com',
            contact_number='9876543210',
            address='10 Station Road',
            city='Indore',
            state='Madhya Pradesh',
            pincode='452001',
            authorized_representative='Dr. Meena Rao',
            supporting_document=self._pdf(),
            verification_status='Approved',
        )
        self.pending_hospital = HospitalProfile.objects.create(
            user=self.pending_hosp_user,
            hospital_name='Pending Clinic',
            hospital_type='Government',
            registration_number='HOSP-ST5-002',
            official_email='pending@example.com',
            contact_number='9876543211',
            address='20 Park Road',
            city='Bhopal',
            state='Madhya Pradesh',
            pincode='462001',
            authorized_representative='Dr. Arun Das',
            supporting_document=self._pdf(),
            verification_status='Pending',
        )
        self.blood_bank = BloodBankProfile.objects.create(
            user=self.bb_user,
            blood_bank_name='Central Regional Blood Bank',
            license_number='BB-ST5-001',
            registration_details='Valid FDA Blood Bank License 2026-2030.',
            official_email='centralbb@example.com',
            contact_number='9811122233',
            address='55 Civil Lines',
            city='Indore',
            state='Madhya Pradesh',
            pincode='452002',
            authorized_representative='Mr. Vivek Nair',
            license_document=self._pdf(),
            verification_status='Approved',
        )

        self.verified_donor = DonorProfile.objects.create(
            user=self.donor_user,
            full_name='Verified O Plus Donor',
            age=27,
            blood_group='O+',
            phone_number='9998887776',
            city='Indore',
            state='Madhya Pradesh',
            is_verified=True,
            is_available=True,
        )
        DonorProfile.objects.create(
            user=self.unver_donor_user,
            full_name='Unverified O Plus Donor',
            age=28,
            blood_group='O+',
            phone_number='9998887775',
            city='Indore',
            state='Madhya Pradesh',
            is_verified=False,
            is_available=True,
        )

        self.hosp_req_pending = BloodRequest.objects.create(
            requester=self.hosp_user,
            relationship='Other',
            patient_name='Hospital Patient A',
            patient_age=42,
            blood_group='O+',
            blood_component='PRBC',
            urgency='Urgent',
            hospital_name='Apex Care Hospital',
            city='Indore',
            state='Madhya Pradesh',
            units_required=2,
            required_date=timezone.localdate() + timedelta(days=1),
            contact_number='9876543210',
            additional_info='PRIVATE_HOSP_MEDICAL_NOTE',
            status='Pending',
        )
        self.hosp_req_done = BloodRequest.objects.create(
            requester=self.hosp_user,
            relationship='Other',
            patient_name='Hospital Patient B',
            patient_age=35,
            blood_group='A+',
            blood_component='Whole Blood',
            urgency='Normal',
            hospital_name='Apex Care Hospital',
            city='Indore',
            state='Madhya Pradesh',
            units_required=1,
            required_date=timezone.localdate(),
            contact_number='9876543210',
            status='Completed',
        )
        self.other_req = BloodRequest.objects.create(
            requester=self.other_user,
            relationship='Self',
            patient_name='OUTSIDER_PRIVATE_PATIENT',
            patient_age=30,
            blood_group='B+',
            blood_component='Whole Blood',
            urgency='Emergency',
            hospital_name='Apex Care Hospital',  # Same text name must NOT leak record!
            city='Indore',
            state='Madhya Pradesh',
            units_required=1,
            required_date=timezone.localdate(),
            contact_number='9123456780',
            additional_info='OUTSIDER_SECRET_NOTE',
            status='Pending',
        )

    def test_cross_type_and_pending_access_blocked(self):
        # Pending hospital blocked from dashboard, profile edit, and request status update
        self.client.force_login(self.pending_hosp_user)
        self.assertEqual(self.client.get(reverse('hospital_dashboard')).status_code, 403)
        self.assertEqual(self.client.get(reverse('hospital_profile_manage')).status_code, 403)
        self.assertEqual(
            self.client.post(reverse('hospital_request_status', args=[self.hosp_req_pending.pk]), {'status': 'Completed'}).status_code,
            403,
        )

        # Approved hospital blocked from ALL blood bank endpoints
        self.client.force_login(self.hosp_user)
        self.assertEqual(self.client.get(reverse('blood_bank_dashboard')).status_code, 403)
        self.assertEqual(self.client.get(reverse('blood_bank_profile_manage')).status_code, 403)
        self.assertEqual(self.client.post(reverse('blood_bank_donation_create'), {}).status_code, 403)

        # Approved blood bank blocked from ALL hospital endpoints
        self.client.force_login(self.bb_user)
        self.assertEqual(self.client.get(reverse('hospital_dashboard')).status_code, 403)
        self.assertEqual(self.client.get(reverse('hospital_profile_manage')).status_code, 403)
        self.assertEqual(
            self.client.post(reverse('hospital_request_status', args=[self.hosp_req_pending.pk]), {'status': 'Completed'}).status_code,
            403,
        )

    def test_hospital_dashboard_stats_isolation_and_status_updates(self):
        self.client.force_login(self.hosp_user)
        resp = self.client.get(reverse('hospital_dashboard'))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context['total_requests'], 2)
        self.assertEqual(resp.context['pending_requests'], 1)
        self.assertEqual(resp.context['completed_requests'], 1)
        self.assertContains(resp, 'Hospital Patient A')
        self.assertContains(resp, 'Hospital Patient B')
        # Must NOT leak other users' requests or medical notes
        self.assertNotContains(resp, 'OUTSIDER_PRIVATE_PATIENT')
        self.assertNotContains(resp, 'OUTSIDER_SECRET_NOTE')
        self.assertNotContains(resp, 'PRIVATE_HOSP_MEDICAL_NOTE')

        # Status filter works
        filtered = self.client.get(reverse('hospital_dashboard'), {'status': 'Pending'})
        self.assertContains(filtered, 'Hospital Patient A')
        self.assertNotContains(filtered, 'Hospital Patient B')

        # Can update OWN request status
        self.assertRedirects(
            self.client.post(reverse('hospital_request_status', args=[self.hosp_req_pending.pk]), {'status': 'Completed'}),
            reverse('hospital_dashboard'),
        )
        self.hosp_req_pending.refresh_from_db()
        self.assertEqual(self.hosp_req_pending.status, 'Completed')

        # CANNOT update another user's request status (404)
        self.assertEqual(
            self.client.post(reverse('hospital_request_status', args=[self.other_req.pk]), {'status': 'Cancelled'}).status_code,
            404,
        )
        self.other_req.refresh_from_db()
        self.assertEqual(self.other_req.status, 'Pending')

    def test_hospital_profile_manage_locks_verified_identity(self):
        self.client.force_login(self.hosp_user)
        resp = self.client.post(reverse('hospital_profile_manage'), {
            'contact_number': '9990001112',
            'authorized_representative': 'Dr. Updated Officer',
            'address': '99 New Road',
            'city': 'Indore',
            'state': 'Madhya Pradesh',
            'pincode': '452009',
            # Attempt tampering locked identity fields
            'hospital_name': 'Fake Renamed Hospital',
            'registration_number': 'FAKE-999',
            'verification_status': 'Rejected',
        }, follow=True)
        self.assertRedirects(resp, reverse('hospital_profile_manage'))
        self.hospital.refresh_from_db()
        self.assertEqual(self.hospital.contact_number, '9990001112')
        self.assertEqual(self.hospital.authorized_representative, 'Dr. Updated Officer')
        self.assertEqual(self.hospital.hospital_name, 'Apex Care Hospital')
        self.assertEqual(self.hospital.registration_number, 'HOSP-ST5-001')
        self.assertEqual(self.hospital.verification_status, 'Approved')

    def test_blood_bank_dashboard_real_availability_and_donations(self):
        other_donation = DonationRecord.objects.create(
            donor=self.verified_donor,
            donation_date=timezone.localdate() - timedelta(days=5),
            hospital_or_centre='Other Centre',
            units_donated=1,
            status='Scheduled',
            recorded_by=self.other_user,
        )

        self.client.force_login(self.bb_user)
        resp = self.client.get(reverse('blood_bank_dashboard'))
        self.assertEqual(resp.status_code, 200)
        # Only 1 verified+available O+ donor (unverified excluded)
        self.assertEqual(resp.context['total_available_donors'], 1)
        self.assertContains(resp, 'Self-reported inventory:')
        self.assertNotContains(resp, 'OUTSIDER_PRIVATE_PATIENT')
        self.assertNotContains(resp, 'OUTSIDER_SECRET_NOTE')
        self.assertNotContains(resp, 'Other Centre')

        # Future-dated Completed donation MUST be rejected
        future_resp = self.client.post(reverse('blood_bank_donation_create'), {
            'donor': self.verified_donor.pk,
            'donation_date': (timezone.localdate() + timedelta(days=2)).isoformat(),
            'units_donated': 1,
            'status': 'Completed',
            'notes': 'Invalid future',
        }, follow=True)
        self.assertContains(future_resp, 'cannot be in the future')
        self.assertEqual(DonationRecord.objects.filter(recorded_by=self.bb_user).count(), 0)

        # Valid Completed donation saved & linked to blood bank
        ok_resp = self.client.post(reverse('blood_bank_donation_create'), {
            'donor': self.verified_donor.pk,
            'donation_date': timezone.localdate().isoformat(),
            'units_donated': 1,
            'status': 'Completed',
            'notes': 'Voluntary camp donation',
        }, follow=True)
        self.assertEqual(ok_resp.status_code, 200)
        bb_rec = DonationRecord.objects.get(recorded_by=self.bb_user)
        self.assertEqual(bb_rec.hospital_or_centre, self.blood_bank.blood_bank_name)
        self.assertEqual(bb_rec.status, 'Completed')
        self.assertEqual(bb_rec.verification_status, 'Pending')
        # Unverified (Pending) donation must NOT advance donor.last_donation_date
        self.verified_donor.refresh_from_db()
        self.assertIsNone(self.verified_donor.last_donation_date)

        # Verifying the donation DOES synchronize donor.last_donation_date
        self.client.post(reverse('blood_bank_donation_verify', args=[bb_rec.pk]), {'action': 'verify'})
        self.verified_donor.refresh_from_db()
        self.assertEqual(self.verified_donor.last_donation_date, timezone.localdate())

        # Cannot modify another user's donation record (404)
        self.assertEqual(
            self.client.post(reverse('blood_bank_donation_status', args=[other_donation.pk]), {'status': 'Completed'}).status_code,
            404,
        )
        other_donation.refresh_from_db()
        self.assertEqual(other_donation.status, 'Scheduled')

    def test_blood_bank_profile_manage_locks_license_identity(self):
        self.client.force_login(self.bb_user)
        resp = self.client.post(reverse('blood_bank_profile_manage'), {
            'contact_number': '9888777666',
            'authorized_representative': 'Ms. Updated Director',
            'registration_details': 'Renewed State FDA License valid through Dec 2032.',
            'address': '77 Updated Street',
            'city': 'Indore',
            'state': 'Madhya Pradesh',
            'pincode': '452010',
            # Attempt tampering locked license fields
            'blood_bank_name': 'Unauthorized Name',
            'license_number': 'FAKE-LIC-000',
        }, follow=True)
        self.assertRedirects(resp, reverse('blood_bank_profile_manage'))
        self.blood_bank.refresh_from_db()
        self.assertEqual(self.blood_bank.contact_number, '9888777666')
        self.assertEqual(self.blood_bank.authorized_representative, 'Ms. Updated Director')
        self.assertEqual(self.blood_bank.blood_bank_name, 'Central Regional Blood Bank')
        self.assertEqual(self.blood_bank.license_number, 'BB-ST5-001')


class BloodInventoryStage6Tests(TestCase):
    """Tests for Stage 6 Blood Inventory Management, expiry exclusion, negative stock, isolation, and audit logs."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._temp_private_media = tempfile.mkdtemp(prefix='bc_stage6_media_')
        cls._media_override = override_settings(PRIVATE_MEDIA_ROOT=cls._temp_private_media)
        cls._media_override.enable()

    @classmethod
    def tearDownClass(cls):
        cls._media_override.disable()
        shutil.rmtree(cls._temp_private_media, ignore_errors=True)
        super().tearDownClass()

    def _pdf(self):
        return SimpleUploadedFile('lic.pdf', b'%PDF-1.4\n%%EOF', content_type='application/pdf')

    def setUp(self):
        self.bb1_user = User.objects.create_user(username='st6_bb1', email='st6.bb1@example.com', password='SafePass123!')
        self.bb2_user = User.objects.create_user(username='st6_bb2', email='st6.bb2@example.com', password='SafePass123!')
        self.pending_bb_user = User.objects.create_user(username='st6_pbb', email='st6.pbb@example.com', password='SafePass123!')
        self.hosp_user = User.objects.create_user(username='st6_hosp', email='st6.h@example.com', password='SafePass123!')
        self.staff_user = User.objects.create_user(username='st6_staff', email='st6.s@example.com', password='SafePass123!', is_staff=True)
        self.superuser = User.objects.create_superuser(username='st6_admin', email='st6.a@example.com', password='SafePass123!')

        self.bb1 = BloodBankProfile.objects.create(
            user=self.bb1_user,
            blood_bank_name='Alpha Blood Bank',
            license_number='BB-ST6-001',
            registration_details='Licensed Blood Bank 2026-2030.',
            official_email='alpha@example.com',
            contact_number='9876500001',
            address='1 Alpha Way',
            city='Indore',
            state='Madhya Pradesh',
            pincode='452001',
            authorized_representative='Alpha Officer',
            license_document=self._pdf(),
            verification_status='Approved',
        )
        self.bb2 = BloodBankProfile.objects.create(
            user=self.bb2_user,
            blood_bank_name='Beta Blood Bank',
            license_number='BB-ST6-002',
            registration_details='Licensed Blood Bank 2026-2030.',
            official_email='beta@example.com',
            contact_number='9876500002',
            address='2 Beta Way',
            city='Bhopal',
            state='Madhya Pradesh',
            pincode='462001',
            authorized_representative='Beta Officer',
            license_document=self._pdf(),
            verification_status='Approved',
        )
        self.pending_bb = BloodBankProfile.objects.create(
            user=self.pending_bb_user,
            blood_bank_name='Pending Blood Bank',
            license_number='BB-ST6-003',
            registration_details='Pending verification.',
            official_email='pendingbb@example.com',
            contact_number='9876500003',
            address='3 Pending Way',
            city='Dewas',
            state='Madhya Pradesh',
            pincode='455001',
            authorized_representative='Pending Officer',
            license_document=self._pdf(),
            verification_status='Pending',
        )
        self.hospital = HospitalProfile.objects.create(
            user=self.hosp_user,
            hospital_name='Approved Hospital Only',
            hospital_type='Private',
            registration_number='HOSP-ST6-001',
            official_email='hosp6@example.com',
            contact_number='9876500004',
            address='4 Hosp Way',
            city='Indore',
            state='Madhya Pradesh',
            pincode='452002',
            authorized_representative='Hosp Officer',
            supporting_document=self._pdf(),
            verification_status='Approved',
        )

    def _inv_payload(self, **overrides):
        today = timezone.localdate()
        data = {
            'blood_group': 'O+',
            'blood_component': 'PRBC',
            'available_units': 6,
            'collection_date': (today - timedelta(days=2)).isoformat(),
            'expiry_date': (today + timedelta(days=20)).isoformat(),
            'status': 'Available',
            'notes': 'Batch A1',
        }
        data.update(overrides)
        return data

    def test_inventory_create_validation_and_history_log(self):
        self.client.force_login(self.bb1_user)
        today = timezone.localdate()

        # Negative / zero units blocked on create
        self.client.post(reverse('blood_bank_inventory_create'), self._inv_payload(available_units=0))
        self.client.post(reverse('blood_bank_inventory_create'), self._inv_payload(available_units=-3))
        # Expiry before collection blocked
        self.client.post(reverse('blood_bank_inventory_create'), self._inv_payload(
            collection_date=today.isoformat(),
            expiry_date=(today - timedelta(days=1)).isoformat(),
        ))
        # Already-expired new batch blocked
        self.client.post(reverse('blood_bank_inventory_create'), self._inv_payload(
            collection_date=(today - timedelta(days=10)).isoformat(),
            expiry_date=(today - timedelta(days=1)).isoformat(),
        ))
        self.assertEqual(BloodInventory.objects.count(), 0)

        # Valid creation succeeds & logs Added transaction
        self.assertRedirects(
            self.client.post(reverse('blood_bank_inventory_create'), self._inv_payload()),
            reverse('blood_bank_inventory'),
        )
        item = BloodInventory.objects.get(blood_bank=self.bb1)
        self.assertEqual(item.available_units, 6)
        log = BloodInventoryLog.objects.get(blood_bank=self.bb1, action='Added')
        self.assertEqual(log.units_changed, 6)
        self.assertEqual(log.new_units, 6)

    def test_expiry_exclusion_low_stock_out_of_stock_and_filters(self):
        today = timezone.localdate()
        # Active healthy batch
        BloodInventory.objects.create(
            blood_bank=self.bb1, blood_group='O+', blood_component='Whole Blood',
            available_units=8, collection_date=today - timedelta(days=3),
            expiry_date=today + timedelta(days=20), status='Available',
        )
        # Low stock & expiring soon batch
        BloodInventory.objects.create(
            blood_bank=self.bb1, blood_group='A-', blood_component='Platelets',
            available_units=2, collection_date=today - timedelta(days=2),
            expiry_date=today + timedelta(days=3), status='Available',
        )
        # Expired batch MUST be excluded from total_available_units!
        expired_item = BloodInventory.objects.create(
            blood_bank=self.bb1, blood_group='B+', blood_component='Plasma',
            available_units=10, collection_date=today - timedelta(days=40),
            expiry_date=today - timedelta(days=2), status='Available',
        )

        self.client.force_login(self.bb1_user)
        resp = self.client.get(reverse('blood_bank_inventory'))
        self.assertEqual(resp.status_code, 200)
        # 8 + 2 = 10 (expired 10 units excluded automatically!)
        self.assertEqual(resp.context['total_available_units'], 10)
        self.assertEqual(resp.context['expired_entries_count'], 1)
        self.assertEqual(resp.context['expiring_soon_count'], 1)
        self.assertEqual(resp.context['low_stock_entries_count'], 1)
        self.assertEqual(resp.context['out_of_stock_groups_count'], 6)
        self.assertContains(resp, 'does <strong>not</strong> guarantee confirmed live availability')

        # Expired stock usage MUST be blocked
        self.client.post(
            reverse('blood_bank_inventory_use', args=[expired_item.pk]),
            {'units_used': 1, 'reason': 'Attempted issue'},
        )
        expired_item.refresh_from_db()
        self.assertEqual(expired_item.available_units, 10)

        # Blood group & component filtering
        f_resp = self.client.get(reverse('blood_bank_inventory'), {'blood_group': 'A-', 'blood_component': 'Platelets'})
        self.assertEqual(len(f_resp.context['items']), 1)
        self.assertEqual(f_resp.context['items'][0].blood_group, 'A-')

    def test_update_usage_negative_stock_prevention_and_remove_keeps_log(self):
        today = timezone.localdate()
        item = BloodInventory.objects.create(
            blood_bank=self.bb1, blood_group='B-', blood_component='PRBC',
            available_units=4, collection_date=today - timedelta(days=2),
            expiry_date=today + timedelta(days=15), status='Available',
        )
        self.client.force_login(self.bb1_user)

        # Update stock to 5
        self.assertRedirects(
            self.client.post(reverse('blood_bank_inventory_update', args=[item.pk]), self._inv_payload(
                blood_group='B-', blood_component='PRBC', available_units=5, notes='Recounted',
            )),
            reverse('blood_bank_inventory'),
        )
        item.refresh_from_db()
        self.assertEqual(item.available_units, 5)
        self.assertTrue(BloodInventoryLog.objects.filter(blood_bank=self.bb1, action='Updated', units_changed=1).exists())

        # Over-usage (negative stock) blocked
        self.client.post(reverse('blood_bank_inventory_use', args=[item.pk]), {'units_used': 9, 'reason': 'Too much'})
        item.refresh_from_db()
        self.assertEqual(item.available_units, 5)

        # Valid usage depletes to 0 and marks Depleted
        self.client.post(reverse('blood_bank_inventory_use', args=[item.pk]), {'units_used': 5, 'reason': 'Issued to OT'})
        item.refresh_from_db()
        self.assertEqual(item.available_units, 0)
        self.assertEqual(item.status, 'Depleted')
        self.assertTrue(BloodInventoryLog.objects.filter(blood_bank=self.bb1, action='Used', units_changed=-5).exists())

        # Remove entry keeps immutable Removed log
        self.client.post(reverse('blood_bank_inventory_delete', args=[item.pk]), {'reason': 'Cleared depleted batch'})
        self.assertFalse(BloodInventory.objects.filter(pk=item.pk).exists())
        self.assertTrue(BloodInventoryLog.objects.filter(blood_bank=self.bb1, action='Removed').exists())

        # Full history page shows all logs
        hist_resp = self.client.get(reverse('blood_bank_inventory_history'))
        self.assertEqual(hist_resp.status_code, 200)
        self.assertContains(hist_resp, 'Updated')
        self.assertContains(hist_resp, 'Used')
        self.assertContains(hist_resp, 'Removed')

    def test_blood_bank_isolation_hospital_blocked_and_admin_monitor(self):
        today = timezone.localdate()
        bb2_item = BloodInventory.objects.create(
            blood_bank=self.bb2, blood_group='AB+', blood_component='Whole Blood',
            available_units=7, collection_date=today - timedelta(days=1),
            expiry_date=today + timedelta(days=25), status='Available',
            notes='BETA_SECRET_BATCH',
        )

        # Blood Bank 1 CANNOT view, edit, use, or remove Blood Bank 2's inventory
        self.client.force_login(self.bb1_user)
        list_resp = self.client.get(reverse('blood_bank_inventory'))
        self.assertNotContains(list_resp, 'BETA_SECRET_BATCH')
        self.assertEqual(self.client.get(reverse('blood_bank_inventory_update', args=[bb2_item.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse('blood_bank_inventory_use', args=[bb2_item.pk]), {'units_used': 1, 'reason': 'steal'}).status_code, 404)
        self.assertEqual(self.client.post(reverse('blood_bank_inventory_delete', args=[bb2_item.pk])).status_code, 404)

        # Approved Hospital MUST be blocked (403) from ALL inventory endpoints
        self.client.force_login(self.hosp_user)
        self.assertEqual(self.client.get(reverse('blood_bank_inventory')).status_code, 403)
        self.assertEqual(self.client.post(reverse('blood_bank_inventory_create'), self._inv_payload()).status_code, 403)
        self.assertEqual(self.client.get(reverse('blood_bank_inventory_history')).status_code, 403)

        # Pending Blood Bank MUST be blocked (403)
        self.client.force_login(self.pending_bb_user)
        self.assertEqual(self.client.get(reverse('blood_bank_inventory')).status_code, 403)

        # Non-superuser staff blocked (403) from super-admin inventory monitor
        self.client.force_login(self.staff_user)
        self.assertEqual(self.client.get(reverse('admin_inventory')).status_code, 403)

        # Superuser can monitor ALL blood bank inventory records
        self.client.force_login(self.superuser)
        admin_resp = self.client.get(reverse('admin_inventory'))
        self.assertEqual(admin_resp.status_code, 200)
        self.assertContains(admin_resp, 'Beta Blood Bank')
        self.assertEqual(admin_resp.context['total_available_units'], 7)

    def test_existing_features_compatibility(self):
        self.assertEqual(self.client.get(reverse('donor_search')).status_code, 200)
        self.client.force_login(self.bb1_user)
        self.assertEqual(self.client.get(reverse('dashboard')).status_code, 200)
        self.assertEqual(self.client.get(reverse('blood_bank_dashboard')).status_code, 200)


class EmergencyAlertsAndEmailStage7Tests(TestCase):
    """Tests for Stage 7 Emergency Blood Alerts, Email Notifications, Duplicate Prevention, and Privacy."""

    def _create_donor(self, username, email, blood_group, city, state, is_verified=True, is_available=True):
        user = User.objects.create_user(username=username, email=email, password='SafePass123!')
        donor = DonorProfile.objects.create(
            user=user,
            full_name=username.replace('_', ' ').title(),
            age=26,
            blood_group=blood_group,
            phone_number='9800000001',
            city=city,
            state=state,
            is_verified=is_verified,
            is_available=is_available,
        )
        return user, donor

    def setUp(self):
        self.patient_user = User.objects.create_user(
            username='st7_patient',
            email='patient7@example.com',
            password='SafePass123!',
        )
        self.admin_user = User.objects.create_user(
            username='st7_admin',
            email='admin7@example.com',
            password='SafePass123!',
            is_staff=True,
        )
        self.exact_user, self.exact_donor = self._create_donor(
            'indore_opos', 'indore.opos@example.com', 'O+', 'Indore', 'Madhya Pradesh',
        )
        self.nearby_user, self.nearby_donor = self._create_donor(
            'dewas_opos', 'dewas.opos@example.com', 'O+', 'Dewas', 'Madhya Pradesh',
        )
        self.state_user, self.state_donor = self._create_donor(
            'bhopal_opos', 'bhopal.opos@example.com', 'O+', 'Bhopal', 'Madhya Pradesh',
        )
        self.other_state_user, _ = self._create_donor(
            'jaipur_opos', 'jaipur.opos@example.com', 'O+', 'Jaipur', 'Rajasthan',
        )
        self.wrong_group_user, _ = self._create_donor(
            'indore_oneg', 'indore.oneg@example.com', 'O-', 'Indore', 'Madhya Pradesh',
        )
        self.unver_user, _ = self._create_donor(
            'indore_unver', 'indore.unver@example.com', 'O+', 'Indore', 'Madhya Pradesh',
            is_verified=False, is_available=True,
        )
        self.unavail_user, _ = self._create_donor(
            'indore_unavail', 'indore.unavail@example.com', 'O+', 'Indore', 'Madhya Pradesh',
            is_verified=True, is_available=False,
        )
        # Requester also owns a verified O+ donor profile in Indore -> must NOT alert self
        self.self_donor = DonorProfile.objects.create(
            user=self.patient_user,
            full_name='Self Donor',
            age=30,
            blood_group='O+',
            phone_number='9811111199',
            city='Indore',
            state='Madhya Pradesh',
            is_verified=True,
            is_available=True,
        )

    def _blood_req_payload(self, urgency='Emergency', blood_group='O+'):
        return {
            'relationship': 'Father',
            'patient_name': 'SECRET_PATIENT_NAME',
            'patient_age': 58,
            'patient_gender': 'Male',
            'blood_group': blood_group,
            'blood_component': 'PRBC',
            'urgency': urgency,
            'hospital_name': 'Apollo Indore',
            'city': 'Indore',
            'state': 'Madhya Pradesh',
            'units_required': 2,
            'required_date': (timezone.localdate() + timedelta(days=1)).isoformat(),
            'contact_number': '9998881122',
            'additional_info': 'SECRET_MEDICAL_DIAGNOSIS',
        }

    def test_emergency_alert_smart_matching_privacy_and_individual_emails(self):
        mail.outbox.clear()
        self.client.force_login(self.patient_user)
        resp = self.client.post(reverse('blood_request_create'), self._blood_req_payload('Emergency', 'O+'))
        self.assertEqual(resp.status_code, 302)

        # Only exact, nearby, and same-state verified+available O+ donors get alerts
        alerted_users = set(
            Notification.objects.filter(notification_type='emergency_blood_alert')
            .values_list('recipient__username', flat=True)
        )
        self.assertEqual(alerted_users, {'indore_opos', 'dewas_opos', 'bhopal_opos'})

        # Verify match tier labels in notifications
        exact_notif = Notification.objects.get(recipient=self.exact_user, notification_type='emergency_blood_alert')
        nearby_notif = Notification.objects.get(recipient=self.nearby_user, notification_type='emergency_blood_alert')
        state_notif = Notification.objects.get(recipient=self.state_user, notification_type='emergency_blood_alert')
        self.assertIn('Exact City Match', exact_notif.title)
        self.assertIn('Nearby City Match', nearby_notif.title)
        self.assertIn('Same State Match', state_notif.title)

        # Privacy: patient private details MUST NEVER appear in donor alerts or emails
        for n in (exact_notif, nearby_notif, state_notif):
            self.assertNotIn('SECRET_PATIENT_NAME', n.message)
            self.assertNotIn('SECRET_MEDICAL_DIAGNOSIS', n.message)
            self.assertNotIn('9998881122', n.message)
            self.assertNotIn('58', n.message)

        # 3 individual emails sent (each donor sees ONLY their own address in `to`)
        self.assertEqual(len(mail.outbox), 3)
        recipients = set()
        for msg in mail.outbox:
            self.assertEqual(len(msg.to), 1)
            recipients.add(msg.to[0])
            self.assertNotIn('SECRET_PATIENT_NAME', msg.body)
            self.assertNotIn('SECRET_MEDICAL_DIAGNOSIS', msg.body)
            self.assertNotIn('9998881122', msg.body)
        self.assertEqual(recipients, {
            'indore.opos@example.com',
            'dewas.opos@example.com',
            'bhopal.opos@example.com',
        })

    def test_non_emergency_request_does_not_blast_donor_alerts(self):
        mail.outbox.clear()
        self.client.force_login(self.patient_user)
        self.client.post(reverse('blood_request_create'), self._blood_req_payload('Normal', 'O+'))
        self.assertEqual(Notification.objects.filter(notification_type='emergency_blood_alert').count(), 0)
        self.assertEqual(len(mail.outbox), 0)

    def test_duplicate_notifications_and_emails_prevented(self):
        mail.outbox.clear()
        blood_req = BloodRequest.objects.create(
            requester=self.patient_user,
            relationship='Self',
            patient_name='Dup Patient',
            patient_age=40,
            blood_group='O+',
            blood_component='Whole Blood',
            urgency='Emergency',
            hospital_name='City Hospital',
            city='Indore',
            state='Madhya Pradesh',
            units_required=1,
            required_date=timezone.localdate(),
            contact_number='9898989898',
        )
        first = send_emergency_blood_alerts(blood_req)
        second = send_emergency_blood_alerts(blood_req)
        self.assertEqual(first['notifications_created'], 3)
        self.assertEqual(first['emails_sent'], 3)
        self.assertEqual(second['notifications_created'], 0)
        self.assertEqual(second['emails_sent'], 0)
        self.assertEqual(Notification.objects.filter(notification_type='emergency_blood_alert').count(), 3)
        self.assertEqual(len(mail.outbox), 3)

        # Direct create_notification_once dedupe check
        _, c1 = create_notification_once(self.exact_user, 'blood_request_status', 'T', 'M', event_key='evt-123')
        _, c2 = create_notification_once(self.exact_user, 'blood_request_status', 'T', 'M', event_key='evt-123')
        self.assertTrue(c1)
        self.assertFalse(c2)

    def test_contact_request_accept_reject_notifies_both_parties_with_email(self):
        mail.outbox.clear()
        cr = ContactRequest.objects.create(
            requester=self.patient_user,
            donor=self.exact_donor,
            patient_name='Patient A',
            required_blood_group='O+',
            hospital_name='City Hospital',
            city='Indore',
            status='Pending',
        )
        self.client.force_login(self.exact_user)
        self.client.post(reverse('contact_request_respond', args=[cr.pk]), {'action': 'accept'})
        self.assertTrue(Notification.objects.filter(recipient=self.patient_user, notification_type='contact_request_accepted').exists())
        self.assertTrue(Notification.objects.filter(recipient=self.exact_user, notification_type='contact_request_accepted').exists())
        email_targets = {m.to[0] for m in mail.outbox}
        self.assertEqual(email_targets, {'patient7@example.com', 'indore.opos@example.com'})
        # Donor phone must NOT leak into email body
        for m in mail.outbox:
            self.assertNotIn('9800000001', m.body)

        # Rejection test on second donor
        mail.outbox.clear()
        cr2 = ContactRequest.objects.create(
            requester=self.patient_user,
            donor=self.nearby_donor,
            patient_name='Patient B',
            required_blood_group='O+',
            hospital_name='City Hospital',
            city='Indore',
            status='Pending',
        )
        self.client.force_login(self.nearby_user)
        self.client.post(reverse('contact_request_respond', args=[cr2.pk]), {'action': 'reject'})
        self.assertTrue(Notification.objects.filter(recipient=self.patient_user, notification_type='contact_request_rejected').exists())
        self.assertTrue(Notification.objects.filter(recipient=self.nearby_user, notification_type='contact_request_rejected').exists())
        self.assertEqual({m.to[0] for m in mail.outbox}, {'patient7@example.com', 'dewas.opos@example.com'})

    def test_blood_request_status_change_sends_email_and_notification(self):
        mail.outbox.clear()
        req = BloodRequest.objects.create(
            requester=self.patient_user,
            relationship='Mother',
            patient_name='Mother Patient',
            patient_age=55,
            blood_group='O+',
            blood_component='Whole Blood',
            urgency='Urgent',
            hospital_name='City Hospital',
            city='Indore',
            state='Madhya Pradesh',
            units_required=1,
            required_date=timezone.localdate(),
            contact_number='9898989898',
            status='Pending',
        )
        self.client.force_login(self.admin_user)
        self.client.post(reverse('admin_blood_request_status', args=[req.pk]), {'status': 'Accepted'})
        self.assertTrue(Notification.objects.filter(recipient=self.patient_user, notification_type='blood_request_status').exists())
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['patient7@example.com'])
        self.assertIn('Accepted', mail.outbox[0].subject)

    def test_email_failure_handled_gracefully_without_breaking_app(self):
        self.client.force_login(self.patient_user)
        with patch('donors.notifications.EmailMessage.send', side_effect=RuntimeError('SMTP unreachable')):
            resp = self.client.post(reverse('blood_request_create'), self._blood_req_payload('Emergency', 'O+'))
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(BloodRequest.objects.count(), 1)
        # In-app notifications were STILL created despite email failure
        self.assertEqual(Notification.objects.filter(notification_type='emergency_blood_alert').count(), 3)

    def test_notification_dashboard_filters_mark_read_and_permissions(self):
        n1 = Notification.objects.create(
            recipient=self.exact_user,
            notification_type='emergency_blood_alert',
            title='Emergency Alert Test',
            message='Urgent O+ needed',
            event_key='dash-1',
            is_read=False,
        )
        Notification.objects.create(
            recipient=self.exact_user,
            notification_type='blood_request_status',
            title='Read Status Test',
            message='Already read',
            event_key='dash-2',
            is_read=True,
        )

        # Another user CANNOT mark exact_user's notification as read (404)
        self.client.force_login(self.nearby_user)
        self.assertEqual(self.client.post(reverse('notification_mark_read', args=[n1.pk])).status_code, 404)
        n1.refresh_from_db()
        self.assertFalse(n1.is_read)

        # Owner can filter unread / emergency / read and mark as read
        self.client.force_login(self.exact_user)
        unread_resp = self.client.get(reverse('notifications_list'), {'filter': 'unread'})
        self.assertContains(unread_resp, 'Emergency Alert Test')
        self.assertNotContains(unread_resp, 'Read Status Test')

        emerg_resp = self.client.get(reverse('notifications_list'), {'filter': 'emergency'})
        self.assertContains(emerg_resp, 'Emergency Alert Test')
        self.assertNotContains(emerg_resp, 'Read Status Test')

        self.client.post(reverse('notification_mark_read', args=[n1.pk]))
        n1.refresh_from_db()
        self.assertTrue(n1.is_read)

        read_resp = self.client.get(reverse('notifications_list'), {'filter': 'read'})
        self.assertContains(read_resp, 'Emergency Alert Test')
        self.assertContains(read_resp, 'Read Status Test')


class DonationHistoryAndRemindersStage8Tests(TestCase):
    """Tests for Stage 8 Donation Verification, Audit Logs, Duplicate Prevention, and Reminders."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._temp_private_media = tempfile.mkdtemp(prefix='bc_stage8_media_')
        cls._media_override = override_settings(PRIVATE_MEDIA_ROOT=cls._temp_private_media)
        cls._media_override.enable()

    @classmethod
    def tearDownClass(cls):
        cls._media_override.disable()
        shutil.rmtree(cls._temp_private_media, ignore_errors=True)
        super().tearDownClass()

    def _pdf(self):
        return SimpleUploadedFile('doc.pdf', b'%PDF-1.4\n%%EOF', content_type='application/pdf')

    def setUp(self):
        self.donor1_user = User.objects.create_user(username='st8_d1', email='d1@example.com', password='SafePass123!')
        self.donor2_user = User.objects.create_user(username='st8_d2', email='d2@example.com', password='SafePass123!')
        self.hosp_user = User.objects.create_user(username='st8_hosp', email='h8@example.com', password='SafePass123!')
        self.bb_user = User.objects.create_user(username='st8_bb', email='bb8@example.com', password='SafePass123!')
        self.staff_user = User.objects.create_user(username='st8_staff', email='s8@example.com', password='SafePass123!', is_staff=True)
        self.superuser = User.objects.create_superuser(username='st8_super', email='sa8@example.com', password='SafePass123!')

        self.donor1 = DonorProfile.objects.create(
            user=self.donor1_user, full_name='Donor One', age=25, blood_group='O+',
            phone_number='9810000001', city='Indore', state='Madhya Pradesh',
            is_verified=True, is_available=True, reminder_notifications_enabled=True,
            medical_history='STAGE8_PRIVATE_MED_HISTORY',
        )
        self.donor2 = DonorProfile.objects.create(
            user=self.donor2_user, full_name='Donor Two', age=29, blood_group='A+',
            phone_number='9810000002', city='Indore', state='Madhya Pradesh',
            is_verified=True, is_available=True, reminder_notifications_enabled=True,
        )
        self.hospital = HospitalProfile.objects.create(
            user=self.hosp_user, hospital_name='Stage8 Hospital', hospital_type='Private',
            registration_number='HOSP-ST8-001', official_email='hosp8@example.com',
            contact_number='9810000010', address='10 Main St', city='Indore',
            state='Madhya Pradesh', pincode='452001', authorized_representative='Dr. Eight',
            supporting_document=self._pdf(), verification_status='Approved',
        )
        self.blood_bank = BloodBankProfile.objects.create(
            user=self.bb_user, blood_bank_name='Stage8 Blood Bank',
            license_number='BB-ST8-001', registration_details='Licensed 2026-2030.',
            official_email='bb8org@example.com', contact_number='9810000020',
            address='20 Park Ave', city='Indore', state='Madhya Pradesh',
            pincode='452002', authorized_representative='Mr. Eight',
            license_document=self._pdf(), verification_status='Approved',
        )

    def test_hospital_donation_create_duplicate_prevention_verify_and_audit(self):
        today = timezone.localdate()
        self.client.force_login(self.hosp_user)

        payload = {
            'donor': self.donor1.pk,
            'blood_component': 'PRBC',
            'donation_date': (today - timedelta(days=5)).isoformat(),
            'units_donated': 1,
            'status': 'Completed',
            'notes': 'Routine donation',
        }
        self.assertRedirects(self.client.post(reverse('hospital_donation_create'), payload), reverse('hospital_dashboard'))
        rec = DonationRecord.objects.get(donor=self.donor1)
        self.assertEqual(rec.verification_status, 'Pending')
        self.assertEqual(rec.blood_component, 'PRBC')
        self.assertEqual(rec.hospital_or_centre, 'Stage8 Hospital')
        self.assertTrue(DonationAuditLog.objects.filter(donation=rec, action='Created', performed_by=self.hosp_user).exists())

        # Duplicate event MUST be prevented
        self.client.post(reverse('hospital_donation_create'), payload)
        self.assertEqual(DonationRecord.objects.filter(donor=self.donor1).count(), 1)

        # Blood bank CANNOT verify hospital's donation record (404)
        self.client.force_login(self.bb_user)
        self.assertEqual(
            self.client.post(reverse('blood_bank_donation_verify', args=[rec.pk]), {'action': 'verify'}).status_code,
            404,
        )

        # Donor CANNOT verify or create donation records (403)
        self.client.force_login(self.donor1_user)
        self.assertEqual(
            self.client.post(reverse('hospital_donation_verify', args=[rec.pk]), {'action': 'verify'}).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(reverse('hospital_donation_create'), payload).status_code,
            403,
        )

        # Hospital verifies its OWN donation record
        self.client.force_login(self.hosp_user)
        self.client.post(reverse('hospital_donation_verify', args=[rec.pk]), {'action': 'verify'})
        rec.refresh_from_db()
        self.assertEqual(rec.verification_status, 'Verified')
        self.assertEqual(rec.verified_by, self.hosp_user)
        self.assertIsNotNone(rec.verified_at)
        self.assertTrue(DonationAuditLog.objects.filter(donation=rec, action='Verified', performed_by=self.hosp_user).exists())

    def test_superadmin_reject_and_permissions(self):
        rec = DonationRecord.objects.create(
            donor=self.donor1,
            blood_component='Whole Blood',
            donation_date=timezone.localdate() - timedelta(days=3),
            hospital_or_centre='Stage8 Blood Bank',
            units_donated=1,
            status='Completed',
            verification_status='Pending',
            recorded_by=self.bb_user,
        )
        # Non-superuser staff blocked from superadmin verify endpoint (403)
        self.client.force_login(self.staff_user)
        self.assertEqual(
            self.client.post(reverse('admin_donation_verify', args=[rec.pk]), {'action': 'verify'}).status_code,
            403,
        )
        # Superadmin can reject any org's record with reason
        self.client.force_login(self.superuser)
        self.client.post(
            reverse('admin_donation_verify', args=[rec.pk]),
            {'action': 'reject', 'rejection_reason': 'Incomplete slip'},
        )
        rec.refresh_from_db()
        self.assertEqual(rec.verification_status, 'Rejected')
        self.assertEqual(rec.rejection_reason, 'Incomplete slip')
        self.assertEqual(rec.verified_by, self.superuser)
        self.assertTrue(DonationAuditLog.objects.filter(donation=rec, action='Rejected', performed_by=self.superuser).exists())

    def test_donor_history_visibility_privacy_and_dashboard_stats(self):
        today = timezone.localdate()
        DonationRecord.objects.create(
            donor=self.donor1, blood_component='Platelets',
            donation_date=today - timedelta(days=10), hospital_or_centre='Stage8 Hospital',
            units_donated=1, status='Completed', verification_status='Verified',
            verified_by=self.hosp_user, verified_at=timezone.now(),
        )
        DonationRecord.objects.create(
            donor=self.donor2, blood_component='Whole Blood',
            donation_date=today - timedelta(days=4), hospital_or_centre='Other Centre',
            units_donated=1, status='Completed', verification_status='Verified',
            verified_by=self.superuser, verified_at=timezone.now(),
        )

        # Donor 1 sees ONLY own history + disclaimer + configurable reminder date
        self.client.force_login(self.donor1_user)
        with override_settings(DONATION_REMINDER_INTERVAL_DAYS=60):
            resp = self.client.get(reverse('donation_history'))
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.context['total_verified_donations'], 1)
            self.assertEqual(resp.context['next_donation_reminder_date'], today - timedelta(days=10) + timedelta(days=60))
            self.assertContains(resp, 'Platelets')
            self.assertContains(resp, 'Informational Only')
            self.assertNotContains(resp, 'Other Centre')
            self.assertNotContains(resp, 'STAGE8_PRIVATE_MED_HISTORY')

            dash = self.client.get(reverse('dashboard'))
            self.assertEqual(dash.context['total_verified_donations'], 1)
            self.assertContains(dash, 'Donation History')

        # Admin stats reflect real DB counts
        self.client.force_login(self.superuser)
        admin_ov = self.client.get(reverse('admin_dashboard'))
        self.assertEqual(admin_ov.context['total_verified_donations'], 2)
        admin_don = self.client.get(reverse('admin_donations'))
        self.assertEqual(admin_don.context['total_verified_donations'], 2)
        self.assertEqual(admin_don.context['pending_verification_donations'], 0)

    @override_settings(DONATION_REMINDER_INTERVAL_DAYS=90, DONATION_REMINDER_LEAD_DAYS=7)
    def test_reminders_opt_out_inactive_unavailable_duplicate_and_email_failure(self):
        mail.outbox.clear()
        today = timezone.localdate()
        # Verified 85 days ago -> reminder due in 5 days (within 7-day lead window!)
        DonationRecord.objects.create(
            donor=self.donor1, blood_component='Whole Blood',
            donation_date=today - timedelta(days=85), hospital_or_centre='Stage8 Hospital',
            units_donated=1, status='Completed', verification_status='Verified',
        )
        # Opt out donor2 via preference endpoint
        self.client.force_login(self.donor2_user)
        self.client.post(reverse('donor_reminder_preferences'), {})
        self.donor2.refresh_from_db()
        self.assertFalse(self.donor2.reminder_notifications_enabled)
        DonationRecord.objects.create(
            donor=self.donor2, blood_component='Whole Blood',
            donation_date=today - timedelta(days=85), hospital_or_centre='Stage8 Hospital',
            units_donated=1, status='Completed', verification_status='Verified',
        )

        # Unavailable donor must NOT get reminder
        unavail_user = User.objects.create_user(username='st8_unav', email='unav@example.com', password='SafePass123!')
        unavail_donor = DonorProfile.objects.create(
            user=unavail_user, full_name='Unavail Donor', age=28, blood_group='B+',
            phone_number='9810000099', city='Indore', state='Madhya Pradesh',
            is_verified=True, is_available=False, reminder_notifications_enabled=True,
        )
        DonationRecord.objects.create(
            donor=unavail_donor, blood_component='Whole Blood',
            donation_date=today - timedelta(days=85), hospital_or_centre='Stage8 Hospital',
            units_donated=1, status='Completed', verification_status='Verified',
        )

        # First run sends ONLY to donor1
        stats1 = send_upcoming_donation_reminders(today=today)
        self.assertEqual(stats1['notifications_created'], 1)
        self.assertEqual(stats1['emails_sent'], 1)
        self.assertEqual(mail.outbox[0].to, ['d1@example.com'])
        self.assertIn('informational only', mail.outbox[0].body.lower())

        # Second run (and management command) sends ZERO duplicates
        stats2 = send_upcoming_donation_reminders(today=today)
        self.assertEqual(stats2['notifications_created'], 0)
        self.assertEqual(stats2['emails_sent'], 0)
        call_command('send_donation_reminders')
        self.assertEqual(Notification.objects.filter(notification_type='donation_reminder').count(), 1)

        # Email failure handled gracefully without crashing
        Notification.objects.filter(notification_type='donation_reminder').delete()
        with patch('donors.notifications.EmailMessage.send', side_effect=RuntimeError('SMTP error')):
            stats3 = send_upcoming_donation_reminders(today=today)
        self.assertEqual(stats3['notifications_created'], 1)
        self.assertEqual(stats3['emails_sent'], 0)


class DonationCertificatesStage9Tests(TestCase):
    """Tests for Stage 9 PDF Donation Certificates, Unique Numbering, Permissions, and Public Verification."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._temp_private_media = tempfile.mkdtemp(prefix='bc_stage9_media_')
        cls._media_override = override_settings(PRIVATE_MEDIA_ROOT=cls._temp_private_media)
        cls._media_override.enable()

    @classmethod
    def tearDownClass(cls):
        cls._media_override.disable()
        shutil.rmtree(cls._temp_private_media, ignore_errors=True)
        super().tearDownClass()

    def _pdf(self):
        return SimpleUploadedFile('doc.pdf', b'%PDF-1.4\n%%EOF', content_type='application/pdf')

    def setUp(self):
        self.donor_user = User.objects.create_user(username='st9_d1', email='donor9.private@example.com', password='SafePass123!')
        self.other_user = User.objects.create_user(username='st9_d2', email='other9@example.com', password='SafePass123!')
        self.hosp_user = User.objects.create_user(username='st9_hosp', email='hosp9@example.com', password='SafePass123!')
        self.other_hosp_user = User.objects.create_user(username='st9_ohosp', email='ohosp9@example.com', password='SafePass123!')
        self.pending_bb_user = User.objects.create_user(username='st9_pbb', email='pbb9@example.com', password='SafePass123!')
        self.staff_user = User.objects.create_user(username='st9_staff', email='staff9@example.com', password='SafePass123!', is_staff=True)
        self.superuser = User.objects.create_superuser(username='st9_super', email='super9@example.com', password='SafePass123!')

        self.donor = DonorProfile.objects.create(
            user=self.donor_user,
            full_name='Aarav Sharma',
            age=26,
            blood_group='O+',
            phone_number='9899112233',
            city='Indore',
            state='Madhya Pradesh',
            is_verified=True,
            is_available=True,
            medical_history='STAGE9_SECRET_MEDICAL_NOTE',
        )
        self.hospital = HospitalProfile.objects.create(
            user=self.hosp_user, hospital_name='Sunrise Hospital', hospital_type='Private',
            registration_number='HOSP-ST9-001', official_email='sunrise9@example.com',
            contact_number='9899110001', address='1 Sunrise Rd', city='Indore',
            state='Madhya Pradesh', pincode='452001', authorized_representative='Dr. Sun',
            supporting_document=self._pdf(), verification_status='Approved',
        )
        self.other_hospital = HospitalProfile.objects.create(
            user=self.other_hosp_user, hospital_name='Other Hospital', hospital_type='Private',
            registration_number='HOSP-ST9-002', official_email='other9h@example.com',
            contact_number='9899110002', address='2 Other Rd', city='Indore',
            state='Madhya Pradesh', pincode='452002', authorized_representative='Dr. Other',
            supporting_document=self._pdf(), verification_status='Approved',
        )
        self.pending_bb = BloodBankProfile.objects.create(
            user=self.pending_bb_user, blood_bank_name='Unapproved BB',
            license_number='BB-ST9-001', registration_details='Pending license review.',
            official_email='pbb9org@example.com', contact_number='9899110003',
            address='3 BB Rd', city='Indore', state='Madhya Pradesh', pincode='452003',
            authorized_representative='Mr. Pend', license_document=self._pdf(),
            verification_status='Pending',
        )

        today = timezone.localdate()
        self.verified_rec = DonationRecord.objects.create(
            donor=self.donor, blood_component='PRBC',
            donation_date=today - timedelta(days=5), hospital_or_centre='Sunrise Hospital',
            units_donated=1, status='Completed', verification_status='Verified',
            recorded_by=self.hosp_user, verified_by=self.hosp_user, verified_at=timezone.now(),
        )
        self.verified_rec_2 = DonationRecord.objects.create(
            donor=self.donor, blood_component='Whole Blood',
            donation_date=today - timedelta(days=120), hospital_or_centre='Sunrise Hospital',
            units_donated=1, status='Completed', verification_status='Verified',
            recorded_by=self.hosp_user, verified_by=self.superuser, verified_at=timezone.now(),
        )
        self.pending_rec = DonationRecord.objects.create(
            donor=self.donor, blood_component='Platelets',
            donation_date=today - timedelta(days=2), hospital_or_centre='Sunrise Hospital',
            units_donated=1, status='Completed', verification_status='Pending',
            recorded_by=self.hosp_user,
        )
        self.rejected_rec = DonationRecord.objects.create(
            donor=self.donor, blood_component='Plasma',
            donation_date=today - timedelta(days=8), hospital_or_centre='Sunrise Hospital',
            units_donated=1, status='Completed', verification_status='Rejected',
            recorded_by=self.hosp_user,
        )

    def test_pdf_generation_headers_and_permanent_unique_number(self):
        self.client.force_login(self.donor_user)
        url = reverse('donation_certificate_download', args=[self.verified_rec.pk])
        resp1 = self.client.get(url)
        self.assertEqual(resp1.status_code, 200)
        self.assertEqual(resp1['Content-Type'], 'application/pdf')
        self.assertEqual(resp1['X-Content-Type-Options'], 'nosniff')
        self.assertEqual(resp1['Cache-Control'], 'no-store')
        self.assertIn('attachment; filename="BloodConnect_Certificate_BC-', resp1['Content-Disposition'])
        self.assertTrue(resp1.content.startswith(b'%PDF-'))

        self.verified_rec.refresh_from_db()
        year = timezone.localdate().year
        self.assertEqual(self.verified_rec.certificate_number, f'BC-{year}-000001')

        # Second download preserves EXACT SAME permanent certificate number (no duplicate!)
        resp2 = self.client.get(url)
        self.assertEqual(resp2.status_code, 200)
        self.verified_rec.refresh_from_db()
        self.assertEqual(self.verified_rec.certificate_number, f'BC-{year}-000001')
        self.assertEqual(CertificateSequence.objects.get(year=year).last_number, 1)

        # Second distinct verified record gets next sequential unique number
        self.client.get(reverse('donation_certificate_download', args=[self.verified_rec_2.pk]))
        self.verified_rec_2.refresh_from_db()
        self.assertEqual(self.verified_rec_2.certificate_number, f'BC-{year}-000002')

        # Private info must never appear in raw PDF bytes
        self.assertNotIn(b'9899112233', resp1.content)
        self.assertNotIn(b'donor9.private@example.com', resp1.content)
        self.assertNotIn(b'STAGE9_SECRET_MEDICAL_NOTE', resp1.content)

    def test_pending_and_rejected_donations_cannot_generate_certificates(self):
        self.client.force_login(self.donor_user)
        self.assertEqual(self.client.get(reverse('donation_certificate_download', args=[self.pending_rec.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse('donation_certificate_download', args=[self.rejected_rec.pk])).status_code, 403)
        self.pending_rec.refresh_from_db()
        self.rejected_rec.refresh_from_db()
        self.assertIsNone(self.pending_rec.certificate_number)
        self.assertIsNone(self.rejected_rec.certificate_number)

        with self.assertRaises(ValueError):
            issue_certificate_number(self.pending_rec.pk)

    def test_certificate_download_permissions(self):
        url = reverse('donation_certificate_download', args=[self.verified_rec.pk])

        # Anonymous redirected to login
        self.assertEqual(self.client.get(url).status_code, 302)

        # Other donor forbidden (403)
        self.client.force_login(self.other_user)
        self.assertEqual(self.client.get(url).status_code, 403)

        # Another approved hospital that did NOT record this donation forbidden (403)
        self.client.force_login(self.other_hosp_user)
        self.assertEqual(self.client.get(url).status_code, 403)

        # Pending blood bank forbidden (403)
        self.client.force_login(self.pending_bb_user)
        self.assertEqual(self.client.get(url).status_code, 403)

        # Non-superuser staff who did not record it forbidden (403)
        self.client.force_login(self.staff_user)
        self.assertEqual(self.client.get(url).status_code, 403)

        # Recording approved hospital allowed (200)
        self.client.force_login(self.hosp_user)
        self.assertEqual(self.client.get(url).status_code, 200)

        # Superadmin allowed (200)
        self.client.force_login(self.superuser)
        self.assertEqual(self.client.get(url).status_code, 200)

    def test_public_certificate_verification_and_privacy(self):
        rec = issue_certificate_number(self.verified_rec.pk)
        self.assertEqual(mask_donor_name('Aarav Sharma'), 'A**** S*****')

        # Public (logged out) user can verify using certificate number
        resp = self.client.get(reverse('certificate_verify'), {'certificate_number': rec.certificate_number.lower()})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Valid &amp; Verified')
        self.assertContains(resp, rec.certificate_number)
        self.assertContains(resp, 'A**** S*****')
        self.assertContains(resp, 'O+')
        self.assertContains(resp, 'Sunrise Hospital (Hospital)')

        # Privacy: no full name, phone, email, medical note, or PDF download URL exposed!
        self.assertNotContains(resp, 'Aarav Sharma')
        self.assertNotContains(resp, '9899112233')
        self.assertNotContains(resp, 'donor9.private@example.com')
        self.assertNotContains(resp, 'STAGE9_SECRET_MEDICAL_NOTE')
        self.assertNotContains(resp, reverse('donation_certificate_download', args=[rec.pk]))

        # Invalid certificate number handled cleanly
        bad_resp = self.client.get(reverse('certificate_verify'), {'certificate_number': 'BC-2099-999999'})
        self.assertEqual(bad_resp.status_code, 200)
        self.assertContains(bad_resp, 'Certificate Not Found or Invalid')

        # If a previously verified record is later rejected, public verification rejects it
        rec.verification_status = 'Rejected'
        rec.save(update_fields=['verification_status'])
        # If a previously verified record is later rejected, public verification rejects it
        rec.verification_status = 'Rejected'
        rec.save(update_fields=['verification_status'])
        rev_resp = self.client.get(reverse('certificate_verify'), {'certificate_number': rec.certificate_number})
        self.assertContains(rev_resp, 'Certificate Not Found or Invalid')

    def test_cancelled_donation_cannot_be_verified_or_receive_certificate(self):
        cancelled = DonationRecord.objects.create(
            donor=self.donor,
            blood_component='Whole Blood',
            donation_date=timezone.localdate() - timedelta(days=3),
            hospital_or_centre='Sunrise Hospital',
            units_donated=1,
            status='Cancelled',
            verification_status='Pending',
            recorded_by=self.hosp_user,
        )
        # Cannot be verified by hospital or superadmin
        self.client.force_login(self.hosp_user)
        self.client.post(reverse('hospital_donation_verify', args=[cancelled.pk]), {'action': 'verify'})
        cancelled.refresh_from_db()
        self.assertEqual(cancelled.verification_status, 'Pending')

        self.client.force_login(self.superuser)
        self.client.post(reverse('admin_donation_verify', args=[cancelled.pk]), {'action': 'verify'})
        cancelled.refresh_from_db()
        self.assertEqual(cancelled.verification_status, 'Pending')

        # Cannot receive certificate even if somehow marked Verified while Cancelled
        cancelled.verification_status = 'Verified'
        cancelled.save(update_fields=['verification_status'])
        self.assertFalse(cancelled.can_issue_certificate)
        with self.assertRaises(ValueError):
            issue_certificate_number(cancelled.pk)

        self.client.force_login(self.donor_user)
        self.assertEqual(self.client.get(reverse('donation_certificate_download', args=[cancelled.pk])).status_code, 403)

    def test_record_donation_prefill_shortcut_and_no_deferred_fields(self):
        # Approved hospital creates blood request + accepted contact request
        hosp_req = BloodRequest.objects.create(
            requester=self.hosp_user, relationship='Other', patient_name='Hosp Patient',
            patient_age=34, blood_group='O+', blood_component='PRBC', urgency='Urgent',
            hospital_name='Sunrise Hospital', city='Indore', state='Madhya Pradesh',
            units_required=1, required_date=timezone.localdate(), contact_number='9899110001',
            status='Pending',
        )
        accepted_cr = ContactRequest.objects.create(
            requester=self.hosp_user, donor=self.donor, blood_request=hosp_req,
            patient_name='Hosp Patient', required_blood_group='O+',
            hospital_name='Sunrise Hospital', city='Indore', status='Accepted',
        )
        pending_cr = ContactRequest.objects.create(
            requester=self.other_hosp_user, donor=self.donor,
            patient_name='Other Patient', required_blood_group='O+',
            hospital_name='Other Hospital', city='Indore', status='Pending',
        )

        initial_count = DonationRecord.objects.count()
        self.client.force_login(self.hosp_user)
        resp = self.client.get(reverse('hospital_dashboard'), {'contact_request': accepted_cr.pk})
        self.assertEqual(resp.status_code, 200)
        # Shortcut button & prefilled banner shown, NOTHING auto-created
        self.assertContains(resp, f'?contact_request={accepted_cr.pk}#record-donation-card')
        self.assertContains(resp, accepted_cr.request_id)
        self.assertEqual(resp.context['donation_form'].initial['donor'], self.donor.pk)
        self.assertEqual(resp.context['donation_form'].initial['blood_request'], hosp_req.pk)
        self.assertEqual(resp.context['donation_form'].initial['blood_component'], 'PRBC')
        self.assertEqual(DonationRecord.objects.count(), initial_count)
        # Hospital Recorded Donations table shows Units & Status columns
        self.assertContains(resp, '<th>Units</th>')
        self.assertContains(resp, '<th>Status</th>')
        self.assertContains(resp, 'Completed')

        # Other org's pending contact request must NOT prefill
        bad_resp = self.client.get(reverse('hospital_dashboard'), {'contact_request': pending_cr.pk})
        self.assertIsNone(bad_resp.context['prefilled_contact_request'])
        self.assertEqual(bad_resp.context['donation_form'].initial, {})

        # Verify blood_bank_dashboard_view loads blood_component & verification_status with NO deferred fields
        bb_user = User.objects.create_user(username='st9_bb_ok', email='bbok9@example.com', password='SafePass123!')
        BloodBankProfile.objects.create(
            user=bb_user, blood_bank_name='Approved BB 9',
            license_number='BB-ST9-OK', registration_details='Licensed 2026-2030.',
            official_email='bbok9org@example.com', contact_number='9899110099',
            address='9 BB Rd', city='Indore', state='Madhya Pradesh', pincode='452009',
            authorized_representative='Mr. OK', license_document=self._pdf(),
            verification_status='Approved',
        )
        bb_cr = ContactRequest.objects.create(
            requester=bb_user, donor=self.donor,
            patient_name='BB Patient', required_blood_group='O+',
            hospital_name='Approved BB 9', city='Indore', status='Accepted',
        )
        DonationRecord.objects.create(
            donor=self.donor, blood_component='Platelets',
            donation_date=timezone.localdate() - timedelta(days=15),
            hospital_or_centre='Approved BB 9', units_donated=2,
            status='Completed', verification_status='Pending', recorded_by=bb_user,
        )
        self.client.force_login(bb_user)
        bb_resp = self.client.get(reverse('blood_bank_dashboard'), {'contact_request': bb_cr.pk})
        self.assertEqual(bb_resp.status_code, 200)
        self.assertContains(bb_resp, bb_cr.request_id)
        for rec in bb_resp.context['donations']:
            deferred = rec.get_deferred_fields()
            self.assertNotIn('blood_component', deferred)
            self.assertNotIn('verification_status', deferred)


class AdminAnalyticsStage10Tests(TestCase):
    """Tests for Stage 10 Super Admin Analytics Dashboard, Permissions, Filters, Inventory, and CSV Export."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._temp_private_media = tempfile.mkdtemp(prefix='bc_stage10_media_')
        cls._media_override = override_settings(PRIVATE_MEDIA_ROOT=cls._temp_private_media)
        cls._media_override.enable()

    @classmethod
    def tearDownClass(cls):
        cls._media_override.disable()
        shutil.rmtree(cls._temp_private_media, ignore_errors=True)
        super().tearDownClass()

    def _pdf(self):
        return SimpleUploadedFile('doc.pdf', b'%PDF-1.4\n%%EOF', content_type='application/pdf')

    def setUp(self):
        today = timezone.localdate()
        self.superuser = User.objects.create_superuser(username='st10_super', email='sa10@example.com', password='SafePass123!')
        self.staff_user = User.objects.create_user(username='st10_staff', email='staff10@example.com', password='SafePass123!', is_staff=True)
        self.regular_user = User.objects.create_user(username='st10_user', email='user10.private@example.com', password='SafePass123!')
        self.hosp_user = User.objects.create_user(username='st10_hosp', email='hosp10@example.com', password='SafePass123!')
        self.bb_approved_user = User.objects.create_user(username='st10_bb_ok', email='bb10ok@example.com', password='SafePass123!')
        self.bb_pending_user = User.objects.create_user(username='st10_bb_pend', email='bb10pend@example.com', password='SafePass123!')

        self.donor1 = DonorProfile.objects.create(
            user=self.regular_user, full_name='SECRET_DONOR_ONE', age=25, blood_group='O+',
            phone_number='9811100001', city='Indore', state='Madhya Pradesh',
            is_verified=True, is_available=True, medical_history='STAGE10_SECRET_MED',
        )
        self.donor2 = DonorProfile.objects.create(
            user=self.staff_user, full_name='Donor Two', age=30, blood_group='A-',
            phone_number='9811100002', city='Bhopal', state='Madhya Pradesh',
            is_verified=False, is_available=False,
        )

        self.hospital = HospitalProfile.objects.create(
            user=self.hosp_user, hospital_name='City Hospital 10', hospital_type='Private',
            registration_number='HOSP-ST10-01', official_email='ch10@example.com',
            contact_number='9811100010', address='1 Main Rd', city='Indore',
            state='Madhya Pradesh', pincode='452001', authorized_representative='Dr. Ten',
            supporting_document=self._pdf(), verification_status='Approved',
        )
        self.bb_approved = BloodBankProfile.objects.create(
            user=self.bb_approved_user, blood_bank_name='Approved BB 10',
            license_number='BB-ST10-OK', registration_details='Valid License 2026-2030.',
            official_email='bbok10@example.com', contact_number='9811100020',
            address='2 BB Rd', city='Indore', state='Madhya Pradesh', pincode='452002',
            authorized_representative='Mr. OK', license_document=self._pdf(),
            verification_status='Approved',
        )
        self.bb_pending = BloodBankProfile.objects.create(
            user=self.bb_pending_user, blood_bank_name='Pending BB 10',
            license_number='BB-ST10-PEND', registration_details='Awaiting review.',
            official_email='bbpend10@example.com', contact_number='9811100021',
            address='3 BB Rd', city='Indore', state='Madhya Pradesh', pincode='452003',
            authorized_representative='Mr. Pend', license_document=self._pdf(),
            verification_status='Pending',
        )

        # Requests
        BloodRequest.objects.create(
            requester=self.regular_user, relationship='Self', patient_name='SECRET_PATIENT_10',
            patient_age=40, blood_group='O+', blood_component='PRBC', urgency='Emergency',
            hospital_name='City Hospital 10', city='Indore', state='Madhya Pradesh',
            units_required=2, required_date=today, contact_number='9990001111',
            additional_info='STAGE10_PATIENT_SECRET', status='Pending',
        )
        BloodRequest.objects.create(
            requester=self.regular_user, relationship='Father', patient_name='Patient Done',
            patient_age=60, blood_group='A-', blood_component='Whole Blood', urgency='Urgent',
            hospital_name='City Hospital 10', city='Bhopal', state='Madhya Pradesh',
            units_required=1, required_date=today, contact_number='9990001112', status='Completed',
        )
        BloodRequest.objects.create(
            requester=self.regular_user, relationship='Other', patient_name='Patient Cancel',
            patient_age=33, blood_group='O+', blood_component='Plasma', urgency='Normal',
            hospital_name='City Hospital 10', city='Indore', state='Madhya Pradesh',
            units_required=1, required_date=today, contact_number='9990001113', status='Cancelled',
        )

        # Verified donation
        DonationRecord.objects.create(
            donor=self.donor1, blood_component='PRBC',
            donation_date=today - timedelta(days=3), hospital_or_centre='Approved BB 10',
            units_donated=1, status='Completed', verification_status='Verified',
            verified_by=self.superuser, verified_at=timezone.now(),
        )

        # Inventory: approved active (5), approved low (2), approved expired (9), UNAPPROVED active (50!)
        BloodInventory.objects.create(
            blood_bank=self.bb_approved, blood_group='O+', blood_component='PRBC',
            available_units=5, collection_date=today - timedelta(days=2),
            expiry_date=today + timedelta(days=20), status='Available',
        )
        BloodInventory.objects.create(
            blood_bank=self.bb_approved, blood_group='A-', blood_component='Platelets',
            available_units=2, collection_date=today - timedelta(days=1),
            expiry_date=today + timedelta(days=4), status='Available',
        )
        BloodInventory.objects.create(
            blood_bank=self.bb_approved, blood_group='B+', blood_component='Whole Blood',
            available_units=9, collection_date=today - timedelta(days=40),
            expiry_date=today - timedelta(days=2), status='Available',
        )
        BloodInventory.objects.create(
            blood_bank=self.bb_pending, blood_group='O+', blood_component='Whole Blood',
            available_units=50, collection_date=today - timedelta(days=1),
            expiry_date=today + timedelta(days=20), status='Available',
        )

    def test_permissions_superadmin_only(self):
        analytics_url = reverse('admin_analytics')
        export_url = reverse('admin_analytics_export')

        # Anonymous redirected to login
        self.assertEqual(self.client.get(analytics_url).status_code, 302)
        self.assertEqual(self.client.get(export_url).status_code, 302)

        # Regular user, donor, hospital, blood bank, and non-superuser staff ALL forbidden (403)
        for denied_user in (self.regular_user, self.hosp_user, self.bb_approved_user, self.staff_user):
            self.client.force_login(denied_user)
            self.assertEqual(self.client.get(analytics_url).status_code, 403)
            self.assertEqual(self.client.get(export_url).status_code, 403)

        # Superadmin allowed (200)
        self.client.force_login(self.superuser)
        self.assertEqual(self.client.get(analytics_url).status_code, 200)

    def test_statistics_blood_groups_and_inventory_calculations(self):
        self.client.force_login(self.superuser)
        resp = self.client.get(reverse('admin_analytics'))
        self.assertEqual(resp.status_code, 200)

        s = resp.context['summary']
        self.assertEqual(s['total_users'], 6)
        self.assertEqual(s['total_donors'], 2)
        self.assertEqual(s['verified_donors'], 1)
        self.assertEqual(s['available_donors'], 1)
        self.assertEqual(s['unavailable_donors'], 1)
        self.assertEqual(s['total_blood_requests'], 3)
        self.assertEqual(s['pending_blood_requests'], 1)
        self.assertEqual(s['fulfilled_blood_requests'], 1)
        self.assertEqual(s['cancelled_blood_requests'], 1)
        self.assertEqual(s['total_verified_donations'], 1)
        self.assertEqual(s['total_hospitals'], 1)
        self.assertEqual(s['approved_hospitals'], 1)
        self.assertEqual(s['total_blood_banks'], 2)
        self.assertEqual(s['approved_blood_banks'], 1)
        self.assertEqual(s['pending_blood_banks'], 1)

        # Inventory MUST count ONLY approved non-expired stock: 5 + 2 = 7 (excludes 9 expired & 50 unapproved!)
        inv = resp.context['inventory_summary']
        self.assertEqual(inv['total_available_stock'], 7)
        self.assertEqual(inv['low_stock_entries'], 1)
        self.assertEqual(inv['expired_stock_entries'], 1)
        self.assertEqual(inv['expired_stock_units'], 9)
        self.assertEqual(inv['out_of_stock_count'], 30)  # 32 pairs - 2 active pairs

        bg_map = {r['blood_group']: r for r in resp.context['blood_group_rows']}
        self.assertEqual(bg_map['O+']['total_donors'], 1)
        self.assertEqual(bg_map['O+']['available_donors'], 1)
        self.assertEqual(bg_map['O+']['pending_requests'], 1)
        self.assertEqual(bg_map['O+']['inventory_units'], 5)
        self.assertEqual(bg_map['A-']['total_donors'], 1)
        self.assertEqual(bg_map['A-']['available_donors'], 0)
        self.assertEqual(bg_map['A-']['inventory_units'], 2)

        # Privacy: no private donor/patient names, phones, emails, or medical notes on dashboard
        self.assertNotContains(resp, 'SECRET_DONOR_ONE')
        self.assertNotContains(resp, 'SECRET_PATIENT_10')
        self.assertNotContains(resp, 'STAGE10_SECRET_MED')
        self.assertNotContains(resp, 'STAGE10_PATIENT_SECRET')
        self.assertNotContains(resp, 'user10.private@example.com')

    def test_date_filters_and_custom_range(self):
        today = timezone.localdate()
        self.assertEqual(resolve_date_range('7d', today=today)[0], '7d')
        self.assertEqual(resolve_date_range('30d', today=today)[0], '30d')
        self.assertEqual(resolve_date_range('6m', today=today)[0], '6m')
        self.assertEqual(resolve_date_range('12m', today=today)[0], '12m')
        self.assertEqual(
            resolve_date_range('custom', '2026-01-01', '2026-01-31', today=today)[0],
            'custom',
        )
        # Reversed invalid custom range safely falls back to 12m
        self.assertEqual(
            resolve_date_range('custom', '2026-12-31', '2026-01-01', today=today)[0],
            '12m',
        )

        self.client.force_login(self.superuser)
        # Past range excludes today's requests
        past = self.client.get(reverse('admin_analytics'), {
            'period': 'custom',
            'start': '2020-01-01',
            'end': '2020-01-31',
        })
        self.assertEqual(past.status_code, 200)
        self.assertEqual(past.context['request_stats']['emergency'], 0)

    def test_csv_export_reports_sanitization_and_privacy(self):
        self.assertEqual(sanitize_csv_cell('=SUM(A1:A2)'), "'=SUM(A1:A2)")
        self.assertEqual(sanitize_csv_cell('Normal'), 'Normal')

        self.client.force_login(self.superuser)
        for report in ('summary', 'blood_groups', 'monthly', 'inventory', 'cities', 'organizations'):
            resp = self.client.get(reverse('admin_analytics_export'), {'report': report, 'period': '12m'})
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp['Content-Type'], 'text/csv; charset=utf-8')
            self.assertEqual(resp['X-Content-Type-Options'], 'nosniff')
            self.assertEqual(resp['Cache-Control'], 'no-store')
            self.assertIn('attachment;', resp['Content-Disposition'])
            body = resp.content.decode('utf-8')
            self.assertNotIn('SECRET_DONOR_ONE', body)
            self.assertNotIn('SECRET_PATIENT_10', body)
            self.assertNotIn('STAGE10_SECRET_MED', body)
            self.assertNotIn('STAGE10_PATIENT_SECRET', body)
            self.assertNotIn('user10.private@example.com', body)
            self.assertNotIn('9811100001', body)


class SeedDemoDataCommandTests(TestCase):
    """Verify idempotency, safety defaults, labeling, and real-record isolation of seed_demo_data."""

    def setUp(self):
        self.tmp_private_media = tempfile.mkdtemp(prefix='bc_demo_test_')
        self.addCleanup(lambda: shutil.rmtree(self.tmp_private_media, ignore_errors=True))
        self.real_user = User.objects.create_user(
            username='real_existing_user',
            email='real.user@example.org',
            password='RealUserPass!99',
        )
        self.real_donor = DonorProfile.objects.create(
            user=self.real_user,
            full_name='Real Existing Donor',
            age=30,
            blood_group='O+',
            phone_number='9111100099',
            city='Indore',
            state='Madhya Pradesh',
            is_available=True,
            is_verified=True,
        )

    def test_requires_password_env_and_flag_guard(self):
        import io
        import os
        from django.core.management import CommandError, call_command

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop('DEMO_ACCOUNT_PASSWORD', None)
            with self.assertRaises(CommandError):
                call_command('seed_demo_data')

        with self.assertRaises(CommandError):
            call_command('seed_demo_data', '--allow-demo-donor-search')

        # --dry-run works without password and writes nothing
        call_command('seed_demo_data', '--dry-run', stdout=io.StringIO())
        self.assertEqual(DonorProfile.objects.count(), 1)

    def test_safe_default_mode_idempotency_and_real_record_isolation(self):
        import io
        import os
        from django.core import mail
        from django.core.management import call_command

        # Create a non-demo user colliding with demo_donor_18 to ensure skip-without-overwrite
        colliding = User.objects.create_user(
            username='demo_donor_18',
            email='real.collision@example.org',
            password='KeepMyPassword!1',
        )

        out = io.StringIO()
        with override_settings(PRIVATE_MEDIA_ROOT=self.tmp_private_media):
            with patch.dict(os.environ, {'DEMO_ACCOUNT_PASSWORD': 'UnitTestDemoPass!2026'}):
                call_command('seed_demo_data', stdout=out)
                # Running a second time must create zero duplicates
                call_command('seed_demo_data', stdout=io.StringIO())

        # Password never printed in stdout
        self.assertNotIn('UnitTestDemoPass!2026', out.getvalue())

        # Zero emails sent to anyone
        self.assertEqual(len(mail.outbox), 0)

        # Real existing donor & colliding user completely untouched
        self.real_donor.refresh_from_db()
        self.assertEqual(self.real_donor.full_name, 'Real Existing Donor')
        self.assertTrue(self.real_donor.is_available)
        self.assertEqual(Notification.objects.filter(recipient=self.real_user).count(), 0)
        colliding.refresh_from_db()
        self.assertEqual(colliding.email, 'real.collision@example.org')
        self.assertTrue(colliding.check_password('KeepMyPassword!1'))

        # Demo donors: 17 created (demo_donor_18 skipped safely), ALL [DEMO], unverified & unavailable
        demo_donors = DonorProfile.objects.exclude(user=self.real_user)
        self.assertEqual(demo_donors.count(), 17)
        for dp in demo_donors:
            self.assertTrue(dp.full_name.startswith('[DEMO] '))
            self.assertTrue(dp.user.email.endswith('@bloodconnect-demo.invalid'))
            self.assertTrue(dp.phone_number.startswith('00000000'))
            self.assertFalse(dp.is_verified)
            self.assertFalse(dp.is_available)

        # Safe default: all orgs Pending, all donations Pending, zero certificates issued
        self.assertEqual(HospitalProfile.objects.filter(verification_status='Pending').count(), 2)
        self.assertEqual(BloodBankProfile.objects.filter(verification_status='Pending').count(), 2)
        self.assertEqual(BloodRequest.objects.count(), 6)
        self.assertEqual(ContactRequest.objects.count(), 3)
        self.assertEqual(BloodInventory.objects.count(), 12)
        self.assertEqual(BloodInventoryLog.objects.count(), 12)
        self.assertEqual(DonationRecord.objects.filter(verification_status='Pending').count(), 8)
        self.assertEqual(DonationRecord.objects.filter(verification_status='Verified').count(), 0)
        self.assertEqual(DonationRecord.objects.exclude(certificate_number__isnull=True).count(), 0)
        self.assertEqual(Notification.objects.count(), 6)

    def test_confirm_viva_demo_mode_and_optional_search_flag(self):
        import io
        import os
        from django.core.management import call_command

        with override_settings(PRIVATE_MEDIA_ROOT=self.tmp_private_media):
            with patch.dict(os.environ, {'DEMO_ACCOUNT_PASSWORD': 'UnitTestDemoPass!2026'}):
                call_command('seed_demo_data', '--confirm-viva-demo', stdout=io.StringIO())
                call_command('seed_demo_data', '--confirm-viva-demo', stdout=io.StringIO())

        # 1 hospital & 1 blood bank Approved; 1 each remain Pending
        self.assertEqual(HospitalProfile.objects.filter(verification_status='Approved').count(), 1)
        self.assertEqual(HospitalProfile.objects.filter(verification_status='Pending').count(), 1)
        self.assertEqual(BloodBankProfile.objects.filter(verification_status='Approved').count(), 1)
        self.assertEqual(BloodBankProfile.objects.filter(verification_status='Pending').count(), 1)

        # 4 Verified + 4 Pending demo donations, ZERO certificate numbers generated
        self.assertEqual(DonationRecord.objects.filter(verification_status='Verified').count(), 4)
        self.assertEqual(DonationRecord.objects.filter(verification_status='Pending').count(), 4)
        self.assertEqual(DonationRecord.objects.exclude(certificate_number__isnull=True).count(), 0)

        # 6 demo donors verified, STILL unavailable without --allow-demo-donor-search
        demo_donors = DonorProfile.objects.exclude(user=self.real_user)
        self.assertEqual(demo_donors.count(), 18)
        self.assertEqual(demo_donors.filter(is_verified=True).count(), 6)
        self.assertEqual(demo_donors.filter(is_available=True).count(), 0)

        # Separate DB test for --allow-demo-donor-search
        DonorProfile.objects.exclude(user=self.real_user).delete()
        User.objects.filter(username__startswith='demo_').delete()
        with override_settings(PRIVATE_MEDIA_ROOT=self.tmp_private_media):
            with patch.dict(os.environ, {'DEMO_ACCOUNT_PASSWORD': 'UnitTestDemoPass!2026'}):
                call_command(
                    'seed_demo_data',
                    '--confirm-viva-demo',
                    '--allow-demo-donor-search',
                    stdout=io.StringIO(),
                )
        demo_donors_after = DonorProfile.objects.exclude(user=self.real_user)
        self.assertEqual(demo_donors_after.filter(is_verified=True, is_available=True).count(), 6)
        self.assertEqual(demo_donors_after.filter(is_available=False).count(), 12)
        # Ensure donor search returns [DEMO] entries without exposing private fields
        resp = self.client.get(reverse('donor_search'), {'blood_group': 'O+', 'city': 'Indore'})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, '[DEMO] Donor 01')
        self.assertNotContains(resp, '0000000001')
        self.assertNotContains(resp, 'bloodconnect-demo.invalid')
