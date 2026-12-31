"""
Database-backed analytics helpers for the Super Admin Analytics Dashboard.

Design rules:
- All metrics use Django ORM aggregations/annotations over real database records.
- Zero fake or placeholder chart data is ever generated.
- Inventory metrics count ONLY approved blood banks and exclude expired stock from available units.
- No private donor medical details, passwords, phone numbers, emails, or patient names are exposed.
"""

import calendar
from datetime import date, timedelta

from django.contrib.auth.models import User
from django.core.paginator import Paginator
from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncMonth
from django.utils import timezone

from .models import (
    BloodBankProfile,
    BloodInventory,
    BloodRequest,
    DonationRecord,
    DonorProfile,
    HospitalProfile,
    LOW_STOCK_THRESHOLD,
)


def _subtract_months(ref_date, months):
    year = ref_date.year
    month = ref_date.month - months
    while month <= 0:
        month += 12
        year -= 1
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(ref_date.day, last_day))


def _iter_month_starts(start_date, end_date):
    cursor = date(start_date.year, start_date.month, 1)
    end_month = date(end_date.year, end_date.month, 1)
    months = []
    while cursor <= end_month:
        months.append(cursor)
        if cursor.month == 12:
            cursor = date(cursor.year + 1, 1, 1)
        else:
            cursor = date(cursor.year, cursor.month + 1, 1)
    return months


def _parse_iso_date(raw):
    if not raw:
        return None
    try:
        return date.fromisoformat(raw.strip())
    except ValueError:
        return None


def resolve_date_range(period='12m', start_str='', end_str='', today=None):
    """Parse date filter presets or custom range safely."""
    ref_today = today or timezone.localdate()
    clean_period = (period or '12m').strip().lower()

    if clean_period == '7d':
        return '7d', ref_today - timedelta(days=6), ref_today, 'Last 7 Days'
    if clean_period == '30d':
        return '30d', ref_today - timedelta(days=29), ref_today, 'Last 30 Days'
    if clean_period == '6m':
        start = _subtract_months(ref_today, 5).replace(day=1)
        return '6m', start, ref_today, 'Last 6 Months'
    if clean_period == 'custom':
        s = _parse_iso_date(start_str)
        e = _parse_iso_date(end_str)
        if s and e and s <= e:
            return 'custom', s, e, f'{s.strftime("%d %b %Y")} – {e.strftime("%d %b %Y")}'

    # Default: Last 12 months
    start = _subtract_months(ref_today, 11).replace(day=1)
    return '12m', start, ref_today, 'Last 12 Months'


def sanitize_csv_cell(value):
    """Guard exported CSV cells against spreadsheet formula injection."""
    text = str(value if value is not None else '')
    if text and text[0] in ('=', '+', '-', '@', '\t', '\r'):
        return "'" + text
    return text


