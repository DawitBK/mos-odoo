from odoo import Command, fields
from odoo.exceptions import AccessError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestStockReportSiteScope(TransactionCase):
    """A site-scoped person's stock reports hold only their sites' rows (FR-RPT-002, FR-PLT-012, FR-INV-001, FR-INV-014)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.sites, cls.locations = [], []
        for code in ('RSA', 'RSB'):
            warehouse = cls.env['stock.warehouse'].create({'name': code, 'code': code})
            cls.sites.append(cls.env['mos.site'].create({'name': code, 'code': code, 'warehouse_id': warehouse.id}))
            cls.locations.append(warehouse.lot_stock_id)
        cls.a, cls.b = cls.sites
        cls.product = cls.env['product.product'].create({'name': 'Scoped grain', 'is_storable': True, 'mos_reorder_min': 100.0})
        cls.user = new_test_user(cls.env, login='xscope', groups='mos_core.group_mos_user')
        cls.user.mos_site_ids = [Command.set(cls.a.ids)]
        source = cls.env.ref('stock.stock_location_suppliers')
        cls._move(source, cls.locations[0], 30.0)
        cls._move(source, cls.locations[1], 500.0)
        cls._move(cls.locations[1], cls.locations[0], 20.0)

    @classmethod
    def _move(cls, source, destination, qty):
        move = cls.env['stock.move'].create({'product_id': cls.product.id, 'product_uom_qty': qty, 'location_id': source.id, 'location_dest_id': destination.id})
        move._action_confirm()
        move.quantity = qty
        move.picked = True
        move._action_done()
        cls.env.flush_all()

    def _rows(self, model, user=None):
        records = self.env[model].with_user(user) if user else self.env[model]
        return records.search([('product_id', '=', self.product.id)])

    def test_overview_shows_only_my_sites(self):
        self.assertEqual(set(self._rows('mos.stock.position').site_id.ids), {self.a.id, self.b.id})
        mine = self._rows('mos.stock.position', self.user)
        self.assertEqual(mine.site_id, self.a)
        self.assertAlmostEqual(sum(mine.mapped('on_hand')), 50.0)
        with self.assertRaises(AccessError):
            self._rows('mos.stock.position').filtered(lambda r: r.site_id == self.b).with_user(self.user).check_access('read')

    def test_history_counts_a_transfer_at_both_ends(self):
        mine = self._rows('mos.stock.history', self.user).sorted('id')
        self.assertEqual(mine.site_id, self.a)
        self.assertEqual(mine.mapped('received'), [30.0, 20.0])
        self.assertAlmostEqual(mine[-1].balance_after, 50.0)
        other = self._rows('mos.stock.history').filtered(lambda r: r.site_id == self.b)
        self.assertEqual(sum(other.mapped('issued')), 20.0)

    def _balance(self, user, site=None):
        values = {'date_from': fields.Date.today().replace(day=1), 'date_to': fields.Date.today(), 'site_id': site and site.id}
        balance = self.env['mos.stock.balance'].with_user(user).create(values)
        balance.action_build()
        return balance.line_ids.filtered(lambda line: line.product_id == self.product)

    def test_balance_covers_my_sites_only(self):
        line = self._balance(self.user)
        self.assertEqual((line.closing, line.received, line.available), (50.0, 50.0, 50.0))
        self.user.mos_site_ids = [Command.set((self.a | self.b).ids)]
        line = self._balance(self.user)
        self.assertEqual((line.closing, line.received, line.issued), (530.0, 530.0, 0.0), 'a transfer between my sites adds nothing')
        line = self._balance(self.user, self.b)
        self.assertEqual((line.closing, line.received, line.issued, line.available), (480.0, 500.0, 20.0, 480.0))

    def test_balance_refuses_another_site(self):
        with self.assertRaises(AccessError):
            self._balance(self.user, self.b)

    def test_reorder_is_worked_out_per_site(self):
        rows = {row.site_id: row for row in self._rows('mos.reorder.report') if row.site_id in (self.a | self.b)}
        self.assertEqual((rows[self.a].on_hand, rows[self.a].shortfall), (50.0, 50.0))
        self.assertEqual((rows[self.b].on_hand, rows[self.b].shortfall), (480.0, 0.0))
        mine = self._rows('mos.reorder.report', self.user)
        self.assertEqual(mine.site_id, self.a)
