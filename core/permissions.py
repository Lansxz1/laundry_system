"""Who may open what: managers run the shop, customers only see their own things."""
from functools import wraps

from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect
from django.urls import reverse

from .models import Customer


def is_manager(user):
    """A manager is a user with the "staff status" switched on."""
    return user.is_authenticated and user.is_staff


def role_home(user):
    """The first page a signed-in user should see."""
    return 'dashboard' if user.is_staff else 'portal_home'


def customer_for(user):
    """The customer record that belongs to a signed-in customer (created when missing)."""
    customer = Customer.objects.filter(user=user).first()
    if customer is None:
        customer = Customer.objects.create(
            user=user,
            name=user.get_full_name() or user.username,
            phone='',
            email=user.email or None,
        )
    return customer


def _to_login(request):
    return redirect_to_login(request.get_full_path(), login_url=reverse('login'))


def manager_required(view_func):
    """Only managers. Visitors are sent to the login page, customers get a 403 page."""
    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return _to_login(request)
        if not request.user.is_staff:
            raise PermissionDenied
        return view_func(request, *args, **kwargs)
    return wrapper


def customer_required(view_func):
    """Only customers. Managers are sent to their own pages."""
    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return _to_login(request)
        if request.user.is_staff:
            messages.info(request, 'You are signed in as a manager, so you use the management pages.')
            return redirect('dashboard')
        request.customer = customer_for(request.user)
        return view_func(request, *args, **kwargs)
    return wrapper
