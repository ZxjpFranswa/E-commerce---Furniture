from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.http import JsonResponse
from django.views.decorators.http import require_POST
from django.conf import settings
from django.core.mail import send_mail
from django.template.loader import render_to_string
from cart.cart import Cart
from .models import Order, OrderItem, ShippingAddress
from .forms import CheckoutForm, GuestCheckoutForm, ShippingAddressForm
from products.models import Product
import stripe
import uuid

stripe.api_key = settings.STRIPE_SECRET_KEY

def checkout(request):
    cart = Cart(request)
    if len(cart) == 0:
        messages.error(request, 'Your cart is empty.')
        return redirect('cart:cart_detail')
    
    if request.method == 'POST':
        form = CheckoutForm(request.POST, user=request.user)
        if form.is_valid():
            return process_order(request, form, cart)
    else:
        form = CheckoutForm(user=request.user)
    
    context = {
        'form': form,
        'cart': cart,
        'stripe_publishable_key': settings.STRIPE_PUBLISHABLE_KEY,
    }
    
    return render(request, 'orders/checkout.html', context)

def process_order(request, form, cart):
    try:
        # Create order
        order = form.save(commit=False)
        
        if request.user.is_authenticated:
            order.user = request.user
        else:
            order.guest_email = form.cleaned_data['guest_email']
        
        # Calculate totals
        order.total_amount = cart.get_total_price()
        order.shipping_cost = 0  # Free shipping
        order.tax_amount = 0    # No tax for simplicity
        
        # Handle payment processing
        payment_method = form.cleaned_data['payment_method']
        
        if payment_method == 'online':
            # Process Stripe payment
            try:
                payment_intent = stripe.PaymentIntent.create(
                    amount=int(order.total_amount * 100),  # Convert to cents
                    currency='usd',
                    metadata={
                        'order_id': str(uuid.uuid4()),
                        'customer_email': order.customer_email,
                    }
                )
                order.stripe_payment_intent_id = payment_intent.id
                order.payment_status = 'completed'
            except stripe.error.StripeError as e:
                messages.error(request, f'Payment failed: {str(e)}')
                return redirect('orders:checkout')
        else:
            # Cash on delivery
            order.payment_status = 'pending'
        
        order.save()
        
        # Create order items
        for item in cart:
            OrderItem.objects.create(
                order=order,
                product=item['product'],
                quantity=item['quantity'],
                price=item['price'],
                product_name=item['product'].name,
                product_sku=getattr(item['product'], 'sku', '')
            )
            
            # Update product stock
            product = item['product']
            product.stock -= item['quantity']
            product.save()
        
        # Save shipping address if requested
        if request.user.is_authenticated and form.cleaned_data.get('save_address'):
            ShippingAddress.objects.create(
                user=request.user,
                first_name=order.shipping_first_name,
                last_name=order.shipping_last_name,
                address=order.shipping_address,
                city=order.shipping_city,
                country=order.shipping_country,
                postal_code=order.shipping_postal_code,
            )
        
        # Clear cart
        cart.clear()
        
        # Send confirmation email
        send_order_confirmation_email(order)
        
        messages.success(request, f'Order {order.order_id} has been placed successfully!')
        return redirect('orders:order_detail', order_id=order.order_id)
        
    except Exception as e:
        messages.error(request, f'An error occurred while processing your order: {str(e)}')
        return redirect('orders:checkout')

def order_detail(request, order_id):
    if request.user.is_authenticated:
        order = get_object_or_404(Order, order_id=order_id, user=request.user)
    else:
        # For guest orders, we need to verify email or provide a different access method
        order = get_object_or_404(Order, order_id=order_id, user__isnull=True)
    
    return render(request, 'orders/order_detail.html', {'order': order})

@login_required
def order_list(request):
    orders = Order.objects.filter(user=request.user).order_by('-created_at')
    return render(request, 'orders/order_list.html', {'orders': orders})

@login_required
def order_cancel(request, order_id):
    order = get_object_or_404(Order, order_id=order_id, user=request.user)
    
    if order.status in ['pending', 'processing']:
        order.status = 'cancelled'
        order.save()
        
        # Restore product stock
        for item in order.items.all():
            product = item.product
            product.stock += item.quantity
            product.save()
        
        messages.success(request, f'Order {order.order_id} has been cancelled.')
    else:
        messages.error(request, 'This order cannot be cancelled.')
    
    return redirect('orders:order_detail', order_id=order.order_id)

def guest_order_lookup(request):
    if request.method == 'POST':
        order_id = request.POST.get('order_id')
        email = request.POST.get('email')
        
        try:
            order = Order.objects.get(
                order_id=order_id,
                guest_email=email,
                user__isnull=True
            )
            return redirect('orders:order_detail', order_id=order.order_id)
        except Order.DoesNotExist:
            messages.error(request, 'Order not found. Please check your order ID and email.')
    
    return render(request, 'orders/guest_order_lookup.html')

def send_order_confirmation_email(order):
    try:
        subject = f'Order Confirmation - {order.order_id}'
        html_message = render_to_string('orders/email/order_confirmation.html', {'order': order})
        plain_message = render_to_string('orders/email/order_confirmation.txt', {'order': order})
        
        send_mail(
            subject=subject,
            message=plain_message,
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[order.customer_email],
            html_message=html_message,
            fail_silently=False,
        )
    except Exception as e:
        print(f"Failed to send order confirmation email: {e}")

@require_POST
def webhook_stripe(request):
    payload = request.body
    sig_header = request.META.get('HTTP_STRIPE_SIGNATURE')
    endpoint_secret = settings.STRIPE_WEBHOOK_SECRET

    try:
        event = stripe.Webhook.construct_event(
            payload, sig_header, endpoint_secret
        )
    except ValueError:
        return JsonResponse({'error': 'Invalid payload'}, status=400)
    except stripe.error.SignatureVerificationError:
        return JsonResponse({'error': 'Invalid signature'}, status=400)

    # Handle the event
    if event['type'] == 'payment_intent.succeeded':
        payment_intent = event['data']['object']
        
        try:
            order = Order.objects.get(stripe_payment_intent_id=payment_intent.id)
            order.payment_status = 'completed'
            order.save()
        except Order.DoesNotExist:
            pass
    
    return JsonResponse({'status': 'success'})
