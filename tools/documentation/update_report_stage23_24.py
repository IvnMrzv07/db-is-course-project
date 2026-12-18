"""Точкове доповнення звіту результатами етапів 22–24 (18.12.2026).

    python -X utf8 tools/documentation/update_report_stage23_24.py
    python -X utf8 tools/documentation/finalize_report_layout.py --pdf artifacts/report-final.pdf

Чому не restructure_final_report.py: коміт c2ebf57 доповнив DOCX напряму (+59 абзаців у розділах 3–6),
а генератор цих правок не містить, тож його запуск стер би їх. Скрипт працює з поточним DOCX:
1) робить копію artifacts/report-before-stage23-24.docx (якщо її ще немає);
2) зливає таблиці, які попередня верстка поділила абзацом «Продовження таблиці X.Y»;
3) змінює й додає абзаци, рядки таблиць і рисунок, знаходячи місця за початком тексту;
4) відновлює порожні рядки навколо заголовків, таблиць і рисунків тими самими правилами, що й генератор;
5) нормалізує тире (лише U+2013, «--» лишається в прапорцях CLI) і пробіли в розрядах чисел.
Скрипт завжди починає з копії, тому повторний запуск дає той самий результат.
"""
from __future__ import annotations

import copy
import re
import shutil
import sys
from pathlib import Path

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools' / 'documentation'))
DOCX = ROOT / 'Звіт з курсової роботи Кіберспортивні турніри та гравці.docx'
BACKUP = ROOT / 'artifacts' / 'report-before-stage23-24.docx'
FIGURE = ROOT / 'docs' / 'coursework' / 'stages' / 'final-report' / 'ui' / 'demo-ops-panel.png'
MARKER = 'REPLAY_DEFER_LIMIT'

DASHES = re.compile('[—⸺⸻]|-{2,}')
CLI_FLAG = re.compile(r'(?<![\w\-–′])(?:–|-{2,})(?=[a-zA-Z][a-zA-Z0-9-]*)')
DIGITS = re.compile(r'(?<=\d) (?=\d{3}(?!\d))')


def loose(text: str) -> re.Pattern:
    """Шаблон, у якому звичайний пробіл збігається і з нерозривним (розряди чисел, «65 %»)."""
    return re.compile(''.join('[ \u00a0\u202f]' if ch == ' ' else re.escape(ch) for ch in text))


def text_of(el) -> str:
    return ''.join(t.text or '' for t in el.iter(qn('w:t')))


def style_of(el) -> str:
    s = el.find(qn('w:pPr') + '/' + qn('w:pStyle'))
    value = s.get(qn('w:val')) if s is not None else ''
    # генератор писав ідентифікатори '1' і '2', після збереження у Word вони стали Heading1 і Heading2
    return {'Heading1': '1', 'Heading2': '2'}.get(value, value)


