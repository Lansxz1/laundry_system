from django.contrib import messages
from django.contrib.auth import login, logout
from django.contrib.auth.forms import AuthenticationForm
from django.db import transaction
from django.shortcuts import render, redirect, get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from . import reports
from .forms import (
    CustomerForm, ServiceForm, OrderForm, WeightRecordingForm, OrderPricingForm,
    PaymentForm, ReleaseForm, SignUpForm, ProfileForm, CustomerOrderForm,
)
from .models import Customer, Service, Order, Payment, Release
from .permissions import manager_required, customer_required, role_home


def home(request):
    return render(request, 'home.html')


@manager_required
def dashboard(request):
    return render(request, 'dashboard.html', {'data': reports.dashboard_data()})


# ---------- Customers ----------

@manager_required
def customer_list(request):
    customers = Customer.objects.all().order_by('-date_registered')
    return render(request, 'customers/customer_list.html', {'customers': customers})


@manager_required
def customer_create(request):
    form = CustomerForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Customer added.')
        return redirect('customer_list')
    return render(request, 'customers/customer_form.html', {'form': form})


@manager_required
def customer_detail(request, pk):
    customer = get_object_or_404(Customer, pk=pk)
    orders = customer.orders.select_related('service').prefetch_related('payments').order_by('-date_received')
    return render(request, 'customers/customer_detail.html', {'customer': customer, 'orders': orders})


@manager_required
def customer_update(request, pk):
    customer = get_object_or_404(Customer, pk=pk)
    form = CustomerForm(request.POST or None, instance=customer)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Customer updated.')
        return redirect('customer_detail', pk=customer.pk)
    return render(request, 'customers/customer_form.html', {'form': form})


@manager_required
def customer_delete(request, pk):
    customer = get_object_or_404(Customer, pk=pk)
    payment_count = Payment.objects.filter(order__customer=customer).count()
    blocked = payment_count > 0  # payments are financial records and must be kept
    if request.method == 'POST' and not blocked:
        customer.delete()
        messages.success(request, 'Customer deleted.')
        return redirect('customer_list')
    return render(request, 'customers/customer_confirm_delete.html', {
        'customer': customer,
        'order_count': customer.orders.count(),
        'payment_count': payment_count,
        'blocked': blocked,
    })


# ---------- Services ----------

@manager_required
def service_list(request):
    services = Service.objects.all()
    return render(request, 'services/service_list.html', {'services': services})


@manager_required
def service_create(request):
    form = ServiceForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Service added.')
        return redirect('service_list')
    return render(request, 'services/service_form.html', {'form': form})


@manager_required
def service_update(request, pk):
    service = get_object_or_404(Service, pk=pk)
    form = ServiceForm(request.POST or None, instance=service)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Service updated.')
        return redirect('service_list')
    return render(request, 'services/service_form.html', {'form': form})


@manager_required
def service_delete(request, pk):
    service = get_object_or_404(Service, pk=pk)
    order_count = service.order_set.count()
    if request.method == 'POST' and order_count == 0:
        service.delete()
        messages.success(request, 'Service deleted.')
        return redirect('service_list')
    return render(request, 'services/service_confirm_delete.html', {
        'service': service,
        'order_count': order_count,
        'blocked': order_count > 0,
    })


# ---------- Orders ----------

def _closed_guard(request, order):
    """Closed orders (released or cancelled) can no longer be changed."""
    if order.is_closed:
        messages.error(
            request,
            f'This order is {order.get_status_display().lower()}, so it can no longer be changed.',
        )
        return redirect('order_detail', pk=order.pk)
    return None


@manager_required
def order_list(request):
    orders = list(
        Order.objects.select_related('customer', 'service')
        .prefetch_related('payments').order_by('-date_received')
    )
    active = request.GET.get('filter', '')
    if active == 'ready':
        orders = [o for o in orders if o.status == 'READY_FOR_RELEASE']
    elif active == 'due':
        orders = [o for o in orders if o.is_overdue]
    elif active == 'unpaid':
        orders = [o for o in orders if o.status != 'CANCELLED' and o.payment_label in ('Unpaid', 'Partial')]
    else:
        active = ''
    return render(request, 'orders/order_list.html', {'orders': orders, 'active_filter': active})


