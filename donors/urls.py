from django.urls import path
from . import views

urlpatterns = [
    # Homepage
    path('', views.home, name='home'),

    # User Authentication & Account Management
    path('register/', views.register_view, name='register'),
    path('login/', views.login_view, name='login'),
    path('logout/', views.logout_view, name='logout'),
    path('dashboard/', views.dashboard_view, name='dashboard'),
    path('profile/', views.profile_manage_view, name='profile_manage'),

    # Donor Registration & Profile Management
    path('donor/register/', views.donor_register_view, name='donor_register'),
    path('donor/profile/', views.donor_profile_view, name='donor_profile'),
    path('donor/edit/', views.donor_edit_view, name='donor_edit'),
    path('donor/toggle-availability/', views.donor_toggle_availability_view, name='donor_toggle_availability'),

    # Donor Search & Public Profile
    path('donors/', views.donor_search_view, name='donor_search'),
    path('donors/<int:pk>/', views.public_donor_detail_view, name='donor_detail'),

    # Blood Requests & Contact Requests
    path('requests/', views.my_requests_dashboard_view, name='my_requests'),
    path('blood-requests/new/', views.blood_request_create_view, name='blood_request_create'),
    path('blood-requests/<int:pk>/', views.blood_request_detail_view, name='blood_request_detail'),
    path('blood-requests/<int:pk>/cancel/', views.blood_request_cancel_view, name='blood_request_cancel'),
    path('donors/<int:donor_pk>/request/', views.contact_request_create_view, name='contact_request_create'),
    path('contact-requests/<int:pk>/', views.contact_request_detail_view, name='contact_request_detail'),
    path('contact-requests/<int:pk>/cancel/', views.contact_request_cancel_view, name='contact_request_cancel'),
    path('contact-requests/<int:pk>/respond/', views.contact_request_respond_view, name='contact_request_respond'),

    # Donation History
    path('donations/history/', views.donation_history_view, name='donation_history'),

    # In-App Notifications
    path('notifications/', views.notifications_list_view, name='notifications_list'),
    path('notifications/<int:pk>/read/', views.notification_mark_read_view, name='notification_mark_read'),
    path('notifications/read-all/', views.notifications_mark_all_read_view, name='notifications_mark_all_read'),

    # Custom Admin Dashboard (Staff / Admin Only)
    path('admin-dashboard/', views.admin_dashboard_view, name='admin_dashboard'),
    path('admin-dashboard/users/', views.admin_users_view, name='admin_users'),
    path('admin-dashboard/donors/', views.admin_donors_view, name='admin_donors'),
    path('admin-dashboard/donors/<int:pk>/action/', views.admin_donor_action_view, name='admin_donor_action'),
    path('admin-dashboard/blood-requests/', views.admin_blood_requests_view, name='admin_blood_requests'),
    path('admin-dashboard/blood-requests/<int:pk>/status/', views.admin_blood_request_status_view, name='admin_blood_request_status'),
    path('admin-dashboard/contact-requests/', views.admin_contact_requests_view, name='admin_contact_requests'),
    path('admin-dashboard/donations/', views.admin_donations_view, name='admin_donations'),
    path('admin-dashboard/donations/<int:pk>/status/', views.admin_donation_status_view, name='admin_donation_status'),
]
