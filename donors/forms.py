import re

from django import forms
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.utils import timezone

from .models import (
    BloodBankProfile,
    BloodInventory,
    BloodRequest,
    ContactRequest,
    DonationRecord,
    DonorProfile,
    HospitalProfile,
)
from .storage import validate_organization_document


class UserRegistrationForm(UserCreationForm):
    """Registration form with required unique email and password confirmation."""

    first_name = forms.CharField(
        max_length=50,
        required=True,
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Enter your first name'}),
    )
    last_name = forms.CharField(
        max_length=50,
        required=True,
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Enter your last name'}),
    )
    email = forms.EmailField(
        required=True,
        widget=forms.EmailInput(attrs={'class': 'form-control', 'placeholder': 'name@example.com'}),
    )

    class Meta:
        model = User
        fields = ('username', 'first_name', 'last_name', 'email', 'password1', 'password2')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['username'].widget.attrs.update({
            'class': 'form-control',
            'placeholder': 'Choose a unique username',
        })
        self.fields['password1'].widget.attrs.update({
            'class': 'form-control',
            'placeholder': 'Create a strong password',
        })
        self.fields['password2'].widget.attrs.update({
            'class': 'form-control',
            'placeholder': 'Re-enter your password',
        })
        self.fields['password2'].label = 'Confirm Password'

    def clean_email(self):
        email = self.cleaned_data['email'].strip().lower()
        if User.objects.filter(email__iexact=email).exists():
            raise ValidationError('An account with this email address already exists.')
        return email

    def save(self, commit=True):
        user = super().save(commit=False)
        user.email = self.cleaned_data['email']
        user.first_name = self.cleaned_data['first_name'].strip()
        user.last_name = self.cleaned_data['last_name'].strip()
        if commit:
            user.save()
        return user


class UserLoginForm(AuthenticationForm):
    """Styled login form using Django's built-in authentication checks."""

    username = forms.CharField(
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Enter your username', 'autofocus': True})
    )
    password = forms.CharField(
        widget=forms.PasswordInput(attrs={'class': 'form-control', 'placeholder': 'Enter your password'})
    )


class UserProfileUpdateForm(forms.ModelForm):
    """Allows a logged-in user to update basic account details safely."""

    first_name = forms.CharField(
        max_length=50,
        required=True,
        widget=forms.TextInput(attrs={'class': 'form-control'}),
    )
    last_name = forms.CharField(
        max_length=50,
        required=True,
        widget=forms.TextInput(attrs={'class': 'form-control'}),
    )
    email = forms.EmailField(
        required=True,
        widget=forms.EmailInput(attrs={'class': 'form-control'}),
    )

    class Meta:
        model = User
        fields = ('first_name', 'last_name', 'email')

    def clean_email(self):
        email = self.cleaned_data['email'].strip().lower()
        if User.objects.filter(email__iexact=email).exclude(pk=self.instance.pk).exists():
            raise ValidationError('This email address is already used by another account.')
        return email