@manager_required
def order_create(request):
    form = OrderForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        order = form.save()
        messages.success(request, f'Order {order.order_number} created. Record the weight next.')
        return redirect('order_detail', pk=order.pk)
    return render(request, 'orders/order_form.html', {'form': form})


@manager_required
def order_detail(request, pk):
    order = get_object_or_404(Order.objects.select_related('customer', 'service'), pk=pk)
    release = Release.objects.filter(order=order).first()
    return render(request, 'orders/order_detail.html', {
        'order': order,
        'payments': order.payments.all(),
        'release': release,
        'logs': order.status_logs.all(),
        'next_action': order.next_action(),
        'can_pay': not order.payment_block_reason(),
        'balance': order.balance_due,
        'paid': order.paid_total,
    })


@manager_required
def order_update(request, pk):
    order = get_object_or_404(Order, pk=pk)
    guard = _closed_guard(request, order)
    if guard:
        return guard
    form = OrderForm(request.POST or None, instance=order)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Order updated.')
        return redirect('order_detail', pk=order.pk)
    return render(request, 'orders/order_form.html', {'form': form, 'order': order})


@manager_required
def order_delete(request, pk):
    order = get_object_or_404(Order, pk=pk)
    payment_count = order.payments.count()
    released = Release.objects.filter(order=order).exists()
    blocked = payment_count > 0 or released
    if request.method == 'POST' and not blocked:
        order.delete()
        messages.success(request, 'Order deleted.')
        return redirect('order_list')
    return render(request, 'orders/order_confirm_delete.html', {
        'order': order,
        'payment_count': payment_count,
        'blocked': blocked,
    })


@manager_required
def record_weight(request, pk):
    order = get_object_or_404(Order, pk=pk)
    guard = _closed_guard(request, order)
    if guard:
        return guard
    form = WeightRecordingForm(request.POST or None, instance=order)
    if request.method == 'POST' and form.is_valid():
        form.save()
        if order.status in ('RECEIVED', 'WEIGHED'):
            order.set_status('PRICED')  # Lab 37: the status moves on by itself
            messages.success(request, 'Weight saved and the price calculated. The order is now Priced.')
        else:
            messages.success(request, 'Weight saved and the price recalculated.')
        return redirect('order_detail', pk=order.pk)
    return render(request, 'orders/record_weight.html', {'form': form, 'order': order})


@manager_required
def update_pricing_status(request, pk):
    order = get_object_or_404(Order, pk=pk)
    guard = _closed_guard(request, order)
    if guard:
        return guard
    form = OrderPricingForm(request.POST or None, instance=order)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Order updated.')
        return redirect('order_detail', pk=order.pk)
    return render(request, 'orders/update_pricing.html', {'form': form, 'order': order})


@manager_required
@require_POST
def order_advance(request, pk):
    """Lab 17: move the order to its next processing step."""
    order = get_object_or_404(Order, pk=pk)
    action = order.next_action()
    if order.is_closed:
        messages.error(request, 'This order is closed and cannot move forward.')
    elif action is None:
        messages.error(request, 'Record the weight first. The order cannot move forward without it.')
    else:
        order.set_status(action[0])
        messages.success(request, f'Order moved to {order.get_status_display()}.')
    return redirect('order_detail', pk=order.pk)


@manager_required
def order_cancel(request, pk):
    order = get_object_or_404(Order, pk=pk)
    reason = ''
    if order.is_closed:
        reason = f'This order is already {order.get_status_display().lower()}.'
    elif order.payments.exists():
        reason = 'This order already has payments, so it cannot be cancelled.'
    if request.method == 'POST' and not reason:
        order.set_status('CANCELLED')
        messages.success(request, 'Order cancelled.')
        return redirect('order_detail', pk=order.pk)
    return render(request, 'orders/order_cancel_confirm.html', {'order': order, 'reason': reason})


