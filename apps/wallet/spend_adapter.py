"""Actual WeChat user-signed currency contract; no synthetic query success.

Verified official docs: server/API/VirtualPayment/api_currency_pay and
api_query_order. query_order explicitly excludes currency spends.
"""
from django.conf import settings
from rest_framework.exceptions import ValidationError
from .coin_sync import _request_session
from apps.payments.xpay_user import user_xpay_post


class WeChatSpendAdapter:
    def _ensure_enabled(self, attempt):
        if attempt.kind in ('order', 'patronage') and not getattr(settings, 'WECHAT_VIRTUALPAY_ENABLED', False):
            raise ValidationError({'code': 'PLATFORM_DISABLED', 'detail': '微信虚拟支付已关闭'})
        if not getattr(settings, 'SHARED_SPEND_PLATFORM_APPROVED', False):
            raise ValidationError({'code': 'POLICY_UNCONFIRMED', 'detail': '共享消费场景尚未获平台准入批准'})

    def authenticate(self, attempt, code):
        self._ensure_enabled(attempt)
        return _request_session(attempt.wallet.profile, code)

    def spend(self, attempt, session):
        return user_xpay_post('/xpay/currency_pay', attempt.request_payload, session,
                              idempotent_success=False)

    def query(self, attempt):
        # No documented per-currency-spend query. Balance deltas and cash order
        # queries are NOT proof. Keep the reservation for audited resolution.
        return None


class PreauthenticatedWeChatSpendAdapter(WeChatSpendAdapter):
    """One request's already owner-verified session, never cached or persisted."""
    def __init__(self, profile, session):
        self.profile_id = profile.pk
        self.openid = profile.openid
        self.session = session

    def authenticate(self, attempt, code):
        self._ensure_enabled(attempt)
        profile = attempt.wallet.profile
        if (profile.pk != self.profile_id or profile.openid != self.openid or
                attempt.request_payload['openid'] != self.openid):
            raise ValidationError({'code': 'IDENTITY_CHANGED', 'detail': 'IDENTITY_CHANGED'})
        return self.session
