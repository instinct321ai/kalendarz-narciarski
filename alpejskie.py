"""Czyta terminarz PŚ 2026/27 z Wikipedii i testowe godziny z TheSportsDB."""
import calendar
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from http.client import HTTPException
import json
import os
import re
from time import monotonic, sleep
import unicodedata
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

WIKI = 'https://en.wikipedia.org/wiki/2026%E2%80%9327_FIS_Alpine_Ski_World_Cup'
LICENSE = 'https://creativecommons.org/licenses/by-sa/4.0/'
MONTH = {name: i for i, name in enumerate(calendar.month_name) if i}
DISC = {'SL', 'GS', 'SG', 'DH'}
CLOCK = re.compile(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]')
SEASON_START, SEASON_END = date(2026, 10, 1), date(2027, 4, 30)
WORLDS = '2027-02-01|2027-02-14|Crans-Montana|X|MS'
LIMIT = 4_000_000
WARSAW = ZoneInfo('Europe/Warsaw')
SPORTSDB_BASE = 'https://www.thesportsdb.com/api/v1/json'
# 123 to wspólny klucz testowy. Własny klucz ustaw w THESPORTSDB_API_KEY.
SPORTSDB_KEY = '123'
SPORTSDB_LEAGUE = '5625'
SPORTSDB_LIMIT = 1_000_000
# Ogranicz liczbę zapytań z dzielonego klucza testowego i zacznij od najbliższych zawodów.
SPORTSDB_TEST_DAYS = 14
# Jeden odczyt na dzień zawodów, co najmniej 2,1 s pomiędzy zapytaniami (30/min).
SPORTSDB_INTERVAL = 2.1
SPORTSDB_CLOCK = re.compile(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]')
SPORTSDB_TIMESTAMP = re.compile(
    rf'\d{{4}}-\d{{2}}-\d{{2}}T{SPORTSDB_CLOCK.pattern}(?:Z|[+-]\d{{2}}:\d{{2}})?'
)
SPORTSDB_TITLES = re.compile(
    r"(men'?s|women'?s) (giant slalom|slalom|super[ -]g|downhill) at (.+)"
)
SPORTSDB_DISC = {'slalom': 'SL', 'giant slalom': 'GS', 'super g': 'SG', 'super-g': 'SG', 'downhill': 'DH'}


def download():
    repo = os.environ.get('GITHUB_REPOSITORY', '')
    # Podaj publiczny adres projektu jako kontakt, bez prywatnego adresu e-mail.
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repo):
        raise ValueError('Brak nazwy repozytorium do identyfikacji klienta Wikipedii.')
    req = Request(WIKI, headers={'User-Agent': f'KalendarzNarciarskiBot/2.0 (https://github.com/{repo})',
                                 'Accept': 'text/html'})
    with urlopen(req, timeout=30) as response:
        if response.geturl() != WIKI or response.headers.get_content_type() != 'text/html':
            raise ValueError('Wikipedia nie zwróciła oczekiwanej strony kalendarza sezonu.')
        content = response.read(LIMIT + 1)
        if not 1000 <= len(content) <= LIMIT:
            raise ValueError('Nieoczekiwany rozmiar strony kalendarza.')
        return content.decode(response.headers.get_content_charset() or 'utf-8')


def clean(node, discard='sup, style'):
    if node is None:
        return ''
    copy = BeautifulSoup(str(node), 'html.parser')
    for n in copy.select(discard):
        n.decompose()
    return ' '.join(copy.get_text(' ', strip=True).split())


def first_cells(row, spans):
    # Czytamy tylko kolumny do pierwszego pola wyniku (może oznaczać odwołanie).
    # Dalsze kolumny nie opisują terminarza i mogą mieć inne rozpiętości komórek.
    cells = iter(row.find_all(['td', 'th'], recursive=False))
    values, slot, width = [], 0, 0
    while slot < 6:
        cell = next(cells, None) if width == 0 and slot not in spans else None
        if slot in spans:
            old, left = spans.pop(slot)
            values.append(old)
            if left > 1:
                spans[slot] = old, left - 1
        else:
            if width == 0:
                if cell is None:
                    break
                active = cell
                width = int(active.get('colspan', 1))
                depth = int(active.get('rowspan', 1))
                if not 1 <= width <= 10 or not 1 <= depth <= 15:
                    raise ValueError('Nieoczekiwany układ komórek tabeli alpejskiej.')
            values.append(active)
            if depth > 1:
                spans[slot] = active, depth - 1
            width -= 1
        slot += 1
    return values


