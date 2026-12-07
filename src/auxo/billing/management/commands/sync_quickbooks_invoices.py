"""Actualiza el estado de pago de las facturas abiertas en QuickBooks. Pensado para correr programado
(p. ej. cada hora) desde la infraestructura: `python manage.py sync_quickbooks_invoices`."""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand

from auxo.billing import services
from auxo.core.errors import ProblemError


class Command(BaseCommand):
    help = "Sincroniza con QuickBooks el saldo y estado de pago de las facturas abiertas."

    def handle(self, *args: Any, **options: Any) -> None:
        ok = failed = 0
        for breakdown_id in services.open_invoices():
            try:
                services.sync_invoice(actor=None, breakdown_id=breakdown_id)
                ok += 1
            except ProblemError:
                failed += 1  # El detalle ya quedó en el log del cliente HTTP (sin datos sensibles).
        self.stdout.write(f"Facturas sincronizadas: {ok}; con error: {failed}.")