class Report:
    def __init__(self, path: Path):
        self.doc = Document(path)
        self.body = self.doc.element.body

    def children(self):
        return [c for c in self.body.iterchildren() if c.tag in (qn('w:p'), qn('w:tbl'))]

    def find(self, prefix: str, start: str | None = None):
        """Перший абзац, що починається з prefix (після абзацу start, якщо задано)."""
        items = self.children()
        if start is not None:
            items = items[items.index(self.find(start)):]
        for el in items:
            if el.tag == qn('w:p') and loose(prefix).match(text_of(el)):
                return el
        raise LookupError(prefix)

    @staticmethod
    def set_text(p, text: str):
        runs = p.findall(qn('w:r'))
        rpr = runs[0].find(qn('w:rPr')) if runs else None
        for child in list(p):
            if child.tag != qn('w:pPr'):
                p.remove(child)
        r = OxmlElement('w:r')
        if rpr is not None:
            r.append(copy.deepcopy(rpr))
        t = OxmlElement('w:t')
        t.set('{http://www.w3.org/XML/1998/namespace}space', 'preserve')
        t.text = text
        r.append(t)
        p.append(r)

    def replace(self, prefix: str, old: str, new: str, start: str | None = None):
        p = self.find(prefix, start)
        text = text_of(p)
        found = loose(old).search(text)
        if not found:
            raise LookupError(f'{prefix!r}: немає {old!r}')
        self.set_text(p, text[:found.start()] + new + text[found.end():])
        return p

    def after(self, anchor, *texts):
        """Нові звичайні абзаци з форматуванням абзацу-зразка anchor, одразу після нього."""
        ref = anchor
        for text in texts:
            p = copy.deepcopy(anchor)
            self.set_text(p, text)
            ref.addnext(p)
            ref = p
        return ref

    def table_after_caption(self, caption_prefix: str):
        el = self.find(caption_prefix).getnext()
        while el.tag != qn('w:tbl'):
            el = el.getnext()
        return el

    @staticmethod
    def rows(tbl):
        return tbl.findall(qn('w:tr'))

    @staticmethod
    def set_row(tr, values):
        for tc, value in zip(tr.findall(qn('w:tc')), values):
            if value is None:
                continue
            paras = tc.findall(qn('w:p'))
            for extra in paras[1:]:
                tc.remove(extra)
            Report.set_text(paras[0], value)

    def row_where(self, tbl, first_cell: str):
        for tr in self.rows(tbl):
            cell = tr.find(qn('w:tc'))
            if text_of(cell).replace('​', '') == first_cell:
                return tr
        raise LookupError(first_cell)

    def add_row(self, tbl, values, like=None):
        like = like if like is not None else self.rows(tbl)[-1]
        tr = copy.deepcopy(like)
        self.set_row(tr, values)
        like.addnext(tr)
        return tr

    # ------------------------------------------------------------------ верстка
    def merge_continued_tables(self) -> int:
        merged = 0
        for p in [c for c in self.children() if c.tag == qn('w:p') and text_of(c).startswith('Продовження таблиці')]:
            first, second = p.getprevious(), p.getnext()
            if first is None or second is None or first.tag != qn('w:tbl') or second.tag != qn('w:tbl'):
                continue
            for tr in self.rows(second)[1:]:  # перший рядок другої частини – повтор шапки
                first.append(tr)
            self.body.remove(p)
            self.body.remove(second)
            merged += 1
        return merged

    def picture_after(self, anchor, path: Path, caption: str, like_image, like_caption, width_cm=16.0):
        holder = self.doc.add_paragraph()
        holder.add_run().add_picture(str(path), width=Cm(width_cm))
        img = holder._p
        ppr = like_image.find(qn('w:pPr'))
        if ppr is not None:
            img.insert(0, copy.deepcopy(ppr))
        cap = copy.deepcopy(like_caption)
        self.set_text(cap, caption)
        anchor.addnext(img)
        img.addnext(cap)
        return cap


def kind(el) -> str:
    if el.tag == qn('w:tbl'):
        return 'tbl'
    style = style_of(el)
    if style in ('1', '2'):
        return 'h' + style
    text = text_of(el)
    if el.xpath('.//a:blip') and not text.strip():
        return 'img'
    if re.match(r'^Рисунок [\dА]+\.\d+ – ', text):
        return 'fcap'
    if re.match(r'^Таблиця [\dА]+\.\d+ – ', text):
        return 'tcap'
    if not text.strip() and not el.xpath('.//w:sectPr|.//w:fldChar|.//w:instrText|.//m:oMath|.//w:br[@w:type="page"]'):
        return 'empty'
    return 'p'


GAP_BEFORE = {'h2', 'tcap', 'img'}
GAP_AFTER = {'h1', 'h2', 'tbl', 'fcap'}


def blank_paragraph(keep_next: bool):
    el = OxmlElement('w:p')
    ppr = OxmlElement('w:pPr')
    if keep_next:
        ppr.append(OxmlElement('w:keepNext'))
    sp = OxmlElement('w:spacing')
    sp.set(qn('w:before'), '0'); sp.set(qn('w:after'), '0')
    sp.set(qn('w:line'), '360'); sp.set(qn('w:lineRule'), 'auto')
    ppr.append(sp)
    ind = OxmlElement('w:ind'); ind.set(qn('w:firstLine'), '0'); ppr.append(ind)
    rpr = OxmlElement('w:rPr')
    fonts = OxmlElement('w:rFonts')
    for a in ('w:ascii', 'w:hAnsi', 'w:cs'):
        fonts.set(qn(a), 'Times New Roman')
    rpr.append(fonts)
    for tag in ('w:sz', 'w:szCs'):
        sz = OxmlElement(tag); sz.set(qn('w:val'), '28'); rpr.append(sz)
    ppr.append(rpr)
    el.append(ppr)
    return el


