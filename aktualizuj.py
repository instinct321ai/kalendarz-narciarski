#!/usr/bin/env python3
"""Sprawdza oba kalendarze i zapisuje strona/dane.json tylko po zmianie danych."""
import argparse
from collections import defaultdict
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
from urllib.request import Request, urlopen

from bs4 import BeautifulSoup

import alpejskie

ROOT = Path(__file__).resolve().parent
SOURCE = 'https://www.skijumping.pl/kalendarz-kibica'
CATEGORIES = {
    'ps': 'PS', 'lps': 'LPS', 'coc': 'COC', 'icoc': 'ICOC',
    'fis_cup': 'FC', 'ac': 'AC', 'lac': 'LAC',
    'ms_junior': 'MSJ', 'ms': 'MS',
}
STAGES = {
    'odprawa techniczna': 'o', 'oficjalny trening': 't',
    'kwalifikacje': 'k', 'seria próbna': 'p', 'pierwsza seria konkursowa': 'c',
}
MONTHS = {
    m: n for n, m in enumerate('sty lut mar kwi maj cze lip sie wrz paź lis gru'.split(), 1)
}
CLOCK = re.compile(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]')
DAY_LABEL = re.compile(r'[^,]+,\s*([0-9]{1,2})\s+(\w+)\.?\s+([0-9]{4})')
EVENT_PATH = re.compile(r'/zawody/[0-9]+/[^/]+/([a-z_]+)/[0-9]{4}-[0-9]{2}-[0-9]{2}/?')
LIMIT = 3_000_000


def text(node):
    return ' '.join(node.get_text(' ', strip=True).split())


def field(value):
    # JSON sam koduje znaki specjalne; kod strony osobno zabezpiecza wstawianie HTML.
    # Zamień separatory formatu aplikacji, żeby tekst nie utworzył nowego pola/wiersza.
    return ' '.join(value.split()).translate(str.maketrans({'|': '｜', '~': '～', ',': '，'}))


def download():
    request = Request(SOURCE, headers={'User-Agent': 'Kalendarz-skokow/1.0', 'Accept': 'text/html'})
    with urlopen(request, timeout=25) as response:
        if response.geturl().rstrip('/') != SOURCE or response.headers.get_content_type() != 'text/html':
            raise ValueError('Źródło przekierowało żądanie lub nie zwróciło strony HTML.')
        content = response.read(LIMIT + 1)
        if not 1000 <= len(content) <= LIMIT:
            raise ValueError('Rozmiar odpowiedzi źródła jest podejrzany.')
        return content.decode(response.headers.get_content_charset() or 'utf-8')


def parse_calendar(html):
    tables = BeautifulSoup(html, 'html.parser').select('table.competition-calendar-table')
    if len(tables) != 1:
        raise ValueError('Brak jednej rozpoznawalnej tabeli kalendarza.')
    events, day_counts = defaultdict(set), {}
    day = None
    for row in tables[0].find_all('tr'):
        cells = row.find_all('td', recursive=False)
        if not cells and row.find('th', recursive=False):
            continue
        if len(cells) == 1 and cells[0].get('colspan') == '4':
            match = DAY_LABEL.fullmatch(text(cells[0]).casefold())
            if not match or match[2] not in MONTHS:
                raise ValueError('Nie rozpoznano daty w nagłówku dnia.')
            new_day = date(int(match[3]), MONTHS[match[2]], int(match[1])).isoformat()
            if day is not None and new_day <= day:
                raise ValueError('Nagłówki dni nie są w oczekiwanej kolejności.')
            day = new_day
            day_counts[day] = 0
            continue
        if len(cells) != 4 or day is None:
            raise ValueError('Nieoczekiwany wiersz kalendarza.')
        link = cells[1].select_one('a[href^="/zawody/"]')
        path = EVENT_PATH.fullmatch(link['href']) if link else None
        if not path or path[1] not in CATEGORIES:
            raise ValueError(f'Nieznana kategoria w dniu {day}.')
        comp = CATEGORIES[path[1]]
        marker = link.find('span')
        if marker is None:
            raise ValueError(f'Brak oznaczenia kategorii w dniu {day}.')
        marker.decompose()
        parts = re.split(r'\s+[-–—]\s+', text(link), maxsplit=2)
        where = re.fullmatch(r'(?:w|we)\s+(.+)', parts[0], re.IGNORECASE)
        if not where or len(parts) < 2 or len(where[1]) > 100:
            raise ValueError(f'Nie rozpoznano miejsca lub etapu w dniu {day}.')
        city = field(where[1])
        stage = STAGES.get(parts[1].casefold())
        if not stage:
            raise ValueError(f'Nieznany etap w dniu {day}; trzeba sprawdzić tabelę źródłową.')
        start = text(cells[0])
        if not CLOCK.fullmatch(start):
            raise ValueError(f'Brak prawidłowej godziny w dniu {day}; nie zgaduję.')
        note = field(parts[2]) if len(parts) == 3 else ''
        if len(note) > 140:
            raise ValueError(f'Nietypowo długa uwaga w dniu {day}.')
        events[day, city, comp].add(start + stage + ('~' + note if note else ''))
        day_counts[day] += 1
    if not events or not all(day_counts.values()) or not any(
        any(item[5] == 'c' for item in items) for items in events.values()
    ):
        raise ValueError('Brak pełnej listy zawodów; poprzedni plik zostaje bez zmian.')
    return {key: ','.join(sorted(items)) for key, items in events.items()}


