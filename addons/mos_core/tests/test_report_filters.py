from lxml import etree

from odoo.tests import tagged
from odoo.tests.common import TransactionCase

# FR-RPT-002: report model -> (date field, site field). A model whose addon is not installed is skipped.
REPORTS = {
    'mos.po.outstanding': ('planned_date', None),
    'mos.price.history': ('date', None),
    'mos.pr.ageing': (None, 'site_id'),
    'mos.receipt.valuation': ('date', None),
    'mos.vat.register': ('date', None),
    'mos.wht.register': ('date', None),
    'mos.lot.expiry': ('expiry', None),
    'mos.gate.report': ('day', 'site_id'),
    'mos.production.report': ('day', 'site_id'),
    'mos.downtime.report': ('day', None),
    'mos.milling.run': ('run_date', 'site_id'),
}


@tagged('post_install', '-at_install')
class TestReportFilters(TransactionCase):
    def test_reports_can_be_narrowed_by_period_and_site(self):
        for model, (date, site) in REPORTS.items():
            if model not in self.env:
                continue
            with self.subTest(model):
                arch = etree.fromstring(self.env[model].get_view(view_type='search')['arch'])
                if date:
                    self.assertTrue(arch.xpath(f'//filter[@date="{date}"]'), 'no period filter')
                if site:
                    self.assertTrue(arch.xpath(f'//field[@name="{site}"]'), 'no site search')
