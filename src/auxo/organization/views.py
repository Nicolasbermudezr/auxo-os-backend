from __future__ import annotations

from django.db.models import Q, QuerySet
from rest_framework import serializers
from rest_framework.generics import ListAPIView

from auxo.access import policy
from auxo.access.permissions import grants_for, require
from auxo.access.roles import Perm, ScopeType
from auxo.delivery.models import Project
from auxo.organization.models import Company


class CompanyOut(serializers.ModelSerializer[Company]):
    class Meta:
        model = Company
        fields = ["id", "legal_name", "short_name", "country", "default_currency", "timezone"]
        read_only_fields = fields


class CompanyListView(ListAPIView[Company]):
    serializer_class = CompanyOut
    permission_classes = [require(Perm.COMPANY_VIEW, any_scope=True)]
    pagination_class = None

    def get_queryset(self) -> QuerySet[Company]:
        grants = grants_for(self.request)
        allowed = policy.scope_ids(grants, Perm.COMPANY_VIEW, ScopeType.COMPANY)
        qs = Company.objects.filter(is_active=True).order_by("short_name")
        if allowed is None:
            return qs
        # Con rol de proyecto se ve la sociedad dueña de ese proyecto.
        projects = policy.scope_ids(grants, Perm.COMPANY_VIEW, ScopeType.PROJECT) or set()
        via_projects = Project.objects.filter(id__in=projects).values("company_id")
        return qs.filter(Q(id__in=allowed) | Q(id__in=via_projects))