class DonorProfileForm(forms.ModelForm):
    """Donor registration & edit form. Excludes user and is_verified for security."""

    BOOL_DECLARATION_CHOICES = [
        ('', 'Not specified'),
        ('False', 'No'),
        ('True', 'Yes'),
    ]

    recent_illness = forms.TypedChoiceField(
        required=False,
        choices=BOOL_DECLARATION_CHOICES,
        coerce=lambda val: None if val == '' else val == 'True',
        empty_value=None,
        widget=forms.Select(attrs={'class': 'form-select'}),
        label='Recent Illness Declaration',
    )
    previous_blood_transfusion = forms.TypedChoiceField(
        required=False,
        choices=BOOL_DECLARATION_CHOICES,
        coerce=lambda val: None if val == '' else val == 'True',
        empty_value=None,
        widget=forms.Select(attrs={'class': 'form-select'}),
        label='Previous Blood Transfusion',
    )

    class Meta:
        model = DonorProfile
        fields = (
            'full_name',
            'date_of_birth',
            'age',
            'gender',
            'weight_kg',
            'height_cm',
            'blood_group',
            'phone_number',
            'city',
            'state',
            'last_donation_date',
            'last_haemoglobin',
            'medical_history',
            'current_medication',
            'recent_illness',
            'previous_blood_transfusion',
            'is_available',
        )
        widgets = {
            'full_name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Full name as on ID'}),
            'date_of_birth': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'age': forms.NumberInput(attrs={'class': 'form-control', 'min': 18, 'max': 65, 'placeholder': '18 - 65'}),
            'gender': forms.Select(attrs={'class': 'form-select'}),
            'weight_kg': forms.NumberInput(attrs={'class': 'form-control', 'min': 30, 'max': 250, 'step': '0.1', 'placeholder': 'e.g. 60.5'}),
            'height_cm': forms.NumberInput(attrs={'class': 'form-control', 'min': 100, 'max': 250, 'placeholder': 'e.g. 168'}),
            'blood_group': forms.Select(attrs={'class': 'form-select'}),
            'phone_number': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. 9876543210 or +919876543210'}),
            'city': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. New Delhi'}),
            'state': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. Delhi'}),
            'last_donation_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'last_haemoglobin': forms.NumberInput(attrs={'class': 'form-control', 'min': 5, 'max': 22, 'step': '0.1', 'placeholder': 'e.g. 13.5'}),
            'medical_history': forms.Textarea(attrs={'class': 'form-control', 'rows': 2, 'placeholder': 'Private: mention any relevant medical conditions (optional)'}),
            'current_medication': forms.Textarea(attrs={'class': 'form-control', 'rows': 2, 'placeholder': 'Private: mention any current medications (optional)'}),
            'is_available': forms.CheckboxInput(attrs={'class': 'form-check-input', 'role': 'switch'}),
        }
        labels = {
            'date_of_birth': 'Date of Birth (Optional)',
            'gender': 'Gender (Optional)',
            'weight_kg': 'Weight in kg (Optional)',
            'height_cm': 'Height in cm (Optional)',
            'last_haemoglobin': 'Last Known Haemoglobin g/dL (Optional)',
            'medical_history': 'Medical History (Private, Optional)',
            'current_medication': 'Current Medication (Private, Optional)',
            'is_available': 'I am currently available to donate blood',
        }
        help_texts = {
            'last_donation_date': 'Leave blank if you are a first-time donor.',
            'medical_history': 'Kept strictly private — visible only to you and authorized medical/admin staff.',
            'current_medication': 'Kept strictly private — never displayed publicly.',
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['gender'].required = False
        self.fields['gender'].choices = [('', 'Prefer not to specify')] + DonorProfile.GENDER_CHOICES
        if not self.is_bound and self.instance and self.instance.pk:
            self.initial['recent_illness'] = '' if self.instance.recent_illness is None else str(self.instance.recent_illness)
            self.initial['previous_blood_transfusion'] = (
                '' if self.instance.previous_blood_transfusion is None else str(self.instance.previous_blood_transfusion)
            )

    def clean_age(self):
        age = self.cleaned_data['age']
        if age < 18 or age > 65:
            raise ValidationError('Eligible donors must be between 18 and 65 years old.')
        return age

    def clean_date_of_birth(self):
        dob = self.cleaned_data.get('date_of_birth')
        if dob is None:
            return dob
        today = timezone.localdate()
        if dob > today:
            raise ValidationError('Date of birth cannot be in the future.')
        computed_age = today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))
        if computed_age < 18 or computed_age > 65:
            raise ValidationError('Donor date of birth must correspond to an age between 18 and 65 years.')
        return dob

    def clean_weight_kg(self):
        weight = self.cleaned_data.get('weight_kg')
        if weight is not None and (weight < 30 or weight > 250):
            raise ValidationError('Enter a valid weight between 30 and 250 kg.')
        return weight

    def clean_height_cm(self):
        height = self.cleaned_data.get('height_cm')
        if height is not None and (height < 100 or height > 250):
            raise ValidationError('Enter a valid height between 100 and 250 cm.')
        return height

    def clean_last_haemoglobin(self):
        hb = self.cleaned_data.get('last_haemoglobin')
        if hb is not None and (hb < 5 or hb > 22):
            raise ValidationError('Enter a valid haemoglobin level between 5.0 and 22.0 g/dL.')
        return hb

    def clean_phone_number(self):
        raw_phone = self.cleaned_data['phone_number'].strip()
        cleaned_phone = re.sub(r'[\s\-()]', '', raw_phone)
        if not re.fullmatch(r'\+?\d{10,15}', cleaned_phone):
            raise ValidationError('Enter a valid phone number containing 10 to 15 digits.')
        return cleaned_phone

    def clean_last_donation_date(self):
        donation_date = self.cleaned_data.get('last_donation_date')
        if donation_date and donation_date > timezone.localdate():
            raise ValidationError('Last donation date cannot be in the future.')
        return donation_date