def rows_to_map(rows):
    if isinstance(rows, str):
        rows = rows.splitlines()
    if not isinstance(rows, list) or not rows:
        raise ValueError('Nie ma poprawnej listy zapasowej w formacie strony.')
    result = {}
    for row in rows:
        if not isinstance(row, str):
            raise ValueError('Nieprawidłowy typ wiersza zapasowego.')
        day, city, comp, items = row.split('|')
        date.fromisoformat(day)
        if not city or comp not in CATEGORIES.values() or not items:
            raise ValueError('Nieprawidłowy wiersz zapasowy.')
        key = day, city, comp
        result[key] = f'{result[key]},{items}' if key in result else items
    return result


def merge(existing, parsed):
    # Kalendarz źródłowy nie pokazuje całego sezonu. Zostaw historię, dalsze
    # daty bez godzin oraz kategorie spoza zakresu tego źródła (np. Falun).
    by_category = defaultdict(list)
    for day, city, comp in parsed:
        by_category[comp].append(day)
    ranges = {comp: (min(days), max(days)) for comp, days in by_category.items()}
    merged = {
        key: items for key, items in existing.items()
        if key[2] not in ranges or not ranges[key[2]][0] <= key[0] <= ranges[key[2]][1]
    }
    comparable = len(existing) - len(merged)
    if comparable >= 10 and len(parsed) * 2 < comparable:
        raise ValueError('Źródło straciło podejrzanie dużo wpisów. Sprawdź je ręcznie.')
    return merged | parsed


def update_jump(data, html, now):
    source = data.get('jump')
    if source is None:
        page = (ROOT / 'strona' / 'index.html').read_text(encoding='utf-8')
        raw = re.search(r"\blet\s+RAW\s*=\s*`([^`]+)`", page)
        if not raw:
            raise ValueError('Nie znaleziono listy zapasowej RAW w index.html.')
        source = raw[1].strip()
    existing = rows_to_map(source)
    parsed = parse_calendar(html)
    merged = merge(existing, parsed)
    print(f'Skoki: odczytane grupy: {len(parsed)}.')
    if 'jump' in data and merged == existing:
        return
    groups = sorted(merged.keys() | existing.keys())
    edits = [key for key in groups if merged.get(key) != existing.get(key)]
    notes = [{'text': f'{d} · {city} · {comp}: {existing.get((d, city, comp), "brak")} → {merged.get((d, city, comp), "brak")}'}
             for d, city, comp in edits[:15]]
    data.update(jump=['|'.join((*key, merged[key])) for key in sorted(merged)],
                checked=now, changed=now if edits else None, status='ok', changes=notes)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--jump-html', '--html', type=Path, help='Do testów: lokalna kopia tabeli skoków.')
    cli.add_argument('--alpine-html', type=Path, help='Do testów: lokalna kopia tabeli alpejskiej.')
    cli.add_argument('--skip-alpine', action='store_true', help='Nie uruchamiaj aktualizacji alpejskiej.')
    cli.add_argument('--manual', type=Path, default=ROOT / 'godziny-alpejskie.json')
    cli.add_argument('--output', type=Path, default=ROOT / 'strona' / 'dane.json')
    args = cli.parse_args()
    output = args.output
    try:
        data = json.loads(output.read_text(encoding='utf-8')) if output.exists() else {}
        if not isinstance(data, dict):
            raise ValueError('dane.json nie jest obiektem JSON.')
    except (OSError, ValueError) as error:
        print(f'Nie zmieniono pliku: {error}', file=sys.stderr)
        return 1
    previous = dict(data)
    failures = 0
    now = datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')
    if args.jump_html or os.environ.get('AKTUALIZACJA_SKOKOW') == 'tak':
        try:
            html = args.jump_html.read_text(encoding='utf-8') if args.jump_html else download()
            update_jump(data, html, now)
        except (OSError, ValueError, AttributeError, TypeError, KeyError) as error:
            print(f'Skoki: ostatnie dane skoków zostają bez zmian. {error}', file=sys.stderr)
            failures += 1
    else:
        print('Skoki wyłączone. Włącz dopiero po zgodzie redakcji.')
    if not args.skip_alpine:
        try:
            html = args.alpine_html.read_text(encoding='utf-8') if args.alpine_html else alpejskie.download()
            failures += alpejskie.update(data, html, args.manual, now)
        except (OSError, ValueError, AttributeError, TypeError, KeyError) as error:
            print(f'Alpejskie: ostatnie dane alpejskie zostają bez zmian. {error}', file=sys.stderr)
            failures += 1
    if data != previous:
        temp = output.with_suffix('.json.tmp')
        try:
            temp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
            temp.replace(output)
        except OSError as error:
            print(f'Nie zapisano nowego pliku: {error}', file=sys.stderr)
            return 1
        print(f'Zapisano {output.name}.')
    else:
        print('Bez zmian. Nie zapisuję pliku.')
    return int(failures > 0)


if __name__ == '__main__':
    sys.exit(main())
