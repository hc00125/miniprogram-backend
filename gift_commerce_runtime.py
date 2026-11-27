"""Live gift/surcharge settings; preserve the existing KOOK and payment setup."""
from kook_runtime import *
from decimal import Decimal as _Decimal
MEDIA_ROOT = '/www/wwwroot/django_backend/media'
STATIC_ROOT = '/www/wwwroot/django_backend/staticfiles'
GIFT_CATALOG_ENABLED = True
GIFT_PURCHASE_ENABLED = True
GIFT_INVENTORY_SEND_ENABLED = True
GIFT_EARNINGS_RELEASE_ENABLED = True
GIFT_REFUND_ENABLED = False
GIFT_ADMIN_FREE_GRANT_ENABLED = False
ORDER_SURCHARGE_CHECKOUT_READY = True
ORDER_SURCHARGE_ENABLED = True
SHARED_SPEND_PLATFORM_APPROVED = True
ORDER_SURCHARGE_ISOLATED_TEST_MODE = False
# Technical storage bounds only, not a new operational cap or account allowlist.
# PlayerWallet has 12 digits / 2 decimal places; quote totals must fit its unit.
GIFT_TRANSACTION_POLICY = {
    'version': 'diamond-gift-immediate-fish-v1', 'platform_approved': True,
    'max_quantity': 2**31 - 1,
    'max_diamonds': int((_Decimal(10)**10 - _Decimal('0.01')) * 10 / _Decimal(str(FISH_CRACKER_EXCHANGE_RATE))),
    'daily_diamonds': None, 'recipient_scope': 'approved',
}

# Approved read-only public rankings rollout.
RANKINGS_ENABLED = True

# Authorized staff console pilot; existing global cookie policy unchanged.
STAFF_CONSOLE_ENABLED = True
STAFF_CONSOLE_REQUIRE_HTTPS = True
STAFF_CONSOLE_PRIVATE_ROOT = "/var/lib/touchi/staff-evidence"