class DonorSearchForm(forms.Form):
    """Validated GET search form for finding verified and available donors."""

    AVAILABILITY_CHOICES = [
        ('available', 'Available Only'),
        ('unavailable', 'Unavailable'),
    ]

    blood_group = forms.ChoiceField(
        required=False,
        choices=[('', 'All Blood Groups')] + DonorProfile.BLOOD_GROUP_CHOICES,
        widget=forms.Select(attrs={'class': 'form-select'}),
        label='Blood Group',
    )
    city = forms.CharField(
        required=False,
        max_length=100,
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. New Delhi'}),
        label='City',
    )
    state = forms.CharField(
        required=False,
        max_length=100,
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. Delhi'}),
        label='State',
    )
    availability = forms.ChoiceField(
        required=False,
        choices=AVAILABILITY_CHOICES,
        initial='available',
        widget=forms.Select(attrs={'class': 'form-select'}),
        label='Availability Status',
    )

    def _validate_location_text(self, value, field_label):
        cleaned = value.strip()
        if cleaned and not re.fullmatch(r"[A-Za-z\s.\-']+", cleaned):
            raise ValidationError(f'Enter a valid {field_label} using letters and spaces only.')
        return cleaned

    def clean_city(self):
        return self._validate_location_text(self.cleaned_data.get('city', ''), 'city name')

    def clean_state(self):
        return self._validate_location_text(self.cleaned_data.get('state', ''), 'state name')


