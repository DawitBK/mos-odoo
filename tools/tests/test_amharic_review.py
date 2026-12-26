import csv
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import amharic_review as review  # noqa: E402

PO = '''msgid ""
msgstr ""
"Language: am\\n"

#. module: mos_gate
#: model:ir.ui.menu,name:mos_gate.menu
msgid "Truck %(plate)s has %s kg"
msgstr "መኪና %(plate)s %s ኪግ"

#. module: mos_gate
#: model:ir.ui.menu,name:mos_gate.other
msgid ""
"A long "
"<b>line</b>"
msgstr ""
"ረጅም "
"<b>መስመር</b>"
'''


class ReviewSheet(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        for addon in ('mos_aaa', 'mos_gate'):
            path = self.root / 'addons' / addon / 'i18n' / 'am.po'
            path.parent.mkdir(parents=True)
            path.write_text(PO, encoding='utf-8', newline='\n')
        self.po = self.root / 'addons' / 'mos_gate' / 'i18n' / 'am.po'
        self.sheet = self.root / 'review.csv'
        review.export(self.root, self.sheet)
        with open(self.sheet, encoding='utf-8-sig', newline='') as handle:
            self.rows = list(csv.DictReader(handle))

    def tearDown(self):
        self.tmp.cleanup()

    def save(self):
        with open(self.sheet, 'w', encoding='utf-8-sig', newline='') as handle:
            writer = csv.DictWriter(handle, review.COLUMNS)
            writer.writeheader()
            writer.writerows(self.rows)

    def test_gate_comes_first_and_long_entries_are_whole(self):
        self.assertEqual([r['addon'] for r in self.rows], ['mos_gate', 'mos_gate', 'mos_aaa', 'mos_aaa'])
        self.assertEqual(self.rows[1]['source'], 'A long <b>line</b>')
        self.assertEqual(self.rows[1]['where'], 'model:ir.ui.menu,name:mos_gate.other')

    def test_only_approved_lines_change(self):
        self.rows[0].update(correction='ተሽከርካሪ %(plate)s: %s ኪግ', approved='yes')
        self.rows[1].update(correction='ሌላ <b>x</b>', approved='')
        self.save()
        self.assertEqual(review.import_sheet(self.root, self.sheet), (1, []))
        texts = [e['text'] for e in review.read_po(self.po)[1]]
        self.assertEqual(texts, ['ተሽከርካሪ %(plate)s: %s ኪግ', 'ረጅም <b>መስመር</b>'])

    def test_a_lost_placeholder_or_tag_stops_the_whole_import(self):
        before = self.po.read_bytes()
        self.rows[0].update(correction='ተሽከርካሪ %s ኪግ', approved='yes')
        self.rows[1].update(correction='ረጅም መስመር', approved='yes')
        self.rows[2].update(correction='ጥሩ %(plate)s %s', approved='yes')
        self.save()
        changed, problems = review.import_sheet(self.root, self.sheet)
        self.assertEqual((changed, len(problems)), (0, 2))
        self.assertEqual(self.po.read_bytes(), before)

    def test_a_percent_sign_in_a_sentence_is_not_a_placeholder(self):
        self.assertEqual(review.problems_with('% silo capacity used', 'የተያዘ % አቅም'), [])

    def test_quotes_and_new_lines_survive(self):
        self.rows[1].update(correction='<b>"ሀ"</b>\nለ', approved='Yes')
        self.save()
        review.import_sheet(self.root, self.sheet)
        self.assertEqual(review.read_po(self.po)[1][1]['text'], '<b>"ሀ"</b>\nለ')


if __name__ == '__main__':
    unittest.main()
