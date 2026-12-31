"""
On-demand A4 PDF donation certificate generation and atomic certificate numbering.

Security & privacy rules:
- Certificates are issued ONLY for DonationRecord entries with verification_status == 'Verified'.
- Certificate numbers (e.g. BC-2027-000001) are generated atomically under select_for_update()
  and stored permanently so duplicates or multiple certificates per donation cannot occur.
- PDFs are generated on demand in memory (no duplicate files on disk, no public media URLs).
- PDFs and public verification NEVER include phone numbers, email addresses, home addresses,
  private medical details, or internal database IDs.
"""

import io
import re

from django.db import transaction
from django.utils import timezone
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

from .models import BloodBankProfile, CertificateSequence, DonationRecord, HospitalProfile

PRIMARY_RED = colors.HexColor('#C62828')
DARK_RED = colors.HexColor('#8E1B1B')
SOFT_RED = colors.HexColor('#FDECEC')
NAVY = colors.HexColor('#172033')
MUTED = colors.HexColor('#5F6B7A')
BORDER_LIGHT = colors.HexColor('#E5E7EB')


def mask_donor_name(full_name):
    """Mask donor name for public verification (e.g., 'Aarav Sharma' -> 'A**** S*****')."""
    parts = [p for p in (full_name or '').strip().split() if p]
    if not parts:
        return 'Verified Donor'
    masked_parts = []
    for part in parts:
        if len(part) <= 1:
            masked_parts.append(part)
        else:
            masked_parts.append(part[0] + '*' * min(len(part) - 1, 5))
    return ' '.join(masked_parts)


def get_authorized_organization_name(record):
    """Return the authorized verifying organization's display name (never personal emails/IDs)."""
    verifier = record.verified_by
    if verifier:
        hospital = HospitalProfile.objects.filter(user=verifier).only('hospital_name').first()
        if hospital:
            return f'{hospital.hospital_name} (Hospital)'
        blood_bank = BloodBankProfile.objects.filter(user=verifier).only('blood_bank_name').first()
        if blood_bank:
            return f'{blood_bank.blood_bank_name} (Licensed Blood Bank)'
        if verifier.is_superuser:
            return 'BloodConnect Administration'
    return record.hospital_or_centre or 'BloodConnect Administration'


def safe_certificate_filename(certificate_number):
    """Return a sanitized PDF download filename."""
    token = re.sub(r'[^A-Za-z0-9\-_]', '', certificate_number or 'certificate')
    return f'BloodConnect_Certificate_{token}.pdf'


def issue_certificate_number(donation_pk):
    """
    Atomically assign (or return the existing) permanent unique certificate number
    for a verified DonationRecord. Safe under concurrent requests.
    """
    with transaction.atomic():
        # Lock ONLY the DonationRecord row (no OUTER JOIN on nullable verified_by),
        # avoiding PostgreSQL's "FOR UPDATE cannot be applied to the nullable side of an outer join".
        record = DonationRecord.objects.select_for_update().get(pk=donation_pk)
        if record.verification_status != 'Verified' or record.status == 'Cancelled':
            raise ValueError('Certificates can only be issued for non-cancelled verified donation records.')

        if not record.certificate_number:
            year = timezone.localdate().year
            seq, _created = CertificateSequence.objects.select_for_update().get_or_create(
                year=year,
                defaults={'last_number': 0},
            )
            seq.last_number += 1
            seq.save(update_fields=['last_number'])

            record.certificate_number = f'BC-{year}-{seq.last_number:06d}'
            record.certificate_issued_at = timezone.now()
            record.save(update_fields=['certificate_number', 'certificate_issued_at', 'updated_at'])

    return DonationRecord.objects.select_related('donor', 'verified_by').get(pk=donation_pk)


def _draw_blood_drop_logo(c, cx, cy, size=10 * mm):
    """Draw a minimal crisp BloodConnect drop+cross logo."""
    r = size * 0.42
    c.saveState()
    c.setFillColor(PRIMARY_RED)
    p = c.beginPath()
    p.moveTo(cx, cy + size * 0.62)
    p.curveTo(cx + size * 0.56, cy + size * 0.05, cx + r, cy - r * 0.85, cx, cy - r * 0.85)
    p.curveTo(cx - r, cy - r * 0.85, cx - size * 0.56, cy + size * 0.05, cx, cy + size * 0.62)
    p.close()
    c.drawPath(p, stroke=0, fill=1)

    c.setFillColor(colors.white)
    bar_len = size * 0.34
    bar_w = size * 0.11
    c.rect(cx - bar_w / 2, cy - r * 0.25 - bar_len / 2, bar_w, bar_len, stroke=0, fill=1)
    c.rect(cx - bar_len / 2, cy - r * 0.25 - bar_w / 2, bar_len, bar_w, stroke=0, fill=1)
    c.restoreState()