class BloodRequestForm(forms.ModelForm):
    """Form for submitting a blood requirement request for self or family members."""

    patient_age = forms.IntegerField(
        required=True,
        min_value=0,
        max_value=120,
        widget=forms.NumberInput(attrs={'class': 'form-control', 'min': 0, 'max': 120, 'placeholder': '0 - 120'}),
        label='Patient Age',
    )

    class Meta:
        model = BloodRequest
        fields = (
            'relationship',
            'patient_name',
            'patient_age',
            'patient_gender',
            'blood_group',
            'blood_component',
            'urgency',
            'hospital_name',
            'city',
            'state',
            'units_required',
            'required_date',
            'contact_number',
            'additional_info',
        )
        widgets = {
            'relationship': forms.Select(attrs={'class': 'form-select'}),
            'patient_name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Enter patient full name'}),
            'patient_gender': forms.Select(attrs={'class': 'form-select'}),
            'blood_group': forms.Select(attrs={'class': 'form-select'}),
            'blood_component': forms.Select(attrs={'class': 'form-select'}),
            'urgency': forms.Select(attrs={'class': 'form-select'}),
            'hospital_name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Enter hospital name'}),
            'city': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. New Delhi'}),
            'state': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. Delhi'}),
            'units_required': forms.NumberInput(attrs={'class': 'form-control', 'min': 1, 'max': 20, 'placeholder': '1 - 20'}),
            'required_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'contact_number': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. 9876543210 or +919876543210'}),
            'additional_info': forms.Textarea(attrs={'class': 'form-control', 'rows': 3, 'placeholder': 'Any urgency notes, ward details, or doctor reference (optional)'}),
        }
        labels = {
            'relationship': 'Patient Relationship',
            'patient_gender': 'Patient Gender (Optional)',
            'blood_group': 'Required Blood Group',
            'blood_component': 'Blood Component',
            'urgency': 'Urgency Level',
            'units_required': 'Required Blood Units',
            'additional_info': 'Additional Information (Optional)',
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['patient_gender'].required = False
        self.fields['patient_gender'].choices = [('', 'Prefer not to specify')] + BloodRequest.GENDER_CHOICES

    def clean_patient_age(self):
        age = self.cleaned_data.get('patient_age')
        if age is None or age < 0 or age > 120:
            raise ValidationError('Enter a valid patient age between 0 and 120 years.')
        return age

    def clean_relationship(self):
        value = self.cleaned_data.get('relationship', '')
        valid = {choice[0] for choice in BloodRequest.RELATIONSHIP_CHOICES}
        if value not in valid:
            raise ValidationError('Select a valid relationship.')
        return value

    def clean_blood_component(self):
        value = self.cleaned_data.get('blood_component', '')
        valid = {choice[0] for choice in BloodRequest.COMPONENT_CHOICES}
        if value not in valid:
            raise ValidationError('Select a valid blood component.')
        return value

    def clean_urgency(self):
        value = self.cleaned_data.get('urgency', '')
        valid = {choice[0] for choice in BloodRequest.URGENCY_CHOICES}
        if value not in valid:
            raise ValidationError('Select a valid urgency level.')
        return value

    def clean_units_required(self):
        units = self.cleaned_data['units_required']
        if units < 1 or units > 20:
            raise ValidationError('Required blood units must be between 1 and 20.')
        return units

    def clean_required_date(self):
        req_date = self.cleaned_data['required_date']
        if req_date < timezone.localdate():
            raise ValidationError('Required date cannot be in the past.')
        return req_date

    def clean_contact_number(self):
        raw_phone = self.cleaned_data['contact_number'].strip()
        cleaned_phone = re.sub(r'[\s\-()]', '', raw_phone)
        if not re.fullmatch(r'\+?\d{10,15}', cleaned_phone):
            raise ValidationError('Enter a valid contact number containing 10 to 15 digits.')
        return cleaned_phone

    def _clean_text(self, value, label):
        cleaned = value.strip()
        if not cleaned:
            raise ValidationError(f'{label} is required.')
        return cleaned

    def clean_patient_name(self):
        return self._clean_text(self.cleaned_data['patient_name'], 'Patient name')

    def clean_hospital_name(self):
        return self._clean_text(self.cleaned_data['hospital_name'], 'Hospital name')

    def clean_city(self):
        return self._clean_text(self.cleaned_data['city'], 'City')

    def clean_state(self):
        return self._clean_text(self.cleaned_data['state'], 'State')


class ContactRequestForm(forms.ModelForm):
    """Form to send a consent-based contact request to a verified & available donor."""

    class Meta:
        model = ContactRequest
        fields = (
            'blood_request',
            'patient_name',
            'required_blood_group',
            'hospital_name',
            'city',
            'message',
        )
        widgets = {
            'blood_request': forms.Select(attrs={'class': 'form-select'}),
            'patient_name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Patient name'}),
            'required_blood_group': forms.Select(attrs={'class': 'form-select'}),
            'hospital_name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Hospital name'}),
            'city': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'City'}),
            'message': forms.Textarea(attrs={'class': 'form-control', 'rows': 3, 'placeholder': 'Write a brief, polite message explaining the blood requirement (optional)'}),
        }
        labels = {
            'blood_request': 'Link to Existing Blood Request (Optional)',
            'required_blood_group': 'Required Blood Group',
            'message': 'Message to Donor (Optional)',
        }

    def __init__(self, *args, user=None, donor=None, **kwargs):
        super().__init__(*args, **kwargs)
        # Only allow linking to the requester's OWN active blood requests
        if user is not None:
            self.fields['blood_request'].queryset = BloodRequest.objects.filter(
                requester=user,
                status__in=['Pending', 'Accepted'],
            )
        else:
            self.fields['blood_request'].queryset = BloodRequest.objects.none()
        self.fields['blood_request'].required = False
        self.fields['blood_request'].empty_label = '— Do not link a blood request —'

        if donor is not None and not self.is_bound:
            self.fields['required_blood_group'].initial = donor.blood_group
            self.fields['city'].initial = donor.city


