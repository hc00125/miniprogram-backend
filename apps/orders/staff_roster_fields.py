"""Active roster relation for both related-manager and reverse JOIN readers.

A filtered manager alone does NOT filter Order.objects.filter(order_players__…)
or Count/Exists joins. Apply the active predicate only to the reverse relation;
forward historical member.select_related('order') remains unfiltered.
"""
from django.db.models import ForeignKey
from django.db.models.expressions import Col
from django.db.models.fields.reverse_related import ManyToOneRel
from django.db.models.lookups import Exact


class ActiveRosterRel(ManyToOneRel):
    def get_extra_restriction(self, alias, related_alias):
        active = self.field.model._meta.get_field('is_active')
        return Exact(Col(alias, active), True)


class ActiveRosterOrderForeignKey(ForeignKey):
    rel_class = ActiveRosterRel

    def get_extra_restriction(self, alias, related_alias):
        # Django's NOT EXISTS pushdown trims the reverse JOIN and asks the
        # forward field with alias=None to preserve its extra restriction.
        # Ordinary forward historical select_related must remain unfiltered.
        if alias is None:
            active = self.model._meta.get_field('is_active')
            return Exact(Col(related_alias, active), True)
        return None