@manager_required
def order_bill(request, pk):
    """Lab 19: the customer's bill."""
    order = get_object_or_404(Order.objects.select_related('customer', 'service'), pk=pk)
    return render(request, 'orders/order_bill.html', {
        'order': order,
        'subtotal': order.weight_kg * order.service.price_per_kg,
        'paid': order.paid_total,
        'balance': order.balance_due,
        'today': timezone.localdate(),
        'back_url': reverse('order_detail', args=[order.pk]),
    })


# ---------- Payments ----------

@manager_required
def payment_create(request, pk):
    order = get_object_or_404(Order.objects.select_related('customer', 'service'), pk=pk)
    form = PaymentForm(request.POST or None, order=order)
    if request.method == 'POST' and form.is_valid():
        with transaction.atomic():
            payment = form.save(commit=False)
            payment.order = order
            payment.amount_due = order.balance_due
            payment.save()
        messages.success(request, 'Payment recorded.')
        return redirect('payment_receipt', pk=payment.pk)
    return render(request, 'payments/payment_form.html', {
        'order': order,
        'form': form,
        'reason': order.payment_block_reason(),
        'paid': order.paid_total,
        'balance': order.balance_due,
    })


@manager_required
def payment_receipt(request, pk):
    """Lab 22: printable receipt."""
    payment = get_object_or_404(Payment.objects.select_related('order__customer', 'order__service'), pk=pk)
    order = payment.order
    return render(request, 'payments/receipt.html', {
        'payment': payment,
        'order': order,
        'subtotal': order.weight_kg * order.service.price_per_kg,
        'balance': order.balance_due,
        'back_url': reverse('order_detail', args=[order.pk]),
    })


# ---------- Release ----------

@manager_required
def release_create(request, pk):
    order = get_object_or_404(Order.objects.select_related('customer', 'service'), pk=pk)
    form = ReleaseForm(request.POST or None, order=order)
    if request.method == 'POST' and form.is_valid():
        with transaction.atomic():
            release = form.save(commit=False)
            release.order = order
            release.released_at = timezone.now()
            release.save()
            order.set_status('RELEASED')
        messages.success(request, f'Laundry released. Release number {release.release_number}.')
        return redirect('release_detail', pk=release.pk)
    checks = [
        ('The laundry is ready for release', order.status == 'READY_FOR_RELEASE'),
        ('Payment is complete', order.is_fully_paid),
        ('The order is still open', not order.is_closed),
    ]
    return render(request, 'releases/release_form.html', {
        'order': order,
        'form': form,
        'checks': checks,
        'balance': order.balance_due,
    })


@manager_required
def release_detail(request, pk):
    release = get_object_or_404(Release.objects.select_related('order__customer', 'order__service'), pk=pk)
    return render(request, 'releases/release_detail.html', {'release': release, 'order': release.order})


# ---------- Reports ----------

@manager_required
def reports_home(request):
    return render(request, 'reports/reports_home.html')


@manager_required
def report_daily(request):
    today = timezone.localdate()
    day = reports.parse_date(request.GET.get('date'), today)
    status = request.GET.get('status', '')
    data = reports.daily_orders_report(day, status)
    return render(request, 'reports/daily.html', {
        'day': day, 'status': status, 'statuses': Order.STATUS_CHOICES, **data,
    })


@manager_required
def report_processing(request):
    status = request.GET.get('status', '')
    data = reports.processing_report(status)
    return render(request, 'reports/processing.html', {'status': status, **data})


@manager_required
def report_revenue(request):
    start, end = reports.get_range(request)
    data = reports.revenue_report(start, end)
    return render(request, 'reports/revenue.html', {'start': start, 'end': end, **data})


@manager_required
def report_customers(request):
    start, end = reports.get_range(request)
    data = reports.customer_report(start, end)
    return render(request, 'reports/customers.html', {'start': start, 'end': end, **data})


@manager_required
def report_services(request):
    start, end = reports.get_range(request)
    data = reports.service_report(start, end)
    return render(request, 'reports/services.html', {'start': start, 'end': end, **data})


# ---------- Public pages and sign-in ----------

