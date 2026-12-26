from odoo import fields, models, tools
from odoo.exceptions import AccessError, UserError

# One row per finished move and site it touches: a move between two sites leaves one and enters the other.
# A location belongs to the site whose warehouse holds it; a move inside one site changes nothing.
SITE_FLOW = """
    WITH wh_site AS (SELECT warehouse_id, MIN(id) AS site_id FROM mos_site WHERE active AND warehouse_id IS NOT NULL GROUP BY warehouse_id),
    move AS (
        SELECT sm.id, sm.product_id, sm.date, sm.reference, sm.write_uid AS user_id, sm.product_qty AS qty,
               src.usage AS src_usage, dst.usage AS dst_usage, a.site_id AS src_site, b.site_id AS dst_site
          FROM stock_move sm
          JOIN stock_location src ON src.id = sm.location_id
          JOIN stock_location dst ON dst.id = sm.location_dest_id
     LEFT JOIN wh_site a ON a.warehouse_id = src.warehouse_id
     LEFT JOIN wh_site b ON b.warehouse_id = dst.warehouse_id
         WHERE sm.state = 'done'
           AND (src.usage = 'internal' OR dst.usage = 'internal')
           AND NOT (src.usage = 'internal' AND dst.usage = 'internal' AND a.site_id IS NOT DISTINCT FROM b.site_id)
    ),
    flow AS (
        SELECT id, id * 2 AS leg_id, product_id, date, reference, user_id, dst_site AS site_id, qty AS net,
               (src_usage = 'inventory') AS adj,
               (src_usage = 'internal') AS peer_internal, src_site AS peer_site
          FROM move WHERE dst_usage = 'internal'
     UNION ALL
        SELECT id, id * 2 + 1, product_id, date, reference, user_id, src_site, -qty,
               (dst_usage = 'inventory'),
               (dst_usage = 'internal'), dst_site
          FROM move WHERE src_usage = 'internal'
    )
"""


class MosStockHistory(models.Model):
    """Every finished stock movement with what came in, what went out, what was adjusted and the balance after it, per product
    (the transaction history behind the stock balance, FR-INV-014)."""

    _name = 'mos.stock.history'
    _description = 'MOS stock transaction history'
    _auto = False
    _order = 'product_id, date, id'

    product_id = fields.Many2one('product.product', readonly=True)
    site_id = fields.Many2one('mos.site', readonly=True)
    date = fields.Datetime(readonly=True)
    move_id = fields.Many2one('stock.move', readonly=True)
    reference = fields.Char(readonly=True)
    kind = fields.Selection([('received', 'Received'), ('issued', 'Issued'), ('adjusted', 'Adjusted')], readonly=True)
    received = fields.Float(readonly=True, aggregator='sum')
    issued = fields.Float(readonly=True, aggregator='sum')
    adjustment = fields.Float(readonly=True, aggregator='sum')
    balance_after = fields.Float(readonly=True, aggregator=None, help="The site's balance of the product after this movement.")
    user_id = fields.Many2one('res.users', readonly=True)

    def init(self):
        tools.drop_view_if_exists(self.env.cr, self._table)
        self.env.cr.execute(
            f"""
            CREATE OR REPLACE VIEW {self._table} AS (
                {SITE_FLOW}
                SELECT f.leg_id AS id, f.id AS move_id, f.product_id, f.site_id, f.date, f.reference, f.user_id,
                       CASE WHEN f.adj THEN 'adjusted' WHEN f.net > 0 THEN 'received' ELSE 'issued' END AS kind,
                       CASE WHEN NOT f.adj AND f.net > 0 THEN f.net ELSE 0 END AS received,
                       CASE WHEN NOT f.adj AND f.net < 0 THEN -f.net ELSE 0 END AS issued,
                       CASE WHEN f.adj THEN f.net ELSE 0 END AS adjustment,
                       SUM(f.net) OVER (PARTITION BY f.product_id, f.site_id ORDER BY f.date, f.leg_id) AS balance_after
                  FROM flow f
            )
            """
        )