class DonationRecordForm(forms.ModelForm):
    """Admin-only form for recording scheduled or completed blood donations."""

    blood_component = forms.ChoiceField(
        required=False,
        choices=BloodRequest.COMPONENT_CHOICES,
        initial='Whole Blood',
        widget=forms.Select(attrs={'class': 'form-select'}),
        label='Blood Component',
    )

    class Meta:
        model = DonationRecord
        fields = (
            'donor',
            'blood_request',
            'blood_component',
            'donation_date',
            'hospital_or_centre',
            'units_donated',
            'status',
            'notes',
        )
        widgets = {
            'donor': forms.Select(attrs={'class': 'form-select'}),
            'blood_request': forms.Select(attrs={'class': 'form-select'}),
            'donation_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'hospital_or_centre': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Hospital or blood donation centre'}),
            'units_donated': forms.NumberInput(attrs={'class': 'form-control', 'min': 1, 'max': 2}),
            'status': forms.Select(attrs={'class': 'form-select'}),
            'notes': forms.Textarea(attrs={'class': 'form-control', 'rows': 2, 'placeholder': 'Optional remarks or certificate ref'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['blood_request'].required = False
        self.fields['blood_request'].empty_label = '— Voluntary / Not linked to a request —'

    def clean_blood_component(self):
        return self.cleaned_data.get('blood_component') or 'Whole Blood'

    def clean_units_donated(self):
        units = self.cleaned_data['units_donated']
        if units < 1 or units > 2:
            raise ValidationError('Units donated must be 1 or 2 per session.')
        return units

    def clean(self):
        cleaned = super().clean()
        donor = cleaned.get('donor')
        donation_date = cleaned.get('donation_date')
        component = cleaned.get('blood_component') or 'Whole Blood'
        centre = (cleaned.get('hospital_or_centre') or '').strip()
        status = cleaned.get('status')

        if donation_date and status == 'Completed' and donation_date > timezone.localdate():
            self.add_error('donation_date', 'Completed donation date cannot be in the future.')

        if donor and donation_date and centre:
            qs = DonationRecord.objects.filter(
                donor=donor,
                donation_date=donation_date,
                blood_component=component,
                hospital_or_centre__iexact=centre,
            )
            if self.instance and self.instance.pk:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                raise ValidationError(
                    'A donation record for this donor, date, component, and hospital/centre already exists.'
                )
        return cleaned


_INVALID_LICENSE_PLACEHOLDERS = {
    'N/A', 'NA', 'NONE', 'NIL', 'NULL', '-', '--', 'UNLICENSED', 'NO LICENSE', 'NOT LICENSED', 'PENDING', 'TEST',
}


class _BaseOrganizationForm(forms.ModelForm):
    """Shared strict server-side validators for organization registrations."""

    def _clean_required_text(self, value, label):
        cleaned = (value or '').strip()
        if not cleaned:
            raise ValidationError(f'{label} is required.')
        return cleaned

    def clean_contact_number(self):
        raw_phone = self.cleaned_data['contact_number'].strip()
        cleaned_phone = re.sub(r'[\s\-()]', '', raw_phone)
        if not re.fullmatch(r'\+?\d{10,15}', cleaned_phone):
            raise ValidationError('Enter a valid contact number containing 10 to 15 digits.')
        return cleaned_phone

    def clean_pincode(self):
        pincode = self.cleaned_data['pincode'].strip()
        if not re.fullmatch(r'\d{6}', pincode):
            raise ValidationError('Enter a valid 6-digit pincode.')
        return pincode

    def clean_address(self):
        return self._clean_required_text(self.cleaned_data.get('address'), 'Address')

    def clean_city(self):
        return self._clean_required_text(self.cleaned_data.get('city'), 'City')

    def clean_state(self):
        return self._clean_required_text(self.cleaned_data.get('state'), 'State')

    def clean_authorized_representative(self):
        return self._clean_required_text(
            self.cleaned_data.get('authorized_representative'),
            'Authorized representative name',
        )


class HospitalRegistrationForm(_BaseOrganizationForm):
    """Hospital registration form. Excludes user and verification fields for security."""

    class Meta:
        model = HospitalProfile
        fields = (
            'hospital_name',
            'hospital_type',
            'registration_number',
            'official_email',
            'contact_number',
            'address',
            'city',
            'state',
            'pincode',
            'authorized_representative',
            'supporting_document',
        )
        widgets = {
            'hospital_name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Official registered hospital name'}),
            'hospital_type': forms.Select(attrs={'class': 'form-select'}),
            'registration_number': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. HOSP-MP-2026-1045'}),
            'official_email': forms.EmailInput(attrs={'class': 'form-control', 'placeholder': 'admin@hospital.org'}),
            'contact_number': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. 9876543210 or +919876543210'}),
            'address': forms.Textarea(attrs={'class': 'form-control', 'rows': 2, 'placeholder': 'Complete street address'}),
            'city': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. Indore'}),
            'state': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. Madhya Pradesh'}),
            'pincode': forms.TextInput(attrs={'class': 'form-control', 'maxlength': 6, 'placeholder': '6-digit pincode'}),
            'authorized_representative': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Full name of authorized officer'}),
            'supporting_document': forms.ClearableFileInput(attrs={'class': 'form-control', 'accept': '.pdf,.jpg,.jpeg,.png'}),
        }
        help_texts = {
            'supporting_document': 'Upload registration certificate (PDF, JPG, JPEG, PNG; max 5 MB). Kept private for super-admin verification.',
        }

    def clean_hospital_name(self):
        return self._clean_required_text(self.cleaned_data.get('hospital_name'), 'Official hospital name')

    def clean_registration_number(self):
        reg = self._clean_required_text(
            self.cleaned_data.get('registration_number'),
            'Hospital registration number',
        ).upper()
        qs = HospitalProfile.objects.filter(registration_number__iexact=reg)
        if self.instance and self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise ValidationError('A hospital with this registration number is already registered.')
        return reg

    def clean_official_email(self):
        email = self.cleaned_data['official_email'].strip().lower()
        qs = HospitalProfile.objects.filter(official_email__iexact=email)
        if self.instance and self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise ValidationError('A hospital with this official email is already registered.')
        return email

    def clean_supporting_document(self):
        return validate_organization_document(self.cleaned_data.get('supporting_document'))