def service_menu(request):
    """Read-only list of services for visitors and customers."""
    services = Service.objects.filter(is_active=True).order_by('name')
    return render(request, 'services_public.html', {'services': services})


def login_view(request):
    if request.user.is_authenticated:
        return redirect(role_home(request.user))
    form = AuthenticationForm(request, data=request.POST or None)
    next_url = request.POST.get('next') or request.GET.get('next', '')
    if request.method == 'POST' and form.is_valid():
        user = form.get_user()
        login(request, user)
        if next_url and url_has_allowed_host_and_scheme(
            next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure(),
        ):
            return redirect(next_url)
        return redirect(role_home(user))
    return render(request, 'auth/login.html', {'form': form, 'next': next_url})


def signup_view(request):
    if request.user.is_authenticated:
        return redirect(role_home(request.user))
    form = SignUpForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        user = form.save()
        login(request, user)
        messages.success(request, 'Your account is ready. You can request laundry service now.')
        return redirect('portal_home')
    return render(request, 'auth/signup.html', {'form': form})


@require_POST
def logout_view(request):
    logout(request)
    messages.success(request, 'You have been signed out.')
    return redirect('home')


# ---------- Customer portal (customers only see their own records) ----------

@customer_required
def portal_home(request):
    orders = list(
        request.customer.orders.select_related('service').prefetch_related('payments').order_by('-date_received')
    )
    return render(request, 'portal/home.html', {
        'customer': request.customer,
        'orders': orders,
        'ready': [o for o in orders if o.status == 'READY_FOR_RELEASE'],
    })


@customer_required
def my_order_create(request):
    form = CustomerOrderForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        order = form.save(commit=False)
        order.customer = request.customer
        order.save()
        messages.success(
            request,
            f'Your request {order.order_number} was received. Bring your laundry in and we will weigh it and set the price.',
        )
        return redirect('my_order_detail', pk=order.pk)
    return render(request, 'portal/order_form.html', {'form': form})


@customer_required
def my_order_detail(request, pk):
    order = get_object_or_404(
        Order.objects.select_related('customer', 'service'), pk=pk, customer=request.customer,
    )
    return render(request, 'portal/order_detail.html', {
        'order': order,
        'payments': order.payments.all(),
        'release': Release.objects.filter(order=order).first(),
        'logs': order.status_logs.all(),
        'balance': order.balance_due,
        'paid': order.paid_total,
        'can_cancel': order.status == 'RECEIVED' and not order.payments.exists(),
    })


@customer_required
@require_POST
def my_order_cancel(request, pk):
    order = get_object_or_404(Order, pk=pk, customer=request.customer)
    if order.status == 'RECEIVED' and not order.payments.exists():
        order.set_status('CANCELLED')
        messages.success(request, 'Your request was cancelled.')
    else:
        messages.error(request, 'This order is already being handled, so it can no longer be cancelled here. Please talk to the shop.')
    return redirect('my_order_detail', pk=order.pk)


@customer_required
def my_bill(request, pk):
    order = get_object_or_404(
        Order.objects.select_related('customer', 'service'), pk=pk, customer=request.customer,
    )
    return render(request, 'orders/order_bill.html', {
        'order': order,
        'subtotal': order.weight_kg * order.service.price_per_kg,
        'paid': order.paid_total,
        'balance': order.balance_due,
        'today': timezone.localdate(),
        'back_url': reverse('my_order_detail', args=[order.pk]),
    })


@customer_required
def my_receipt(request, pk):
    payment = get_object_or_404(
        Payment.objects.select_related('order__customer', 'order__service'),
        pk=pk, order__customer=request.customer,
    )
    order = payment.order
    return render(request, 'payments/receipt.html', {
        'payment': payment,
        'order': order,
        'subtotal': order.weight_kg * order.service.price_per_kg,
        'balance': order.balance_due,
        'back_url': reverse('my_order_detail', args=[order.pk]),
    })


@customer_required
def my_profile(request):
    form = ProfileForm(request.POST or None, instance=request.customer)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Your details were saved.')
        return redirect('my_profile')
    return render(request, 'portal/profile.html', {'form': form})