def generate_donation_certificate_pdf(record):
    """
    Generate an A4 landscape PDF certificate in memory for a verified DonationRecord
    with an issued certificate number. Never writes private data or internal DB IDs.
    """
    if record.verification_status != 'Verified' or record.status == 'Cancelled' or not record.certificate_number:
        raise ValueError('Certificate PDF requires a non-cancelled verified donation record with an issued certificate number.')

    buffer = io.BytesIO()
    width, height = landscape(A4)
    c = canvas.Canvas(buffer, pagesize=landscape(A4))
    c.setTitle(f'Blood Donation Certificate - {record.certificate_number}')
    c.setAuthor('BloodConnect')

    # Clean white background
    c.setFillColor(colors.white)
    c.rect(0, 0, width, height, stroke=0, fill=1)

    # Subtle outer & inner formal borders
    c.setStrokeColor(DARK_RED)
    c.setLineWidth(2.5)
    c.rect(12 * mm, 12 * mm, width - 24 * mm, height - 24 * mm, stroke=1, fill=0)

    c.setStrokeColor(PRIMARY_RED)
    c.setLineWidth(0.8)
    c.rect(16 * mm, 16 * mm, width - 32 * mm, height - 32 * mm, stroke=1, fill=0)

    # Minimal corner accent ticks
    corner_len = 8 * mm
    c.setStrokeColor(DARK_RED)
    c.setLineWidth(2)
    for x, y, dx, dy in (
        (16 * mm, height - 16 * mm, corner_len, -corner_len),
        (width - 16 * mm, height - 16 * mm, -corner_len, -corner_len),
        (16 * mm, 16 * mm, corner_len, corner_len),
        (width - 16 * mm, 16 * mm, -corner_len, corner_len),
    ):
        c.line(x, y, x + dx, y)
        c.line(x, y, x, y + dy)

    # Top subtle accent bar
    c.setFillColor(SOFT_RED)
    c.rect(16.4 * mm, height - 42 * mm, width - 32.8 * mm, 25.6 * mm, stroke=0, fill=1)

    # Header: Logo + BloodConnect wordmark + Certificate Number
    _draw_blood_drop_logo(c, width / 2 - 28 * mm, height - 29 * mm, size=10 * mm)
    c.setFillColor(NAVY)
    c.setFont('Helvetica-Bold', 21)
    c.drawString(width / 2 - 19 * mm, height - 31.5 * mm, 'Blood')
    c.setFillColor(PRIMARY_RED)
    c.drawString(width / 2 + 1.5 * mm, height - 31.5 * mm, 'Connect')

    c.setFillColor(MUTED)
    c.setFont('Helvetica', 8.5)
    c.drawCentredString(width / 2, height - 38 * mm, 'VOLUNTARY BLOOD DONOR & MANAGEMENT PLATFORM')

    c.setFillColor(DARK_RED)
    c.setFont('Helvetica-Bold', 9)
    c.drawRightString(width - 23 * mm, height - 27 * mm, f'Certificate No: {record.certificate_number}')
    issue_date = record.certificate_issued_at or timezone.now()
    c.setFillColor(MUTED)
    c.setFont('Helvetica', 8)
    c.drawRightString(width - 23 * mm, height - 32 * mm, f'Issued: {issue_date.strftime("%d %b %Y")}')

    # Title
    c.setFillColor(DARK_RED)
    c.setFont('Helvetica-Bold', 28)
    c.drawCentredString(width / 2, height - 58 * mm, 'Blood Donation Certificate')

    c.setStrokeColor(PRIMARY_RED)
    c.setLineWidth(1.2)
    c.line(width / 2 - 55 * mm, height - 62 * mm, width / 2 + 55 * mm, height - 62 * mm)

    # Main recognition body
    c.setFillColor(MUTED)
    c.setFont('Helvetica', 11.5)
    c.drawCentredString(width / 2, height - 74 * mm, 'This is to certify with gratitude that')

    c.setFillColor(NAVY)
    c.setFont('Helvetica-Bold', 26)
    c.drawCentredString(width / 2, height - 88 * mm, record.donor.full_name)

    c.setStrokeColor(BORDER_LIGHT)
    c.setLineWidth(0.8)
    c.line(width / 2 - 75 * mm, height - 92 * mm, width / 2 + 75 * mm, height - 92 * mm)

    c.setFillColor(NAVY)
    c.setFont('Helvetica', 11.5)
    c.drawCentredString(
        width / 2,
        height - 102 * mm,
        'has completed a verified voluntary blood donation recorded on BloodConnect.',
    )

    # Highlighted blood group pill
    pill_w, pill_h = 34 * mm, 12 * mm
    pill_x, pill_y = (width - pill_w) / 2, height - 120 * mm
    c.setFillColor(PRIMARY_RED)
    c.roundRect(pill_x, pill_y, pill_w, pill_h, 6 * mm, stroke=0, fill=1)
    c.setFillColor(colors.white)
    c.setFont('Helvetica-Bold', 14)
    c.drawCentredString(width / 2, pill_y + 3.2 * mm, record.blood_group)

    # Structured Details Box (no private phone, email, address, medical info, or DB PK)
    box_x = 30 * mm
    box_y = 52 * mm
    box_w = width - 60 * mm
    box_h = 32 * mm
    c.setFillColor(colors.HexColor('#F8FAFC'))
    c.setStrokeColor(BORDER_LIGHT)
    c.setLineWidth(0.8)
    c.roundRect(box_x, box_y, box_w, box_h, 3 * mm, stroke=1, fill=1)

    auth_org = get_authorized_organization_name(record)
    details = [
        ('Donation Date', record.donation_date.strftime('%d %B %Y')),
        ('Blood Component', f'{record.blood_component} ({record.units_donated} unit{"s" if record.units_donated != 1 else ""})'),
        ('Hospital / Blood Bank', record.hospital_or_centre),
        ('Verification Status', record.verification_status),
    ]
    col_w = box_w / 4
    for idx, (label, value) in enumerate(details):
        cx = box_x + col_w * idx + col_w / 2
        c.setFillColor(MUTED)
        c.setFont('Helvetica', 8)
        c.drawCentredString(cx, box_y + 21.5 * mm, label.upper())
        c.setFillColor(NAVY)
        c.setFont('Helvetica-Bold', 10)
        text = str(value)
        if len(text) > 28:
            text = text[:25] + '...'
        c.drawCentredString(cx, box_y + 12 * mm, text)

    # Authorized Organization & Signature Section
    sig_y = 33 * mm
    c.setFillColor(NAVY)
    c.setFont('Helvetica-Bold', 9.5)
    c.drawString(30 * mm, sig_y + 5 * mm, 'Authorized Organization')
    c.setFillColor(MUTED)
    c.setFont('Helvetica', 9)
    c.drawString(30 * mm, sig_y - 1 * mm, auth_org[:55])
    c.setFont('Helvetica', 8)
    c.drawString(30 * mm, sig_y - 6 * mm, f'Issued on {issue_date.strftime("%d %B %Y")}')

    sig_line_x1 = width - 95 * mm
    sig_line_x2 = width - 30 * mm
    c.setStrokeColor(NAVY)
    c.setLineWidth(0.8)
    c.line(sig_line_x1, sig_y + 1 * mm, sig_line_x2, sig_y + 1 * mm)
    c.setFillColor(NAVY)
    c.setFont('Helvetica-Bold', 9.5)
    c.drawCentredString((sig_line_x1 + sig_line_x2) / 2, sig_y - 4 * mm, 'Authorized Signatory')
    c.setFillColor(MUTED)
    c.setFont('Helvetica', 8)
    c.drawCentredString((sig_line_x1 + sig_line_x2) / 2, sig_y - 8.5 * mm, auth_org[:42])

    # Footer & Medical Disclaimer
    c.setFillColor(MUTED)
    c.setFont('Helvetica', 7.3)
    c.drawCentredString(
        width / 2,
        20 * mm,
        'Disclaimer: This certificate confirms a recorded and verified blood donation on BloodConnect and does not certify medical eligibility for future donations.',
    )
    c.setFillColor(DARK_RED)
    c.setFont('Helvetica-Bold', 7.5)
    c.drawCentredString(
        width / 2,
        16.8 * mm,
        f'Verify authenticity online with Certificate No: {record.certificate_number}  |  BloodConnect',
    )

    c.showPage()
    c.save()
    pdf_bytes = buffer.getvalue()
    buffer.close()
    return pdf_bytes
