#!/usr/bin/env node
/**
 * Backs up MOS and proves the backup can be restored (ADR-0022: nightly full backup, the attachment store, a copy elsewhere, a restore test).
 *
 *   node tools/backup.mjs backup --mos-env <file with MOS_DB_PASSWORD> --out <dir> [--db mos] [--keep 14] [--copy-to <dir>]
 *   node tools/backup.mjs check  --mos-env <file> --out <dir> [--db mos]        restores the newest backup into a scratch database and checks it
 *
 * A backup is one folder, mos-YYYYMMDD-HHMMSS, holding: database.dump (pg_dump custom format), filestore/ (the attached files),
 * and manifest.json (sizes, SHA-256 of the dump, the row count of every table and the head of the audit hash chain, all read from the
 * same database snapshot as the dump). The manifest is also the external copy of the chain head: a restored database whose chain
 * does not end at that hash has been altered. `check` compares every table's row count, every attached file and the chain.
 *
 *   node tools/backup.mjs verify --mos-env <file> --out <dir> [--db mos]      proves the live audit trail still holds what every backup
 *                                                                              manifest in <dir> recorded (point <dir> at the off-machine copy)
 *   node tools/backup.mjs restore --mos-env <file> --out <dir> --into <new database> [--from mos-YYYYMMDD-HHMMSS]
 *                                                                              restores database and files into a database that does not exist yet
 */
