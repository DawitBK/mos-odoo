from odoo import api, fields, models
from odoo.exceptions import UserError


class MosPaymentVoucher(models.Model):
    """A request to pay: DRAFT, SUBMITTED for approval, APPROVED, then PARTIALLY_PAID or PAID (FR-AP-007, 013, 014).

    Each line shows gross, VAT, withholding and the net actually paid to the supplier. A payment can only be made
    against an approved voucher."""

    _name = 'mos.payment.voucher'
    _inherit = ['mos.audited', 'mos.approvable', 'mail.thread']
    _description = 'MOS payment voucher'
    _order = 'id desc'

    name = fields.Char(readonly=True, copy=False, default='New')
    supplier_id = fields.Many2one('res.partner', required=True, domain="[('supplier_rank', '>', 0)]")
    line_ids = fields.One2many('mos.payment.voucher.line', 'voucher_id', string='Invoices')
    date = fields.Date(default=fields.Date.context_today)
    method = fields.Selection([('transfer', 'Bank transfer'), ('cheque', 'Cheque'), ('cash', 'Cash'), ('wallet', 'Mobile money')], string='Payment method', help='How the money is to leave. It is part of what is approved: the payment must use the same method (FR-AP-007, 008).')
    gross_amount = fields.Float(compute='_compute_totals', store=True)
    vat_amount = fields.Float(compute='_compute_totals', store=True)
    wht_amount = fields.Float(compute='_compute_totals', store=True, string='Withheld')
    net_amount = fields.Float(compute='_compute_totals', store=True, string='Net payable')
    paid_amount = fields.Float(compute='_compute_paid', store=True)
    remaining_amount = fields.Float(compute='_compute_paid', store=True)
    state = fields.Selection(
        [('draft', 'Draft'), ('submitted', 'Submitted'), ('approved', 'Approved'), ('partially_paid', 'Partially paid'), ('paid', 'Paid'), ('rejected', 'Rejected'), ('cancelled', 'Cancelled')],
        default='draft',
        readonly=True,
        tracking=True,
    )
    payment_ids = fields.One2many('mos.payment', 'voucher_id')
    requester_id = fields.Many2one(related='mos_approval_request_id.requester_id', string='Requested by')
    invoice_item_ids = fields.Many2many('mos.supplier.invoice.line', compute='_compute_review', string='Invoice items')
    invoice_refs = fields.Char(compute='_compute_review', string='Supplier invoices')
    purchase_refs = fields.Char(compute='_compute_review', string='Purchase orders')
    grn_refs = fields.Char(compute='_compute_review', string='Goods receipts')
    delivery_note_refs = fields.Char(compute='_compute_review', string='Delivery notes')
    match_summary = fields.Selection([('full', 'Full match'), ('variance', 'Accepted with a variance')], compute='_compute_review', string='Match status')
    bank_account = fields.Char(compute='_compute_review', string='Account number')
    approval_terms = fields.Char(compute='_compute_review', string='Submission terms')

    @api.depends('line_ids.gross', 'line_ids.vat', 'line_ids.wht', 'line_ids.net')
    def _compute_totals(self):
        for v in self:
            v.gross_amount = sum(v.line_ids.mapped('gross'))
            v.vat_amount = sum(v.line_ids.mapped('vat'))
            v.wht_amount = sum(v.line_ids.mapped('wht'))
            v.net_amount = sum(v.line_ids.mapped('net'))

    @api.depends('line_ids.invoice_id.line_ids', 'line_ids.invoice_id.match_state', 'supplier_id')
    def _compute_review(self):
        terms = self.env['mos.approval.request']._attestation_text('approve')
        for v in self:
            invoices = v.line_ids.invoice_id.sudo()
            v.invoice_item_ids = invoices.line_ids
            v.invoice_refs = ', '.join(invoices.mapped('supplier_ref'))
            v.purchase_refs = ', '.join(sorted(set(invoices.purchase_id.mapped('name'))))
            v.grn_refs = ', '.join(sorted(set(filter(None, invoices.mapped('grn_numbers')))))
            v.delivery_note_refs = ', '.join(filter(None, invoices.mapped('delivery_note_ref')))
            v.match_summary = ('variance' if any(i.match_state == 'exception' for i in invoices) else 'full') if invoices else False
            v.bank_account = v.supplier_id.sudo().mos_bank_account
            v.approval_terms = terms

    @api.depends('payment_ids.amount', 'net_amount')
    def _compute_paid(self):
        for v in self:
            v.paid_amount = sum(v.payment_ids.mapped('amount'))
            v.remaining_amount = round(v.net_amount - v.paid_amount, 2)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('name', 'New') == 'New':
                vals['name'] = self.env['ir.sequence'].next_by_code('mos.payment.voucher')
            vals.setdefault('method', 'transfer')
        return super().create(vals_list)

    @api.model
    def default_get(self, fields_list):
        # Not a field default: that would also stamp a method on the vouchers approved before the field existed.
        values = super().default_get(fields_list)
        if 'method' in fields_list:
            values.setdefault('method', 'transfer')
        return values

    def write(self, vals):
        if {'method', 'supplier_id', 'line_ids'} & set(vals):
            self._mos_check_draft()
        return super().write(vals)

    def _mos_check_draft(self):
        if any(v.state != 'draft' for v in self):
            raise UserError(self.env._('A submitted voucher cannot change. Cancel it and raise a new one, so that it is approved again.'))

    def _mos_approval_excluded_users(self):
        """Who may not approve this payment (BR-AP-05): whoever created a purchase order it pays, received the goods, or accepted a
        variance on one of its invoices."""
        self.ensure_one()
        invoices = self.sudo().line_ids.invoice_id
        orders = invoices.purchase_id
        users = orders.create_uid | invoices.mos_approval_request_id.step_ids.decided_by_id
        return users | self._mos_receivers(orders)

    def _mos_receivers(self, orders):
        """Who posted the goods receipts of these orders (a receipt older than the field falls back to its responsible officer)."""
        receipts = orders.picking_ids.filtered(lambda p: p.picking_type_id.code == 'incoming' and p.state == 'done')
        return self.env['res.users'].union(*(p.mos_received_by_id or p.user_id for p in receipts))

    # -- the approval chain: gross amount, matrix by amount band ---------------------------------------------------
    def _mos_doc_type(self):
        return 'mos.payment.voucher'

    def _mos_approval_amount(self):
        self.ensure_one()
        return self.gross_amount

    def action_submit(self):
        dialog = self._mos_attestation_dialog('action_submit')
        if dialog:
            return dialog
        for v in self:
            if v.state != 'draft':
                raise UserError(self.env._('Only a draft voucher can be submitted.'))
            if not v.line_ids:
                raise UserError(self.env._('Add at least one invoice to the voucher.'))
            if any(l.invoice_id.state != 'payable' or l.invoice_id.supplier_id != v.supplier_id for l in v.line_ids):
                raise UserError(self.env._('Every invoice must be payable and belong to the voucher\'s supplier.'))
            v.sudo().write({'state': 'submitted'})
            v.line_ids.invoice_id.sudo().write({'state': 'vouchered'})
            if v._mos_approval_required():
                v.action_mos_submit_approval()
            else:  # below every band: nothing to approve
                v.sudo().write({'state': 'approved'})
            self.env['mos.audit.event'].record('voucher_submitted', v, f'{v.name}: {v.gross_amount}')

    def _mos_approval_done(self, request):
        super()._mos_approval_done(request)
        self.sudo().write({'state': 'approved'})

    def _mos_approval_closed(self, request, state):
        super()._mos_approval_closed(request, state)
        if state in ('rejected', 'returned', 'cancelled'):
            # The invoices are freed so they can go on another voucher.
            self.sudo().write({'state': 'rejected' if state == 'rejected' else 'draft'})
            self.line_ids.invoice_id.sudo().write({'state': 'payable'})
            if state == 'rejected':
                self.line_ids.sudo().write({'live': False})
                self.env['mos.payment.voucher.line'].flush_model(['live'])

    def action_cancel(self):
        for v in self:
            if v.payment_ids:
                raise UserError(self.env._('A voucher with payments cannot be cancelled.'))
            if v.state == 'cancelled':
                continue
            v.sudo().write({'state': 'cancelled'})
            v.line_ids.invoice_id.sudo().write({'state': 'payable'})
            v.line_ids.sudo().write({'live': False})
            self.env['mos.payment.voucher.line'].flush_model(['live'])  # the freed invoices may go on a new voucher at once

    def _refresh_state(self):
        for v in self:
            if v.state in ('approved', 'partially_paid', 'paid'):
                paid = v.paid_amount
                state = 'paid' if v.remaining_amount <= 0.005 else 'partially_paid' if paid > 0 else 'approved'
                v.sudo().write({'state': state})
                if state == 'paid':
                    v.line_ids.invoice_id.sudo().write({'state': 'paid'})


