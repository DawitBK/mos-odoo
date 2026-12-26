# Times the gate, weighbridge and dashboard screens with a year of trucks. Run in the Odoo shell on a SCRATCH COPY of the demo database
# (its name must contain "load"):   odoo shell -d <copy> --no-http < tools/load_test.py
# Assumed volume, until the client's figures are known: 60 trucks a day, 300 days: 18,000 visits, each with a weigh ticket and, where the
# demo visit had one, a lab inspection. Server time only: the browser and the network come on top.
import statistics
import time

assert 'load' in env.cr.dbname, 'use a scratch copy'
cr = env.cr
VISITS = 18000


def columns(table):
    cr.execute("SELECT column_name FROM information_schema.columns WHERE table_name = %s AND table_schema = 'public' ORDER BY ordinal_position", [table])
    return [r[0] for r in cr.fetchall()]


def clone(table, copies, where, shifted):
    cols = columns(table)
    exprs = []
    for c in cols:
        if c in shifted:
            exprs.append(shifted[c])
        else:
            exprs.append(f't."{c}"')
    names = ', '.join(f'"{c}"' for c in cols)
    cr.execute(f'INSERT INTO {table} ({names}) SELECT {", ".join(exprs)} FROM {table} t, generate_series(1, {copies}) k WHERE {where}')
    return cr.rowcount


def shifts(table, links):
    out = {'id': 't.id + k * 100000'}
    cr.execute("SELECT column_name FROM information_schema.columns WHERE table_name = %s AND data_type LIKE 'timestamp%%'", [table])
    for (c,) in cr.fetchall():
        out[c] = f't."{c}" - (k %% 365) * interval \'1 day\''.replace('%%', '%')
    for c in links:
        out[c] = f't."{c}" + k * 100000'
    return out


cr.execute("SELECT count(*) FROM mos_gate_visit WHERE state = 'exited' AND id < 100000")
done = cr.fetchone()[0]
copies = VISITS // done + 1
source = "t.id < 100000 AND t.{} IN (SELECT id FROM mos_gate_visit WHERE state = 'exited' AND id < 100000)"
cr.execute('SET session_replication_role = replica')  # load rows as they are; the copies point at each other
visit_links = [c for c in ('ticket_id', 'inspection_id') if c in columns('mos_gate_visit')]
shift = shifts('mos_gate_visit', visit_links)
shift['plate'] = "t.plate || '-' || k"
if 'name' in columns('mos_gate_visit'):
    shift['name'] = "t.name || '-' || k"
print('LOAD visits', clone('mos_gate_visit', copies, source.format('id'), shift))
for table in ('mos_weigh_ticket', 'mos_lab_inspection'):
    print('LOAD', table, clone(table, copies, source.format('visit_id'), shifts(table, ['visit_id'])))
cr.execute('SET session_replication_role = DEFAULT')
cr.commit()
for table in ('mos_gate_visit', 'mos_weigh_ticket', 'mos_lab_inspection'):
    cr.execute(f'ANALYZE {table}')


def user(role):
    return env['res.users'].search([('login', '=', f'mos.{role}@examplecorp.com')], limit=1)


def timed(label, role, call):
    who = user(role)
    assert who, role
    scoped = env(user=who.id)
    times = []
    for _ in range(5):
        env.invalidate_all()
        start = time.perf_counter()
        call(scoped)
        times.append((time.perf_counter() - start) * 1000)
    print(f'TIME {label:45} {role:10} median {statistics.median(times):7.0f} ms   worst {max(times):7.0f} ms')


def listing(model, domain=()):
    def call(e):
        spec = {name: {} for name in ('display_name', 'state', 'create_date') if name in e[model]._fields}
        e[model].web_search_read(list(domain), spec, limit=80)
    return call


def figures(model):
    def call(e):
        rec = e[model].create({})
        rec.read([n for n, f in rec._fields.items() if f.compute and n != 'display_name'])
    return call


timed('gate: visit list', 'guard', listing('mos.gate.visit'))
timed('gate: trucks on site', 'guard', listing('mos.gate.visit', [('state', 'in', ['arrived', 'weighing', 'weighed', 'cleared'])]))
timed('gate: search by plate', 'guard', listing('mos.gate.visit', [('plate', 'ilike', '-77')]))
timed('weighbridge: ticket list', 'verifier', listing('mos.weigh.ticket'))
timed('weighbridge: tickets to verify', 'verifier', listing('mos.weigh.ticket', [('state', '=', 'weighed')]))
timed('lab: inspection list', 'analyst', listing('mos.lab.inspection'))
for role in ('guard', 'gm'):
    timed('dashboard: home', role, lambda e: e['mos.overview'].get_home())
timed('dashboard: mill overview', 'gm', figures('mos.overview'))
timed('dashboard: approvals', 'gm', figures('mos.approval.dashboard'))
for model, role in (('mos.gate.visit', 'guard'), ('mos.weigh.ticket', 'verifier'), ('mos.lab.inspection', 'analyst')):
    print('TIME rows seen', model, role, env(user=user(role).id)[model].search_count([]))
env.cr.rollback()
