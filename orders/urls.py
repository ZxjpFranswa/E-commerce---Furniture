from django.urls import path
from . import views

app_name = 'orders'

urlpatterns = [
    path('checkout/', views.checkout, name='checkout'),
    path('order/<uuid:order_id>/', views.order_detail, name='order_detail'),
    path('my-orders/', views.order_list, name='order_list'),
    path('cancel/<uuid:order_id>/', views.order_cancel, name='order_cancel'),
    path('guest-lookup/', views.guest_order_lookup, name='guest_order_lookup'),
    path('webhook/stripe/', views.webhook_stripe, name='webhook_stripe'),
]
