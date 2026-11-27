"""Admin-only new-order notice, without model or schema changes."""
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.test import RequestFactory, TestCase
from apps.catalog.admin import PackageSpecInline
from apps.catalog.models import Package, PackageSpec


class CommissionHelpTests(TestCase):
    def test_existing_package_spec_and_inline_forms_explain_new_orders_only(self):
        actor = get_user_model().objects.create_superuser('commission-help-admin',
            'synthetic@example.invalid', 'synthetic-admin-password')
        request = RequestFactory().get('/admin/')
        request.user = actor
        package = Package.objects.create(name='合成提示商品', base_price=50)
        spec = PackageSpec.objects.create(package=package, name='合成提示规格', price=50)
        package_form = admin.site._registry[Package].get_form(request, package)
        spec_form = admin.site._registry[PackageSpec].get_form(request, spec)
        inline_form = PackageSpecInline(Package, admin.site).get_formset(request, package).form
        for form in (package_form, spec_form, inline_form):
            with self.subTest(form=form.__name__):
                text = form.base_fields['commission_rate'].help_text
                self.assertIn('仅影响新订单', text)
                self.assertIn('旧订单不会自动重算', text)
        self.assertNotIn('仅影响新订单', Package._meta.get_field('commission_rate').help_text)
        self.assertNotIn('仅影响新订单', PackageSpec._meta.get_field('commission_rate').help_text)
