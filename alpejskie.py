"""Czyta daty Pucharu Świata 2026/27 z Wikipedii. Nie pobiera z FIS."""
import calendar
from datetime import date
import json
import os
import re
from urllib.request import Request, urlopen

from bs4 import BeautifulSoup

WIKI = 'https://en.wikipedia.org/wiki/2026%E2%80%9327_FIS_Alpine_Ski_World_Cup'
LICENSE = 'https://creativecommons.org/licenses/by-sa/4.0/'
MONTH = {name: i for i, name in enumerate(calendar.month_name) if i}
DISC = {'SL', 'GS', 'SG', 'DH'}
CLOCK = re.compile(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]')
SEASON_START, SEASON_END = date(2026, 10, 1), date(2027, 4, 30)
WORLDS = '2027-02-01|2027-02-14|Crans-Montana|X|MS'
LIMIT = 4_000_000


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
    rows = sorted([f'{d}|{d}|{city}|{gender}|{kind}' for d, city, kind, gender in events] + [WORLDS])
    meta = {'source': WIKI, 'license': LICENSE, 'season': '2026/27', 'blockedTimes': sorted(blocked)}
    if any(old_meta.get(k) != v for k, v in meta.items()) or data.get('alpine') != rows or data.get('alpineTimes') != times:
        meta['checked'] = now
        data.update(alpine=rows, alpineTimes=times, alpineMeta=meta)
    print(f'Alpejskie: {len(events)} startów Pucharu Świata; godziny wpisane ręcznie: {len(times)}.')