def parse_wiki(html):
    soup = BeautifulSoup(html, 'html.parser')
    tables = {}
    for table in soup.select('table.wikitable'):
        rows = table.find_all('tr')
        head = [clean(x) for x in rows[0].find_all(['td', 'th'], recursive=False)] if rows else []
        if len(head) < 5 or head[2] != 'Date' or not head[3].startswith('Venue') or head[4] != 'Type':
            continue
        prev = table.find_previous('h2')
        name = prev.get('id', '') if prev else ''
        if name not in {'Men', 'Women'} or name in tables:
            raise ValueError('Nie rozpoznano osobnych tabel kobiet i mężczyzn.')
        tables[name] = rows[1:]
    if set(tables) != {'Men', 'Women'}:
        raise ValueError('Brakuje jednej z tabel Pucharu Świata.')
    found = set()
    for label, gender in [('Men', 'M'), ('Women', 'W')]:
        spans, count = {}, 0
        for row in tables[label]:
            raw = row.find_all(['td', 'th'], recursive=False)
            if not raw:
                continue
            caption = clean(raw[0])
            if int(raw[0].get('colspan', 1)) >= 5 and (
                'World Cup' in caption or 'World Ski Championships' in caption
            ):
                if spans:
                    raise ValueError('Nieoczekiwany koniec grupy zawodów alpejskich.')
                continue
            vals = first_cells(row, spans)
            if len(vals) < 6:
                raise ValueError('Niepełny wiersz narciarstwa alpejskiego.')
            when = re.fullmatch(r'(\d{1,2}) ([A-Za-z]+) (20\d\d)', clean(vals[2]))
            if not when or when[2] not in MONTH:
                raise ValueError('Nie rozpoznano daty narciarstwa alpejskiego.')
            day = date(int(when[3]), MONTH[when[2]], int(when[1]))
            city = clean(vals[3]).split(' (', 1)[0].strip()
            kind = clean(vals[4], 'sup, sub').upper()
            note = clean(vals[5]).lower()
            mark = vals[4].find('sub')
            cancelled = (mark is not None and clean(mark).lower() == 'cnx') or bool(
                re.match(r'(cancelled|canceled|abandoned|postponed)\b', note))
            if cancelled:
                continue
            if kind not in DISC or not re.fullmatch(r"[\w .’'()/\-]+", city) or not 2 <= len(city) <= 90:
                raise ValueError('Nie rozpoznano miejscowości lub konkurencji alpejskiej.')
            # Znany błąd roku w Wikipedii w tych dwóch wierszach. Daty sprawdzone
            # w ręcznie odczytanym programie organizatora, bez pobierania go przez automat.
            if gender == 'W' and city == 'Soldeu' and (day, kind) in {
                (date(2026, 3, 6), 'GS'), (date(2026, 3, 7), 'SL'),
            }:
                day = day.replace(year=2027)
            if not SEASON_START <= day <= SEASON_END:
                raise ValueError('Jedna z dat jest poza sezonem 2026/27.')
            key = (day.isoformat(), city, kind, gender)
            if key in found:
                raise ValueError('Dwie identyczne pozycje w kalendarzu alpejskim.')
            found.add(key)
            count += 1
        if count < 25:
            raise ValueError('Kalendarz alpejski zawiera podejrzanie mało zawodów.')
    return found


def sportsdb_key():
    return os.environ.get('THESPORTSDB_API_KEY') or SPORTSDB_KEY


def download_sportsdb(day):
    key = sportsdb_key()
    if not re.fullmatch(r'[A-Za-z0-9_-]+', key):
        raise ValueError('Nieprawidłowy format klucza TheSportsDB.')
    url = f'{SPORTSDB_BASE}/{key}/eventsday.php?' + urlencode({'d': day, 'l': SPORTSDB_LEAGUE})
    req = Request(url, headers={'User-Agent': 'KalendarzNarciarskiBot/2.0', 'Accept': 'application/json'})
    with urlopen(req, timeout=6) as response:
        if response.geturl() != url or response.headers.get_content_type() != 'application/json':
            raise ValueError('TheSportsDB nie zwróciło oczekiwanego formatu.')
        raw = response.read(SPORTSDB_LIMIT + 1)
    if not raw or len(raw) > SPORTSDB_LIMIT:
        raise ValueError('Nieoczekiwany rozmiar odpowiedzi TheSportsDB.')
    return json.loads(raw)


