"""
Idempotent management command to populate clearly labeled [DEMO] data for college
viva demonstrations without modifying or deleting any real database records.

Safety rules enforced:
- Passwords are NEVER hardcoded; DEMO_ACCOUNT_PASSWORD must be provided via env var.
- All demo emails use RFC 2606 non-routable @bloodconnect-demo.invalid addresses.
- All demo phone numbers use reserved fictional 00000000xx digits (pincode 00000x).
- Every sample record is unmistakably prefixed with [DEMO].
- By default, demo donors are UNVERIFIED and UNAVAILABLE, demo organizations are
  PENDING, and demo donations are PENDING (no certificates issued).
- Pass --confirm-viva-demo (isolated demo DB only) to approve 1 [DEMO] hospital,
  1 [DEMO] blood bank, and verify half of the [DEMO] donations (leaving the rest Pending
  and never pre-generating certificate numbers).
- Pass --allow-demo-donor-search (only with --confirm-viva-demo) to mark 6 verified
  [DEMO] donors as available solely so donor search filters can be demonstrated.
- Never triggers emergency email alerts or modifies existing real records.
"""

from datetime import date, timedelta
from decimal import Decimal
import io
import os

from django.contrib.auth.models import User
from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from donors.models import (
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

DEMO_EMAIL_DOMAIN = 'bloodconnect-demo.invalid'
DEMO_USER_PREFIX = 'demo_'
DEMO_MIN_PASSWORD_LEN = 10

DEMO_DONORS = [
    # (username, full_name, age, gender, weight, blood_group, city, state, phone, days_ago_last)
    ('demo_donor_01', '[DEMO] Donor 01', 24, 'Male', '68.00', 'O+', 'Indore', 'Madhya Pradesh', '0000000001', 120),
    ('demo_donor_02', '[DEMO] Donor 02', 27, 'Female', '56.50', 'A+', 'Indore', 'Madhya Pradesh', '0000000002', 140),
    ('demo_donor_03', '[DEMO] Donor 03', 31, 'Male', '74.00', 'B+', 'Dewas', 'Madhya Pradesh', '0000000003', 105),
    ('demo_donor_04', '[DEMO] Donor 04', 29, 'Female', '59.00', 'O-', 'Ujjain', 'Madhya Pradesh', '0000000004', 180),
    ('demo_donor_05', '[DEMO] Donor 05', 35, 'Male', '78.50', 'AB+', 'Bhopal', 'Madhya Pradesh', '0000000005', 95),
    ('demo_donor_06', '[DEMO] Donor 06', 22, 'Female', '54.00', 'A-', 'Mumbai', 'Maharashtra', '0000000006', None),
    ('demo_donor_07', '[DEMO] Donor 07', 26, 'Male', '71.00', 'B-', 'Thane', 'Maharashtra', '0000000007', 200),
    ('demo_donor_08', '[DEMO] Donor 08', 33, 'Other', '64.00', 'AB-', 'Navi Mumbai', 'Maharashtra', '0000000008', None),
    ('demo_donor_09', '[DEMO] Donor 09', 28, 'Male', '69.50', 'O+', 'Pune', 'Maharashtra', '0000000009', 150),
    ('demo_donor_10', '[DEMO] Donor 10', 30, 'Female', '57.00', 'A+', 'New Delhi', 'Delhi', '0000000010', 110),
    ('demo_donor_11', '[DEMO] Donor 11', 25, 'Male', '66.00', 'B+', 'Noida', 'Uttar Pradesh', '0000000011', None),
    ('demo_donor_12', '[DEMO] Donor 12', 32, 'Female', '61.50', 'O+', 'Ahmedabad', 'Gujarat', '0000000012', 130),
    ('demo_donor_13', '[DEMO] Donor 13', 29, 'Male', '73.00', 'O-', 'Gandhinagar', 'Gujarat', '0000000013', None),
    ('demo_donor_14', '[DEMO] Donor 14', 23, 'Female', '55.00', 'A+', 'Jaipur', 'Rajasthan', '0000000014', 160),
    ('demo_donor_15', '[DEMO] Donor 15', 34, 'Male', '80.00', 'B+', 'Bengaluru', 'Karnataka', '0000000015', 115),
    ('demo_donor_16', '[DEMO] Donor 16', 27, 'Female', '58.00', 'AB+', 'Hyderabad', 'Telangana', '0000000016', None),
    ('demo_donor_17', '[DEMO] Donor 17', 38, 'Male', '76.00', 'A-', 'Chennai', 'Tamil Nadu', '0000000017', 210),
    ('demo_donor_18', '[DEMO] Donor 18', 21, 'Prefer not to say', '62.00', 'B-', 'Kolkata', 'West Bengal', '0000000018', None),
]

# First 6 donors marked verified (and optionally available only with --allow-demo-donor-search)
DEMO_VIVA_VERIFIED_DONORS = {
    'demo_donor_01',
    'demo_donor_02',
    'demo_donor_03',
    'demo_donor_04',
    'demo_donor_06',
    'demo_donor_09',
}

DEMO_BLOOD_REQUESTS = [
    # (request_id, owner_username, rel, patient, age, gender, group, comp, urgency, hospital, city, state, units, days_offset, phone, status)
    ('BC-DEMO-0001', 'demo_user', 'Father', '[DEMO] Sample Patient 01', 58, 'Male', 'O+', 'Whole Blood', 'Emergency', '[DEMO] City Care Hospital', 'Indore', 'Madhya Pradesh', 2, 1, '0000000051', 'Pending'),
    ('BC-DEMO-0002', 'demo_user', 'Mother', '[DEMO] Sample Patient 02', 52, 'Female', 'A+', 'PRBC', 'Urgent', '[DEMO] City Care Hospital', 'Indore', 'Madhya Pradesh', 2, 3, '0000000052', 'Accepted'),
    ('BC-DEMO-0003', 'demo_user', 'Self', '[DEMO] Sample Patient 03', 29, 'Male', 'B+', 'Platelets', 'Normal', '[DEMO] Hope Regional Blood Bank', 'Dewas', 'Madhya Pradesh', 1, 5, '0000000053', 'Pending'),
    ('BC-DEMO-0004', 'demo_hospital_01', 'Other', '[DEMO] Sample Patient 04', 41, 'Female', 'O-', 'PRBC', 'Urgent', '[DEMO] City Care Hospital', 'Indore', 'Madhya Pradesh', 1, 2, '0000000054', 'Pending'),
    ('BC-DEMO-0005', 'demo_hospital_01', 'Child', '[DEMO] Sample Patient 05', 11, 'Male', 'AB+', 'Plasma', 'Normal', '[DEMO] City Care Hospital', 'Indore', 'Madhya Pradesh', 1, 7, '0000000055', 'Completed'),
    ('BC-DEMO-0006', 'demo_user', 'Spouse', '[DEMO] Sample Patient 06', 34, 'Female', 'A-', 'Whole Blood', 'Normal', '[DEMO] Lifeline General Hospital', 'Mumbai', 'Maharashtra', 1, 10, '0000000056', 'Cancelled'),
]

DEMO_INVENTORY = [
    # (blood_group, component, units, collected_days_ago, expires_days_from_now, status, note)
    ('O+', 'Whole Blood', 12, 6, 29, 'Available', '[DEMO] Sample stock — not real blood'),
    ('O-', 'PRBC', 2, 10, 25, 'Available', '[DEMO] Low-stock sample entry'),
    ('A+', 'Whole Blood', 9, 4, 31, 'Available', '[DEMO] Sample stock — not real blood'),
    ('A-', 'PRBC', 3, 12, 23, 'Available', '[DEMO] Low-stock sample entry'),
    ('B+', 'Platelets', 4, 1, 4, 'Available', '[DEMO] Expiring-soon sample entry'),
    ('B-', 'Whole Blood', 5, 8, 27, 'Available', '[DEMO] Sample stock — not real blood'),
    ('AB+', 'Plasma', 10, 15, 90, 'Available', '[DEMO] Sample stock — not real blood'),
    ('AB-', 'Plasma', 0, 20, 60, 'Depleted', '[DEMO] Out-of-stock sample entry'),
    ('O+', 'Platelets', 3, 6, -2, 'Expired', '[DEMO] Expired sample entry (excluded from live stock)'),
    ('A+', 'PRBC', 4, 9, 26, 'Reserved', '[DEMO] Reserved sample entry'),
    ('B+', 'Whole Blood', 8, 5, 30, 'Available', '[DEMO] Sample stock — not real blood'),
    ('O+', 'Plasma', 6, 14, 120, 'Available', '[DEMO] Sample stock — not real blood'),
]

DEMO_DONATIONS = [
    # (donor_username, days_ago, component, centre, units, status, verify_in_viva_mode, req_id_or_none)
    ('demo_donor_01', 120, 'Whole Blood', '[DEMO] Hope Regional Blood Bank', 1, 'Completed', True, None),
    ('demo_donor_02', 140, 'PRBC', '[DEMO] City Care Hospital', 1, 'Completed', True, 'BC-DEMO-0005'),
    ('demo_donor_03', 105, 'Platelets', '[DEMO] Hope Regional Blood Bank', 1, 'Completed', True, None),
    ('demo_donor_04', 180, 'Whole Blood', '[DEMO] City Care Hospital', 1, 'Completed', True, None),
    ('demo_donor_05', 14, 'Whole Blood', '[DEMO] Hope Regional Blood Bank', 1, 'Completed', False, None),
    ('demo_donor_09', 7, 'PRBC', '[DEMO] City Care Hospital', 1, 'Completed', False, 'BC-DEMO-0002'),
    ('demo_donor_10', 3, 'Whole Blood', '[DEMO] Hope Regional Blood Bank', 1, 'Scheduled', False, None),
    ('demo_donor_12', 20, 'Plasma', '[DEMO] City Care Hospital', 1, 'Completed', False, None),
]


def _build_demo_pdf_bytes(title, ref_number):
    """Create a small valid PDF clearly marked as a DEMO placeholder document."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    width, height = A4
    c.setTitle(f'DEMO Placeholder Document - {ref_number}')
    c.setFont('Helvetica-Bold', 18)
    c.drawCentredString(width / 2, height - 140, 'DEMO PLACEHOLDER DOCUMENT')
    c.setFont('Helvetica-Bold', 13)
    c.drawCentredString(width / 2, height - 175, title)
    c.setFont('Helvetica', 11)
    c.drawCentredString(width / 2, height - 205, f'Reference: {ref_number}')
    c.drawCentredString(
        width / 2,
        height - 250,
        'NOT A REAL HOSPITAL, BLOOD BANK, OR GOVERNMENT LICENSE DOCUMENT.',
    )
    c.drawCentredString(
        width / 2,
        height - 272,
        'Generated solely for academic BloodConnect demonstration purposes.',
    )
    c.showPage()
    c.save()
    return buf.getvalue()


class Command(BaseCommand):
    help = (
        'Idempotently seed clearly labeled [DEMO] data for viva demonstrations. '
        'Requires DEMO_ACCOUNT_PASSWORD in the environment; never touches real records.'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--confirm-viva-demo',
            action='store_true',
            help=(
                'Explicitly opt in to approving 1 [DEMO] hospital, 1 [DEMO] blood bank, '
                'verifying 6 [DEMO] donors (still unavailable), and verifying 4 [DEMO] donations '
                '(no certificates generated). Use ONLY on an isolated demo instance.'
            ),
        )
        parser.add_argument(
            '--allow-demo-donor-search',
            action='store_true',
            help=(
                'Explicitly mark 6 verified [DEMO] donors as available so donor search '
                'can be demonstrated. Requires --confirm-viva-demo. Do NOT use on a live '
                'production site serving real patients.'
            ),
        )
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Show what would be created without modifying the database.',
        )

    def handle(self, *args, **options):
        confirm_viva = options['confirm_viva_demo']
        allow_search = options['allow_demo_donor_search']
        dry_run = options['dry_run']

        if allow_search and not confirm_viva:
            raise CommandError(
                '--allow-demo-donor-search requires --confirm-viva-demo.'
            )

        if dry_run:
            self.stdout.write(
                self.style.NOTICE(
                    f'[DRY RUN] Would ensure: 1 demo user, {len(DEMO_DONORS)} demo donors, '
                    f'2 demo hospitals, 2 demo blood banks, {len(DEMO_BLOOD_REQUESTS)} demo blood requests, '
                    f'3 demo contact requests, {len(DEMO_INVENTORY)} demo inventory entries, '
                    f'{len(DEMO_DONATIONS)} demo donations, and 6 demo notifications. '
                    f'confirm_viva_demo={confirm_viva}, allow_demo_donor_search={allow_search}.'
                )
            )
            return

        demo_password = os.environ.get('DEMO_ACCOUNT_PASSWORD', '')
        if not demo_password or len(demo_password) < DEMO_MIN_PASSWORD_LEN:
            raise CommandError(
                f'Set DEMO_ACCOUNT_PASSWORD environment variable (at least '
                f'{DEMO_MIN_PASSWORD_LEN} characters) before running seed_demo_data. '
                'Passwords are never hardcoded or printed.'
            )

        if allow_search:
            self.stdout.write(
                self.style.WARNING(
                    'WARNING: --allow-demo-donor-search is enabled. 6 [DEMO] donors will be '
                    'marked available strictly for isolated viva demonstration.'
                )
            )

        counts = {
            'users': 0,
            'donors': 0,
            'hospitals': 0,
            'blood_banks': 0,
            'blood_requests': 0,
            'contact_requests': 0,
            'inventory': 0,
            'donations': 0,
            'notifications': 0,
            'skipped_collisions': 0,
        }
        today = timezone.localdate()

        with transaction.atomic():
            def ensure_demo_user(username, first_name, last_name, email):
                existing = User.objects.filter(username=username).first()
                if existing:
                    if not existing.email.lower().endswith(f'@{DEMO_EMAIL_DOMAIN}'):
                        counts['skipped_collisions'] += 1
                        self.stdout.write(
                            self.style.WARNING(
                                f'Skipping username "{username}": already exists as a non-demo user.'
                            )
                        )
                        return None
                    return existing

                user = User(
                    username=username,
                    first_name=first_name,
                    last_name=last_name,
                    email=email,
                    is_staff=False,
                    is_superuser=False,
                    is_active=True,
                )
                user.set_password(demo_password)
                user.save()
                counts['users'] += 1
                return user

            # 1. Standard demo requester account
            demo_user = ensure_demo_user(
                'demo_user',
                '[DEMO]',
                'Requester',
                f'demo.user@{DEMO_EMAIL_DOMAIN}',
            )

            # 2. 18 demo donors across all 8 blood groups & varied cities
            donor_users = {}
            donor_profiles = {}
            for idx, row in enumerate(DEMO_DONORS, start=1):
                uname, full_name, age, gender, weight, bg, city, state, phone, days_ago = row
                u = ensure_demo_user(
                    uname,
                    '[DEMO]',
                    f'Donor {idx:02d}',
                    f'{uname.replace("_", ".")}@{DEMO_EMAIL_DOMAIN}',
                )
                if not u:
                    continue
                donor_users[uname] = u

                existing_dp = DonorProfile.objects.filter(user=u).first()
                if existing_dp:
                    donor_profiles[uname] = existing_dp
                    continue

                is_verified = bool(confirm_viva and uname in DEMO_VIVA_VERIFIED_DONORS)
                is_available = bool(allow_search and is_verified)
                last_date = (today - timedelta(days=days_ago)) if days_ago is not None else None
                dob = date(today.year - age, 1, min(idx, 28))

                dp = DonorProfile.objects.create(
                    user=u,
                    full_name=full_name,
                    date_of_birth=dob,
                    age=age,
                    gender=gender,
                    weight_kg=Decimal(weight),
                    height_cm=165 + (idx % 18),
                    blood_group=bg,
                    phone_number=phone,
                    city=city,
                    state=state,
                    last_donation_date=last_date,
                    last_haemoglobin=Decimal('13.5'),
                    medical_history='DEMO SAMPLE RECORD — not a real donor or medical history.',
                    current_medication='None (DEMO placeholder)',
                    recent_illness=False,
                    previous_blood_transfusion=False,
                    is_available=is_available,
                    is_verified=is_verified,
                    reminder_notifications_enabled=False,
                )
                donor_profiles[uname] = dp
                counts['donors'] += 1

            # 3. Sample Hospital Organizations (2: 1 approved in viva mode, 1 stays Pending)
            hosp_specs = [
                (
                    'demo_hospital_01',
                    '[DEMO] City Care Hospital',
                    'Private',
                    'DEMO-HOSP-2026-01',
                    f'demo.hospital01@{DEMO_EMAIL_DOMAIN}',
                    '0000000081',
                    '1 Demo Academic Avenue',
                    'Indore',
                    'Madhya Pradesh',
                    '000001',
                    '[DEMO] Representative A',
                    confirm_viva,
                ),
                (
                    'demo_hospital_02',
                    '[DEMO] Lifeline General Hospital',
                    'Government',
                    'DEMO-HOSP-2026-02',
                    f'demo.hospital02@{DEMO_EMAIL_DOMAIN}',
                    '0000000082',
                    '2 Demo Academic Road',
                    'Mumbai',
                    'Maharashtra',
                    '000002',
                    '[DEMO] Representative B',
                    False,
                ),
            ]
            hosp_users = {}
            hospitals = {}
            for spec in hosp_specs:
                (
                    uname, name, htype, reg_no, email, phone,
                    addr, city, state, pincode, rep, should_approve,
                ) = spec
                u = ensure_demo_user(uname, '[DEMO]', name.replace('[DEMO] ', '')[:25], email)
                if not u:
                    continue
                hosp_users[uname] = u
                existing_h = HospitalProfile.objects.filter(registration_number=reg_no).first()
                if existing_h:
                    hospitals[uname] = existing_h
                    continue

                pdf_bytes = _build_demo_pdf_bytes(name, reg_no)
                hp = HospitalProfile.objects.create(
                    user=u,
                    hospital_name=name,
                    hospital_type=htype,
                    registration_number=reg_no,
                    official_email=email,
                    contact_number=phone,
                    address=addr,
                    city=city,
                    state=state,
                    pincode=pincode,
                    authorized_representative=rep,
                    supporting_document=ContentFile(pdf_bytes, name=f'{reg_no.lower()}.pdf'),
                    verification_status='Approved' if should_approve else 'Pending',
                    verified_at=timezone.now() if should_approve else None,
                )
                hospitals[uname] = hp
                counts['hospitals'] += 1

            # 4. Sample Blood Bank Organizations (2: 1 approved in viva mode, 1 stays Pending)
            bb_specs = [
                (
                    'demo_bloodbank_01',
                    '[DEMO] Hope Regional Blood Bank',
                    'DEMO-BB-LIC-2026-01',
                    'DEMO placeholder registration details — not a real licensed blood bank.',
                    f'demo.bloodbank01@{DEMO_EMAIL_DOMAIN}',
                    '0000000091',
                    '3 Demo Centre Plaza',
                    'Indore',
                    'Madhya Pradesh',
                    '000003',
                    '[DEMO] Representative C',
                    confirm_viva,
                ),
                (
                    'demo_bloodbank_02',
                    '[DEMO] Unity Licensed Blood Bank',
                    'DEMO-BB-LIC-2026-02',
                    'DEMO placeholder registration details — not a real licensed blood bank.',
                    f'demo.bloodbank02@{DEMO_EMAIL_DOMAIN}',
                    '0000000092',
                    '4 Demo Care Complex',
                    'Pune',
                    'Maharashtra',
                    '000004',
                    '[DEMO] Representative D',
                    False,
                ),
            ]
            bb_users = {}
            blood_banks = {}
            for spec in bb_specs:
                (
                    uname, name, lic_no, details, email, phone,
                    addr, city, state, pincode, rep, should_approve,
                ) = spec
                u = ensure_demo_user(uname, '[DEMO]', name.replace('[DEMO] ', '')[:25], email)
                if not u:
                    continue
                bb_users[uname] = u
                existing_bb = BloodBankProfile.objects.filter(license_number=lic_no).first()
                if existing_bb:
                    blood_banks[uname] = existing_bb
                    continue

                pdf_bytes = _build_demo_pdf_bytes(name, lic_no)
                bb = BloodBankProfile.objects.create(
                    user=u,
                    blood_bank_name=name,
                    license_number=lic_no,
                    registration_details=details,
                    official_email=email,
                    contact_number=phone,
                    address=addr,
                    city=city,
                    state=state,
                    pincode=pincode,
                    authorized_representative=rep,
                    license_document=ContentFile(pdf_bytes, name=f'{lic_no.lower()}.pdf'),
                    verification_status='Approved' if should_approve else 'Pending',
                    verified_at=timezone.now() if should_approve else None,
                )
                blood_banks[uname] = bb
                counts['blood_banks'] += 1

            # 5. Sample Blood Requests (never fires live emergency emails/alerts)
            all_demo_users = {}
            if demo_user:
                all_demo_users['demo_user'] = demo_user
            all_demo_users.update(hosp_users)
            all_demo_users.update(bb_users)

            blood_requests_by_id = {}
            for row in DEMO_BLOOD_REQUESTS:
                (
                    req_id, owner_uname, rel, patient, age, gender, bg, comp,
                    urgency, hospital, city, state, units, days_offset, phone, status,
                ) = row
                owner = all_demo_users.get(owner_uname)
                if not owner:
                    continue
                existing_br = BloodRequest.objects.filter(request_id=req_id).first()
                if existing_br:
                    blood_requests_by_id[req_id] = existing_br
                    continue

                br = BloodRequest.objects.create(
                    request_id=req_id,
                    requester=owner,
                    relationship=rel,
                    patient_name=patient,
                    patient_age=age,
                    patient_gender=gender,
                    blood_group=bg,
                    blood_component=comp,
                    urgency=urgency,
                    hospital_name=hospital,
                    city=city,
                    state=state,
                    units_required=units,
                    required_date=today + timedelta(days=days_offset),
                    contact_number=phone,
                    additional_info='DEMO DATA ONLY — not a real patient or emergency requirement.',
                    status=status,
                )
                blood_requests_by_id[req_id] = br
                counts['blood_requests'] += 1

            # 6. Sample Contact Requests (Pending, Accepted, Rejected)
            cr_specs = [
                ('CR-DEMO-0001', 'demo_user', 'demo_donor_01', 'BC-DEMO-0001', '[DEMO] Sample Patient 01', 'O+', '[DEMO] City Care Hospital', 'Indore', 'Pending'),
                ('CR-DEMO-0002', 'demo_hospital_01', 'demo_donor_02', 'BC-DEMO-0002', '[DEMO] Sample Patient 02', 'A+', '[DEMO] City Care Hospital', 'Indore', 'Accepted'),
                ('CR-DEMO-0003', 'demo_user', 'demo_donor_03', 'BC-DEMO-0003', '[DEMO] Sample Patient 03', 'B+', '[DEMO] Hope Regional Blood Bank', 'Dewas', 'Rejected'),
            ]
            for cr_id, req_uname, donor_uname, br_id, patient, bg, hosp_name, city, status in cr_specs:
                requester = all_demo_users.get(req_uname)
                donor = donor_profiles.get(donor_uname)
                if not requester or not donor:
                    continue
                if ContactRequest.objects.filter(request_id=cr_id).exists():
                    continue
                ContactRequest.objects.create(
                    request_id=cr_id,
                    requester=requester,
                    donor=donor,
                    blood_request=blood_requests_by_id.get(br_id),
                    patient_name=patient,
                    required_blood_group=bg,
                    hospital_name=hosp_name,
                    city=city,
                    message='DEMO contact request for viva presentation only.',
                    status=status,
                    responded_at=timezone.now() if status != 'Pending' else None,
                )
                counts['contact_requests'] += 1

            # 7. Sample Blood Inventory for [DEMO] Hope Regional Blood Bank
            primary_bb = blood_banks.get('demo_bloodbank_01')
            primary_bb_user = bb_users.get('demo_bloodbank_01')
            if primary_bb:
                for bg, comp, units, col_ago, exp_offset, status, note in DEMO_INVENTORY:
                    exists = BloodInventory.objects.filter(
                        blood_bank=primary_bb,
                        blood_group=bg,
                        blood_component=comp,
                        notes=note,
                    ).exists()
                    if exists:
                        continue
                    item = BloodInventory.objects.create(
                        blood_bank=primary_bb,
                        blood_group=bg,
                        blood_component=comp,
                        available_units=units,
                        collection_date=today - timedelta(days=col_ago),
                        expiry_date=today + timedelta(days=exp_offset),
                        status=status,
                        notes=note,
                    )
                    BloodInventoryLog.objects.create(
                        blood_bank=primary_bb,
                        inventory_item=item,
                        blood_group=bg,
                        blood_component=comp,
                        action='Expired' if status == 'Expired' else 'Added',
                        units_changed=units,
                        previous_units=0,
                        new_units=units,
                        reason='[DEMO] Initial sample inventory entry',
                        performed_by=primary_bb_user,
                    )
                    counts['inventory'] += 1

            # 8. Sample Donation Records (NEVER pre-issues certificate_number)
            for d_uname, days_ago, comp, centre, units, status, verify_flag, br_id in DEMO_DONATIONS:
                donor = donor_profiles.get(d_uname)
                if not donor:
                    continue
                d_date = today - timedelta(days=days_ago)
                exists = DonationRecord.objects.filter(
                    donor=donor,
                    blood_component=comp,
                    hospital_or_centre=centre,
                    notes='DEMO RECORD ONLY — NOT A REAL MEDICAL DONATION.',
                ).exists()
                if exists:
                    continue

                is_verified = bool(confirm_viva and verify_flag and status != 'Cancelled')
                recorder = primary_bb_user if 'Blood Bank' in centre else hosp_users.get('demo_hospital_01')
                rec = DonationRecord.objects.create(
                    donor=donor,
                    blood_request=blood_requests_by_id.get(br_id) if br_id else None,
                    blood_component=comp,
                    donation_date=d_date,
                    hospital_or_centre=centre,
                    units_donated=units,
                    status=status,
                    verification_status='Verified' if is_verified else 'Pending',
                    verified_at=timezone.now() if is_verified else None,
                    notes='DEMO RECORD ONLY — NOT A REAL MEDICAL DONATION.',
                    recorded_by=recorder,
                )
                DonationAuditLog.objects.create(
                    donation=rec,
                    action='Created',
                    performed_by=recorder,
                    details='[DEMO] Sample donation record created for viva demonstration.',
                )
                if is_verified:
                    DonationAuditLog.objects.create(
                        donation=rec,
                        action='Verified',
                        performed_by=recorder,
                        details='[DEMO] Marked Verified under --confirm-viva-demo.',
                    )
                counts['donations'] += 1

            # 9. Sample In-App Notifications (demo accounts ONLY; never notifies real users)
            notif_specs = [
                ('demo:notif:user:1', demo_user, 'blood_request_new', '[DEMO] Blood Request Submitted', 'Your sample blood request BC-DEMO-0001 is recorded for demonstration.', '/requests/', False),
                ('demo:notif:user:2', demo_user, 'blood_request_status', '[DEMO] Request Status Updated', 'Sample request BC-DEMO-0002 is currently marked Accepted.', '/requests/', True),
                ('demo:notif:donor1:1', donor_users.get('demo_donor_01'), 'contact_request_new', '[DEMO] New Contact Request', 'You have a sample pending contact request CR-DEMO-0001.', '/dashboard/', False),
                ('demo:notif:donor2:1', donor_users.get('demo_donor_02'), 'contact_request_accepted', '[DEMO] Contact Request Accepted', 'Sample coordination request CR-DEMO-0002 is marked Accepted.', '/dashboard/', True),
                ('demo:notif:hosp1:1', hosp_users.get('demo_hospital_01'), 'organization_verification', '[DEMO] Hospital Status Notice', 'Sample status notice for [DEMO] City Care Hospital.', '/organizations/', False),
                ('demo:notif:bb1:1', bb_users.get('demo_bloodbank_01'), 'organization_verification', '[DEMO] Blood Bank Status Notice', 'Sample status notice for [DEMO] Hope Regional Blood Bank.', '/organizations/', False),
            ]
            for event_key, recipient, ntype, title, msg, link, is_read in notif_specs:
                if not recipient:
                    continue
                if Notification.objects.filter(recipient=recipient, event_key=event_key).exists():
                    continue
                Notification.objects.create(
                    recipient=recipient,
                    notification_type=ntype,
                    title=title,
                    message=msg,
                    link_url=link,
                    event_key=event_key,
                    is_read=is_read,
                )
                counts['notifications'] += 1

        self.stdout.write(self.style.SUCCESS('Demo data seed complete (idempotent). Created:'))
        for key, val in counts.items():
            self.stdout.write(f'  - {key}: {val}')
        self.stdout.write(
            'Note: Password was read from DEMO_ACCOUNT_PASSWORD and was NOT logged. '
            'No certificate numbers were issued and no real records were modified.'
        )