class MosPaymentVoucherLine(models.Model):
    _name = 'mos.payment.voucher.line'
    _description = 'MOS payment voucher line'

    voucher_id = fields.Many2one('mos.payment.voucher', required=True, ondelete='cascade')
    invoice_id = fields.Many2one('mos.supplier.invoice', required=True, ondelete='restrict', domain="[('state', '=', 'payable')]")
    gross = fields.Float(related='invoice_id.gross_amount', store=True)
    vat = fields.Float(related='invoice_id.vat_amount', store=True)
    wht = fields.Float(related='invoice_id.wht_amount', store=True)
    net = fields.Float(related='invoice_id.payable_amount', store=True)
    allocation_ids = fields.One2many('mos.payment.line', 'voucher_line_id')
    paid_amount = fields.Float(compute='_compute_paid')
    balance = fields.Float(compute='_compute_paid', string='Balance due')

    live = fields.Boolean(default=True, help='False once the voucher is cancelled or rejected: the invoice is free again.')

    _invoice_once = models.UniqueIndex('(invoice_id) WHERE live', 'An invoice can be on only one live voucher.')

    def _paying_allocations(self):
        """The part of the payments that stands: a model that can void a payment narrows this."""
        return self.allocation_ids

    @api.model_create_multi
    def create(self, vals_list):
        self.env['mos.payment.voucher'].browse({vals['voucher_id'] for vals in vals_list if vals.get('voucher_id')})._mos_check_draft()
        return super().create(vals_list)

    def write(self, vals):
        if {'voucher_id', 'invoice_id'} & set(vals):
            self.voucher_id._mos_check_draft()
        return super().write(vals)

    def unlink(self):
        self.voucher_id._mos_check_draft()
        return super().unlink()

    @api.depends('allocation_ids.amount', 'net')
    def _compute_paid(self):
        for line in self:
            line.paid_amount = round(sum(line._paying_allocations().mapped('amount')), 2)
            line.balance = round(line.net - line.paid_amount, 2)