def blank_lines(report: Report) -> tuple[int, int]:
    """Рівно один порожній рядок там, де його вимагають правила генератора; зайві підряд прибираються."""
    items = report.children()
    start = next(i for i, c in enumerate(items) if kind(c) == 'h1')
    landscape = set()
    for i, c in enumerate(items):  # альбомний рисунок 3.1 стоїть сам на сторінці
        if kind(c) == 'fcap' and text_of(c).startswith('Рисунок 3.1 –'):
            landscape |= {id(c), id(items[i - 1])}
    removed = 0
    for a, b in zip(items[start:], items[start + 1:]):
        if kind(a) == 'empty' and kind(b) == 'empty' and a.getparent() is not None:
            report.body.remove(a); removed += 1
    items = report.children()
    added = 0
    for a, b in zip(items[start:], items[start + 1:]):
        ka, kb = kind(a), kind(b)
        if ka not in GAP_AFTER and kb not in GAP_BEFORE:
            continue
        if 'empty' in (ka, kb) or kb == 'h1' or id(a) in landscape or id(b) in landscape:
            continue
        if (ka, kb) in (('img', 'fcap'), ('tcap', 'tbl')):
            continue  # підпис впритул
        a.addnext(blank_paragraph(keep_next=ka in ('h1', 'h2')))
        added += 1
    return added, removed


def normalize_text(body) -> None:
    for t in body.iter(qn('w:t')):
        if not t.text:
            continue
        text = t.text
        if DASHES.search(text) or '–' in text:
            text = DASHES.sub('–', CLI_FLAG.sub('\0', text)).replace('\0', '--')
        t.text = DIGITS.sub(' ', text)


