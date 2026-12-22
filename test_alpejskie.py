import io
import json
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

import aktualizuj
import alpejskie
from alpejskie import parse_wiki, sportsdb_matches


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


DAY = '2026-12-23'
MADONNA = '2026-12-23|Madonna di Campiglio|SL|M'
MADONNA_W = '2026-12-23|Madonna di Campiglio|SL|W'
BORMIO = '2026-12-28|Bormio|DH|M'


def record(**changes):
    return dict(idLeague='5625', dateEvent=DAY, dateEventLocal=DAY,
                strEvent='Mens Slalom at Madonna di Campiglio', strVenue='Madonna di Campiglio',
                strTime='16:45:00', strTimestamp=DAY + 'T16:45:00', strTimeLocal='17:45:00') | changes


class SportsDbTest(unittest.TestCase):
    def test_matching_uses_date_venue_discipline_gender_and_league(self):
        for changes in (
            {'dateEvent': '2026-12-24'}, {'dateEventLocal': '2026-12-24'}, {'strVenue': 'Bormio'},
            {'strEvent': 'Mens Slalom at Madonna'}, {'strEvent': 'Womens Slalom at Madonna di Campiglio'},
            {'strEvent': 'Mens Giant Slalom at Madonna di Campiglio'}, {'idLeague': '0'},
            {'strEvent': 'Mens Slalom 2 at Madonna di Campiglio'}, {'strPostponed': 'yes'},
        ):
            with self.subTest(changes=changes):
                self.assertEqual(sportsdb_matches({'events': [record(**changes)]}, DAY, {MADONNA}), {})
        self.assertEqual(sportsdb_matches({'events': [record()]}, DAY, {MADONNA, MADONNA_W}), {MADONNA: ['17:45']})

    def test_duplicate_matching_or_normalized_wiki_collision_leaves_no_time(self):
        self.assertEqual(sportsdb_matches({'events': [record(), record()]}, DAY, {MADONNA}), {})
        other = MADONNA.replace('Madonna', 'MADONNA')
        self.assertEqual(sportsdb_matches({'events': [record()]}, DAY, {MADONNA, other}), {})

    def test_timestamp_utc_conversion_handles_winter_and_summer_time(self):
        self.assertEqual(alpejskie.sportsdb_time(record(strTimestamp=DAY + 'T17:45:00+01:00'), DAY), '17:45')
        self.assertEqual(alpejskie.sportsdb_time(record(strTimestamp=None), DAY), '17:45')
        self.assertEqual(alpejskie.sportsdb_time(record(strTime=None), DAY), '17:45')
        spring = '2027-04-02'
        rec = record(strTimestamp=spring + 'T16:45:00Z', strTimeLocal='10:45:00')
        self.assertEqual(alpejskie.sportsdb_time(rec, spring), '18:45')
        night = record(strTimestamp=None, strTime='23:30:00')
        self.assertIsNone(alpejskie.sportsdb_time(night, DAY))
        with self.assertRaises(ValueError):
            alpejskie.sportsdb_time(record(strTimestamp=DAY + 'T18:45:00'), DAY)

    def test_empty_is_valid_but_unexpected_json_is_error(self):
        for payload in ({'events': None}, {'events': []}):
            self.assertEqual(sportsdb_matches(payload, DAY, {MADONNA}), {})
        for payload in ([], {}, {'events': {}}, {'events': [None]}, {'events': [{}]}):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                sportsdb_matches(payload, DAY, {MADONNA})

    def test_refresh_preserves_failed_day_but_clears_successful_unmatched_day(self):
        previous = {'alpineTimes': {MADONNA: ['17:45'], BORMIO: ['11:30']}}
        meta = {'sportsDbTimeKeys': [MADONNA, BORMIO]}
        for error in (URLError('brak sieci'), {'events': [{}]}, {'events': [record(strTime='?')]}):
            with self.subTest(error=error), redirect_stdout(io.StringIO()), patch.object(
                alpejskie, 'download_sportsdb', side_effect=[error, {'events': None}]
            ), patch.object(alpejskie, 'SPORTSDB_INTERVAL', 0):
                times, failures = alpejskie.refresh_sportsdb({MADONNA, BORMIO}, previous, meta, date.fromisoformat(DAY))
                self.assertEqual((times, failures), ({MADONNA: ['17:45']}, 1))

    def test_test_key_checks_only_14_days_and_stops_immediately_on_rate_limit(self):
        future = '2027-01-06|Schladming|SL|M'
        candidates = {MADONNA, BORMIO, future}
        previous = {'alpineTimes': {MADONNA: ['17:45'], BORMIO: ['11:30']}}
        meta = {'sportsDbTimeKeys': [MADONNA, BORMIO]}
        assert_out = redirect_stdout(io.StringIO())
        with assert_out, patch.object(alpejskie, 'sportsdb_key', return_value=alpejskie.SPORTSDB_KEY), patch.object(
            alpejskie, 'SPORTSDB_INTERVAL', 0
        ), patch.object(alpejskie, 'download_sportsdb', return_value={'events': None}) as fetch:
            alpejskie.refresh_sportsdb(candidates, previous, meta, date.fromisoformat(DAY))
            self.assertEqual([call.args[0] for call in fetch.call_args_list], [DAY, '2026-12-28'])
        with assert_out, patch.object(alpejskie, 'download_sportsdb', side_effect=HTTPError(
            'https://example.test', 429, 'Too Many Requests', {}, None
        )) as fetch:
            self.assertEqual(alpejskie.refresh_sportsdb(candidates, previous, meta, date.fromisoformat(DAY)),
                             (previous['alpineTimes'], 1))
            fetch.assert_called_once_with(DAY)

    def test_manual_override_has_priority_and_identical_data_is_not_rewritten(self):
        with TemporaryDirectory() as tmp, patch.object(alpejskie, 'parse_wiki', return_value={
            tuple(MADONNA.split('|')), tuple(MADONNA_W.split('|')),
        }), patch.object(alpejskie, 'download_sportsdb', return_value={'events': [record()]}), redirect_stdout(io.StringIO()):
            manual = Path(tmp) / 'manual.json'
            manual.write_text(json.dumps({MADONNA: ['16:30', '20:00']}), encoding='utf-8')
            data = {}
            self.assertEqual(alpejskie.update(data, '', manual, DAY + 'T12:00:00Z'), 0)
            self.assertEqual(data['alpineTimes'], {MADONNA: ['16:30', '20:00']})
            self.assertNotIn('sportsDbTimeKeys', data['alpineMeta'])
            alpejskie.update(data, '', manual, DAY + 'T13:00:00Z')
            self.assertEqual(data['alpineMeta']['checked'], DAY + 'T12:00:00Z')

    def test_cli_saves_jump_fixture_when_sportsdb_fails(self):
        tomorrow = (aktualizuj.datetime.now(alpejskie.WARSAW).date() + timedelta(days=1)).isoformat()
        event = (tomorrow, 'Madonna di Campiglio', 'SL', 'M')
        key = '|'.join(event)
        jump_html = '''<table class="competition-calendar-table">
            <tr><td colspan="4">poniedziałek, 1 lut 2027</td></tr>
            <tr><td>17:30</td><td><a href="/zawody/123/fixture/ps/2027-02-01/">
            <span>PŚ</span> w Wiśle - pierwsza seria konkursowa</a></td><td></td><td></td></tr>
            </table>'''
        with TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            jump, wiki, manual, output = (Path(tmp) / name for name in ('jump.html', 'wiki.html', 'manual.json', 'dane.json'))
            jump.write_text(jump_html, encoding='utf-8')
            wiki.write_text('', encoding='utf-8')
            manual.write_text('{}', encoding='utf-8')
            output.write_text(json.dumps({'alpineTimes': {key: ['17:45']},
                                          'alpineMeta': {'sportsDbTimeKeys': [key]}}), encoding='utf-8')
            argv = ['aktualizuj.py', '--jump-html', str(jump), '--alpine-html', str(wiki),
                    '--manual', str(manual), '--output', str(output)]
            with patch.object(aktualizuj.sys, 'argv', argv), patch.object(alpejskie, 'parse_wiki', return_value={event}), patch.object(
                alpejskie, 'download_sportsdb', side_effect=URLError('brak sieci')
            ) as fetch:
                self.assertEqual(aktualizuj.main(), 1)
                fetch.assert_called_once_with(tomorrow)
            data = json.loads(output.read_text(encoding='utf-8'))
            self.assertIn('2027-02-01|Wiśle|PS|17:30c', data['jump'])
            self.assertEqual(data['alpineTimes'], {key: ['17:45']})
