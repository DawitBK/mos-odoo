# Proves the e-mail path against a local mail catcher (MailHog), never a real mailbox. Run in the Odoo shell on a SCRATCH database
# that has mos_notify, mos_platform_plus and mos_supplier_portal installed:
#   docker run -d --name mos_mailcatcher --network <compose project>_default mailhog/mailhog:v1.0.1
#   docker compose --env-file <env> run --rm -T odoo odoo shell -d <scratch db> --no-http < tools/mail_check.py
# The database is changed and committed. It refuses a database whose name does not contain "mail" or "scratch".
import json
import time
import urllib.request

CATCHER = 'mos_mailcatcher'
assert 'mail' in env.cr.dbname or 'scratch' in env.cr.dbname, 'use a scratch database'


def inbox():
    with urllib.request.urlopen(f'http://{CATCHER}:8025/api/v2/messages?limit=200', timeout=10) as r:
        return json.load(r)['items']


def sent_to(address):
    return [m for m in inbox() if address in m['Raw']['To']]


def check(label, ok):
    print('MAILCHECK', 'ok  ' if ok else 'FAIL', label)
    assert ok, label


def run_queue():
    env.cr.commit()
    env['mail.mail'].process_email_queue()
    env.cr.commit()


urllib.request.urlopen(urllib.request.Request(f'http://{CATCHER}:8025/api/v1/messages', method='DELETE'), timeout=10)
run = str(int(time.time()))
param = env['ir.config_parameter'].sudo()
for key in ('mos_notify.supplier_notices', 'mos_platform_plus.digest_enabled', 'mos_supplier_portal.invite_by_email'):
    param.set_str(key, 'True')
env.company.email = 'mos@example.test'
env['ir.mail_server'].search([]).unlink()
server = env['ir.mail_server'].create({'name': 'Catcher', 'smtp_host': CATCHER, 'smtp_port': 1, 'smtp_encryption': 'none'})  # wrong port: down

supplier = env['res.partner'].create({'name': 'Catcher Supplier ' + run, 'supplier_rank': 1, 'email': f's{run}@example.test'})
broken = env['res.partner'].create({'name': 'Broken Address ' + run, 'supplier_rank': 1, 'email': 'not-an-address'})
silent = env['res.partner'].create({'name': 'No Address ' + run, 'supplier_rank': 1})
Notice = env['mos.supplier.notice']
notice = Notice.notify(supplier, 'payment', supplier, 'Payment advice ' + run, '<p>We have paid you.</p>')
check('a second call for the same event makes no second notice', Notice.notify(supplier, 'payment', supplier, 'x', '<p>x</p>') == notice)
check('a supplier with no address is recorded as not told', Notice.notify(silent, 'payment', silent, 'x', '<p>x</p>').state == 'no_email')
bad = Notice.notify(broken, 'payment', broken, 'Payment advice', '<p>x</p>')

run_queue()
check('server down: the notice is failed, nothing arrived', notice.state == 'failed' and not inbox())
server.smtp_port = 1025
env['mail.mail']._mos_cron_retry()
run_queue()
check('server back: the retry delivers it', notice.state == 'sent' and len(sent_to(f's{run}@example.test')) == 1)
check('the sender is the company address', 'mos@example.test' in sent_to(f's{run}@example.test')[0]['Raw']['From'] or 'mos@example.test' in json.dumps(sent_to(f's{run}@example.test')[0]['Content']['Headers']['From']))
check('the bad address stays failed with a reason', bad.state == 'failed' and bool(bad.failure_reason))
broken.email = f'fixed{run}@example.test'
bad.action_send_again()
run_queue()
check('corrected address: "send again" delivers', bad.state == 'sent' and len(sent_to(f'fixed{run}@example.test')) == 1)

user = env['res.users'].with_context(no_reset_password=True).create({'name': 'Digest ' + run, 'login': f'd{run}@example.test', 'email': f'd{run}@example.test'})
env['mos.exception'].create({'kind': 'gate_incident', 'summary': 'Seal broken', 'assignee_id': user.id})
env['mos.exception.digest']._cron_send()
env['mos.exception.digest']._cron_send()
run_queue()
check('one daily digest, although the job ran twice', len(sent_to(f'd{run}@example.test')) == 1)

admin = env.ref('base.user_admin')
admin.group_ids = [(4, env.ref('mos_core.group_mos_admin').id)]
invited = env['res.partner'].create({'name': 'Invited ' + run, 'supplier_rank': 1, 'email': f'i{run}@example.test'})
invited.with_user(admin).mos_portal_invite()
run_queue()
mails = sent_to(f'i{run}@example.test')
check('the portal invitation arrives with the sign-in link', len(mails) >= 1 and 'signup' in mails[0]['Content']['Body'].replace('=\r\n', '') + mails[0]['Raw']['Data'].replace('=\r\n', ''))
print('MAILCHECK messages in the catcher:', len(inbox()))
print('MAILCHECK passed')