# ====================================================================== зміст правок
def apply(r: Report, n: dict) -> None:
    # ---------------- 4.2 генератор, відкладення, purge, стеля генератора
    r.replace('Оператор задає ціль від 10 до 100 000',
              'Коли черговий запис спрямовано на заповнений напрям, генерація чекає звільнення місця.',
              'Частини пакета для шарда, у якого вичерпано ліміт, генератор не чекає. Вони отримують у outbox '
              'стан deferred, де зберігаються лише номери записів, а решта пакета йде на інші шарди.')
    p = r.find('Диспетчер обмежує кількість документів у доставці до 2 500')
    r.after(p, 'Відкладені частини не входять у бюджети завдання і системи, їх рахує поле parked_docs. '
               'На кожному циклі диспетчер напряму переводить deferred у ready, щойно в шарді звільняється місце. '
               'Загальний обсяг відкладеного обмежує REPLAY_DEFER_LIMIT (1 000 000 документів). Панель «Черги та '
               'доступність» показує його в колонці «Відкладено» і додає сповіщення про відкладення. 18 грудня 2026 року '
               'при цілі 600 док/с і зупиненому shard3-rs два інші шарди понад 90 с записували від 156 до 232 док/с.')
    p = r.find('Для навантажувальних дослідів генератор LoadSnapshot')
    r.after(p, 'Стеля 20 000 000 документів стосується лише навантажувального сценарію. Публічний корпус має '
               '100 000 документів, і саме на ньому працюють пошук, статистика та map-reduce. Команда purge '
               'зменшує лічильник у базі квитанцій того шарда, якому належить кожен видалений ID. Кожна його транзакція '
               'охоплює документи лише одного шарда разом із лічильником цього шарда, тож 18 грудня 915 043 навантажувальні '
               'документи видалено без розподілених транзакцій. Спільна транзакція на три шарди під навантаженням '
               'перевищувала ліміт часу. Якщо лічильники все ж розійшлися з даними, python -m content_service.manage recount-load --yes перераховує load-cs '
               'у всіх базах за фактом.')

    # ---------------- 4.4 фільтри корпусу і статистики
    r.replace('MongoDB виконує читання за UUID', 'точної назви команди чи турніру та діапазону дат',
              'назви команди за частиною слова без урахування регістру, назви турніру, діапазону дат і '
              'сортування від нових або від старих записів')
    p = r.find('Вкладка «Статистика» також має сторінки турнірів і команд')
    r.after(p, 'Таблиця гравців на вкладці «Статистика» має поле мінімальної кількості карт (min_maps), сортування '
               f'за обраним показником в обидва боки і вибір 20, 50 або 100 рядків. {n["stats"]} Ті самі параметри '
               'приймає GET /api/v1/distributed/map-reduce, тому aggregate і mapReduce повертають однакові рядки '
               f'і з фільтром. {n["stats_mr"]}')

    # ---------------- 4.6 пошук: дати, точна кількість, резервна відповідь з кешу
    r.replace('Вкладка «Повнотекстовий пошук» (рис. 4.9)',
              'фільтри корпусу, типу документа й карти та прапорець виключення синтетичних записів.',
              'фільтри корпусу, типу документа, карти і діапазону дат «Від» і «До». Кількість збігів рахується '
              'точно (track_total_hits: true).')
    p = r.find('Ключ має вигляд cs:search:v2:<покоління>')
    r.after(p, 'Крім звичайного кешу, RedisSearchState зберігає останній успішний результат кожного запиту під '
               'ключем cs:search:v2:last:<sha256> на 24 год. Якщо Elasticsearch не відповідає, API віддає цей '
               'результат з ознаками degraded і stale: true, а інтерфейс попереджає, що дані можуть бути застарілими. '
               'Для запиту, якого немає в кеші, API повертає HTTP 503, і інтерфейс переходить на буквальний пошук MongoDB. '
               f'{n["search"]}')

    # ---------------- 5.1 тести
    p = r.find('Після репетиції додано перевірки глибокої пагінації')
    r.after(p, 'Для змін від 18 грудня додано тести відкладення частин заповненого шарда, перерахунку лічильників '
               'після purge, фільтрів пошуку, корпусу і статистики, резервної відповіді з кешу та модуля ops_control '
               '(tests/test_defense_filters.py, tests/test_ops_control.py, живий тест '
               'test_full_destination_defers_its_parts_and_the_others_keep_writing). '
               f'{n["pytest"]}')

    # ---------------- табл. 5.2 ризики
    tbl = r.table_after_caption('Таблиця 5.2 –')
    r.set_row(r.row_where(tbl, 'PRIMARY шарда'), [None, None, None, None, f'14.12.2026, вибори за 12,8 с; {n["primary_row"]}'])
    r.set_row(r.row_where(tbl, 'Воркери'), [None, None, None,
              'до 25 с на завершення за SIGTERM, канали брокера закриваються раніше за з’єднання, повторна доставка і квитанції',
              f'тести воркерів, підрозділ 5.5; {n["worker_row"]}'])
    r.set_row(r.row_where(tbl, 'Elasticsearch'), [None, None,
              'частково; повторний запит отримує останній результат із Redis (stale), новий – HTTP 503 і буквальний режим MongoDB',
              None, f'17.12.2026, 636 збігів у MongoDB; {n["es_row"]}'])
    r.set_row(r.row_where(tbl, 'Redis'), [None, None, None, None, f'17.12.2026, 636 збігів без кешу; {n["redis_row"]}'])
    r.set_row(r.row_where(tbl, 'Черга імпорту'), [None, None,
              'частини для заповненого шарда відкладаються (deferred), інші шарди пишуть далі, читання працює',
              'ліміти завдання, напряму та системи, REPLAY_DEFER_LIMIT, вивантаження на диск', None])

    # ---------------- 5.5 validate і 30 с на зупинку mongod
    p = r.find('Після кожного досліду з навантаженням ми звіряли записане')
    r.after(p, 'Під записом mongod не встигав завершитися за 10 с, які Docker дає за замовчуванням, і отримував '
               'SIGKILL з кодом 137. Тому панель демонстрації зупиняє члени шарда з паузою 30 с. Після примусової '
               'зупинки швидкий лічильник WiredTiger відставав від даних, і map-reduce document_types показував 99 972 '
               'документи замість 100 000. Тепер verify_isolation.py і панель після повернення шарда виконують validate '
               'на кожному члені, а сценарій наприкінці звіряє суму document_types з очікуваними 100 000.')

    # ---------------- 5.6 панель демонстрації відмов
    cap56 = r.find('Рисунок 5.6 –')
    last = r.find('У недоступному напрямі 1 066 документів', 'Рисунок 5.6 –')
    p = r.after(last,
                'Для захисту додано знімний модуль ops_control. Це окремий сервіс FastAPI, який через /var/run/docker.sock '
                'зупиняє і запускає лише компоненти з білого списку. До нього входять три шарди, поточний PRIMARY shard2-rs, '
                'Redis, Elasticsearch, RabbitMQ і content_worker. Основні сервіси доступу до сокета не мають. Модуль '
                'підключає оверлей deploy/docker-compose.demo-ops.yml, а панель DemoOpsPanel.tsx збірка підтягує '
                'через import.meta.glob, тож без цього файла інтерфейс теж збирається. Якщо сервісу немає, nginx '
                'відповідає {"enabled": false}, і панель не показується.',
                'Кнопка «Зафіксувати базу (До)» запам’ятовує лічильники, а таблиця «Було → Зараз» показує для кожного '
                'шарда різницю записаних документів, темп, очікування, відкладене й вивантажене (рис. 5.7). Дії «На диск», '
                '«Розподілити на інші шарди» і «Повернути в чергу» повторюють виклик, доки в шарді лишаються пакети. '
                'Кнопка «Прибрати непотрібні копії» видаляє файли /spill і записи overflow, на які вже не посилається '
                'жодна частина.')
    p = r.after(p, n['rehearsal'])
    if FIGURE.exists():
        r.picture_after(p, FIGURE, 'Рисунок 5.7 – Панель «Демонстрація відмов» під час зупинки shard3-rs',
                        cap56.getprevious(), cap56, width_cm=n.get('figure_width', 16.0))

    # ---------------- висновки
    r.replace('У курсовій роботі створено розподілену систему', 'з темпом від 10 до 100 000 док/с або без обмеження.',
              'з темпом від 10 до 100 000 док/с або без обмеження. Стеля одного навантажувального завдання становить '
              '20 000 000 документів, а публічний корпус для пошуку й аналітики має 100 000.')
    r.replace('Під час захисту варто одночасно показати приріст',
              'Під час захисту варто одночасно показати приріст лічильників доступних шардів',
              'Для захисту підготовлено панель «Демонстрація відмов», яка однією кнопкою вимикає шард, поточний '
              'PRIMARY, Redis, Elasticsearch, RabbitMQ або воркер і показує різницю лічильників «Було → Зараз». '
              'Варто одночасно показати приріст лічильників доступних шардів')
    p = r.find('Для захисту підготовлено панель «Демонстрація відмов»')
    r.after(p, 'Аудит вимог 18 грудня 2026 року закрив останні розбіжності. Заповнений шард більше не зупиняє '
               'генератор, бо його частини відкладаються. Команда purge правильно зменшує лічильники шардів. Фільтри '
               'пошуку, корпусу і статистики відповідають методичним вказівкам, а пошук за недоступного Elasticsearch '
               f'віддає останній результат із Redis. {n["conclusion"]}')

    # ---------------- додаток А
    tbl = r.table_after_caption('Таблиця А.1 –')
    last = r.rows(tbl)[-1]
    r.add_row(tbl, ['18.12.2026', 'етапи 23–24: відкладення частин, виправлений purge, нові фільтри, резервний кеш '
                    'пошуку, панель демонстрації відмов, генеральна репетиція через інтерфейс'], like=last)
    r.add_row(tbl, ['17.12.2026', 'етап 22: окремі черги й бази квитанцій для кожного шарда, replay-rs, контроль '
                    'переповнення, перевірки ізоляції на стенді 3×3'], like=last)
    r.replace('А.6 Результати етапів 15′–21', '15′–21', '15′–24', start='Таблиця А.1 –')  # не рядок змісту
    r.replace('Етапи 15′–21 виконано на стенді', 'Етапи 15′–21 виконано на стенді cs-sharded-replicated у грудні 2026 року.',
              'Етапи 15′–24 виконано на стенді cs-sharded-replicated у грудні 2026 року.')
    p = r.find('Етап 21 зібрав ризики в табл. 5.2')
    r.after(p,
            'Етап 22 (17 грудня) розділив запис за шардами. Ingestion ділить пакет за власником діапазону хешу, кожен '
            'шард має свою чергу corpus.store.<шард>, базу квитанцій і outbox, а стан імпорту зберігає окремий набір '
            'реплік replay-rs. Запобіжники, затримки з розкидом і дії з переповненням описано в підрозділах 4.2 і 5.5.',
            'Етап 23 (18 грудня) усунув розбіжності, знайдені під час звірки з методичними вказівками. Додано відкладення '
            'частин (deferred), purge і recount-load, автоматичний validate, фільтри дат, команди, сортування і min_maps, '
            'точну кількість збігів пошуку та резервну відповідь із Redis. Етап 24 додав знімну панель демонстрації '
            'відмов ops_control, яку видаляють разом із трьома файлами без змін в основних сервісах.')


def main() -> int:
    import json
    numbers = json.loads((ROOT / 'artifacts' / 'report-stage23-24-numbers.json').read_text(encoding='utf-8'))
    if not BACKUP.exists():
        shutil.copy2(DOCX, BACKUP)
    report = Report(BACKUP)
    if MARKER in ''.join(text_of(p) for p in report.children() if p.tag == qn('w:p')):
        print('копія artifacts/report-before-stage23-24.docx уже містить правки; поверніть оригінал')
        return 1
    merged = report.merge_continued_tables()
    apply(report, numbers)
    added, removed = blank_lines(report)
    normalize_text(report.body)
    report.doc.save(DOCX)
    print(json.dumps({'merged_tables': merged, 'blank_added': added, 'blank_removed': removed}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
