#!/usr/bin/env python3
"""The Amharic review sheet: export the draft translations for a native speaker, and import what they approve.

    python tools/amharic_review.py export review.csv
    python tools/amharic_review.py import review.csv [--dry-run]

The sheet opens in Excel or LibreOffice (UTF-8). The reviewer writes "yes" in `approved` for each line that is right, after writing a
better text in `correction` if the draft is wrong, and may leave a `comment`. Import changes only approved lines, and changes nothing
at all when any approved line lost or gained a placeholder or a tag. Gate, weighbridge and lab screens come first in the sheet.
"""
import ast
import csv
import pathlib
import re
import sys
from collections import Counter

ROOT = pathlib.Path(__file__).resolve().parent.parent
COLUMNS = ['addon', 'source', 'draft', 'where', 'correction', 'comment', 'approved']
FIRST = ('mos_gate', 'mos_gate_multi', 'mos_gate_plus', 'mos_inbound', 'mos_lab', 'mos_quality')
PLACEHOLDER = re.compile(r'%\([^)]+\)[#0\-+]*[\d.]*[sdifr]|%[#0\-+]*[\d.]*[sdifr%]|\{[^{}\s]*\}|</?[a-zA-Z][^<>]*>')


def read_po(path):
    """Entries as dicts with the source, the translation, the references and the lines the translation occupies."""
    lines = path.read_text(encoding='utf-8').split('\n')
    entries, entry, field = [], None, None
    for number, line in enumerate(lines + ['']):
        if not line.strip():
            if entry and entry['source']:
                entries.append(entry)
            entry, field = None, None
            continue
        entry = entry or {'source': '', 'text': '', 'where': [], 'start': None, 'end': None}
        if line.startswith('#:'):
            entry['where'].append(line[2:].strip())
        elif line.startswith('msgid '):
            field, entry['source'] = 'source', ast.literal_eval(line[6:])
        elif line.startswith('msgstr '):
            field, entry['text'], entry['start'], entry['end'] = 'text', ast.literal_eval(line[7:]), number, number + 1
        elif line.startswith('"') and field:
            entry[field] += ast.literal_eval(line)
            if field == 'text':
                entry['end'] = number + 1
    return lines, entries


def quote(text):
    return '"' + text.replace('\\', '\\\\').replace('"', '\\"').replace('\t', '\\t').replace('\n', '\\n') + '"'


def problems_with(source, text):
    out = []
    if not text.strip():
        out.append('the text is empty')
    before, after = Counter(PLACEHOLDER.findall(source)), Counter(PLACEHOLDER.findall(text))
    if before != after:
        out.append(f'placeholders or tags differ (lost: {sorted((before - after).elements())}, added: {sorted((after - before).elements())})')
    return out


def po_files(root):
    return sorted(root.glob('addons/*/i18n/am.po'), key=lambda p: (p.parent.parent.name not in FIRST, p.parent.parent.name))


def export(root, sheet):
    count = 0
    with open(sheet, 'w', encoding='utf-8-sig', newline='') as handle:
        writer = csv.DictWriter(handle, COLUMNS)
        writer.writeheader()
        for path in po_files(root):
            for entry in read_po(path)[1]:
                writer.writerow({'addon': path.parent.parent.name, 'source': entry['source'], 'draft': entry['text'], 'where': ' '.join(entry['where'])})
                count += 1
    return count


def import_sheet(root, sheet, dry_run=False):
    """Returns (number of entries changed, list of problems). Nothing is written when there is any problem."""
    with open(sheet, encoding='utf-8-sig', newline='') as handle:
        rows = [r for r in csv.DictReader(handle) if (r.get('approved') or '').strip().lower() in ('yes', 'y')]
    approved, problems = {}, []
    for row in rows:
        text = row['correction'] if (row.get('correction') or '').strip() else row['draft']
        source = row['source'].replace('\r\n', '\n')
        text = text.replace('\r\n', '\n')
        problems += [f"{row['addon']}: {source[:60]!r}: {p}" for p in problems_with(source, text)]
        approved[(row['addon'], source)] = text
    seen, writes, changed = set(), [], 0
    for path in po_files(root):
        addon = path.parent.parent.name
        lines, entries = read_po(path)
        edits = []
        for entry in entries:
            key = (addon, entry['source'])
            if key in approved:
                seen.add(key)
                if approved[key] != entry['text']:
                    edits.append((entry['start'], entry['end'], 'msgstr ' + quote(approved[key])))
        for start, end, line in reversed(edits):
            lines[start:end] = [line]
        changed += len(edits)
        if edits:
            writes.append((path, '\n'.join(lines)))
    problems += [f'{addon}: {source[:60]!r}: no such entry any more, export a new sheet' for addon, source in sorted(set(approved) - seen)]
    if problems:
        return 0, problems
    if not dry_run:
        for path, text in writes:
            path.write_text(text, encoding='utf-8', newline='\n')
    return changed, []


def main(argv):
    if len(argv) < 2 or argv[0] not in ('export', 'import'):
        sys.exit(__doc__)
    if argv[0] == 'export':
        print(f'{export(ROOT, argv[1])} entries written to {argv[1]}')
        return
    changed, problems = import_sheet(ROOT, argv[1], dry_run='--dry-run' in argv)
    for problem in problems:
        print(problem.encode('ascii', 'backslashreplace').decode())
    if problems:
        sys.exit(f'nothing imported: {len(problems)} problem(s)')
    print(f'{changed} translation(s) {"would change" if "--dry-run" in argv else "changed"}')


if __name__ == '__main__':
    main(sys.argv[1:])