class MosStockBalance(models.TransientModel):
    """Opening stock, received, issued, adjusted and closing stock for each product between two dates, in the product's own unit,
    with the status breakdown as it stands now (FR-INV-014, FR-RPT-004). Closing = opening + received - issued + adjusted."""

    _name = 'mos.stock.balance'
    _description = 'MOS stock balance report'

    date_from = fields.Date(required=True, default=lambda self: fields.Date.context_today(self).replace(day=1))
    date_to = fields.Date(required=True, default=fields.Date.context_today)
    site_id = fields.Many2one('mos.site', help='Empty: all the sites you are assigned to.')
    line_ids = fields.One2many('mos.stock.balance.line', 'balance_id')

    def action_build(self):
        self.ensure_one()
        if self.date_to < self.date_from:
            raise UserError(self.env._('The end date is before the start date.'))
        # The query is raw SQL, so the site rules are applied here.
        own = self.env.user.sudo().mos_site_ids
        if self.site_id and not self.env.su and self.site_id not in own:
            raise AccessError(self.env._('You are not assigned to this site.'))
        sites = self.site_id.ids if self.site_id else (None if self.env.su else own.ids)
        unassigned = not self.site_id
        self.env.flush_all()
        self.env.cr.execute(
            SITE_FLOW
            + """
            SELECT product_id,
                   COALESCE(SUM(net) FILTER (WHERE date::date < %(from)s), 0),
                   COALESCE(SUM(net) FILTER (WHERE date::date >= %(from)s AND net > 0 AND NOT adj), 0),
                   COALESCE(-SUM(net) FILTER (WHERE date::date >= %(from)s AND net < 0 AND NOT adj), 0),
                   COALESCE(SUM(net) FILTER (WHERE date::date >= %(from)s AND adj), 0)
              FROM flow
             WHERE date::date <= %(to)s
               AND (%(all)s OR site_id = ANY(%(sites)s) OR (%(unassigned)s AND site_id IS NULL))
               -- A transfer between two places that are both in the report neither comes in nor goes out.
               AND NOT (peer_internal AND (%(all)s OR COALESCE(peer_site = ANY(%(sites)s), %(unassigned)s)))
          GROUP BY product_id
            """,
            {'from': self.date_from, 'to': self.date_to, 'all': sites is None, 'sites': sites or [], 'unassigned': unassigned},
        )
        movements = self.env.cr.fetchall()
        status = {}
        if self.date_to >= fields.Date.context_today(self):
            site_of = {}
            for site in self.env['mos.site'].sudo().search([('warehouse_id', '!=', False)], order='id desc'):
                site_of[site.warehouse_id.id] = site.id
            for quant in self.env['stock.quant'].sudo().search([('location_id.usage', '=', 'internal')]):
                site_id = site_of.get(quant.location_id.warehouse_id.id)
                if sites is not None and site_id not in sites and not (unassigned and not site_id):
                    continue
                bucket = status.setdefault(quant.product_id.id, {'available': 0.0, 'quarantine': 0.0, 'blocked': 0.0, 'damaged': 0.0, 'rejected': 0.0, 'reserved': 0.0})
                bucket[quant.location_id.mos_stock_status] += quant.quantity
                if quant.location_id.mos_stock_status == 'available':
                    bucket['reserved'] += quant.reserved_quantity
        rows = []
        for pid, op, rec, iss, adj in movements:
            if not (op or rec or iss or adj):
                continue
            s = status.get(pid, {})
            rows.append(
                {
                    'balance_id': self.id,
                    'product_id': pid,
                    'opening': round(op, 3),
                    'received': round(rec, 3),
                    'issued': round(iss, 3),
                    'adjusted': round(adj, 3),
                    'closing': round(op + rec - iss + adj, 3),
                    'available': round(s.get('available', 0.0), 3),
                    'reserved': round(s.get('reserved', 0.0), 3),
                    'quarantine': round(s.get('quarantine', 0.0), 3),
                    'blocked': round(s.get('blocked', 0.0), 3),
                    'damaged': round(s.get('damaged', 0.0), 3),
                    'rejected': round(s.get('rejected', 0.0), 3),
                }
            )
        self.line_ids.unlink()
        self.env['mos.stock.balance.line'].create(rows)
        return {'type': 'ir.actions.act_window', 'res_model': self._name, 'res_id': self.id, 'view_mode': 'form', 'target': 'current'}


class MosStockBalanceLine(models.TransientModel):
    _name = 'mos.stock.balance.line'
    _description = 'MOS stock balance line'
    _order = 'product_id'

    balance_id = fields.Many2one('mos.stock.balance', required=True, ondelete='cascade')
    product_id = fields.Many2one('product.product')
    uom_id = fields.Many2one(related='product_id.uom_id')
    opening = fields.Float(digits=(14, 3))
    received = fields.Float(digits=(14, 3))
    issued = fields.Float(digits=(14, 3))
    adjusted = fields.Float(digits=(14, 3))
    closing = fields.Float(digits=(14, 3))
    available = fields.Float(digits=(14, 3), help='As it stands now; empty for a report that ends in the past.')
    reserved = fields.Float(digits=(14, 3), string='of which reserved')
    quarantine = fields.Float(digits=(14, 3))
    blocked = fields.Float(digits=(14, 3))
    damaged = fields.Float(digits=(14, 3))
    rejected = fields.Float(digits=(14, 3))

    def action_history(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': self.env._('History of %s', self.product_id.display_name),
            'res_model': 'mos.stock.history',
            'view_mode': 'list',
            'domain': [('product_id', '=', self.product_id.id)] + ([('site_id', '=', self.balance_id.site_id.id)] if self.balance_id.site_id else []),
        }