class BloodBankRegistrationForm(_BaseOrganizationForm):
    """Independent Licensed Blood Bank registration form. Unlicensed entities are rejected."""

    is_licensed_confirmation = forms.BooleanField(
        required=True,
        label='I confirm this is an independent blood bank holding a valid government license.',
        widget=forms.CheckboxInput(attrs={'class': 'form-check-input'}),
    )

    class Meta:
        model = BloodBankProfile
        fields = (
            'blood_bank_name',
            'license_number',
            'registration_details',
            'official_email',
            'contact_number',
            'address',
            'city',
            'state',
            'pincode',
            'authorized_representative',
            'license_document',
        )
        widgets = {
            'blood_bank_name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Official licensed blood bank name'}),
            'license_number': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. BB-LIC-MP-2026-009'}),
            'registration_details': forms.Textarea(attrs={'class': 'form-control', 'rows': 3, 'placeholder': 'Issuing authority, license validity dates, and registration details'}),
            'official_email': forms.EmailInput(attrs={'class': 'form-control', 'placeholder': 'compliance@bloodbank.org'}),
            'contact_number': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. 9876543210 or +919876543210'}),
            'address': forms.Textarea(attrs={'class': 'form-control', 'rows': 2, 'placeholder': 'Complete street address'}),
            'city': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. Indore'}),
            'state': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. Madhya Pradesh'}),
            'pincode': forms.TextInput(attrs={'class': 'form-control', 'maxlength': 6, 'placeholder': '6-digit pincode'}),
            'authorized_representative': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Full name of authorized officer'}),
            'license_document': forms.ClearableFileInput(attrs={'class': 'form-control', 'accept': '.pdf,.jpg,.jpeg,.png'}),
        }
        help_texts = {
            'license_document': 'Upload valid blood bank license (PDF, JPG, JPEG, PNG; max 5 MB). Kept private for super-admin verification.',
        }

    def clean_blood_bank_name(self):
        return self._clean_required_text(self.cleaned_data.get('blood_bank_name'), 'Official blood bank name')

    def clean_license_number(self):
        lic = self._clean_required_text(self.cleaned_data.get('license_number'), 'License number').upper()
        if lic in _INVALID_LICENSE_PLACEHOLDERS or len(lic) < 4:
            raise ValidationError(
                'Enter a valid blood bank license number. Unlicensed organizations cannot register as licensed blood banks.'
            )
        qs = BloodBankProfile.objects.filter(license_number__iexact=lic)
        if self.instance and self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise ValidationError('A blood bank with this license number is already registered.')
        return lic

    def clean_registration_details(self):
        details = self._clean_required_text(self.cleaned_data.get('registration_details'), 'Registration details')
        if len(details) < 10:
            raise ValidationError('Please provide complete registration and licensing details (at least 10 characters).')
        return details

    def clean_official_email(self):
        email = self.cleaned_data['official_email'].strip().lower()
        qs = BloodBankProfile.objects.filter(official_email__iexact=email)
        if self.instance and self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise ValidationError('A blood bank with this official email is already registered.')
        return email

    def clean_license_document(self):
        return validate_organization_document(self.cleaned_data.get('license_document'))