def build_admin_analytics(start_date, end_date, org_page=1, city_page=1, today=None):
    """Compute complete real-time system analytics using ORM aggregations and pagination."""
    ref_today = today or timezone.localdate()

    # 1. Real-time system-wide summary statistics (ORM aggregate queries)
    donor_agg = DonorProfile.objects.aggregate(
        total_donors=Count('id'),
        verified_donors=Count('id', filter=Q(is_verified=True)),
        available_donors=Count('id', filter=Q(is_available=True)),
        unavailable_donors=Count('id', filter=Q(is_available=False)),
    )
    req_agg = BloodRequest.objects.aggregate(
        total_blood_requests=Count('id'),
        pending_blood_requests=Count('id', filter=Q(status='Pending')),
        fulfilled_blood_requests=Count('id', filter=Q(status='Completed')),
        cancelled_blood_requests=Count('id', filter=Q(status='Cancelled')),
    )
    hosp_agg = HospitalProfile.objects.aggregate(
        total_hospitals=Count('id'),
        approved_hospitals=Count('id', filter=Q(verification_status='Approved')),
        pending_hospitals=Count('id', filter=Q(verification_status='Pending')),
    )
    bb_agg = BloodBankProfile.objects.aggregate(
        total_blood_banks=Count('id'),
        approved_blood_banks=Count('id', filter=Q(verification_status='Approved')),
        pending_blood_banks=Count('id', filter=Q(verification_status='Pending')),
    )
    total_verified_donations = DonationRecord.objects.filter(verification_status='Verified').count()

    summary = {
        'total_users': User.objects.count(),
        **donor_agg,
        **req_agg,
        'total_verified_donations': total_verified_donations,
        **hosp_agg,
        **bb_agg,
    }

    # Date-filtered querysets for range-based charts and request analytics
    donors_in_range = DonorProfile.objects.filter(
        registration_date__date__gte=start_date,
        registration_date__date__lte=end_date,
    )
    requests_in_range = BloodRequest.objects.filter(
        created_at__date__gte=start_date,
        created_at__date__lte=end_date,
    )
    donations_in_range = DonationRecord.objects.filter(
        donation_date__gte=start_date,
        donation_date__lte=end_date,
    )

    # 2. Blood Inventory Analytics (APPROVED blood banks only; expired excluded from available!)
    approved_inventory = BloodInventory.objects.filter(blood_bank__verification_status='Approved')
    active_inventory_filter = Q(status='Available', expiry_date__gte=ref_today, available_units__gt=0)
    expired_inventory_filter = Q(expiry_date__lt=ref_today) | Q(status='Expired')

    inv_group_map = {
        row['blood_group']: row['units'] or 0
        for row in approved_inventory.filter(active_inventory_filter)
        .values('blood_group')
        .annotate(units=Sum('available_units'))
    }
    inv_comp_map = {
        row['blood_component']: row['units'] or 0
        for row in approved_inventory.filter(active_inventory_filter)
        .values('blood_component')
        .annotate(units=Sum('available_units'))
    }
    inv_pair_map = {
        (row['blood_group'], row['blood_component']): row['units'] or 0
        for row in approved_inventory.filter(active_inventory_filter)
        .values('blood_group', 'blood_component')
        .annotate(units=Sum('available_units'))
    }
    inv_totals = approved_inventory.aggregate(
        total_available_stock=Sum('available_units', filter=active_inventory_filter),
        low_stock_entries=Count(
            'id',
            filter=active_inventory_filter & Q(available_units__lte=LOW_STOCK_THRESHOLD),
        ),
        expired_stock_entries=Count('id', filter=expired_inventory_filter),
        expired_stock_units=Sum('available_units', filter=expired_inventory_filter),
    )

    blood_groups = [bg for bg, _ in DonorProfile.BLOOD_GROUP_CHOICES]
    components = [comp for comp, _ in BloodRequest.COMPONENT_CHOICES]

    inventory_by_group = [
        {'blood_group': bg, 'units': inv_group_map.get(bg, 0)}
        for bg in blood_groups
    ]
    inventory_by_component = [
        {'component': comp, 'units': inv_comp_map.get(comp, 0)}
        for comp in components
    ]
    out_of_stock_categories = [
        {'blood_group': bg, 'component': comp}
        for bg in blood_groups
        for comp in components
        if inv_pair_map.get((bg, comp), 0) == 0
    ]

    inventory_summary = {
        'total_available_stock': inv_totals['total_available_stock'] or 0,
        'low_stock_entries': inv_totals['low_stock_entries'] or 0,
        'expired_stock_entries': inv_totals['expired_stock_entries'] or 0,
        'expired_stock_units': inv_totals['expired_stock_units'] or 0,
        'out_of_stock_count': len(out_of_stock_categories),
        'low_stock_threshold': LOW_STOCK_THRESHOLD,
    }

    # 3. Blood Group Analytics (total donors, available donors, pending requests, range demand, stock)
    donor_bg_map = {
        row['blood_group']: row
        for row in DonorProfile.objects.values('blood_group').annotate(
            total=Count('id'),
            available=Count('id', filter=Q(is_available=True)),
        )
    }
    req_pending_bg_map = {
        row['blood_group']: row['total']
        for row in BloodRequest.objects.filter(status='Pending')
        .values('blood_group')
        .annotate(total=Count('id'))
    }
    req_demand_bg_map = {
        row['blood_group']: row['total']
        for row in requests_in_range.values('blood_group').annotate(total=Count('id'))
    }

    blood_group_rows = []
    for bg in blood_groups:
        d_info = donor_bg_map.get(bg, {})
        blood_group_rows.append({
            'blood_group': bg,
            'total_donors': d_info.get('total', 0),
            'available_donors': d_info.get('available', 0),
            'pending_requests': req_pending_bg_map.get(bg, 0),
            'demand_requests': req_demand_bg_map.get(bg, 0),
            'inventory_units': inv_group_map.get(bg, 0),
        })

    # 4. Monthly Analytics (real DB dates via TruncMonth; no fake values)
    month_starts = _iter_month_starts(start_date, end_date)
    donor_month_map = {
        date(row['month'].year, row['month'].month, 1): row['total']
        for row in donors_in_range.annotate(month=TruncMonth('registration_date'))
        .values('month')
        .annotate(total=Count('id'))
        if row['month']
    }
    req_month_map = {
        date(row['month'].year, row['month'].month, 1): row
        for row in requests_in_range.annotate(month=TruncMonth('created_at'))
        .values('month')
        .annotate(
            total=Count('id'),
            fulfilled=Count('id', filter=Q(status='Completed')),
        )
        if row['month']
    }
    donation_month_map = {
        date(row['month'].year, row['month'].month, 1): row['total']
        for row in donations_in_range.filter(verification_status='Verified')
        .annotate(month=TruncMonth('donation_date'))
        .values('month')
        .annotate(total=Count('id'))
        if row['month']
    }

    monthly_rows = []
    for m_start in month_starts:
        r_info = req_month_map.get(m_start, {})
        monthly_rows.append({
            'month_key': m_start.strftime('%Y-%m'),
            'label': m_start.strftime('%b %Y'),
            'donor_registrations': donor_month_map.get(m_start, 0),
            'blood_requests': r_info.get('total', 0),
            'fulfilled_requests': r_info.get('fulfilled', 0),
            'successful_donations': donation_month_map.get(m_start, 0),
        })

    # 5. Request Analytics (range-filtered)
    req_range_agg = requests_in_range.aggregate(
        emergency=Count('id', filter=Q(urgency='Emergency')),
        urgent=Count('id', filter=Q(urgency='Urgent')),
        normal=Count('id', filter=Q(urgency='Normal')),
        pending=Count('id', filter=Q(status='Pending')),
        accepted=Count('id', filter=Q(status='Accepted')),
        rejected=Count('id', filter=Q(status='Rejected')),
        completed=Count('id', filter=Q(status='Completed')),
        cancelled=Count('id', filter=Q(status='Cancelled')),
    )
    status_distribution = [
        {'status': s, 'count': req_range_agg.get(s.lower(), 0)}
        for s in ('Pending', 'Accepted', 'Completed', 'Rejected', 'Cancelled')
    ]

    city_demand_qs = (
        requests_in_range.values('city', 'state')
        .annotate(
            total_requests=Count('id'),
            pending_requests=Count('id', filter=Q(status='Pending')),
            fulfilled_requests=Count('id', filter=Q(status='Completed')),
            emergency_requests=Count('id', filter=Q(urgency='Emergency')),
        )
        .order_by('-total_requests', 'city')
    )
    city_paginator = Paginator(city_demand_qs, 10)
    city_demand_page = city_paginator.get_page(city_page)

    # 6. Organization-wise Donation Analytics (paginated, no private donor data)
    org_donations_qs = (
        donations_in_range.values('hospital_or_centre')
        .annotate(
            total_records=Count('id'),
            verified_records=Count('id', filter=Q(verification_status='Verified')),
            pending_records=Count('id', filter=Q(verification_status='Pending')),
            verified_units=Sum('units_donated', filter=Q(verification_status='Verified')),
        )
        .order_by('-verified_records', '-total_records', 'hospital_or_centre')
    )
    org_paginator = Paginator(org_donations_qs, 10)
    org_donations_page = org_paginator.get_page(org_page)

    # Safe chart JSON payload (rendered via Django's json_script filter)
    chart_data = {
        'bloodGroups': blood_groups,
        'donorsByGroup': [row['total_donors'] for row in blood_group_rows],
        'availableDonorsByGroup': [row['available_donors'] for row in blood_group_rows],
        'demandByGroup': [row['demand_requests'] for row in blood_group_rows],
        'pendingByGroup': [row['pending_requests'] for row in blood_group_rows],
        'inventoryByGroup': [row['units'] for row in inventory_by_group],
        'inventoryComponents': [row['component'] for row in inventory_by_component],
        'inventoryByComponent': [row['units'] for row in inventory_by_component],
        'monthlyLabels': [row['label'] for row in monthly_rows],
        'monthlyDonors': [row['donor_registrations'] for row in monthly_rows],
        'monthlyRequests': [row['blood_requests'] for row in monthly_rows],
        'monthlyFulfilled': [row['fulfilled_requests'] for row in monthly_rows],
        'monthlyDonations': [row['successful_donations'] for row in monthly_rows],
        'statusLabels': [row['status'] for row in status_distribution],
        'statusCounts': [row['count'] for row in status_distribution],
    }

    return {
        'summary': summary,
        'blood_group_rows': blood_group_rows,
        'monthly_rows': monthly_rows,
        'inventory_summary': inventory_summary,
        'inventory_by_group': inventory_by_group,
        'inventory_by_component': inventory_by_component,
        'out_of_stock_categories': out_of_stock_categories,
        'request_stats': req_range_agg,
        'status_distribution': status_distribution,
        'city_demand_page': city_demand_page,
        'city_demand_all': city_demand_qs,
        'org_donations_page': org_donations_page,
        'org_donations_all': org_donations_qs,
        'chart_data': chart_data,
    }
