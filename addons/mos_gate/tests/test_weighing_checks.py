from odoo import Command
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestWeighingChecks(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.site = env['mos.site'].create({'name': 'Scale yard', 'code': 'SCALE'})
        cls.both = new_test_user(env, login='wc_both', groups='mos_gate.group_mos_gate_guard,mos_gate.group_mos_gate_verifier')
        cls.verifier = new_test_user(env, login='wc_verifier', groups='mos_gate.group_mos_gate_verifier')
        (cls.both | cls.verifier).write({'mos_site_ids': [Command.set(cls.site.ids)]})

    def _ticket(self, plate, purpose='inbound_po'):
        visit = self.env['mos.gate.visit'].with_user(self.both).create({'site_id': self.site.id, 'plate': plate, 'purpose': purpose})
        visit.action_start_weighing()
        return visit.ticket_id.with_user(self.both)

    def test_the_weigher_cannot_verify_their_own_weights(self):
        """FR-GATE-010: a second person verifies."""
        ticket = self._ticket('WC-1')
        ticket.record_first(30000.0)
        ticket.record_second(12000.0)
        with self.assertRaises(UserError):
            ticket.verify_blind(30000.0, 12000.0)
        ticket.with_user(self.verifier).verify_blind(30000.0, 12000.0)
        self.assertEqual((ticket.state, ticket.net_weight), ('posted', 18000.0))

    def test_a_truck_coming_in_is_heavier_first(self):
        """FR-GATE-011: inbound loaded is the first weighing."""
        ticket = self._ticket('WC-2')
        ticket.record_first(12000.0)
        with self.assertRaises(UserError):
            ticket.record_second(30000.0)