class HospitalProfileUpdateForm(_BaseOrganizationForm):
    """Allows an approved hospital to update contact/address info without changing verified identity."""

    class Meta:
        model = HospitalProfile
        fields = (
            'contact_number',
            'authorized_representative',
            'address',
            'city',
            'state',
            'pincode',
        )
        widgets = {
            'contact_number': forms.TextInput(attrs={'class': 'form-control'}),
            'authorized_representative': forms.TextInput(attrs={'class': 'form-control'}),
            'address': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
            'city': forms.TextInput(attrs={'class': 'form-control'}),
            'state': forms.TextInput(attrs={'class': 'form-control'}),
            'pincode': forms.TextInput(attrs={'class': 'form-control', 'maxlength': 6}),
        }


class BloodBankProfileUpdateForm(_BaseOrganizationForm):
    """Allows an approved blood bank to update contact/address details without changing verified license identity."""

    class Meta:
        model = BloodBankProfile
        fields = (
            'contact_number',
            'authorized_representative',
            'registration_details',
            'address',
            'city',
            'state',
            'pincode',
        )
        widgets = {
            'contact_number': forms.TextInput(attrs={'class': 'form-control'}),
            'authorized_representative': forms.TextInput(attrs={'class': 'form-control'}),
            'registration_details': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'address': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
            'city': forms.TextInput(attrs={'class': 'form-control'}),
            'state': forms.TextInput(attrs={'class': 'form-control'}),
            'pincode': forms.TextInput(attrs={'class': 'form-control', 'maxlength': 6}),
        }

    def clean_registration_details(self):
        details = self._clean_required_text(self.cleaned_data.get('registration_details'), 'Registration details')
        if len(details) < 10:
            raise ValidationError('Please provide complete registration and licensing details (at least 10 characters).')
        return details


