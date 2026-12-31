"""
Configurable, non-distance-based nearby-city matching and donor ranking helpers.

Design rules:
- Exact blood group matching only (never assumes medical cross-compatibility).
- Never invents geographical distances.
- Never exposes private contact or medical fields.
"""

# Maintainable nearby-city mapping (lowercase keys and values).
# Update this dictionary to add or refine city clusters for your region.
NEARBY_CITY_MAP = {
    'indore': ['dewas', 'ujjain', 'mhow', 'pithampur', 'sanwer'],
    'dewas': ['indore', 'ujjain', 'sonkatch'],
    'ujjain': ['indore', 'dewas', 'nagda'],
    'bhopal': ['sehore', 'vidisha', 'raisen', 'mandideep'],
    'mumbai': ['thane', 'navi mumbai', 'kalyan', 'panvel', 'vasai'],
    'thane': ['mumbai', 'navi mumbai', 'kalyan', 'bhiwandi'],
    'navi mumbai': ['mumbai', 'thane', 'panvel'],
    'pune': ['pimpri-chinchwad', 'chinchwad', 'lonavala', 'talegaon'],
    'new delhi': ['delhi', 'noida', 'gurugram', 'gurgaon', 'faridabad', 'ghaziabad'],
    'delhi': ['new delhi', 'noida', 'gurugram', 'gurgaon', 'faridabad', 'ghaziabad'],
    'noida': ['new delhi', 'delhi', 'ghaziabad', 'greater noida'],
    'gurugram': ['new delhi', 'delhi', 'faridabad', 'gurgaon'],
    'gurgaon': ['new delhi', 'delhi', 'faridabad', 'gurugram'],
    'ahmedabad': ['gandhinagar', 'sanand', 'nadiad', 'anand'],
    'gandhinagar': ['ahmedabad', 'kalol'],
    'jaipur': ['ajmer', 'alwar', 'sikar', 'dausa'],
    'bengaluru': ['bangalore', 'hosur', 'tumakuru', 'ramanagara'],
    'bangalore': ['bengaluru', 'hosur', 'tumakuru', 'ramanagara'],
    'hyderabad': ['secunderabad', 'sangareddy', 'medchal'],
    'chennai': ['kanchipuram', 'tiruvallur', 'chengalpattu'],
    'kolkata': ['howrah', 'salt lake', 'barrackpore', 'durgapur'],
}

# Optional default state hints for inferring same-state matches when only city is entered.
CITY_STATE_HINTS = {
    'indore': 'madhya pradesh',
    'dewas': 'madhya pradesh',
    'ujjain': 'madhya pradesh',
    'bhopal': 'madhya pradesh',
    'mumbai': 'maharashtra',
    'thane': 'maharashtra',
    'navi mumbai': 'maharashtra',
    'pune': 'maharashtra',
    'new delhi': 'delhi',
    'delhi': 'delhi',
    'noida': 'uttar pradesh',
    'ghaziabad': 'uttar pradesh',
    'gurugram': 'haryana',
    'gurgaon': 'haryana',
    'faridabad': 'haryana',
    'ahmedabad': 'gujarat',
    'gandhinagar': 'gujarat',
    'jaipur': 'rajasthan',
    'bengaluru': 'karnataka',
    'bangalore': 'karnataka',
    'hyderabad': 'telangana',
    'chennai': 'tamil nadu',
    'kolkata': 'west bengal',
}


def normalize_text(value):
    return (value or '').strip().lower()


def get_nearby_cities(city):
    """Return configured nearby city names (lowercase) excluding the city itself."""
    norm = normalize_text(city)
    if not norm:
        return set()
    return {c.strip().lower() for c in NEARBY_CITY_MAP.get(norm, []) if c.strip().lower() != norm}


def infer_state_for_city(city, candidate_donors=None):
    """Infer state from explicit map or exact matching donor records when state isn't provided."""
    norm_city = normalize_text(city)
    if not norm_city:
        return ''
    if norm_city in CITY_STATE_HINTS:
        return CITY_STATE_HINTS[norm_city]
    if candidate_donors is not None:
        for donor in candidate_donors:
            if normalize_text(donor.city) == norm_city and donor.state:
                return normalize_text(donor.state)
    return ''


def match_and_rank_donors(queryset, blood_group='', city='', state=''):
    """
    Filter & rank public-safe verified+available donors with honest tier labels:
      1 - Exact City Match
      2 - Nearby City Match
      3 - Same State Match
      4 - Verified & Available (general match when no location filter is provided)
    """
    norm_city = normalize_text(city)
    norm_state = normalize_text(state)

    # Exact blood group filtering ONLY (never cross-match compatible groups automatically)
    if blood_group:
        queryset = queryset.filter(blood_group=blood_group)

    # Respect explicit state filter strictly
    if norm_state:
        queryset = queryset.filter(state__icontains=state.strip())

    candidates = list(queryset)
    nearby_cities = get_nearby_cities(norm_city)
    effective_state = norm_state or infer_state_for_city(norm_city, candidates)

    ranked = []
    for donor in candidates:
        d_city = normalize_text(donor.city)
        d_state = normalize_text(donor.state)

        tier = None
        label = ''
        badge_class = ''

        if norm_city:
            if d_city == norm_city:
                tier = 1
                label = 'Exact City Match'
                badge_class = 'bg-success-subtle text-success'
            elif d_city in nearby_cities:
                tier = 2
                label = 'Nearby City Match'
                badge_class = 'bg-info-subtle text-info-emphasis'
            elif norm_city in d_city:
                tier = 1
                label = 'Exact City Match'
                badge_class = 'bg-success-subtle text-success'
            elif effective_state and (d_state == effective_state or effective_state in d_state):
                tier = 3
                label = 'Same State Match'
                badge_class = 'bg-light text-dark border'
            else:
                # Exclude unrelated cities in other states when searching by city
                continue
        elif norm_state:
            tier = 3
            label = 'Same State Match'
            badge_class = 'bg-light text-dark border'
        else:
            tier = 4
            label = 'Blood Group Match' if blood_group else ''
            badge_class = 'bg-danger-subtle text-danger'

        donor.match_tier = tier
        donor.match_label = label
        donor.match_badge_class = badge_class
        ranked.append(donor)

    # Intelligent ranking:
    # 1. Exact City -> Nearby City -> Same State -> General
    # 2. Verified donors prioritized
    # 3. Available donors prioritized
    # 4. Most recently registered first
    ranked.sort(
        key=lambda d: (
            d.match_tier,
            0 if d.is_verified else 1,
            0 if d.is_available else 1,
            -d.registration_date.timestamp(),
        )
    )
    return ranked
