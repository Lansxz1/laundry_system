from datetime import timedelta

from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import UserCreationForm
from django.core.validators import RegexValidator
from django.utils import timezone

from .models import Customer, Service, Order, Payment, Release

User = get_user_model()

phone_validator = RegexValidator(
    r'^[0-9+\-\s()]{7,15}$',
    'Enter a valid phone number, for example 09171234567.',
)


class CustomerForm(forms.ModelForm):
    """Used by managers."""

    class Meta:
        model = Customer
        fields = ['name', 'phone', 'email', 'address', 'user']
        labels = {'user': 'Linked account'}
        help_texts = {'user': 'Optional. Lets this customer sign in and see their own orders.'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # only customer accounts that are not linked to another customer yet
        taken = Customer.objects.exclude(pk=self.instance.pk).exclude(user__isnull=True).values_list('user_id', flat=True)
        self.fields['user'].queryset = User.objects.filter(is_staff=False).exclude(pk__in=list(taken))
        self.fields['user'].required = False
        self.fields['user'].empty_label = 'No account'


class SignUpForm(UserCreationForm):
    """A new customer creates their own account."""
    name = forms.CharField(max_length=100, label='Full name')
    phone = forms.CharField(max_length=15, label='Phone number', validators=[phone_validator])
    email = forms.EmailField(required=False, label='Email (optional)')

    field_order = ['name', 'phone', 'email', 'username', 'password1', 'password2']

    class Meta(UserCreationForm.Meta):
        model = User
        fields = ('username',)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # keep the page short and friendly
        self.fields['username'].help_text = 'Letters and numbers only. You will use this to sign in.'
        self.fields['password1'].help_text = 'At least 8 characters.'
        self.fields['password2'].help_text = ''
        self.fields['password2'].label = 'Repeat password'

    def save(self, commit=True):
        user = super().save(commit=False)
        user.first_name = self.cleaned_data['name'][:150]
        user.email = self.cleaned_data.get('email') or ''
        user.is_staff = False
        if commit:
            user.save()
            Customer.objects.create(
                user=user,
                name=self.cleaned_data['name'],
                phone=self.cleaned_data['phone'],
                email=self.cleaned_data.get('email') or None,
            )
        return user


class ProfileForm(forms.ModelForm):
    """A customer edits their own details."""

    class Meta:
        model = Customer
        fields = ['name', 'phone', 'email', 'address']
        widgets = {'address': forms.Textarea(attrs={'rows': 2})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['phone'].validators.append(phone_validator)


class CustomerOrderForm(forms.ModelForm):
    """A customer asks for laundry service."""

    class Meta:
        model = Order
        fields = ['service', 'special_instructions']
        labels = {
            'service': 'Service',
            'special_instructions': 'Anything we should know? (optional)',
        }
        widgets = {'special_instructions': forms.Textarea(attrs={'rows': 3})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['service'].queryset = Service.objects.filter(is_active=True)
        self.fields['service'].empty_label = 'Choose a service'


class ServiceForm(forms.ModelForm):
    class Meta:
        model = Service
        fields = '__all__'


class OrderForm(forms.ModelForm):
    class Meta:
        model = Order
        fields = ['customer', 'service', 'expected_release_date', 'special_instructions']
        widgets = {
            # format makes the saved date show up correctly when editing an order
            'expected_release_date': forms.DateTimeInput(
                format='%Y-%m-%dT%H:%M',
                attrs={'type': 'datetime-local', 'class': 'form-control'},
            ),
            'special_instructions': forms.Textarea(attrs={'rows': 3, 'class': 'form-control'}),
        }


class WeightRecordingForm(forms.ModelForm):
    """Task 4: Laundry Weight Recording & Validation."""
    class Meta:
        model = Order
        fields = ['weight_kg']

    def clean_weight_kg(self):
        weight = self.cleaned_data.get('weight_kg')
        if weight is None or weight <= 0:
            raise forms.ValidationError("Weight must be greater than 0 kg.")
        return weight


class OrderPricingForm(forms.ModelForm):
    """Task 5: Additional Charges, Discounts & Status updating."""
    class Meta:
        model = Order
        fields = ['additional_charge', 'discount_amount', 'status']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Release and cancellation have their own actions with their own checks.
        blocked = set(Order.FINAL_STATUSES)
        self.fields['status'].choices = [c for c in Order.STATUS_CHOICES if c[0] not in blocked]
        self.fields['status'].help_text = (
            'Normally use the Next step button on the order page. '
            'Releasing and cancelling are separate actions.'
        )
    def clean_status(self):
        status = self.cleaned_data.get('status')
        if status == 'READY_FOR_RELEASE' and not self.instance.has_weight:
            raise forms.ValidationError('Record the weight before marking the order ready for release.')
        return status
        
    def clean_additional_charge(self):
        value = self.cleaned_data.get('additional_charge')
        if value is not None and value < 0:
            raise forms.ValidationError("The additional charge cannot be negative.")
        return value

    def clean_discount_amount(self):
        value = self.cleaned_data.get('discount_amount')
        if value is not None and value < 0:
            raise forms.ValidationError("The discount cannot be negative.")
        return value


class PaymentForm(forms.ModelForm):
    """Lab 20-21: record a payment and prevent invalid transactions."""

    class Meta:
        model = Payment
        fields = ['payment_method', 'amount_paid', 'reference_no']
        labels = {
            'payment_method': 'Payment method',
            'amount_paid': 'Amount received (₱)',
            'reference_no': 'Reference number',
        }
        help_texts = {
            'reference_no': 'Required for debit card, credit card and e-wallet payments.',
        }
        widgets = {
            'amount_paid': forms.NumberInput(attrs={'step': '0.01', 'min': '0.01'}),
        }

    def __init__(self, *args, order=None, **kwargs):
        self.order = order
        super().__init__(*args, **kwargs)

    def clean(self):
        cleaned = super().clean()
        order = self.order

        reason = order.payment_block_reason()
        if reason:
            raise forms.ValidationError(reason)

        method = cleaned.get('payment_method')
        amount = cleaned.get('amount_paid')
        reference = (cleaned.get('reference_no') or '').strip()
        balance = order.balance_due

        if amount is not None and method:
            if method != 'CASH':
                if amount > balance:
                    self.add_error(
                        'amount_paid',
                        f"Card and e-wallet payments cannot be more than the balance (₱{balance}).",
                    )
                if not reference:
                    self.add_error('reference_no', 'Enter the reference number for this payment.')

            # Lab 21: a payment cannot be duplicated (for example a double click on Save)
            recent = timezone.now() - timedelta(seconds=60)
            if order.payments.filter(
                payment_method=method, amount_paid=amount, payment_date__gte=recent,
            ).exists():
                raise forms.ValidationError(
                    "This looks like a duplicate of a payment that was just recorded. "
                    "Check the payment list on the order before trying again."
                )
        return cleaned


class ReleaseForm(forms.ModelForm):
    """Lab 23-25: release laundry only when every rule is met."""

    order_number = forms.CharField(
        label='Confirm order number',
        help_text='Type the order number from the laundry tag or the bill.',
    )
    customer_verified = forms.BooleanField(
        label="I have checked the customer's identity",
        error_messages={'required': 'Please confirm that the customer has been verified.'},
    )

    class Meta:
        model = Release
        fields = ['released_by', 'received_by', 'notes']
        labels = {
            'released_by': 'Released by (staff name)',
            'received_by': 'Received by (customer or representative)',
            'notes': 'Notes',
        }
        widgets = {'notes': forms.Textarea(attrs={'rows': 2})}

    def __init__(self, *args, order=None, **kwargs):
        self.order = order
        super().__init__(*args, **kwargs)
        self.order_fields(['order_number', 'customer_verified', 'released_by', 'received_by', 'notes'])

    def clean(self):
        cleaned = super().clean()
        order = self.order
        problems = []

        if order.status == 'RELEASED' or Release.objects.filter(order=order).exists():
            problems.append('This order has already been released.')
        elif order.status == 'CANCELLED':
            problems.append('This order was cancelled and cannot be released.')
        else:
            if order.status != 'READY_FOR_RELEASE':
                problems.append(
                    f'The laundry is not finished yet. Its status is "{order.get_status_display()}", '
                    'and it must be "Ready for Release".'
                )
            if not order.is_fully_paid:
                problems.append(f'Payment is not complete. Outstanding balance: ₱{order.balance_due}.')

        if problems:
            raise forms.ValidationError(problems)

        typed = (cleaned.get('order_number') or '').strip().upper()
        if typed and typed != order.order_number.upper():
            self.add_error('order_number', 'This does not match the order number of this order.')
        return cleaned