class BloodBankDonationForm(forms.ModelForm):
    """Allows an approved blood bank to log donations recorded at its own facility."""

    blood_component = forms.ChoiceField(
        required=False,
        choices=BloodRequest.COMPONENT_CHOICES,
        initial='Whole Blood',
        widget=forms.Select(attrs={'class': 'form-select'}),
        label='Blood Component',
    )

    class Meta:
        model = DonationRecord
        fields = (
            'donor',
            'blood_request',
            'blood_component',
            'donation_date',
            'units_donated',
            'status',
            'notes',
        )
        widgets = {
            'donor': forms.Select(attrs={'class': 'form-select'}),
            'blood_request': forms.Select(attrs={'class': 'form-select'}),
            'donation_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'units_donated': forms.NumberInput(attrs={'class': 'form-control', 'min': 1, 'max': 2}),
            'status': forms.Select(attrs={'class': 'form-select'}),
            'notes': forms.Textarea(attrs={'class': 'form-control', 'rows': 2, 'placeholder': 'Optional non-sensitive reference notes'}),
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        # Only show verified donors for recording donations
        self.fields['donor'].queryset = DonorProfile.objects.filter(is_verified=True).order_by('full_name')
        # Strictly scope optional linked blood requests to this organization's OWN active requests
        if user is not None:
            self.fields['blood_request'].queryset = BloodRequest.objects.filter(
                requester=user,
                status__in=['Pending', 'Accepted'],
            )
        else:
            self.fields['blood_request'].queryset = BloodRequest.objects.none()
        self.fields['blood_request'].required = False
        self.fields['blood_request'].empty_label = '— Voluntary / Not linked to a request —'

    def clean_blood_component(self):
        return self.cleaned_data.get('blood_component') or 'Whole Blood'

    def clean_units_donated(self):
        units = self.cleaned_data['units_donated']
        if units < 1 or units > 2:
            raise ValidationError('Units donated must be 1 or 2 per session.')
        return units

    def clean(self):
        cleaned = super().clean()
        donation_date = cleaned.get('donation_date')
        status = cleaned.get('status')
        if donation_date and status == 'Completed' and donation_date > timezone.localdate():
            self.add_error('donation_date', 'Completed donation date cannot be in the future.')
        return cleaned


class HospitalDonationForm(BloodBankDonationForm):
    """Allows an approved hospital to log donations recorded at its own facility."""
    pass


class BloodInventoryForm(forms.ModelForm):
    """Form for approved Blood Banks to add or update their own blood inventory entries."""

    class Meta:
        model = BloodInventory
        fields = (
            'blood_group',
            'blood_component',
            'available_units',
            'collection_date',
            'expiry_date',
            'status',
            'notes',
        )
        widgets = {
            'blood_group': forms.Select(attrs={'class': 'form-select'}),
            'blood_component': forms.Select(attrs={'class': 'form-select'}),
            'available_units': forms.NumberInput(attrs={'class': 'form-control', 'min': 0, 'max': 5000}),
            'collection_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'expiry_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'status': forms.Select(attrs={'class': 'form-select'}),
            'notes': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Optional storage/batch notes (no patient data)'}),
        }

    def __init__(self, *args, is_create=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.is_create = is_create
        if is_create:
            self.fields['available_units'].widget.attrs['min'] = 1

    def clean_available_units(self):
        units = self.cleaned_data.get('available_units')
        if units is None or units < 0 or units > 5000:
            raise ValidationError('Available units must be between 0 and 5000.')
        if self.is_create and units < 1:
            raise ValidationError('New inventory entries must start with at least 1 unit.')
        return units

    def clean_collection_date(self):
        col_date = self.cleaned_data.get('collection_date')
        if col_date and col_date > timezone.localdate():
            raise ValidationError('Collection date cannot be in the future.')
        return col_date

    def clean(self):
        cleaned = super().clean()
        col_date = cleaned.get('collection_date')
        exp_date = cleaned.get('expiry_date')
        status = cleaned.get('status')
        today = timezone.localdate()

        if col_date and exp_date and exp_date <= col_date:
            self.add_error('expiry_date', 'Expiry date must be after the collection date.')

        if exp_date and self.is_create and exp_date < today:
            self.add_error('expiry_date', 'Cannot add an already-expired batch as new inventory.')

        if exp_date and exp_date < today and status == 'Available':
            cleaned['status'] = 'Expired'

        return cleaned


class BloodInventoryUsageForm(forms.Form):
    """Validates recording stock usage without ever allowing negative or expired stock usage."""

    units_used = forms.IntegerField(
        min_value=1,
        max_value=5000,
        widget=forms.NumberInput(attrs={'class': 'form-control form-control-sm', 'min': 1}),
        label='Units Used',
    )
    reason = forms.CharField(
        max_length=255,
        required=True,
        widget=forms.TextInput(attrs={'class': 'form-control form-control-sm', 'placeholder': 'Usage reason (no patient PII)'}),
        label='Reason',
    )

    def clean_reason(self):
        reason = self.cleaned_data['reason'].strip()
        if not reason:
            raise ValidationError('Please provide a reason for stock usage.')
        return reason
