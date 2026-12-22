import unittest
from datetime import date, timedelta

from alpejskie import parse_wiki


HEADER = '<tr>' + ''.join(
    f'<th>{name}</th>' for name in
    ('All', 'No.', 'Date', 'Venue (slope %)', 'Type', 'Winner', 'Second', 'Third', 'Overall', 'R.')
) + '</tr>'


def table(label, count=25, venue_span=2, first_day=date(2026, 10, 1)):
    rows = []
    for i in range(count):
        day = (first_day + timedelta(days=i)).strftime('%d October %Y')
        cols = [f'<td>{i + 1}</td>', f'<td>{i + 1}</td>', f'<td>{day}</td>']
        if i == 0:
            cols.append(f'<td rowspan="{venue_span}">Sölden</td>')
        elif i != 1:
            cols.append('<td>Sölden</td>')
        cols.append('<td>SL</td>')
        cols.append('<td>Finisher</td>')
        cols.append('<td colspan="2">Other finishers</td>')
        if i == 0:
            cols.append('<td rowspan="16">Overall leader</td>')
        elif i >= 16:
            cols.append('<td>Overall leader</td>')
        cols.append('<td></td>')
        rows.append('<tr>' + ''.join(cols) + '</tr>')
    return f'<h2 id="{label}">{label}</h2><table class="wikitable">{HEADER}{"".join(rows)}</table>'


class ParseWikiTest(unittest.TestCase):
    def test_ignores_tall_span_in_overall_and_keeps_venue_span(self):
        events = parse_wiki(table('Men') + table('Women'))
        self.assertEqual(len(events), 50)
        self.assertIn(('2026-10-02', 'Sölden', 'SL', 'M'), events)
        self.assertIn(('2026-10-02', 'Sölden', 'SL', 'W'), events)

    def test_recognizes_cancellation_spanning_result_columns(self):
        men = table('Men', count=26).replace(
            '<td>Finisher</td><td colspan="2">Other finishers</td>',
            '<td colspan="3">Cancelled</td>', 1)
        events = parse_wiki(men + table('Women'))
        self.assertEqual(len(events), 50)
        self.assertNotIn(('2026-10-01', 'Sölden', 'SL', 'M'), events)

    def test_still_rejects_tall_span_in_venue_column(self):
        with self.assertRaisesRegex(ValueError, 'układ komórek'):
            parse_wiki(table('Men', venue_span=16) + table('Women'))

    def test_still_rejects_date_outside_season(self):
        with self.assertRaisesRegex(ValueError, 'poza sezonem'):
            parse_wiki(table('Men', first_day=date(2025, 10, 1)) + table('Women'))

    def test_still_rejects_too_few_events(self):
        with self.assertRaisesRegex(ValueError, 'podejrzanie mało'):
            parse_wiki(table('Men', count=24) + table('Women'))
