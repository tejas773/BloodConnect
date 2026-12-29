import re

from django import forms
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.utils import timezone

from .models import BloodRequest, ContactRequest, DonationRecord, DonorProfile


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

    class Meta:
        model = DonorProfile
        fields = (
            'full_name',
            'age',
            'blood_group',
            'phone_number',
            'city',
            'state',
            'last_donation_date',
            'is_available',
        )
        widgets = {
            'full_name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Full name as on ID'}),
            'age': forms.NumberInput(attrs={'class': 'form-control', 'min': 18, 'max': 65, 'placeholder': '18 - 65'}),
            'blood_group': forms.Select(attrs={'class': 'form-select'}),
            'phone_number': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. 9876543210 or +919876543210'}),
            'city': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. New Delhi'}),
            'state': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. Delhi'}),
            'last_donation_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'is_available': forms.CheckboxInput(attrs={'class': 'form-check-input', 'role': 'switch'}),
        }
        labels = {
            'is_available': 'I am currently available to donate blood',
        }
        help_texts = {
            'last_donation_date': 'Leave blank if you are a first-time donor.',
        }

    def clean_age(self):
        age = self.cleaned_data['age']
        if age < 18 or age > 65:
            raise ValidationError('Eligible donors must be between 18 and 65 years old.')
        return age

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
    """Form for submitting a blood requirement request with full validation."""

    class Meta:
        model = BloodRequest
        fields = (
            'patient_name',
            'blood_group',
            'hospital_name',
            'city',
            'state',
            'units_required',
            'required_date',
            'contact_number',
            'additional_info',
        )
        widgets = {
            'patient_name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Enter patient full name'}),
            'blood_group': forms.Select(attrs={'class': 'form-select'}),
            'hospital_name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Enter hospital name'}),
            'city': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. New Delhi'}),
            'state': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. Delhi'}),
            'units_required': forms.NumberInput(attrs={'class': 'form-control', 'min': 1, 'max': 20, 'placeholder': '1 - 20'}),
            'required_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'contact_number': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. 9876543210 or +919876543210'}),
            'additional_info': forms.Textarea(attrs={'class': 'form-control', 'rows': 3, 'placeholder': 'Any urgency notes, ward details, or doctor reference (optional)'}),
        }
        labels = {
            'blood_group': 'Required Blood Group',
            'units_required': 'Required Blood Units',
            'additional_info': 'Additional Information (Optional)',
        }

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

    class Meta:
        model = DonationRecord
        fields = (
            'donor',
            'blood_request',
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

    def clean_donation_date(self):
        donation_date = self.cleaned_data['donation_date']
        status = self.data.get('status', 'Scheduled')
        if status == 'Completed' and donation_date > timezone.localdate():
            raise ValidationError('Completed donation date cannot be in the future.')
        return donation_date

    def clean_units_donated(self):
        units = self.cleaned_data['units_donated']
        if units < 1 or units > 2:
            raise ValidationError('Units donated must be 1 or 2 per session.')
        return units
