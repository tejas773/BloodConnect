from datetime import timedelta

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import BloodRequest, ContactRequest, DonationRecord, DonorProfile, Notification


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
            'patient_name': 'Suresh Gupta',
            'blood_group': 'O+',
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
            'patient_name': 'Arjun Nair',
            'blood_group': 'A+',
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

        # Mark donation as Completed -> syncs donor.last_donation_date and notifies donor
        self.client.post(reverse('admin_donation_status', args=[record.pk]), {'status': 'Completed'})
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