import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { spawn, spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const [command, ...args] = process.argv.slice(2);
const arg = (n, d) => {
  const i = args.indexOf(`--${n}`);
  return i >= 0 ? args[i + 1] : d;
};
const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const envFile = arg('mos-env');
const out = arg('out');
const db = arg('db', 'mos');
const keep = Number(arg('keep', '14'));
const copyTo = arg('copy-to');
const SCRATCH = 'mos_restore_check';

function die(message) {
  console.error(message);
  process.exit(1);
}
const into = arg('into');
if (!['backup', 'check', 'restore', 'verify'].includes(command) || !envFile || !out || (command === 'restore' && !/^[a-z][a-z0-9_]{0,62}$/.test(into ?? ''))) {
  die('Usage: node tools/backup.mjs <backup|check|verify|restore --into <new database>> --mos-env <file> --out <dir> [--db mos] [--keep 14] [--copy-to <dir>]');
}
const password = fs.readFileSync(envFile, 'utf8').match(/^MOS_DB_PASSWORD=(.+)$/m)?.[1]?.trim();
if (!password) die(`${envFile} has no MOS_DB_PASSWORD.`);

function compose(extra, opts = {}) {
  const r = spawnSync('docker', ['compose', '--env-file', envFile, ...extra], { cwd: root, windowsHide: true, maxBuffer: 1 << 28, ...opts });
  if (r.status !== 0 && !opts.allowFail) die(`docker compose ${extra.slice(0, 4).join(' ')} failed:\n${r.stderr?.toString().slice(-1500)}`);
  return r;
}
const inDb = (...cmd) => compose(['exec', '-T', '-e', `PGPASSWORD=${password}`, 'db', ...cmd]);
const sql = (database, query) => inDb('psql', '-U', 'odoo', '-d', database, '-tAc', query).stdout.toString().trim();
const sha256 = (file) => crypto.createHash('sha256').update(fs.readFileSync(file)).digest('hex');

const CHAIN_SQL = "SELECT count(*) || '|' || coalesce((SELECT hash FROM mos_audit_event ORDER BY id DESC LIMIT 1), '') FROM mos_audit_event";
const ROWS_SQL =
  "SELECT json_object_agg(table_name, (xpath('/row/c/text()', query_to_xml(format('SELECT count(*) AS c FROM public.%I', table_name), false, true, '')))[1]::text::bigint ORDER BY table_name) FROM information_schema.tables WHERE table_schema = 'public' AND table_type = 'BASE TABLE'";

function chainFacts(database) {
  const [count, head] = sql(database, CHAIN_SQL).split('|');
  return { events: Number(count), head };
}

/** Takes the dump while a second session holds the same snapshot, so the counts and the chain head describe exactly what was dumped. */
async function snapshotDump(database) {
  const session = spawn('docker', ['compose', '--env-file', envFile, 'exec', '-T', '-e', `PGPASSWORD=${password}`, 'db', 'psql', '-U', 'odoo', '-d', database, '-qtA', '-v', 'ON_ERROR_STOP=1'], { cwd: root, windowsHide: true });
  let text = '';
  let errors = '';
  session.stdout.on('data', (d) => (text += d));
  session.stderr.on('data', (d) => (errors += d));
  const closed = new Promise((resolve) => session.on('close', resolve));
  session.stdin.write('BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;\nSELECT pg_export_snapshot();\n');
  while (!text.includes('\n')) {
    if (session.exitCode !== null) die(`could not open a snapshot: ${errors.slice(-500)}`);
    await new Promise((resolve) => setTimeout(resolve, 50));
  }
  const snapshot = text.split('\n')[0].trim();
  const dump = compose(['exec', '-T', '-e', `PGPASSWORD=${password}`, 'db', 'pg_dump', '-U', 'odoo', '-d', database, '-Fc', `--snapshot=${snapshot}`]).stdout;
  session.stdin.end(`${ROWS_SQL};\n${CHAIN_SQL};\nCOMMIT;\n`);
  if ((await closed) !== 0) die(`could not count the rows: ${errors.slice(-500)}`);
  const [, rows, chain] = text.split('\n').map((l) => l.trim());
  const [events, head] = chain.split('|');
  return { dump, rows: JSON.parse(rows), events: Number(events), head };
}

/** Odoo names a stored file after the SHA-1 of its content, so each one can be proven without the original. */
function damagedFiles(database, filestore) {
  const names = sql(database, 'SELECT DISTINCT store_fname FROM ir_attachment WHERE store_fname IS NOT NULL').split('\n').map((l) => l.trim()).filter(Boolean);
  const bad = names.filter((name) => {
    const file = path.join(filestore, name);
    return !fs.existsSync(file) || crypto.createHash('sha1').update(fs.readFileSync(file)).digest('hex') !== path.basename(name);
  });
  return { checked: names.length, bad };
}

function filestoreOf(database) {
  return compose(['exec', '-T', 'odoo', 'sh', '-c', `find /var/lib/odoo -type d -path '*/filestore/${database}' | head -1`], { allowFail: true }).stdout.toString().trim();
}

const exists = (database) => sql('postgres', `SELECT 1 FROM pg_database WHERE datname = '${database}'`) === '1';

/** Restores one backup folder into a database that must not exist, with its files. Returns what pg_restore complained about, if anything. */
function restoreInto(dir, database) {
  if (exists(database)) die(`The database ${database} already exists: restore only into a new name.`);
  const manifest = JSON.parse(fs.readFileSync(path.join(dir, 'manifest.json'), 'utf8'));
  inDb('psql', '-U', 'odoo', '-d', 'postgres', '-c', `CREATE DATABASE ${database}`);
  const restore = compose(['exec', '-T', '-e', `PGPASSWORD=${password}`, 'db', 'pg_restore', '-U', 'odoo', '-d', database, '--no-owner'], { input: fs.readFileSync(path.join(dir, 'database.dump')), allowFail: true });
  const files = path.join(dir, 'filestore');
  if (fs.existsSync(files)) {
    const source = filestoreOf(manifest.database);
    const target = `${source ? path.posix.dirname(source) : '/var/lib/odoo/filestore'}/${database}`;
    compose(['exec', '-T', '-u', 'root', 'odoo', 'mkdir', '-p', target]);
    compose(['cp', `${files}/.`, `odoo:${target}`]);
    compose(['exec', '-T', '-u', 'root', 'odoo', 'chown', '-R', 'odoo:odoo', target]);
  }
  return restore.status === 0 ? '' : restore.stderr.toString().slice(-400);
}

function removeScratch() {
  const files = filestoreOf(SCRATCH);
  if (files) compose(['exec', '-T', '-u', 'root', 'odoo', 'rm', '-rf', files]);
  inDb('psql', '-U', 'odoo', '-d', 'postgres', '-c', `DROP DATABASE IF EXISTS ${SCRATCH}`);
}

function countFiles(dir) {
  return fs.readdirSync(dir, { withFileTypes: true }).reduce((n, e) => n + (e.isDirectory() ? countFiles(path.join(dir, e.name)) : 1), 0);
}

function folders() {
  return fs.existsSync(out) ? fs.readdirSync(out).filter((f) => /^mos-\d{8}-\d{6}$/.test(f)).sort() : [];
}

if (command === 'backup') {
  const now = new Date();
  const p = (n) => String(n).padStart(2, '0');
  const stamp = `${now.getFullYear()}${p(now.getMonth() + 1)}${p(now.getDate())}-${p(now.getHours())}${p(now.getMinutes())}${p(now.getSeconds())}`;
  const dir = path.join(out, `mos-${stamp}`);
  fs.mkdirSync(dir, { recursive: true });

  const facts = await snapshotDump(db);
  fs.writeFileSync(path.join(dir, 'database.dump'), facts.dump);

  // Odoo keeps the attached files under its data directory, which is not the same place on every image: ask the container where.
  const found = filestoreOf(db);
  const attached = Number(sql(db, 'SELECT count(DISTINCT store_fname) FROM ir_attachment'));
  const copied = found ? compose(['cp', `odoo:${found}`, path.join(dir, 'filestore')], { allowFail: true }) : { status: 1 };
  const hasFiles = copied.status === 0;
  if (attached > 0 && !hasFiles) die(`The database refers to ${attached} stored files but the file store was not found in the odoo container: this backup is incomplete.`);
  const stored = hasFiles ? countFiles(path.join(dir, 'filestore')) : 0;
  if (stored < attached) die(`The database refers to ${attached} stored files but only ${stored} were copied: this backup is incomplete.`);

  const manifest = {
    database: db,
    createdAt: now.toISOString(),
    dumpBytes: fs.statSync(path.join(dir, 'database.dump')).size,
    dumpSha256: sha256(path.join(dir, 'database.dump')),
    filestore: hasFiles,
    attachmentsInDatabase: attached,
    filestoreFiles: stored,
    auditEvents: facts.events,
    auditHead: facts.head,
    rows: facts.rows,
    installedModules: Number(sql(db, "SELECT count(*) FROM ir_module_module WHERE state = 'installed'")),
  };
  fs.writeFileSync(path.join(dir, 'manifest.json'), `${JSON.stringify(manifest, null, 2)}\n`);
  console.log(`backup written: ${dir} (${(manifest.dumpBytes / 1e6).toFixed(1)} MB, ${manifest.auditEvents} audit events, ${stored} stored files copied)`);

  if (copyTo) {
    fs.mkdirSync(copyTo, { recursive: true });
    fs.cpSync(dir, path.join(copyTo, path.basename(dir)), { recursive: true });
    console.log(`second copy: ${path.join(copyTo, path.basename(dir))}`);
  }
  for (const old of folders().slice(0, Math.max(0, folders().length - keep))) {
    fs.rmSync(path.join(out, old), { recursive: true, force: true });
    console.log(`removed old backup ${old}`);
  }
} else if (command === 'verify') {
  if (!folders().length) die(`No backup in ${out}.`);
  const broken = [];
  for (const name of folders()) {
    const { auditEvents, auditHead } = JSON.parse(fs.readFileSync(path.join(out, name, 'manifest.json'), 'utf8'));
    if (!auditEvents) continue;
    // Events are only ever added, so the one that was last at backup time must still be the same event at the same place.
    const now = sql(db, `SELECT hash FROM mos_audit_event ORDER BY id LIMIT 1 OFFSET ${Number(auditEvents) - 1}`);
    if (now !== auditHead) broken.push(`${name}: event number ${auditEvents} ${now ? 'is not the one recorded' : 'is gone'}`);
  }
  if (broken.length) die(`AUDIT TRAIL ALTERED (or ${db} is not the database that was backed up):\n - ${broken.join('\n - ')}`);
  console.log(`the audit trail of ${db} agrees with ${folders().length} backup manifest(s)`);
} else {
  const chosen = arg('from') ?? folders().at(-1);
  if (!chosen || !folders().includes(chosen)) die(`No backup ${chosen ?? ''} in ${out}.`);
  const dir = path.join(out, chosen);
  const manifest = JSON.parse(fs.readFileSync(path.join(dir, 'manifest.json'), 'utf8'));
  if (sha256(path.join(dir, 'database.dump')) !== manifest.dumpSha256) die(`The dump in ${chosen} does not match its recorded SHA-256.`);

  if (command === 'restore') {
    const complaint = restoreInto(dir, into);
    if (complaint) die(`pg_restore reported: ${complaint}`);
    console.log(`restored ${chosen} into the new database ${into}. tools/swap-database.mjs puts it in the live one's place.`);
  } else {
    const problems = [];
    if (exists(SCRATCH)) removeScratch();
    try {
      const complaint = restoreInto(dir, SCRATCH);
      if (complaint) problems.push(`pg_restore reported: ${complaint}`);

      const rows = JSON.parse(sql(SCRATCH, ROWS_SQL));
      const expected = manifest.rows ?? {};
      const tables = [...new Set([...Object.keys(expected), ...Object.keys(rows)])];
      const differ = tables.filter((t) => expected[t] !== rows[t]);
      if (!manifest.rows) problems.push('the manifest has no row counts (made by an older version): back up again');
      else if (differ.length) problems.push(`row counts differ in ${differ.length} tables, for example ${differ.slice(0, 5).map((t) => `${t} ${expected[t]} -> ${rows[t]}`).join(', ')}`);

      const files = damagedFiles(SCRATCH, path.join(dir, 'filestore'));
      if (files.bad.length) problems.push(`${files.bad.length} of ${files.checked} attached files are missing or changed, for example ${files.bad[0]}`);

      const facts = chainFacts(SCRATCH);
      if (facts.events !== manifest.auditEvents || facts.head !== manifest.auditHead) problems.push('the audit chain of the restored database does not end where the manifest says');
      const script = "print('CHAIN', env['mos.audit.event'].verify_chain()); print('UNREADABLE', len([a for a in env['ir.attachment'].sudo().search([('store_fname', '!=', False)]) if not a.raw]))";
      const verify = compose(['exec', '-T', 'odoo', 'sh', '-c', `odoo shell -d ${SCRATCH} --db_host db --db_user odoo --db_password ${password} --no-http 2>&1 | grep -E '^(CHAIN|UNREADABLE)'`], { input: `${script}\n`, allowFail: true });
      const [line = '', readable = ''] = verify.stdout.toString().trim().split('\n');
      if (!line.endsWith('None')) problems.push(`audit chain verification: ${line || 'no answer'}`);
      if (readable.trim() !== 'UNREADABLE 0') problems.push(`Odoo reading the restored attachments: ${readable || 'no answer'}`);
      console.log(`restore test of ${chosen}: ${tables.length} tables, ${Object.values(rows).reduce((x, y) => x + y, 0)} rows, ${files.checked} stored files, ${facts.events} audit events, chain ${line || 'unverified'}`);
    } finally {
      removeScratch();
    }
    if (problems.length) die(`RESTORE TEST FAILED for ${chosen}:\n - ${problems.join('\n - ')}`);
    console.log('restore test passed');
  }
}