def normal_name(name):
    # Tylko zapis, nie podobieństwo nazw: zachowaj diakrytyki i całe miejscowości.
    return ' '.join(unicodedata.normalize('NFC', name).casefold().replace('’', "'").split())


def sportsdb_time(record, day):
    # strTime i strTimestamp bez offsetu są w UTC. strTimeLocal jest czasem
    # miejsca zawodów (np. Sun Valley), więc nie służy do obliczania czasu w Polsce.
    clock, stamp = record.get('strTime'), record.get('strTimestamp')
    if clock in ('', None) and stamp in ('', None):
        return None
    clock_utc = stamp_utc = None
    if clock not in ('', None):
        if not isinstance(clock, str) or not SPORTSDB_CLOCK.fullmatch(clock):
            raise ValueError('Nieprawidłowe pole strTime.')
        clock_utc = datetime.fromisoformat(f'{day}T{clock}').replace(tzinfo=timezone.utc)
    if stamp not in ('', None):
        if not isinstance(stamp, str) or not SPORTSDB_TIMESTAMP.fullmatch(stamp):
            raise ValueError('Nieprawidłowe pole strTimestamp.')
        dt = datetime.fromisoformat(stamp.replace('Z', '+00:00'))
        stamp_utc = (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
        if stamp_utc.date().isoformat() != day:
            raise ValueError('Data strTimestamp nie zgadza się z dateEvent.')
    if clock_utc and stamp_utc and clock_utc != stamp_utc:
        raise ValueError('Pola czasu TheSportsDB są sprzeczne.')
    local = (stamp_utc or clock_utc).astimezone(WARSAW)
    # Strona nie ma osobnego pola na datę polską inną niż dzień w terminarzu.
    return local.strftime('%H:%M') if local.date().isoformat() == day else None


def sportsdb_matches(payload, day, candidates):
    if not isinstance(payload, dict) or 'events' not in payload:
        raise ValueError('Brak listy events w odpowiedzi TheSportsDB.')
    records = payload['events']
    if records is None:
        return {}
    if not isinstance(records, list) or any(
        not isinstance(row, dict)
        or any(not isinstance(row.get(field), str) or not row[field]
               for field in ('idLeague', 'dateEvent', 'strEvent'))
        for row in records
    ):
        raise ValueError('Nieprawidłowa lista events w TheSportsDB.')
    wiki = defaultdict(list)
    for key in candidates:
        _, city, kind, gender = key.split('|')
        wiki[normal_name(city), kind, gender].append(key)
    matches = defaultdict(list)
    for record in records:
        if record.get('idLeague') != SPORTSDB_LEAGUE or record.get('dateEvent') != day:
            continue
        if record.get('dateEventLocal') not in (None, '', day):
            continue
        title, venue = record.get('strEvent'), record.get('strVenue')
        if not isinstance(title, str) or not isinstance(venue, str):
            continue
        event = SPORTSDB_TITLES.fullmatch(normal_name(title))
        if not event or event[3] != normal_name(venue):
            continue
        gender = 'W' if event[1].startswith('women') else 'M'
        keys = wiki.get((event[3], SPORTSDB_DISC[event[2]], gender), [])
        if len(keys) != 1:
            continue
        # Dwa rekordy tej samej konkurencji nie rozstrzygają, który jest właściwy.
        matches[keys[0]].append(record)
    result = {}
    for key, records in matches.items():
        if len(records) != 1:
            continue
        record = records[0]
        if record.get('strPostponed') not in (None, '', 'no') or str(record.get('strStatus') or '').casefold() in {
            'canceled', 'cancelled', 'abandoned', 'postponed', 'tbd',
        }:
            continue
        clock = sportsdb_time(record, day)
        if clock:
            result[key] = [clock]
    return result


def refresh_sportsdb(candidates, data, old_meta, today):
    old_times = data.get('alpineTimes', {})
    auto = {
        key: old_times[key] for key in old_meta.get('sportsDbTimeKeys', [])
        if key in candidates and key in old_times
    }
    by_day = defaultdict(set)
    first_day = today.isoformat()
    last_day = (today + timedelta(days=SPORTSDB_TEST_DAYS - 1)).isoformat() if sportsdb_key() == SPORTSDB_KEY else None
    for key in candidates:
        day = key.split('|', 1)[0]
        if day >= first_day and (last_day is None or day <= last_day):
            by_day[day].add(key)
    failures = consecutive = 0
    next_request = 0
    for day, keys in sorted(by_day.items()):
        wait = next_request - monotonic()
        if wait > 0:
            sleep(wait)
        next_request = monotonic() + SPORTSDB_INTERVAL
        try:
            matched = sportsdb_matches(download_sportsdb(day), day, keys)
        except (OSError, ValueError, HTTPException, RecursionError) as error:
            failures += 1
            consecutive += 1
            # Nie wypisuj adresu żądania, który może zawierać prywatny klucz API.
            reason = f'HTTP {error.code}' if isinstance(error, HTTPError) else type(error).__name__
            print(f'TheSportsDB {day}: zostawiam poprzednie godziny ({reason}).')
            if isinstance(error, HTTPError) and error.code == 429:
                print('TheSportsDB: limit zapytań; przerywam odczyt do następnej aktualizacji.')
                break
            if consecutive == 3:
                print('TheSportsDB: po trzech kolejnych błędach kończę sprawdzanie godzin.')
                break
            continue
        consecutive = 0
        # Poprawna odpowiedź bez pewnego dopasowania oznacza brak godziny.
        for key in keys:
            auto.pop(key, None)
        auto.update(matched)
    return auto, failures


def update(data, html, manual_file, now):
    events = parse_wiki(html)
    valid = {'|'.join(key) for key in events}
    manual = json.loads(manual_file.read_text(encoding='utf-8'))
    if not isinstance(manual, dict):
        raise ValueError('godziny-alpejskie.json musi być obiektem JSON.')
    times, blocked = {}, set()
    old_meta = data.get('alpineMeta', {})
    old_blocked = set(old_meta.get('blockedTimes', []))
    for key, value in manual.items():
        day, city, kind, gender = key.split('|')
        if not city or not date.fromisoformat(day) or kind not in DISC or gender not in ('M', 'W'):
            raise ValueError('Nieprawidłowy klucz w godzinach alpejskich.')
        if (not isinstance(value, list) or len(value) not in (1, 2)
                or (len(value) == 2 and kind not in {'GS', 'SL'})
                or any(not isinstance(t, str) or not CLOCK.fullmatch(t) for t in value)
                or value != sorted(set(value))):
            raise ValueError('Wpisz od jednej do dwóch różnych godzin w formacie GG:MM, w kolejności startu.')
        if key in valid and key not in old_blocked:
            times[key] = value
        else:
            blocked.add(key)
            print('Pomijam ręczną godzinę: pozycja zniknęła z kalendarza lub wróciła po zmianie.')
    today = datetime.fromisoformat(now.replace('Z', '+00:00')).astimezone(WARSAW).date()
    auto, failures = refresh_sportsdb(valid - manual.keys(), data, old_meta, today)
    all_times = dict(sorted((auto | times).items()))
    rows = sorted([f'{d}|{d}|{city}|{gender}|{kind}' for d, city, kind, gender in events] + [WORLDS])
    meta = {'source': WIKI, 'license': LICENSE, 'season': '2026/27', 'blockedTimes': sorted(blocked)}
    if auto:
        # Rozróżnij zapisane godziny API od ręcznych przy kolejnym odświeżeniu.
        meta['sportsDbTimeKeys'] = sorted(auto)
    if (meta != {k: v for k, v in old_meta.items() if k != 'checked'}
            or data.get('alpine') != rows or data.get('alpineTimes') != all_times):
        meta['checked'] = now
        data.update(alpine=rows, alpineTimes=all_times, alpineMeta=meta)
    print(f'Alpejskie: {len(events)} startów PŚ; godziny ręczne: {len(times)}; z TheSportsDB: {len(auto)}.')
    return failures
