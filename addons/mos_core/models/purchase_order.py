from odoo import models


class PurchaseOrder(models.Model):
    _inherit = 'purchase.order'

    def _mos_company_price(self, price):
        """An amount of this order in company currency, at the rate stored on the order (FR-MD-008)."""
        self.ensure_one()
        return price / (self.currency_rate or 1.0)
