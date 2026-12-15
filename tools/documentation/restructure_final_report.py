"""Перебудова звіту DOCX за 9 розділами методичних вказівок (Кроки 12–14).

Джерело – архівна копія в docs/coursework/archive/ (повторний запуск дає той самий
результат). Скрипт переставляє наявні абзаци, таблиці й рисунки, виправляє застарілі
формулювання, додає нові підрозділи, таблиці, знімки UI та графіки і пише звіт у корінь.
Оформлення – за скілом dstu-docx: зразки абзаців беруться з самого документа.

    python -X utf8 tools/documentation/restructure_final_report.py
"""
from __future__ import annotations

import copy
import glob
import json
import re
from pathlib import Path

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm
from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
SRC = next(Path(p) for p in glob.glob(str(ROOT / 'docs/coursework/archive/*.docx')) if 'до впорядкування' in p)
OUT = ROOT / 'Звіт з курсової роботи Кіберспортивні турніри та гравці.docx'
UI = ROOT / 'docs/coursework/stages/final-report/ui'
FR = ROOT / 'docs/coursework/stages/final-report'
CROPS = FR / 'report-img'
DIAG = ROOT / 'docs/diagrams/images'
REH = json.loads((ROOT / 'docs/coursework/stages/final-defense/rehearsal.json').read_text(encoding='utf-8'))


def num(value, digits=1):
    """Число українською: кома як десятковий знак, пробіл між розрядами."""
    text = f'{value:,.{digits}f}' if isinstance(value, float) and digits else f'{round(value):,}'
    return text.replace(',', ' ').replace('.', ',')


_pf, _so, _v = REH['primary_failover'], REH['shard_outage'], REH['verify']
REHEARSAL = {
    'primary': f'вибори за 7,62 с (cs-replicated); 14.12.2026 під записом: новий PRIMARY за {num(_pf["election_s"])} с, '
               f'старий повернувся SECONDARY',
    'shard': f'14.12.2026: шард 3 зупинено на {num(_so["stopped_seconds"], 0)} с, запис відновився за '
             f'{num(_so["write_resumed_after_start_s"])} с після старту; verify: {num(_v["confirmed"], 0)} ID, відсутніх {_v["missing"]}',
}

DASHES = re.compile('[—⸺⸻]|-{2,}')
# Прапорець командного рядка: тире або дефіси одразу перед латинським словом, а перед ними не буква,
# не цифра, не дефіс і не штрих (тоді «10–100», «shard1a–c», «15′–21» лишаються діапазонами).
CLI_FLAG = re.compile(r'(?<![\w\-–′])(?:–|-{2,})(?=[a-zA-Z][a-zA-Z0-9-]*)')


def normalize_dashes(root):
    """Лише середнє тире U+2013: довге U+2014, U+2E3A, U+2E3B і подвійний дефіс замінюються на нього.

    Виняток – прапорці CLI (--yes, --apply, --no-cache-dir): у командах вони пишуться з двома дефісами.
    """
    for t in root.iter(qn('w:t')):
        if t.text and (DASHES.search(t.text) or '–' in t.text):
            text = CLI_FLAG.sub('\0', t.text)
            t.text = DASHES.sub('–', text).replace('\0', '--')


doc = Document(SRC)
body = doc.element.body
normalize_dashes(body)
P = list(doc.paragraphs)
T = list(doc.tables)
assert P[86].text.startswith('1 ВСТУП') and P[488].text.startswith('21 ВИСНОВКИ'), 'неочікуване джерело'

# Зразки форматування з самого документа.
TPL = {k: copy.deepcopy(P[i]._p) for k, i in dict(
    h1=86, h2=93, text=87, tcap=111, img=137, fcap=138, code=317, item=180).items()}
seq: list = []


# ================================================================ перенумерація за ДСТУ 3008:2015
# ВСТУП і ВИСНОВКИ не нумеруються (п. 7.1.18), тому розділи 3–8 стають 2–7. Тексти нижче пишуться в
# старій нумерації, а один прохід у кінці переводить заголовки, підписи й посилання в нову.
SEC_MAP = {3: 2, 4: 3, 5: 4, 6: 5, 7: 6, 8: 7}
_NUM = r'\d+(?:\.\d+)*'
_KW = r'(?:[Рр]исун\w*|рис\.|[Тт]аблиц\w*|табл\.|[Пп]ідрозділ\w*|[Рр]озділ\w*)'
_REF = re.compile(rf'(?P<kw>{_KW})(?P<sp>\s+)(?P<nums>{_NUM}(?:(?:\s*[,–-]\s*|\s+(?:і|та|або)\s+){_NUM})*)(?!\s*методичн)')


def _shift(n: str) -> str:
    head, _, rest = n.partition('.')
    return str(SEC_MAP.get(int(head), int(head))) + ('.' + rest if rest else '')


def renum_refs(text: str) -> str:
    """«рис. 5.4», «таблиці 6.1 і 6.2», «у розділі 7» -> нова нумерація; «розділи 8 і 15» (історія) не чіпаємо."""
    def sub(m):
        nums = re.findall(_NUM, m.group('nums'))
        if any(not 1 <= int(x.split('.')[0]) <= 9 for x in nums):
            return m.group(0)
        return m.group('kw') + m.group('sp') + re.sub(_NUM, lambda k: _shift(k.group(0)), m.group('nums'))
    return _REF.sub(sub, text)


def renum_bare(text: str) -> str:
    """Стовпчик «Розділ звіту» таблиці 1.1: голі номери «3.1–3.3», «4.1, А.2»."""
    return re.sub(r'(?<![\d.А])\d+(?:\.\d+)*',
                  lambda k: _shift(k.group(0)) if 1 <= int(k.group(0).split('.')[0]) <= 9 else k.group(0), text)


# ================================================================ перелік джерел посилання (п. 5.5, 7.11.3)
SEEN = '(дата звернення: 15.12.2026)'
REFS = {
    'method': 'Методичні вказівки до виконання курсової роботи з баз даних та інформаційних систем. Тема: проєктування '
              'та розробка розподіленої високонавантаженої системи збору, збереження, повнотекстового пошуку та '
              'моніторингу інформації. 2026. 22 с.',
    'dstu': 'ДСТУ 3008:2015. Інформація та документація. Звіти у сфері науки і техніки. Структура та правила '
            'оформлювання. [Чинний від 2017-07-01]. Вид. офіц. Київ : ДП «УкрНДНЦ», 2016.',
    'kaggle': f'Counter-Strike Pro Matches : набір даних / ektarr. Kaggle. URL: '
              f'https://www.kaggle.com/datasets/ektarr/counter-strike-pro-matches {SEEN}.',
    'mongo_shard': f'Sharding. MongoDB Manual. URL: https://www.mongodb.com/docs/manual/sharding/ {SEEN}.',
    'mongo_repl': f'Replication. MongoDB Manual. URL: https://www.mongodb.com/docs/manual/replication/ {SEEN}.',
    'mongo_tx': f'Transactions. MongoDB Manual. URL: https://www.mongodb.com/docs/manual/core/transactions/ {SEEN}.',
    'rabbit': f'Consumer Acknowledgements and Publisher Confirms. RabbitMQ Documentation. URL: '
              f'https://www.rabbitmq.com/docs/confirms {SEEN}.',
    'es': f'Elasticsearch Guide [8.15]. Elastic. URL: '
          f'https://www.elastic.co/guide/en/elasticsearch/reference/8.15/index.html {SEEN}.',
    'redis': f'Redis Documentation. Redis Ltd. URL: https://redis.io/docs/latest/ {SEEN}.',
    'beanie': f'Beanie: asynchronous Python ODM for MongoDB. URL: https://beanie-odm.dev/ {SEEN}.',
}
# Перша згадка після вступу: посилання [n] ставиться перед крапкою речення, де трапився якір.
CITE_AT = [('kaggle', 'Kaggle'), ('mongo_shard', 'Балансувальник MongoDB 7'), ('mongo_repl', 'secondaryPreferred'),
           ('rabbit', 'публікує команду в RabbitMQ з підтвердженням'), ('es', 'Повнотекстовий пошук виконує Elasticsearch'),
           ('redis', 'Перед Elasticsearch стоїть кеш Redis'), ('mongo_tx', 'ClientSession.with_transaction'),
           ('beanie', 'ODM Beanie')]
MATH_NS = '{http://schemas.openxmlformats.org/officeDocument/2006/math}'


# ================================================================ допоміжні функції
def _clear(p_el):
    for child in list(p_el):
        if child.tag != qn('w:pPr'):
            p_el.remove(child)


def _run(p_el, text, rpr=None):
    r = OxmlElement('w:r')
    if rpr is not None:
        r.append(copy.deepcopy(rpr))
    t = OxmlElement('w:t')
    t.text = text
    t.set(qn('xml:space'), 'preserve')
    r.append(t)
    p_el.append(r)


def set_text(p_el, text):
    rpr = next(iter(p_el.xpath('./w:r/w:rPr')), None)
    rpr = copy.deepcopy(rpr) if rpr is not None else None
    _clear(p_el)
    _run(p_el, text, rpr)


def new(kind, text=''):
    el = copy.deepcopy(TPL[kind])
    rpr = next(iter(el.xpath('./w:r/w:rPr')), None)
    rpr = copy.deepcopy(rpr) if rpr is not None else None
    _clear(el)
    if text:
        _run(el, text, rpr)
    return el


def add(el):
    seq.append(el)
    return el


USED: set[int] = set()


def normalize(el):
    """Абзаци пізніх розділів мали власний шрифт і відступи: приводимо їх до зразків."""
    if el.pPr is not None and el.pPr.find(qn('w:pStyle')) is not None:
        return  # заголовки й списки лишаються як є
    txt = ''.join(el.itertext())
    if el.xpath('.//a:blip'):
        kind = 'img'
    elif re.match(r'^(Рисунок|Таблиця) ', txt):
        kind = 'fcap' if txt.startswith('Рисунок') else 'tcap'
    else:
        kind = 'text'
    if el.pPr is not None:
        el.remove(el.pPr)
    el.insert(0, copy.deepcopy(TPL[kind].pPr))
    if kind != 'img':
        for rpr in el.xpath('./w:r/w:rPr'):
            for tag in ('w:sz', 'w:szCs', 'w:rFonts'):
                for x in rpr.findall(qn(tag)):
                    rpr.remove(x)


def old(i, text=None, subs=()):
    assert i not in USED, f'P{i} використано двічі'
    USED.add(i)
    el = P[i]._p
    if 451 <= i <= 489:
        normalize(el)
    if text is not None:
        set_text(el, text)
    elif subs:
        cur = P[i].text
        for a, b in subs:
            assert a in cur, f'P{i}: немає «{a}»'
            cur = cur.replace(a, b)
        set_text(el, cur)
    return add(el)


def olds(a, b):
    for i in range(a, b + 1):
        old(i)


def h1(text):
    add(new('h1', text))


def h2(text):
    add(new('h2', text))


def para(*texts):
    for t in texts:
        add(new('text', t))


def items(*texts):
    for t in texts:
        el = new('item', t)
        el.xpath('./w:pPr/w:numPr/w:numId')[0].set(qn('w:val'), '5')  # маркер «–»
        add(el)


def code(*lines):
    for line in lines:
        add(new('code', line))


def tcap(text):
    add(new('tcap', text))


def fcap(text):
    add(new('fcap', text))


def crop(src: Path, top_px: int) -> Path:
    CROPS.mkdir(parents=True, exist_ok=True)
    dst = CROPS / src.name
    with Image.open(src) as im:
        im.crop((0, 0, im.width, min(top_px, im.height))).save(dst)
    return dst


def picture(path: Path, max_h_cm=21.0):
    with Image.open(path) as im:
        w, h = im.size
    width = min(16.0, max_h_cm * w / h)
    p = doc.add_paragraph()
    p.add_run().add_picture(str(path), width=Cm(width))
    el = p._p
    el.remove(el.pPr) if el.pPr is not None else None
    el.insert(0, copy.deepcopy(TPL['img'].pPr))
    add(el)


def figure(path, caption, max_h_cm=21.0):
    picture(path, max_h_cm)
    fcap(caption)


def table(header, rows, weights, small=False, bare_numbers=False):
    if bare_numbers:
        rows = [[*r[:-1], renum_bare(r[-1])] for r in rows]
    tbl = doc.add_table(rows=1 + len(rows), cols=len(header))
    t = tbl._tbl
    t.remove(t.tblPr)
    t.insert(0, copy.deepcopy(T[2]._tbl.tblPr))
    total = 9071
    widths = [round(total * w / sum(weights)) for w in weights]
    grid = t.tblGrid
    for gc, w in zip(grid.findall(qn('w:gridCol')), widths):
        gc.set(qn('w:w'), str(w))
    size = '20' if small else '24'
    for r_i, values in enumerate([header] + rows):
        row = tbl.rows[r_i]
        if r_i == 0:
            trpr = row._tr.get_or_add_trPr()
            trpr.append(OxmlElement('w:tblHeader'))
        for c_i, value in enumerate(values):
            cell = row.cells[c_i]
            tcpr = cell._tc.get_or_add_tcPr()
            tcw = tcpr.find(qn('w:tcW'))
            if tcw is None:
                tcw = OxmlElement('w:tcW')
                tcpr.append(tcw)
            tcw.set(qn('w:w'), str(widths[c_i]))
            tcw.set(qn('w:type'), 'dxa')
            p = cell.paragraphs[0]._p
            ppr = OxmlElement('w:pPr')
            sp = OxmlElement('w:spacing')
            sp.set(qn('w:after'), '0')
            sp.set(qn('w:line'), '240')
            sp.set(qn('w:lineRule'), 'auto')
            ppr.append(sp)
            if r_i == 0:
                jc = OxmlElement('w:jc')
                jc.set(qn('w:val'), 'center')
                ppr.append(jc)
            p.insert(0, ppr)
            rpr = OxmlElement('w:rPr')
            if r_i == 0:
                rpr.append(OxmlElement('w:b'))
            sz = OxmlElement('w:sz')
            sz.set(qn('w:val'), size)
            rpr.append(sz)
            _run(p, str(value), rpr)
    add(t)



def retext(i, subs):
    """Заміна в окремих w:t без очищення абзацу: зберігає вбудовані формули OMML."""
    assert i not in USED, f'P{i} використано двічі'
    USED.add(i)
    el = P[i]._p
    for a, b in subs:
        for t in el.iter(qn('w:t')):
            if t.text and a in t.text:
                t.text = t.text.replace(a, b, 1)
                break
        else:
            raise AssertionError(f'P{i}: немає «{a}»')
    return add(el)


def _tab_stop(tabs, kind, pos):
    tab = OxmlElement('w:tab')
    tab.set(qn('w:val'), kind)
    tab.set(qn('w:pos'), str(pos))
    tabs.append(tab)


def formula(src_p, number):
    """Формула окремим рядком посередині, номер у круглих дужках праворуч (п. 7.10.1, 7.10.4)."""
    el = new('text')
    ppr = el.pPr
    for tag in ('w:ind', 'w:jc', 'w:spacing', 'w:tabs'):
        for x in ppr.findall(qn(tag)):
            ppr.remove(x)
    tabs = OxmlElement('w:tabs')
    _tab_stop(tabs, 'center', 4536)
    _tab_stop(tabs, 'right', 9071)
    ppr.append(tabs)
    sp = OxmlElement('w:spacing')
    sp.set(qn('w:before'), '240'); sp.set(qn('w:after'), '240')   # не менше одного рядка (п. 7.10.1)
    sp.set(qn('w:line'), '360'); sp.set(qn('w:lineRule'), 'auto')
    ppr.append(sp)
    ind = OxmlElement('w:ind'); ind.set(qn('w:firstLine'), '0'); ppr.append(ind)
    keep = OxmlElement('w:keepNext'); ppr.insert(0, keep)
    def tab_run():
        r = OxmlElement('w:r'); r.append(OxmlElement('w:tab')); el.append(r)
    tab_run()
    for m in src_p.iter(MATH_NS + 'oMath'):
        el.append(copy.deepcopy(m))
    tab_run()
    _run(el, number)
    add(el)


def where(*parts):
    """Пояснення познак з нового рядка без абзацного відступу, зі слова «де» без двокрапки (п. 7.10.6)."""
    el = new('text')
    ind = el.pPr.find(qn('w:ind'))
    if ind is None:
        ind = OxmlElement('w:ind'); el.pPr.append(ind)
    for a in list(ind.attrib):
        del ind.attrib[a]
    ind.set(qn('w:firstLine'), '0')
    for part in parts:
        text, sub = (part, False) if isinstance(part, str) else part
        rpr = OxmlElement('w:rPr')
        if sub:
            va = OxmlElement('w:vertAlign'); va.set(qn('w:val'), 'subscript'); rpr.append(va)
        _run(el, text, rpr)
    add(el)


def old_table(k):
    add(T[k]._tbl)


LANDSCAPE: list = []  # (абзац перед рисунком, абзац підпису) для альбомних секцій


def landscape_figure(path: Path, caption: str, width_cm=25.5):
    """Рисунок на окремій альбомній сторінці: розриви секцій ставляться після збирання тіла."""
    p = doc.add_paragraph()
    p.add_run().add_picture(str(path), width=Cm(width_cm))
    el = p._p
    el.remove(el.pPr) if el.pPr is not None else None
    el.insert(0, copy.deepcopy(TPL['img'].pPr))
    LANDSCAPE.append((seq[-1], add(el)))
    fcap(caption)
    LANDSCAPE[-1] = (*LANDSCAPE[-1], seq[-1])


def table_font_half_points(columns: int) -> int:
    """Кегль тексту таблиць: 14 pt як основний текст; 13 pt для 5 стовпців, 12 pt для 6–7 стовпців."""
    return 28 if columns <= 4 else 26 if columns == 5 else 24


ZWSP = '​'


def _set_size(rpr, size: int):
    for tag in ('w:sz', 'w:szCs'):
        el = rpr.find(qn(tag))
        if el is None:
            el = OxmlElement(tag)
            # sz/szCs ідуть перед highlight/u/effect/... – для простоти ставимо перед першим з них, інакше в кінець
            follower = next((rpr.find(qn(t)) for t in ((('w:szCs',) if tag == 'w:sz' else ()) + ('w:highlight', 'w:u', 'w:effect', 'w:bdr', 'w:shd', 'w:fitText',
                             'w:vertAlign', 'w:rtl', 'w:cs', 'w:em', 'w:lang', 'w:eastAsianLayout', 'w:specVanish', 'w:oMath'))
                             if rpr.find(qn(t)) is not None), None)
            follower.addprevious(el) if follower is not None else rpr.append(el)
        el.set(qn('w:val'), str(size))


def _mark_rpr(ppr):
    """rPr знака абзацу: у w:pPr стоїть перед sectPr і pPrChange."""
    rpr = ppr.find(qn('w:rPr'))
    if rpr is None:
        rpr = OxmlElement('w:rPr')
        follower = next((el for el in (ppr.find(qn('w:sectPr')), ppr.find(qn('w:pPrChange'))) if el is not None), None)
        follower.addprevious(rpr) if follower is not None else ppr.append(rpr)
    return rpr


def _breakable(word: str) -> str:
    """Точки переносу (U+200B) у латинських ідентифікаторах довше 12 символів."""
    if len(word) <= 12 or not re.search(r'[A-Za-z]', word):
        return word
    word = re.sub(r'(::|_|/|\.)(?=\w)', lambda m: m.group(1) + ZWSP, word)
    return re.sub(r'(?<=[a-z])(?=[A-Z])', ZWSP, word)


NARROW = set("ilјtfrjіїI.,:;!|()[]'\"-")
WIDE_LOWER = set('mwшщжюмыф')
WIDE_UPPER = set('MWШЩЖЮМФ')


def _char_em(ch: str) -> float:
    """Приблизна ширина символу Times New Roman у частках кегля."""
    if ch in NARROW:
        return 0.3
    if ch in WIDE_UPPER:
        return 0.9
    if ch in WIDE_LOWER:
        return 0.72
    if ch.isupper():
        return 0.68
    if ch.isalpha() or ch.isdigit():
        return 0.48 if ch.isalpha() else 0.5
    return 0.4


def _word_twips(word: str, half_points: int, bold: bool) -> float:
    """Оцінка ширини слова Times New Roman у твіпах (1 pt = 20 твіпів), з невеликим запасом."""
    em = sum(_char_em(ch) for ch in word)
    return em * half_points / 2 * 20 * (1.08 if bold else 1.0)


def fit_columns(tbl, half_points: int) -> bool:
    """Ширини стовпців, за яких найдовше слово кожного стовпця вміщується без розриву. False – не вміщується."""
    grid = tbl.tblGrid.findall(qn('w:gridCol'))
    widths = [int(g.get(qn('w:w'))) for g in grid]
    total = sum(widths)
    rows = tbl.findall(qn('w:tr'))
    if any(tc.find(qn('w:tcPr')) is not None and tc.find(qn('w:tcPr')).find(qn('w:gridSpan')) is not None
           for tr in rows for tc in tr.findall(qn('w:tc'))):
        return half_points <= table_font_half_points(len(widths))  # об'єднані клітинки: кегль за кількістю стовпців
    need = [0.0] * len(widths)
    widest = [''] * len(widths)
    for r_i, tr in enumerate(rows):
        for c_i, tc in enumerate(tr.findall(qn('w:tc'))[:len(widths)]):
            text = ''.join(t.text or '' for t in tc.iter(qn('w:t')))
            bold = r_i == 0 or any(r.find(qn('w:b')) is not None for r in tc.iter(qn('w:rPr')))
            for word in re.split(r'[ \t\u200b]+|(?<=-)', text):  # NBSP не ділить число
                w = _word_twips(word, half_points, bold) + 230  # поля клітинки 2 × 108 і запас
                if w > need[c_i]:
                    need[c_i], widest[c_i] = w, word
    fit_columns.last = (total, round(sum(need)), widest)
    if sum(need) > total:
        return False
    fixed = [max(w, n) for w, n in zip(widths, need)]
    # надлишок віднімаємо зі стовпців, що мають запас, пропорційно запасу
    excess = sum(fixed) - total
    spare = [f - n for f, n in zip(fixed, need)]
    if excess > 0:
        room = sum(spare)
        fixed = [f - excess * s / room for f, s in zip(fixed, spare)]
    fixed = [round(f) for f in fixed]
    fixed[-1] += total - sum(fixed)
    for g, w in zip(grid, fixed):
        g.set(qn('w:w'), str(w))
    for tr in rows:
        for c_i, tc in enumerate(tr.findall(qn('w:tc'))[:len(fixed)]):
            tcpr = tc.get_or_add_tcPr()
            tcw = tcpr.find(qn('w:tcW'))
            if tcw is None:
                tcw = OxmlElement('w:tcW')
                tcpr.insert(0, tcw)
            tcw.set(qn('w:w'), str(fixed[c_i]))
            tcw.set(qn('w:type'), 'dxa')
    return True


def format_tables(document):
    """Однаковий кегль і інтервал у всіх таблицях; рядок не розривається між сторінками, шапка повторюється.
    Кегль: 14 pt, якщо найдовші слова вміщуються у стовпці, інакше 13 або 12 pt (широкі таблиці)."""
    from docx.shared import Pt
    from docx.text.paragraph import Paragraph
    for tbl in document.element.body.iter(qn('w:tbl')):
        for t in tbl.iter(qn('w:t')):
            # довгі ідентифікатори (test_…::…, шляхи, camelCase) переносяться по _ / :: . і межі слів, а не посередині
            if t.text:
                t.text = ' '.join(_breakable(w) for w in t.text.replace(ZWSP, '').split(' '))
                # розряди чисел (3 058, 1 822,40) – нерозривний пробіл, число не рветься між рядками
                t.text = re.sub(r'(?<=\d) (?=\d{3}(?!\d))', '\u00a0', t.text)
        size = next((s for s in (28, 26) if fit_columns(tbl, s)), None)
        if size is None:
            size = 24
            if not fit_columns(tbl, 24):
                first = ''.join(t.text or '' for t in next(tbl.iter(qn('w:tr'))).iter(qn('w:t')))[:40]
                print(f'  таблиця «{first}»: найдовші слова не вміщуються навіть у 12 pt: {fit_columns.last}')
        rows_all = tbl.findall(qn('w:tr'))
        for r_i, tr in enumerate(rows_all):
            trpr = tr.get_or_add_trPr()
            if trpr.find(qn('w:cantSplit')) is None:
                trpr.insert(0, OxmlElement('w:cantSplit'))
            if r_i == 0 and trpr.find(qn('w:tblHeader')) is None:
                trpr.append(OxmlElement('w:tblHeader'))
            for p_el in tr.iter(qn('w:p')):
                pf = Paragraph(p_el, None).paragraph_format
                pf.line_spacing = 1.0
                pf.space_after = Pt(0)
                pf.space_before = Pt(0)
                pf.first_line_indent = Cm(0)
                if r_i == 0 or (len(rows_all) <= 6 and r_i < len(rows_all) - 1):
                    pf.keep_with_next = True  # шапка не лишається сама внизу; малу таблицю Word переносить цілою
                _set_size(_mark_rpr(p_el.get_or_add_pPr()), size)
                for r in p_el.iter(qn('w:r')):
                    _set_size(r.get_or_add_rPr(), size)


def format_toc(document):
    """Зміст Times New Roman 14 pt: стилі toc 1/2 і пряме форматування рядків поля TOC."""
    styles = document.styles.element
    for st in styles.findall(qn('w:style')):
        name = st.find(qn('w:name'))
        if name is not None and name.get(qn('w:val')).lower() in ('toc 1', 'toc 2', 'toc 3'):
            _set_size(st.get_or_add_rPr(), 28)
    for p in document.paragraphs:
        if p.style is not None and p.style.name and p.style.name.lower().startswith('toc '):
            for rpr in p._p.iter(qn('w:rPr')):
                for tag in ('w:sz', 'w:szCs'):
                    for el in rpr.findall(qn(tag)):
                        rpr.remove(el)


def apply_landscape(body):
    """Секції: книжкова до рисунка, альбомна з рисунком і підписом, книжкова далі.
    Нумерація сторінок наскрізна; титульна сторінка без номера (titlePg) лише в першій секції."""
    last = body.sectPr
    for index, (before, _img, cap) in enumerate(LANDSCAPE):
        portrait = copy.deepcopy(last)
        if index:  # titlePg і початок нумерації – лише в першій секції
            for tag in ('w:titlePg', 'w:pgNumType'):
                for el in portrait.findall(qn(tag)):
                    portrait.remove(el)
        before.get_or_add_pPr().append(portrait)
        wide = copy.deepcopy(last)
        for tag in ('w:titlePg', 'w:pgNumType', 'w:headerReference', 'w:footerReference'):
            for el in wide.findall(qn(tag)):
                wide.remove(el)
        size = wide.find(qn('w:pgSz'))
        size.set(qn('w:w'), '16838')
        size.set(qn('w:h'), '11906')
        size.set(qn('w:orient'), 'landscape')
        margin = wide.find(qn('w:pgMar'))
        # край підшивки (ліве поле 3 см книжкової сторінки) на альбомній сторінці стає верхнім
        for key, value in (('top', 1701), ('bottom', 1134), ('left', 1134), ('right', 1134)):
            margin.set(qn(f'w:{key}'), str(value))
        cap.get_or_add_pPr().append(wide)
    if LANDSCAPE:
        for tag in ('w:titlePg', 'w:pgNumType'):
            for el in last.findall(qn(tag)):
                last.remove(el)


def set_cell(k, r, c, text):
    cell = T[k].rows[r].cells[c]
    set_text(cell.paragraphs[0]._p, text)


# =================================================================== ВСТУП (за ДСТУ 3008:2015 не нумерується)
old(86, 'ВСТУП')
olds(87, 89)
old(90, 'На етапі проєктування визначено функціональні межі, досліджено початковий набір даних і узгоджено шарову та гексагональну архітектуру з мікросервісним поділом і CQRS. Далі каркас поступово наповнювався робочим кодом: керований імпорт текстів, шардоване сховище MongoDB, розподілені запити, повнотекстовий пошук Elasticsearch, кеш Redis, реплікація і моніторинг.')
old(91, 'Розділ 1 зіставляє завдання семестру з підрозділами звіту. Розділ 3 описує предметну область і дані. Архітектуру й топологію кластера розглянуто в розділі 4, а реалізацію описано в розділі 5. Результати тестів, приклади логів і заміри під навантаженням зібрано в розділі 6, аналіз вузьких місць наведено в розділі 7. Розділ 8 пояснює, чому від частини рішень відмовилися, зокрема від PostgreSQL. Після розділів наведено висновки і перелік джерел посилання.')
para('Фінальний стенд cs-sharded-replicated працює на одному ноутбуці в Docker Desktop: три шарди MongoDB 7.0 по три репліки, конфігураційний набір реплік, mongos, RabbitMQ, Elasticsearch, Redis і вісім процесів застосунку. На ньому 14 грудня 2026 року пройшли всі 289 автоматичних тестів, а корпус містить 100 000 документів.')

# =================================================================== 1 МАПІНГ
h1('1 МАПІНГ ЗАВДАНЬ СЕМЕСТРУ НА РОЗДІЛИ ЗВІТУ')
para('Зміст звіту відповідає дев\'яти пунктам розділу 4 методичних вказівок [[method]], а оформлення – ДСТУ 3008:2015 [[dstu]]. За стандартом вступ і висновки не нумеруються, тому розділи основної частини мають номери від 1 до 7. Протягом семестру команда виконувала 21 завдання, а також окреме завдання 15′ щодо реплікації. Таблиця 1.1 показує, у якому підрозділі звіту описано кожне з них, а хронологію етапів винесено в додаток А. Посилання на код, тести й докази для кожного пункту зібрано в матриці трасування docs/coursework/requirements-traceability.md.')
tcap('Таблиця 1.1 – Відповідність завдань семестру розділам звіту')
table(['№', 'Завдання семестру', 'Розділ звіту'], [
    ['1', 'Команда, тема й мета роботи', 'Вступ'],
    ['2', 'Вибір датасету й мапінг полів', '3.1–3.3'],
    ['3', 'Шарова та гексагональна архітектура', '4.1'],
    ['4', 'Класи, DTO та репозиторії', '4.1, А.2'],
    ['5', 'Взаємодія модулів', '4.2, 4.4'],
    ['6', 'Запуск у Docker', '5.1, А.4'],
    ['7', 'Порівняння RDBMS і NoSQL', '5.1, 8.2'],
    ['8', 'Компроміси CAP', '4.5'],
    ['9', 'Вибір конкретних СУБД', '5.1'],
    ['10', 'Основний корпус і запис', '3.5, 5.2'],
    ['11', 'Запити читання й пошуку', '5.4'],
    ['12', 'UI та наскрізний сценарій', '5.4, 6.6'],
    ['13', 'Партиціювання і шардування', '4.3, 8.2'],
    ['14', 'Розподілена агрегація', '5.5'],
    ['15', 'Elasticsearch і кеш Redis', '5.6'],
    ['15′', 'Реплікація', '4.3, 6.5, А.6'],
    ['16', 'Міграції стану, схеми й індексу', '4.2, 8.2, А.6'],
    ['17', 'ODM для MongoDB', '5.7, А.6'],
    ['18', 'Транзакційні гарантії', '5.7, А.6'],
    ['19', 'Логування й операторський журнал', '5.8, 6.2, А.6'],
    ['20', 'Діаграма класів та актуальні схеми', '4.1–4.3, А.6'],
    ['21', 'Ризики, відмови й відновлення', '6.3, 6.5, А.6'],
], [1, 6, 2], bare_numbers=True)

# =================================================================== 3 ПРЕДМЕТНА ОБЛАСТЬ
old(92, '3 ПРЕДМЕТНА ОБЛАСТЬ І ДАНІ')
old(93, '3.1 Дослідження набору даних')
olds(94, 99)
old(100, '3.2 Якість та доповнення даних')
olds(101, 105)
old(106, subs=[('(підрозділ 2.3)', '(підрозділ 3.3)')])
old(107, '3.3 Догенерування синтетичних даних')
old(108, subs=[('(розділ 13)', '(підрозділ 4.3)'), ('(розділ 14)', '(підрозділ 5.5)'), ('(розділ 15)', '(підрозділ 5.6)')])
old(109)
old(110, subs=[('табл. 2.1', 'табл. 3.1')])
old(111, 'Таблиця 3.1 – Результати доменної фільтрації синтетичних рядків')
old_table(0)
olds(112, 113)
old(114, subs=[('табл. 11.1 (розділ 11)', 'табл. 3.3 (підрозділ 3.5)')])

h2('3.4 Функціональні вимоги та елементи варіанту 28')
olds(116, 119)
old(120, 'За вимогами курсової погоджено базовий діапазон 10–500 документів за секунду та конфігурацію до 5 000 для окремого досліду. Пошук має витримувати щонайменше 10 запитів за секунду із затримкою менш як 100 мс. Завдання не визначає, який процентиль брати, тому ми порівнюємо з порогом p95 і наводимо p50 та максимум. Досягнуті значення наведено в розділах 6 і 7.')
old(121)
para('Варіант 28 «Кіберспортивні турніри та гравці» визначає сутності й фільтри, які має показувати інтерфейс. Таблиця 3.2 показує, як кожна з них представлена в чинній системі. Ролей гравців, призових фондів і посилань на Twitch у наборі Kaggle немає, тому фільтри за ними не реалізовано.')
tcap('Таблиця 3.2 – Сутності варіанту 28 у чинній системі')
table(['Сутність', 'Де зберігається', 'Що показує UI'], [
    ['Турнір', 'поле metadata.tournament документів серій і карт', 'список турнірів, учасники, переможець останньої серії, пул карт, дати'],
    ['Команда', 'metadata.team1/team2, нормалізована назва в межах корпусу', 'склад, основні гравці, частка перемог за картами, останні 10 серій, схожі команди'],
    ['Гравець', 'масив metadata.players з kills, deaths, assists, ADR, KAST', 'профіль, історія команд, схожі гравці за K/D, ADR і KAST'],
    ['Матч (серія) і карта', 'документ SourceDocument з UUIDv5', 'картка документа з підсумком і статистикою'],
    ['Текстовий матеріал', 'title і text документа, індекс Elasticsearch', 'повнотекстовий пошук із підсвічуванням'],
], [2, 4, 5])
h2('3.5 Підготовка корпусу')
olds(390, 393)
old(394, subs=[('в підрозділі 2.3', 'в підрозділі 3.3'), ('табл. 11.1', 'табл. 3.3')])
old(395, 'Таблиця 3.3 – Склад корпусу з 100 000 документів')
old_table(4)
old(396)

# =================================================================== 4 АРХІТЕКТУРА
old(175, '4 АРХІТЕКТУРА ПРОГРАМНОГО ПРОДУКТУ')
old(125, '4.1 Шари, порти та CQRS')
old(126, 'Систему поділено на шість мікросервісів з власними межами відповідальності. Працюють три з них: content_service (корпус, статистика, редагування), ingestion_service (завдання імпорту й генератор навантаження) і search_service (Elasticsearch і кеш Redis). competition_service, identity_service та analytics_service лишилися каркасами з портами й адаптерами-заглушками. Усередині кожного сервісу застосовано шарову та гексагональну архітектуру: шари визначають відповідальність коду, а порти й адаптери відокремлюють прикладні правила від MongoDB, RabbitMQ, Elasticsearch і Redis.')
olds(127, 129)
old(130, 'Серверну частину написано на Python 3.12 з FastAPI. Увесь мережевий код асинхронний: pymongo.AsyncMongoClient для MongoDB, aio-pika для RabbitMQ, redis.asyncio для Redis і httpx для Elasticsearch. Фонові задачі виконують окремі процеси-воркери, тому імпорт і індексація не займають цикл подій API.')
old(177, 'Система одночасно приймає потік документів від генератора і обслуговує запити читання й пошуку з веб-інтерфейсу. Ці два потоки мають різні вимоги: запис має бути ідемпотентним і транзакційним, читання – швидким і масштабованим на репліки.')
old(178, 'Тому кожен сервіс побудовано за шаблоном портів і адаптерів (Ports and Adapters) з поділом команд і запитів (CQRS). Прикладні сервіси знають лише інтерфейси портів, а драйвери сховищ підключаються в runtime.py. Заміна сховища, як-от перенесення стану імпорту з PostgreSQL у MongoDB, торкнулася лише адаптерів.')
old(179, 'Кожен сервіс має чотири шари із залежностями, спрямованими до центру:')
old(180, 'Доменний шар (domain): сутності й політики без залежностей від фреймворків. Приклади: SourceDocument і PublicationPolicy у content_service, ReadRequestGenerator і TokenBucket для фонового читання, QueryNormalizationPolicy і LightEnglishStemmer для ключів кешу пошуку, MatchResultValidator у каркасі competition_service.')
old(181, 'Прикладний шар (application): сценарії, DTO і порти. Content оголошує CorpusStore, ReadWorkloadControl, ReadWorkloadReader, DistributedAggregationReader, TournamentTeamReader і RoutingComparisonReader. В Ingestion це ReplayStore і RateController, у Search це DocumentIndex і SearchState. Шар імпортує лише стандартну бібліотеку, власний сервіс і contracts, що перевіряє tests/test_architecture.py.')
old(182, 'Інфраструктурний шар (infrastructure): адаптери MongoCorpusRepository, MongoShadowReader, MongoDistributedAggregation і MongoTournamentStatistics у Content, MongoReplayStore і AsyncioRateController в Ingestion, ElasticsearchDocumentIndex і RedisSearchState у Search. Моделі Beanie CorpusDocument і ReplayJobDocument також лежать тут.')
old(183, 'Шар представлення (presentation): контролери FastAPI і консюмери RabbitMQ SourceDocumentBatchConsumer (Content), BatchCompletedConsumer (Ingestion) і DocumentIndexConsumer (Search). Вони перетворюють HTTP-запити й повідомлення на DTO і викликають прикладні сервіси.')
old(184)
old(185, 'Контур команд (services/commands): CorpusCommandService зберігає батчі й правки документів, ReplayCommandService і ReplayOperations керують завданнями імпорту, ReadWorkloadCommandService задає темп фонового читання, DocumentIndexingService оновлює індекс. Кожна зміна виконується в транзакції MongoDB з w:majority.')
old(186, 'Контур запитів (services/queries): CorpusQueryService, PlayerProfileQueryService, TournamentQueryService, RoutingComparisonQueryService, ReplayQueryService і FullTextSearchService. Запити Content читають з реплік SECONDARY через secondaryPreferred і не змінюють стану.')
old(187, 'Класи, порти й адаптери чинної реалізації показано на рис. 4.1. Діаграма містить кілька десятків класів, тому її винесено на окрему альбомну сторінку на всю ширину аркуша.')
landscape_figure(DIAG / 'stage5-class-architecture.png', 'Рисунок 4.1 – Класи, порти й адаптери чинної реалізації')

h2('4.2 Схема взаємодії модулів')
para('На рис. 4.2 показано модулі стенда і маршрути між ними. Браузер звертається лише до Nginx у контейнері web. Nginx передає /api/v1/replays і /api/v1/snapshots до Ingestion, /api/v1/search до Search, а решту шляхів до Content. Адресу кожного API він визначає на кожен запит (resolver 127.0.0.11 valid=10s), тому перезапуск контейнера API не вимагає перезапуску web.')
figure(DIAG / 'modules.png', 'Рисунок 4.2 – Модулі стенда і маршрути запису та читання', 19.0)
olds(460, 461)

old(208, '4.3 Топологія шардованого кластера з реплікацією')
old(209, 'Сервіс content_service зберігає корпус у шардованому кластері MongoDB 7.0. На стенді cs-sharded-replicated до нього входять:')
olds(210, 211)
old(212, 'Вузли збереження даних (data shards): три шарди shard1-rs, shard2-rs і shard3-rs. Кожен шард – набір із трьох реплік: PRIMARY і два SECONDARY з кешем WiredTiger 0,25 ГБ. Конфігураційний набір cfg-rs теж має три члени.')
olds(213, 216)
para('Три голосуючі члени дають кворум із двох вузлів. Якщо PRIMARY шарда зупиняється, решта двох членів обирає нового PRIMARY, і шард знову приймає запис. Під час перевірки на окремому наборі реплік новий PRIMARY з\'явився через 7,62 с.')
para('Застосунок розводить запис і читання. Транзакції батчів, outbox, редагування, точкове читання документа після правки і весь ingestion_service працюють з PRIMARY з readConcern snapshot і writeConcern majority. Списки документів, статистика, профілі гравців, map-reduce і фоновий читач використовують READ_PREFERENCE=secondaryPreferred з maxStalenessSeconds=90. SECONDARY отримують зміни асинхронно через oplog, тому дані на них можуть відставати, але не більше ніж на 90 с: відсталий член драйвер не обирає.')
para('На рис. 4.3 зображено обидві топології: одиночний набір реплік rs0 і кластер cs-sharded-replicated. Суцільні стрілки позначають запис на PRIMARY, пунктирні – читання з SECONDARY.')
figure(DIAG / 'cluster-topologies.png', 'Рисунок 4.3 – Топології MongoDB: rs0 і три шарди по три репліки')
old(424, 'Колекцію content.source_documents шардовано за ключем {_id: "hashed"}. content_service підключається лише до mongos. Хешований ключ рівномірно розподіляє стабільні UUIDv5-ідентифікатори незалежно від порядку надходження, а запити за ідентифікатором залишаються адресними. Службові колекції committed_batches, corpus_counters і outbox не шардуються.')
old(425, subs=[('табл. 13.2', 'табл. 4.1')])
old(426, 'Таблиця 4.1 – Розподіл колекції source_documents за шардами')
for r, name in enumerate(['shard1-rs', 'shard2-rs', 'shard3-rs'], start=1):
    set_cell(6, r, 0, name)
old_table(6)
para('Третій шард додали до кластера, який уже містив дані на двох шардах. Балансувальник MongoDB 7 переносить дані лише за різниці понад три розміри чанка, тому shard3-rs лишився б порожнім. Скрипт deploy/mongo-sharded-replicated-init.js у такому разі ділить простір хешованих ключів на рівні діапазони, по одному на шард, і переносить їх командою moveRange. Він обирає призначення, за якого переноситься найменше даних. На живому стенді так перенесено третину простору ключів (33 457 документів).')
old(427, subs=[('(табл. 13.3)', '(табл. 4.2)')])
old(428, 'Таблиця 4.2 – Плани запитів через mongos')
old_table(7)
old(429, 'Запит за ключем шардування mongos надсилає лише на шард-власник. Фільтри за corpus_scope і метаданими не містять ключа шардування, тому виконуються на всіх трьох шардах із локальним складеним індексом, а mongos зливає відсортовані потоки. Отже, хешований _id оптимальний для запису й читання за ідентифікатором, а списки та статистика виконуються як scatter-gather.')
para('Різницю видно і в інтерфейсі. Ендпоінт GET /api/v1/distributed/routing-comparison читає ті самі випадкові документи двічі: за _id (план SINGLE_SHARD) і за metadata.played_at разом із source_id без ключа шардування (план SHARD_MERGE). Він чергує порядок двох форм і повертає p50 і p95 для кожної (рис. 4.4).')
figure(UI / 'routing-comparison.png', 'Рисунок 4.4 – Порівняння «1 шард проти N шардів» на вкладці «Розподілені запити»')

old(229, '4.4 Наскрізні потоки даних')
old(230, 'На рис. 4.5 показано рух документа в чинній конфігурації: від підготовленого корпусу через Ingestion, RabbitMQ і Content до MongoDB, а далі через подію search.index до Elasticsearch і Redis.')
old(462)
old(463, 'Рисунок 4.5 – Наскрізний рух даних у чинній конфігурації')
old(233, 'Потоки даних мають три напрямки:')
old(234, 'Імпорт і генерація:')
old(235, 'ingestion_service виконує два типи завдань: керовану подачу підготовлених знімків kaggle-cs і synthetic-cs та генерацію навантажувальних документів load-cs і load-cs-random на ходу.')
old(236, 'Оператор змінює темп завдання повзунком в інтерфейсі (PATCH /api/v1/replays/{job_id}/rate). AsyncioRateController змінює інтервал між батчами без перезапуску в діапазоні 10–100 000 документів за секунду, а значення MAX (target_rate = 0) знімає обмеження.')
old(237, 'Ingestion записує батч, його outbox і позицію виробника в одній транзакції MongoDB, а диспетчер публікує команду StoreSourceDocumentBatch у чергу corpus.store з підтвердженням RabbitMQ.')
old(238, 'Збереження й оновлення проєкцій:')
old(239, 'RabbitMQ доставляє команди й події до черг споживачів:')
old(241, 'команду StoreSourceDocumentBatch обробляє content_service: SourceDocumentBatchConsumer ідемпотентно записує батч через mongos, який розподіляє документи між трьома шардами за хешованим ключем _id; в тій самій транзакції фіксуються квитанція, лічильник і події corpus.completed та search.index;')
old(240, 'подію corpus.completed обробляє ingestion_service: BatchCompletedConsumer оновлює прогрес і просуває checkpoint завдання;')
old(243)
old(244)
old(245, 'Під час пошуку клієнт звертається до search_service. Той спершу шукає відповідь у Redis за нормалізованим ключем, а за промаху формує запит Query DSL до Elasticsearch і повертає фрагменти з підсвічуванням у порядку релевантності.')
old(246, 'Списки, статистика турнірів, команд і гравців та map-reduce надходять до content_service і читаються з реплік SECONDARY через mongos.')
old(247, 'Потоки запису й читання розведено і на рівні процесів, і на рівні членів набору реплік. Як вони впливають один на одного під навантаженням, показано в підрозділах 6.4 і 7.5.')

h2('4.5 Компроміси CAP і надійність')
old(376, 'Згідно з теоремою CAP, під час мережевого розділення розподілена система мусить обирати між узгодженістю та доступністю. У системі цей вибір зроблено окремо для кожного сховища відповідно до його ролі (табл. 4.3).')
old(377, 'Таблиця 4.3 – Компроміси теореми CAP за частинами системи')
set_cell(2, 1, 0, 'MongoDB, запис і точкове читання')
set_cell(2, 1, 1, 'Доступністю запису шарда на час виборів PRIMARY (7,62 с у перевірці)')
set_cell(2, 1, 2, 'узгодженість, бо запис з w:majority не втрачається після виборів')
set_cell(2, 2, 0, 'MongoDB, читання з SECONDARY')
set_cell(2, 2, 1, 'свіжістю, бо відставання сягає maxStalenessSeconds = 90 с')
set_cell(2, 2, 2, 'Розвантаження PRIMARY; читання працює, поки живий хоча б один член шарда')
set_cell(2, 3, 0, 'Elasticsearch')
set_cell(2, 4, 0, 'Redis')
set_cell(2, 4, 1, 'Узгодженістю до інкременту покоління кешу (до 1 с після індексації, не більше 10 хв за збою Redis)')
old_table(2)
old(378, 'Жертва в одному місці компенсується в іншому. Поки шард обирає нового PRIMARY, ingestion_service продовжує публікувати батчі, RabbitMQ тримає їх у черзі, а content_service повертає невдалий батч у чергу без витрати ліміту спроб (StoreUnavailable). Лічильники збережених документів на панелі моніторингу рахуються з MongoDB, а не з темпу публікації в RabbitMQ.')
old(379)
old(380, subs=[('Резервного копіювання потребують лише PostgreSQL і MongoDB', 'Резервного копіювання потребує лише MongoDB')])
old(381, 'Кожен шард і конфігураційний сервер стенда cs-sharded-replicated – набір із трьох реплік, тому відмова одного вузла не зупиняє ні запис, ні читання. Усі вузли стенда працюють на одному хості, тож справжнього мережевого розділення стенд не відтворює. Для трьох окремих машин підготовлено профіль deploy/three-host (підрозділ 6.5).')

# =================================================================== 5 РЕАЛІЗАЦІЯ
old(382, '5 ОПИС РЕАЛІЗАЦІЇ')
h2('5.1 Стек технологій і контейнеризація')
old(383, 'Єдиною базою даних системи є MongoDB. Вона зберігає корпус документів, стан завдань імпорту, outbox обох сервісів і службові колекції фонового читання. Elasticsearch і Redis тримають лише похідні дані, які можна перебудувати з MongoDB. Склад стека наведено в табл. 5.1.')
tcap('Таблиця 5.1 – Технології стенда та їх призначення')
table(['Технологія', 'Версія', 'Призначення', 'Тип даних'], [
    ['MongoDB', '7.0', 'корпус, стан імпорту, outbox, лічильники; 3 шарди × 3 репліки', 'авторитетні'],
    ['Elasticsearch', '8.15.3', 'повнотекстовий індекс cs-documents-v2', 'похідні'],
    ['Redis', '7.4', 'кеш результатів пошуку, останні 100 запитів', 'похідні'],
    ['RabbitMQ', '4.1', 'черги corpus.store, corpus.completed, search.index', 'повідомлення'],
    ['Python, FastAPI', '3.12+', 'API і воркери, asyncio', '–'],
    ['React, TypeScript, Vite', '–', 'веб-інтерфейс за Nginx', '–'],
], [3, 2, 7, 2])
old(385, 'RabbitMQ – брокер повідомлень, а не база даних: повідомлення зберігаються в стійких чергах до підтвердження. PostgreSQL використовувався для стану імпорту до 13 грудня 2026 року, графову базу розглядали для зв\'язків гравців. Обидва варіанти розглянуто в розділі 8.')
old(249, 'Усі компоненти запускаються в Docker Compose. Стенд cs-sharded-replicated описано у файлі deploy/docker-compose.sharded-replicated.yml: 13 контейнерів MongoDB (cfg-rs, дев\'ять членів шардів, mongos і контейнер ініціалізації), RabbitMQ, Elasticsearch, Redis, вісім процесів застосунку і web. Кожен API має healthcheck /health, а web стартує лише після того, як API стали здоровими (service_healthy). Дані зберігаються в іменованих томах Compose-проєкту.')
old(250)
para('Інші стенди – окремі Compose-проєкти з власними томами: базовий cs-coursework (порт 8080, одночленний rs0), cs-replicated (8083, три репліки), cs-sharded (8082, три одночленні шарди) і cs-acceptance (8081) для руйнівних перевірок. Перша версія контейнерного стенда з PostgreSQL описана в додатку А.4.')

old(397, '5.2 Генератор і керування темпом запису')
old(398, 'Ingestion зберігає завдання в колекції ingestion.replay_jobs. Воркер в одній транзакції записує батч у replay_batches, позицію виробника та outbox, після чого диспетчер публікує команду в RabbitMQ з підтвердженням. Content зберігає документи, квитанцію батча, лічильник і вихідне повідомлення в одній транзакції MongoDB. ACK брокеру надсилається після коміту.')
old(399, 'Завершення батча оновлює прогрес завдання лише один раз. Checkpoint враховує неперервно завершені батчі, навіть якщо підтвердження надійшли не за порядком. Повторна доставка того самого батча повертає його попередній результат; нове завдання для тих самих документів рахує дублікати. Після п\'яти невдалих спроб повідомлення переходить до черги corpus.store.failed.')
old(400, 'Темп задається в документах за секунду: від 10 до 100 000 або MAX без обмеження. Це бажаний темп, а не гарантована пропускна здатність. Розмір батча дорівнює десятій частині темпу (не більше REPLAY_BATCH_SIZE = 500), тож виробник створює близько десяти батчів за секунду. Незавершені батчі одного завдання обмежено REPLAY_MAX_OUTSTANDING = 20 000 документів, тому черга не росте без меж. Пауза зупиняє нове виробництво, але дає завершити вже відправлені батчі.')
para('Для навантажувальних дослідів генератор LoadSnapshot будує документи load-cs на ходу з бази реальних серій і карт: кожен документ отримує свої числові зсуви і власний UUID, що залежить від завдання і номера запису. Одне ядро генерує 1 584 документи за секунду. Обсяг одного завдання обмежує LOAD_DOCUMENTS (20 000 000). Навантажувальний корпус не потрапляє в публічні списки, пошук і map-reduce, а команда tools/ops/cs_ops.py purge видаляє лише його.')
para('На вкладці «Імпорт та моніторинг» оператор задає темп логарифмічним повзунком 10–100 000 або числовим полем і бачить підтверджені записи за секунду, backlog завдання і стан шардів (рис. 5.1). Спарклайни під панеллю показують записи за секунду, фонові читання за секунду і backlog за останні 5 хвилин з опитуванням кожні 2 с (рис. 5.2). Під час знімка завдання load-cs мало ціль 200 док/с, а фоновий читач – 100 чит/с.')
figure(UI / 'monitoring-top.png', 'Рисунок 5.1 – Керування імпортом і темп запису на вкладці «Імпорт та моніторинг»')
figure(UI / 'sparklines.png', 'Рисунок 5.2 – Спарклайни запису, фонового читання і backlog')

h2('5.3 Фоновий читач із контрольованою часткою повторів')
para('Щоб навантажити й читання, у стенд додано процес content_reader (python -m content_service.read_load). Оператор задає ціль від 0 до 2 000 читань за секунду через PATCH /api/v1/read-load або повзунок на панелі «Фонове читання (Shadow Read)». Процес читає ціль з колекції content.read_workload_control і витримує її маркерним відром TokenBucket, одночасно виконуючи не більше READ_LOAD_CONCURRENCY = 64 запитів.')
para('Запити формує доменний клас ReadRequestGenerator: 50 % точкових читань за _id, 30 % фільтрованих списків, по 10 % статистики гравців і команд. Повтором вважається ключ, що ще є серед останніх 1 000 ключів. Генератор видає повтор лише тоді, коли частка повторів за останні 1 000 запитів лишається не більшою за 20 %, а решта запитів бере ключі поза цим вікном. Тест tests/test_read_workload.py перевіряє межу на кожному кроці серії з 10 000 запитів.')
para('Щосекунди читач записує reads_per_sec, repeat_ratio, errors, p50_ms і p95_ms у колекцію content.read_workload_stats з TTL 1 година. Панель показує ці значення наживо (рис. 5.3). Усі запити читача йдуть з secondaryPreferred, тому лічильники opcounters на панелі «Стан кластера» ростуть на SECONDARY, а вставки імпорту – на PRIMARY.')
figure(UI / 'shadow-read.png', 'Рисунок 5.3 – Панель фонового читання: темп, частка повторів, p50 і p95')

old(401, '5.4 Запити читання, статистика й інтерфейс')
old(402, 'MongoDB виконує читання за UUID, список із пагінацією, фільтри типу документа, точної назви команди чи турніру та діапазону дат. Буквальний пошук q без урахування регістру лишився резервним режимом на випадок недоступності Elasticsearch: спеціальні символи екрануються, довжину обмежено 200 символами, час запиту – двома секундами.')
old(403, 'Запис вставляє через insert_many лише нові документи після одного find за $in на батч. Вибірки використовують find_one, find і count_documents, а швидкість рахує агрегація за часом коміту батчів. Лічильник корпусу оновлюється в транзакції в одному з 64 слотів; повне сканування щосекунди не виконується.')
old(404, 'Повний каталог реалізованих запитів із параметрами та індексами міститься у docs/stages9-12-queries.md. Зміна знімка чи шаблону для вже відомого ID потребує версійної міграції tools/ops/schema_migrate.py.')
old(406, 'Інтерфейс написано на React, TypeScript і Vite українською мовою. Вкладки: «Корпус документів», «Статистика» (гравці, команди, турніри, карти), «Повнотекстовий пошук», «Розподілені запити», «Імпорт та моніторинг» і «Журнал». Показники оновлюються опитуванням API кожні 1–2,5 с.')
old(407)
old(408, 'Операції імпорту, правки, зміни темпу читача і журналу захищено bearer-токеном оператора. Токен вводиться в картці «Увійти з токеном» або видається за демонстраційним паролем OPERATOR_PASSWORD через POST /api/v1/operator/token у картці «Отримати токен за паролем» (рис. 5.12). Токен зберігається лише в пам\'яті сторінки. POST /api/v1/replays створює завдання з відповіддю 202 і вимагає заголовок Idempotency-Key; PATCH /rate змінює темп, POST /pause, /resume і /cancel керують станом. Джерело обирається із серверного каталогу, довільний шлях до файлу не приймається.')
old(409, 'Рисунки 5.4 і 5.5 показують корпус документів і картку документа. У картці виділено підсумок матчу та статистику гравців; оригінальний текст і технічні поля відкриваються в розгортних секціях.')
USED.update({410, 411, 412, 413})  # архівні знімки замінено свіжими
figure(UI / 'corpus.png', 'Рисунок 5.4 – Корпус документів')
figure(UI / 'document-card.png', 'Рисунок 5.5 – Картка документа з підсумком і статистикою')
old(464)
para('Вкладка «Статистика» також має сторінки турнірів і команд. TournamentQueryService збирає за турніром учасників, кількість серій і карт, пул карт і переможця останньої зіграної серії (рис. 5.6). Картка команди показує склад в останній серії, гравців з найбільшою кількістю серій, частку перемог за картами, останні 10 серій і схожі команди (рис. 5.7). Схожість рахується за часткою перемог на спільних картах і частотою, з якою команда грає кожну карту. Під кожним результатом пошуку є посилання на команду, турнір і гравців цього документа.')
figure(crop(UI / 'tournament.png', 1900), 'Рисунок 5.6 – Сторінка турніру: учасники і пул карт')
figure(crop(UI / 'team.png', 1800), 'Рисунок 5.7 – Картка команди: склад, частка перемог за картами, останні матчі')

h2('5.5 Розподілена агрегація map-reduce')
old(432)
old(433, subs=[('табл. 14.1', 'табл. 5.2')])
old(434, 'Таблиця 5.2 – Порівняння aggregate та mapReduce на шардованому корпусі')
old_table(8)
old(435)
old(436, subs=[('(рис. 7)', '(рис. 5.8)')])
figure(UI / 'map-reduce.png', 'Рисунок 5.8 – Вкладка «Розподілені запити»: map-reduce за шардами')

h2('5.6 Повнотекстовий пошук і кеш Redis')
old(441, 'Повнотекстовий пошук виконує Elasticsearch 8.15. Основна цінність корпусу – текстові описи матчів, а пошук MongoDB був лише буквальним, без ранжування і словоформ. Перед Elasticsearch стоїть кеш Redis, бо користувачі часто повторюють запити або переставляють у них слова.')
old(442)
old(443, 'Індекс cs-documents-v2 (аліас cs-documents) аналізує заголовок і текст аналізатором cs_text зі стемером light_english, а назви команд, гравців, турнірів і карт – аналізатором cs_name, який лише зводить регістр і діакритику. Повна переіндексація 100 000 документів тривала 73,8 с без помилок. Кількість документів в індексі та в MongoDB збігається: 20 675 kaggle-cs і 79 325 synthetic-cs.')
old(444, subs=[('табл. 15.1', 'табл. 5.3')])
old(445, 'Таблиця 5.3 – Результати повнотекстового пошуку на 100 000 документах')
old_table(9)
old(446, 'Вкладка «Повнотекстовий пошук» (рис. 5.9) має режими «усі слова», «будь-яке слово», «точна фраза» та «нечіткий», фільтри корпусу, типу документа й карти та прапорець виключення синтетичних записів. Результати впорядковано за релевантністю (_score desc), але саму оцінку API не повертає. Показано підсвічені фрагменти і час запиту. За недоступності Elasticsearch API повертає стан degraded, а інтерфейс переходить на резервний пошук MongoDB.')
figure(UI / 'search.png', 'Рисунок 5.9 – Повнотекстовий пошук із підсвічуванням')
para('Ключ кешу будує доменний клас QueryNormalizationPolicy (версія 2). Він застосовує до запиту NFKC і casefold для будь-якої абетки, тож кирилиця й латиниця обробляються однаково, прибирає пунктуацію лише на краях слів (нікнейм s1mple не змінюється), у режимах «усі слова» і «будь-яке слово» видаляє дублікати й сортує слова. Слова ключа додатково проходять LightEnglishStemmer, тому «Vitality matches» і «match vitality» дають той самий ключ. Режими фрази й нечіткого пошуку зберігають порядок слів. Elasticsearch отримує слова без стемінгу, бо поля назв не стемляться.')
para('Ключ має вигляд cs:search:v2:<покоління>:<sha256 нормалізованого запиту>, запис живе 600 с. Після кожної успішної індексації RedisSearchState збільшує лічильник cs:search:generation, і старі ключі стають недосяжними. Під потоком правок інкременти зливаються: не частіше одного на секунду (SET NX PX 1000), а пропущений інкремент виконується один раз після закриття вікна. Останні 100 запитів зберігаються в cs:search:recent і показуються в «Журналі» зі станом «Знайдено» або «Пусто» і джерелом відповіді (рис. 5.10). Якщо Redis недоступний, пошук працює без кешу й історії.')
figure(crop(UI / 'recent-searches.png', 1650), 'Рисунок 5.10 – Останні пошукові запити зі станом і джерелом відповіді')
old(466)
old(468, subs=[('У перевірці інтеграції', 'Під час перевірки')])
old(449, 'Пошук має свої обмеження. Elasticsearch працює одним вузлом без реплік і автентифікації з купою 512 МБ, синоніми назв команд не налаштовано, а пагінація охоплює лише перші 10 000 результатів.')

h2('5.7 Транзакції, outbox і ODM')
para('Кожен запис проходить через ClientSession.with_transaction з ReadConcern(\'snapshot\') і WriteConcern(\'majority\'): у Content це MongoCorpusRepository._write_transaction, в Ingestion – MongoReplayStore._transaction. Клієнтський ліміт однієї транзакції – 20 с (COMMIT_TIMEOUT_SECONDS). Транзакція Content охоплює рівно один батч: документи, квитанцію в committed_batches, інкремент лічильника і події outbox.')
para('Повторний запис з тим самим ID нічого не ламає. Повторна доставка того самого batch_id повертає збережену квитанцію без запису. Документ з наявним _id і тим самим знімком рахується як дублікат. Документ з наявним _id, але іншою контрольною сумою знімка відкочує весь батч з підказкою виконати tools/ops/schema_migrate.py.')
para('Конкурентний запис використовує оптимістичну модель WiredTiger. Якщо дві транзакції вставляють той самий _id, друга отримує WriteConflict (код 112), а with_transaction повторює її з новим знімком, і документ стає дублікатом. Тест test_concurrent_batches_lose_and_duplicate_nothing надсилає 24 батчі паралельно й отримує 3 000 документів і 3 000 дублікатів без втрат. Документи з різними _id не конфліктують. Спільний лічильник розбито на 64 слоти, бо з одним документом-лічильником чотири записувачі працювали повільніше за одного.')
para('Дедлоків у цій схемі немає: транзакція MongoDB не чекає на документ, змінений іншою транзакцією, а одразу отримує WriteConflict. Очікування блокувань колекції обмежено 5 мс, транзакції старші за 60 с сервер скасовує. Конкурентні адміністративні дії (створення завдання й очищення історії) серіалізує інкремент документа replay_control.')
para('Між MongoDB і похідними сховищами діє узгодженість у кінцевому підсумку. Подія search.index пишеться в outbox у тій самій транзакції, що й батч. Диспетчер публікує її після коміту, а search_worker записує документ в індекс з версією як зовнішньою (version_type=external_gte), тож старіша подія не перекриє новішу. Правку видно в пошуку одразу після індексації (refresh=true); від збереження редакції до появи в результатах минуло 2,13 с.')
para('Для відображення документів на об\'єкти Python використано ODM Beanie. Модель CorpusDocument відкриває картку документа і виконує правку з умовою на версію: find_one за _id і version, потім $set і $inc версії. Якщо версію вже змінив інший редактор, фільтр нічого не знаходить, і API повертає 409. Модель ReplayJobDocument читає й очищає історію завдань імпорту. Масовий запис батчів і агрегації лишилися на PyMongo, бо там потрібні транзакції з кількома колекціями і конвеєри агрегації.')

h2('5.8 Логування і потоковий журнал')
para('Кожен процес пише журнал у форматі JSONL з ротацією в спільний том /runtime-logs. Базові рівні задає deploy/config/runtime-logging.yaml (root INFO, httpx WARNING). PATCH /api/v1/logs/{service}/level записує файл <service>.level, і процес перечитує його на ходу, без перезапуску. Фільтр рівня в GET /api/v1/logs повертає вибраний рівень і серйозніші, а параметр exact=true – лише вибраний.')
para('На рівні DEBUG клас MongoCommandTracer (contracts/db_tracing.py) пише кожну команду MongoDB з базою, колекцією, тривалістю і вузлом, а elasticsearch_trace() – кожен запит до Elasticsearch з took, кількістю шардів і повним часом відповіді. На рівні INFO трасувальник коштує одну перевірку isEnabledFor на команду.')
para('Сторінка «Журнал» отримує нові записи через Server-Sent Events: GET /api/v1/logs/stream спершу надсилає останні 50 записів, а потім кожен новий приблизно за 250 мс. Браузерний EventSource не вміє передати заголовок Authorization, тому сторінка читає потік через fetch і ReadableStream. Nginx віддає цей шлях без буферизації. Якщо потік обривається, сторінка переходить на опитування кожні 2 с і пробує відновити потік через 10 с. Значок «Наживо (SSE)» на рис. 5.11 показує, що потік працює.')
figure(UI / 'live-logs.png', 'Рисунок 5.11 – Операторський журнал з потоком SSE і фільтрами')
para('Без токена сторінка «Журнал» показує над журналом дві картки доступу (рис. 5.12). Ліва приймає токен оператора, права обмінює пароль на токен: сервер порівнює його з OPERATOR_PASSWORD, за невірного пароля повертає 401, а коли пароль на стенді не задано, – 503. Отриманий токен можна скопіювати або підставити в поле ліворуч.')
figure(UI / 'operator-access.png', 'Рисунок 5.12 – Картки доступу оператора: вхід із токеном і отримання токена за паролем')

# =================================================================== 6 ТЕСТУВАННЯ
h1('6 РЕЗУЛЬТАТИ ТЕСТУВАННЯ ТА СТАТИСТИКА')
h2('6.1 Автоматичні тести')
para('Набір тестів запускається командою python -m pytest. Без змінних середовища він перевіряє архітектуру, домен, адаптери з підробленими сховищами, API і UI-контракти. Живі тести вмикаються змінними TEST_MONGO_URL, TEST_SHARD_HOSTS, SHARDED_BASE_URL, RUN_SEARCH_STACK_TESTS і RUN_STACK_TESTS. Останній перезапускає воркери, mongos і PRIMARY трьох шардів посеред імпорту.')
para('14 грудня 2026 року повний прогін з усіма змінними стенда cs-sharded-replicated дав 289 passed, 0 skipped, 0 failed за 489,8 с. Тести, яких вимагають методичні вказівки, наведено в табл. 6.1.')
tcap('Таблиця 6.1 – Тести, що перевіряють вимоги методичних вказівок')
table(['Вимога', 'Тест', 'Час, с'], [
    ['Запис через шард-ключ на потрібний шард без втрат', 'test_mongo_runtime.py::test_hashed_shard_key_routes_one_document_to_one_shard_and_spreads_a_batch', '4,75'],
    ['Пошук документа з унікальним маркером', 'test_search_service.py::test_stand_search_finds_a_freshly_edited_marker_and_highlights_it', '12,62'],
    ['Пошук відсутнього маркера дає порожню відповідь 200', 'test_search_service.py::test_stand_search_for_a_missing_marker_is_an_empty_200', '2,08'],
    ['Читання на SECONDARY, точкове читання на PRIMARY', 'test_mongo_runtime.py::test_secondary_preferred_reads_reach_shard_secondaries_and_the_point_read_stays_on_primary', '4,84'],
    ['Імпорт, дублікати, пауза, перезапуски, збереження', 'test_stack_integration.py::test_real_import_search_duplicates_pause_restart_and_persistence', '208,20'],
], [4, 7, 1], small=True)
para('Тест запису обирає документ, записує його через CorpusCommandService і перевіряє, що explain через mongos дає SINGLE_SHARD, а шард збігається з власником діапазону в config.chunks для $toHashedIndexKey. Потім тест читає сирий BSON напряму з PRIMARY цього шарда і порівнює його з прочитаним через mongos. Батч із 600 документів має лягти на всі три шарди, а сума за шардами – збігтися з кількістю записаних. Тест пошуку змінює текст синтетичного документа на унікальний маркер marker-<hex>, чекає індексації й очікує рівно один збіг із підсвіченим маркером, а потім повертає текст. Фрагмент виводу цих тестів і підсумок прогону наведено на рис. 6.1.')
figure(UI / 'pytest-write-search.png', 'Рисунок 6.1 – Фрагмент виводу pytest: тести запису, пошуку й підсумок прогону')

h2('6.2 Приклади логів')
para('Рівень INFO фіксує корисну статистику: коміт кожного батча з кількістю нових документів, дублікатів і часом, завершення батча з checkpoint, кожен пошук зі станом, кількістю результатів і ознакою влучання в кеш, зміну темпу.')
code('2026-12-14T19:26:18.845Z content_worker INFO corpus_command_service',
     '  Committed batch=7bc00f97-40e3-5f37-8997-10bff5752144',
     '  job=2a377cda-5b5e-453a-92f2-c09654ebac5d documents=30 inserted=30',
     '  duplicates=0 elapsed_ms=472.8',
     '2026-12-14T19:26:18.858Z ingestion_worker INFO replay_store',
     '  Completed batch=a1b2e931-90b3-5016-952f-5f06c5d54e44 checkpoint=19590',
     '2026-12-14T13:36:35.159Z search_api INFO full_text_search_service',
     "  Search q='FURIA Esports Inferno' mode=all status=found results=79",
     '  cache_hit=False elapsed_ms=65.2',
     '2026-12-14T12:57:29.970Z ingestion_api INFO replay_operations',
     '  Replay job=500961ef-6272-4956-9fca-dcc8084c740c write rate changed',
     '  to 500 documents/s')
para('На рівні DEBUG видно кожну команду MongoDB з вузлом і тривалістю та кожен запит до Elasticsearch з часом рушія (took) і повним часом відповіді. Рівень вмикали лише на час прикладу, а потім повернули INFO.')
code('2026-12-14T19:26:10.915Z content_api DEBUG content_service.mongo',
     '  Mongo find db=content collection=source_documents duration_ms=22.21',
     '  node=mongos:27017 status=ok',
     '2026-12-14T19:26:10.956Z content_api DEBUG content_service.mongo',
     '  Mongo aggregate db=content collection=source_documents',
     '  duration_ms=60.93 node=mongos:27017 status=ok',
     'search_api DEBUG search_service.elasticsearch',
     '  ES POST /cs-documents/_search status=200 took_ms=101 shards=1/1',
     '  failed=0 response_ms=109.0')
para('WARNING з\'явився, коли тест перезапускав PRIMARY шардів: воркер Ingestion не встиг закомітити підтвердження за 20 с і повернув його в чергу, не витративши ліміт спроб.')
code('2026-12-14T19:32:26.673Z ingestion_worker WARNING',
     '  ingestion_service.infrastructure.messaging.runtime_broker',
     '  Replay store unavailable, completion requeued queue=corpus.completed',
     '  id=e77fd85c-ad92-5044-a6e2-2b7f90e4eaa6: No replay commit within 20 s')
para('ERROR записали диспетчер outbox і фоновий читач, коли під час виборів нового PRIMARY обірвалося з\'єднання. Жоден процес не впав: диспетчер лишив подію в outbox для повтору, читач повторив раунд. Логер обрізає повідомлення до 2 200 символів, тому кінця трасування в записі немає.')
code('2026-12-14T19:12:36.358Z content_dispatcher ERROR __main__',
     '  Content outbox dispatch failed; retained for retry',
     '  File "/app/backend/content_service/worker.py", line 51, in dispatch',
     '2026-12-14T19:12:37.715Z content_reader ERROR __main__',
     '  Shadow read control/metrics round failed; retrying',
     '  File "/app/backend/content_service/read_load.py", line 78, in report')

h2('6.3 Ризики за компонентами')
para('У табл. 6.2 зведено ризики кожного компонента: що саме відмовляє і за яких обставин, чи працює система далі повністю чи частково і як забезпечено відновлення. Стовпець «Перевірено» називає прогін, де механізм спрацював. Відмову виявляємо за станом ok або degraded на панелі «Стан кластера», записами WARNING і ERROR у журналі та зростанням backlog на панелі моніторингу.')
tcap('Таблиця 6.2 – Ризики за компонентами, поведінка системи і способи відновлення')
table(['Компонент', 'Що відмовляє і коли', 'Як працює система далі', 'Захист і відновлення', 'Перевірено'], [
    ['PRIMARY шарда', 'процес або контейнер зупинено чи вбито (SIGKILL), нестача пам\'яті', 'частково на 8–12 с, поки йдуть вибори; читання з SECONDARY і пошук працюють, далі повністю', 'вибори нового PRIMARY з двох членів, повтор транзакції, StoreUnavailable повертає батч у чергу без витрати спроб', REHEARSAL['primary']],
    ['SECONDARY шарда', 'зупинка одного з двох SECONDARY', 'повністю, бо більшість 2 з 3 лишається, а читання переходить на інший член', 'secondaryPreferred, член доганяє oplog після повернення', 'RUN_STACK_TESTS, тест читання на SECONDARY'],
    ['Увесь шард (3 члени)', 'зупинка всіх членів набору реплік', 'частково; запис стоїть, батчі чекають у черзі, списки й статистика дають degraded або помилку, пошук Elasticsearch працює', 'батчі повертаються в чергу; після старту шарда запис продовжується без втрат', REHEARSAL['shard']],
    ['Хост із членами всіх шардів', 'втрата машини або мережі (три хости)', 'повністю після виборів, бо в кожному наборі лишається 2 з 3 членів і mongos на інших хостах', 'priority ставить PRIMARY на різні хости; запис w:majority', 'репетиція на трьох хостах, 1 887 записів за 25 с'],
    ['mongos', 'зупинка процесу mongos', 'на одному хості Content недоступний до перезапуску, на трьох хостах працює через інші mongos', 'restart: unless-stopped, кілька mongos у рядку підключення', 'RUN_STACK_TESTS перезапускає mongos'],
    ['Кеш WiredTiger 0,25 ГБ', 'довгий MAX-запис, розподілені транзакції 2PC', 'частково; запис зависає, читання працює', 'запобіжник 60 с, кеш ≥ 0,5 ГБ, батч за шардом', 'підрозділ 7.3'],
    ['RabbitMQ', 'зупинка брокера', 'частково; читання, пошук і UI працюють, імпорт та індексація стоять', 'події лишаються в outbox MongoDB і публікуються після повернення', 'стенд cs-acceptance, 18.11.2026'],
    ['Воркери', 'SIGKILL посеред батча', 'частково; запис стоїть до перезапуску, решта працює', 'квитанція за batch_id, checkpoint лише неперервним префіксом', 'cs-acceptance; RUN_STACK_TESTS'],
    ['Повідомлення', 'постійна помилка обробки', 'повністю, інші батчі обробляються', '5 спроб, потім corpus.store.failed', 'тести брокера'],
    ['Elasticsearch', 'недоступність індексу', 'частково; пошук переходить на буквальний режим MongoDB (degraded)', 'подія search.index повертається в чергу, індекс доганяє після повернення', 'тести пошуку'],
    ['Redis', 'недоступність кешу', 'повністю, але без кешу й історії запитів', 'RedisSearchState пропускає помилки Redis', 'тести RedisSearchState'],
    ['Черга імпорту', 'запис повільніший за генератор', 'повністю, генератор чекає', 'REPLAY_MAX_OUTSTANDING = 20 000', 'backlog 19 698 у режимі MAX'],
    ['Томи даних', 'втрата або пошкодження диска', 'не працює до відновлення', 'corpus_backup.py restore, повторна індексація', '100 000 документів, 188,8 с індексації'],
    ['Дії оператора', 'помилкове видалення', 'залежить від команди', 'purge видаляє лише load-cs, reset вимагає --yes; руйнівні перевірки на cs-acceptance', 'purge після кожного досліду'],
], [2.2, 2.6, 3.4, 3.6, 2.6], small=True)
para('Відмова всього ноутбука зупиняє весь стенд, і захищає від неї лише профіль на трьох окремих машинах (підрозділ 6.5).')

h2('6.4 Запис і читання під навантаженням')
para('Методичні вказівки вимагають графіків RPS і затримки, починаючи з 10 RPS. Для запису ми провели ступінчастий прогін tools/load/write_read_ramp.py: завдання load-cs проходило темпи 10, 50, 100, 200, 400 і 800 док/с і MAX по 45 с на крок, а фоновий читач увесь час виконував 100 читань за секунду. Для кожного кроку інструмент рахував приріст load-cs у MongoDB, затримку коміту батча з логів content_worker і показники читача (табл. 6.3, рис. 6.2). Перед прогоном читач 40 с працював без запису: p50 3,6 мс, p95 12,8 мс.')
tcap('Таблиця 6.3 – Ступінчастий запис із фоновим читанням 100 чит/с')
table(['Ціль, док/с', 'Записано, док/с', 'Док. у батчі', 'Коміт p50 / p95, мс', 'Читання, чит/с', 'Читання p50 / p95, мс', 'Backlog'], [
    ['10', '10,0', '1', '141 / 306', '100,2', '11,3 / 50,7', '197'],
    ['50', '45,5', '5', '305 / 439', '100,3', '7,9 / 38,4', '2 520'],
    ['100', '88,0', '10', '296 / 485', '99,8', '8,0 / 42,8', '6 585'],
    ['200', '153,7', '20', '302 / 513', '99,8', '7,5 / 45,4', '16 245'],
    ['400', '237,3', '20', '300 / 440', '100,0', '6,1 / 37,8', '20 020'],
    ['800', '189,9', '80', '235 / 525', '100,1', '6,7 / 46,4', '20 000'],
    ['MAX', '541,0', '500', '414 / 560', '100,0', '5,6 / 28,7', '20 000'],
], [1.3, 1.5, 1.2, 1.8, 1.4, 1.9, 1.3], small=True)
figure(FR / 'write-read-ramp.png', 'Рисунок 6.2 – Темп запису і затримки при ступінчастому навантаженні')
para('До 100 док/с записаний темп майже дорівнює цільовому. Далі його обмежує час коміту: розподілена транзакція батча займає близько 300 мс, а content_worker виконує чотири такі транзакції одночасно (CONTENT_CONCURRENCY = 4). Батчі малі, бо їх розмір дорівнює десятій частині темпу, тож при 200 док/с за секунду вдається закомітити менше батчів, ніж створює виробник, і backlog росте. На кроці 400 він досяг межі 20 000. На кроці 800 черга вже була заповнена дрібними батчами з попереднього кроку, тому темп упав до 190 док/с. У режимі MAX батчі мають по 500 документів, і темп піднявся до 541 док/с.')
para('Фонове читання тримало 100 чит/с на кожному кроці без помилок, частка повторів не перевищила 18,2 %. Під записом p95 читання зріс з 12,8 до 38–51 мс, але лишився нижче 100 мс. Найгірша окрема секунда мала p95 315 мс на кроці 800. Після прогону cs_ops.py verify знайшов усі 66 558 підтверджених документів (missing 0), а purge видалив load-cs.')
para('Для пошуку ступінчасте навантаження давав інструмент tools/load/search_latency.py у відкритому циклі: затримка рахується від запланованого моменту відправлення, тож черга на клієнті не ховає сповільнення. Рисунок 6.3 показує p95 залежно від фактичного RPS для трьох потоків: лише нові фрази (Elasticsearch без кешу), реалістичний потік із кешем і повторами до 20 % та потік, повністю обслужений з Redis. Аналіз цих кривих наведено в підрозділі 7.2.')
figure(FR / 'search-latency-rps.png', 'Рисунок 6.3 – Затримка p95 пошуку залежно від фактичного навантаження')
para('Раніше, до оптимізації запиту пошуку, на стенді cs-sharded вимірювали пошук при 12 зап/с під час MAX-імпорту і паралельних правок (табл. 6.4). Тоді відповіді з Redis вкладалися в поріг лише без правок, а обхід кешу давав p95 понад 1,7 с.')
old(477, 'Таблиця 6.4 – Пошук при 12 зап/с на стенді cs-sharded (грудень 2026 року, до оптимізації)')
old_table(10)
olds(478, 480)

h2('6.5 Відмова і повернення шарда та хоста')
old(470)
para('На стенді cs-sharded-replicated відмову PRIMARY відтворює тест RUN_STACK_TESTS: він перезапускає PRIMARY кожного шарда посеред імпорту. Записи WARNING і ERROR з підрозділу 6.2 взято саме з цього прогону. Після нього стан кожного шарда знову ok (PRIMARY і два SECONDARY), а в корпусі 100 000 документів.')
_sr = REH['shadow_read']['200']
para(f'Генеральна репетиція захисту 14 грудня 2026 року (tools/ops/defense_rehearsal.py, результати в docs/coursework/stages/final-defense/rehearsal.json) повторила ці сценарії під записом. '
     f'Темп load-cs змінювали на ходу: ціль 20 док/с дала медіану {num(REH["write_rates"]["20"]["written_per_sec"]["median"])} док/с, ціль 50 дала {num(REH["write_rates"]["50"]["written_per_sec"]["median"])}, а MAX дав {num(REH["write_rates"]["MAX"]["written_per_sec"]["median"])}. '
     f'Фонове читання 200 чит/с вийшло на ціль за {num(_sr["reaction_s"])} с, частка повторів не перевищила {num(_sr["repeat_ratio_max"] * 100)} %. '
     f'Вставки росли лише на PRIMARY (близько 300 за секунду на кожному шарді), а запити – на SECONDARY (близько 30 за секунду на кожному). '
     f'Після SIGKILL PRIMARY шарда 2 новий PRIMARY з\'явився за {num(_pf["election_s"])} с, а старий член повернувся як SECONDARY за {num(_pf["rejoined_as_secondary_s"])} с після старту. '
     f'Поки шард 3 був зупинений повністю, запис стояв, кластер мав стан degraded, список документів повертав degraded, а пошук Elasticsearch працював. '
     f'Після старту шарда запис відновився за {num(_so["write_resumed_after_start_s"])} с. Команда verify знайшла всі {num(_v["confirmed"], 0)} підтверджених ID, відсутніх 0.')
old(471)
old(472,'Для трьох окремих машин підготовлено профіль sharded-replicated у deploy/three-host: на кожному хості A, B і C працюють по одному члену cfg-rs і кожного шарда та власний mongos. Пріоритети ставлять PRIMARY шардів на різні хости. Ми прогнали його на однохостовій репетиції simulate-one-machine.yml, де кожен «хост» має власний мережевий простір імен. Після зупинки всіх процесів хоста C shard3-rs обрав PRIMARY на A, і за 25 с через mongos хоста A записано 1 887 документів з w:majority. Після повернення C знову став PRIMARY shard3-rs, а через його mongos видно всі 2 248 документів. На справжніх VM Azure сценарій ще не запускався.')
para('Після кожного досліду з навантаженням ми звіряли записане командою cs_ops.py verify: вона порівнює підтверджені ID завдання з документами в MongoDB. Після знімків інтерфейсу звірено 42 060 документів, після ступінчастого прогону – 66 558; відсутніх і зайвих не знайшлося.')

h2('6.6 Перевірка інтерфейсу')
para('Скрипт tools/ops/ui_smoke_check.py відкриває інтерфейс у системному браузері Edge через Playwright, проходить усі вкладки і додаткові види (сторінку турніру, картку команди, перехід з пошуку до команди, порівняння маршрутизації) і збирає помилки консолі. Прогін 14 грудня дав 12 із 12 видів без помилок. Прогін 15 грудня після вирівнювання заголовних блоків і карток кластера також дав 12 із 12. Панель «Стан кластера» (рис. 6.4) розкладає три шарди і конфігураційний сервер сіткою 2\u00a0×\u00a02. Картки мають однакову висоту, а плашки членів стоять на одному рівні: адреса й роль, під ними відставання, ping і лічильники query та insert із темпом за секунду.')
figure(UI / 'cluster-status.png', 'Рисунок 6.4 – Панель «Стан кластера»: три шарди по три члени')
para('Синтетичні документи у видачі пошуку позначено плашкою «Синтетичний запис» і рамкою зліва, без штрихування фону, тож підсвічені збіги лишаються читабельними (рис. 6.5).')
figure(UI / 'search-synthetic.png', 'Рисунок 6.5 – Синтетичні записи у видачі повнотекстового пошуку')

# =================================================================== 7 ПРОДУКТИВНІСТЬ
old(473, '7 АНАЛІЗ ПРОДУКТИВНОСТІ ТА ВУЗЬКИХ МІСЦЬ')
h2('7.1 Пропускна здатність шарів')
para('Кожен шар конвеєра ми заміряли окремо інструментом tools/load/bottlenecks.py. Клієнт працював у мережі Docker (docker exec -i <контейнер> python -), тож переадресація порту Windows у WSL не потрапляла в цифри. Стенд: три шарди по три члени з кешем 0,25 ГБ, 100 000 документів, ноутбук з 12 ядрами і 11,6 ГБ пам\'яті для Docker. Результати наведено в табл. 7.1 і на рис. 7.1.')
tcap('Таблиця 7.1 – Виміряна пропускна здатність шарів')
table(['Шар', 'Результат', 'Що обмежує'], [
    ['Redis GET, значення 37,7 КБ', '9 426 GET/с (redis-benchmark), 3 335 GET/с одним з\'єднанням redis-py', 'мережа і копіювання байтів'],
    ['API пошуку з теплим кешем', '110 зап/с за p95 32,7 мс', 'CPU одного процесу uvicorn'],
    ['Elasticsearch без кешу', '30 зап/с за p95 96 мс', 'CPU одного вузла ES з купою 512 МБ'],
    ['Генератор load-cs', '1 584 док/с', 'один потік Python'],
    ['RabbitMQ, публікація', '136 513 док/с (4 видавці)', 'не обмежує'],
    ['RabbitMQ, споживання', '10 883–12 086 док/с', 'розбір JSON у споживачі'],
    ['MongoDB, запис', '1 шард: 1 262 док/с; 3 шарди: 829 док/с', 'витіснення з кешу, реплікація'],
    ['Конвеєр end-to-end, MAX', '687 док/с', 'запис у MongoDB'],
], [3.5, 5, 3.5])
figure(ROOT / 'docs/coursework/stages/final-defense/layer-throughput.png', 'Рисунок 7.1 – Лійка пропускної здатності шарів')
para('Найвужче місце запису – MongoDB. Під час MAX-конвеєра backlog тримався на 19 698 документах, тобто на межі REPLAY_MAX_OUTSTANDING. Генератор, здатний на 1 584 док/с, працював на 45 % ядра і чекав на коміти, а в черзі corpus.store у середньому лежало 1,3 повідомлення. Процеси MongoDB разом займали близько 7,5 ядра з 12: mongos 96 %, кожен член шарда 42–78 %.')
para('Частина навантаження походить не від застосунку. Без імпорту docker stats показував сплески CPU до 275 % на членах шардів і до 215 % на RabbitMQ: кожні 5 с у 13 контейнерах MongoDB healthcheck запускає mongosh, а RabbitMQ кожні 10 с запускає rabbitmq-diagnostics.')

h2('7.2 Теоретична і практична швидкість пошуку')
para('Запит без кешу проходить web, search_api і Elasticsearch, а запит із кешу проходить web, search_api і Redis. Позначимо через h частку влучань у кеш. Тоді шлях пошуку витримує R = 1 / ((1 − h) / R_ES + h / R_кеш), де R_ES = 30 зап/с і R_кеш = 110 зап/с за p95 не більше 100 мс. Redis тут не обмежує: навіть одне з\'єднання дає 3 335 GET/с.')
tcap('Таблиця 7.2 – Теоретична і практична пропускна здатність пошуку')
table(['Потік', 'h', 'Теоретично, зап/с', 'Практично'], [
    ['Лише нові фрази', '0', '30', '30 зап/с (p95 96 мс); 32 – понад поріг'],
    ['Кеш увімкнено, повторів ≤ 20 %', '0,147', '33,7', '30 зап/с (p95 92,9 мс); 35 – p95 2 007 мс'],
    ['Усе з кешу', '1', '110', '110 зап/с (p95 32,7 мс); 120 – p95 833 мс'],
], [4, 1, 2, 5])
para('Для реалістичного потоку з часткою влучань 0,147 формула дає 33,7 зап/с, а прогін – 30 зап/с. Різниця в 11 % пояснюється кроком навантаження: між 30 і 35 зап/с проміжних кроків не було. Відповідь із кешу має p50 8,6–11 мс, хоча GET у Redis займає 0,25 мс; решту часу забирають Nginx і Python-код search_api. Щоб перевищити 110 зап/с із кешем, потрібно кілька воркерів uvicorn, а для запитів без кешу – окремий хост або більша купа Elasticsearch.')
para('Перший змішаний прогін довелося повторити. У генераторі запитів QueryStream лише 1 263 різні фрази, і після прогріву вони всі вже лежали в Redis, тож влучань було 96 % замість заявлених не більше 20 %. Перед повтором ми видалили 1 200 ключів cs:search:v2:* і взяли кроки по 10 с, щоб увесь прогін уклався в пул свіжих фраз.')
para('Оптимізація запиту пошуку перед цими замірами зменшила середній took Elasticsearch для першої сторінки з 30,7 до 25,2 мс, а відповідь – з 35 до 26 КБ: track_total_hits обмежено 1 000, підсвічується один фрагмент на 160 символів, фасети рахуються лише для першої сторінки, а з _source прибрано повний текст і статистику гравців.')

h2('7.3 Один шард проти трьох при однаковому кеші')
para('Щоб відділити ефект шардування від ефекту пам\'яті, ми порівняли запис у тимчасову базу при однаковому сумарному кеші WiredTiger на шляху запису, 2 304 МБ: один шард з трьох членів по 768 МБ проти трьох шардів з дев\'яти членів по 256 МБ. Кожен батч – транзакція на 500 документів із новими UUID (табл. 7.3).')
tcap('Таблиця 7.3 – Запис в один і три шарди з однаковим сумарним кешем')
table(['Конфігурація', 'Паралельно', 'Середнє, док/с', '1-ша хв', 'Остання хв', 'Результат'], [
    ['1 шард × 768 МБ', '4', '1 262', '3 058', '567', '6 хв без помилок'],
    ['3 шарди × 256 МБ', '4', '829', '1 942', '–', 'зупинка на ~340-й с'],
    ['1 шард × 768 МБ', '8', '1 773', '3 775', '942', '6 хв без помилок'],
    ['3 шарди × 256 МБ', '8', '–', '–', '–', 'координатор завис на ~20 хв'],
], [3, 1.5, 1.8, 1.4, 1.6, 3.2], small=True)
para('На одному ноутбуці три шарди записують повільніше за один. Окремого заліза вони не додають: дев\'ять членів ділять ті самі ядра й диск. Батч із хешованим _id потрапляє на всі три шарди, тому кожна транзакція стає розподіленою: prepare на трьох PRIMARY, а координатор пише в config.transaction_coordinators з w:majority. На кожен член припадає лише 256 МБ кешу. Лічильник pages evicted by application threads показав, де бракує пам\'яті: на PRIMARY трьох шардів 748 тис., 117 тис. і 11 тис. витіснень, на SECONDARY – 1–2 тис. Тиснуть відкриті snapshot-транзакції на PRIMARY.')
para('При восьми паралельних транзакціях на PRIMARY shard1a 20 хв висіли insert із startTransaction і оновлення config.transaction_coordinators. Відставання реплік не було, кеш був заповнений на 77 %, killOp лишав операції в killPending. Допоміг лише перезапуск shard1a без зміни томів. При чотирьох транзакціях ситуація повторилася на 340-й секунді, але 60-секундний запобіжник у bottlenecks.py перервав прогін. Тому для довгих MAX-прогонів членам треба давати щонайменше 0,5 ГБ кешу або групувати батч за шардом.')
para('У ранішому короткому парному замірі на стенді cs-sharded один шард записував у середньому 1 336 док/с, а три шарди 1 014 док/с. p95 читання становив 11,80 і 15,23 мс відповідно, а під MAX-навантаженням зріс до 25,09 і 32,16 мс.')
para('На розподілених вузлах картина інша. Кожен шард отримує власні ядра, диск і кеш, тому пропускна здатність запису має рости майже пропорційно кількості шардів, доки батч групується за шардом і транзакція не стає розподіленою. Мережа між хостами додає кілька мілісекунд до кожного коміту з w:majority, бо підтвердження потрібне від члена на іншій машині. Тому на трьох машинах ми очікуємо виграш від трьох шардів, а на одному ноутбуці – програш. Профіль deploy/three-host для такого заміру підготовлено, але на справжніх VM його ще не запускали.')

h2('7.4 Деградація запису з часом, пауза і відновлення')
old(474, subs=[('Основний тест мав кеш', 'Основний 30-хвилинний тест мав кеш'), ('838 док/с.', '838 док/с (рис. 7.2).')])
old(475)
old(476, 'Рисунок 7.2 – Щосекундні заміри, 60-секундна медіана та пауза у MAX-прогоні')
old(481)
old(482, subs=[('кеш ОС.', 'кеш ОС. Обидва прогони порівняно на рис. 7.3.')])
old(483)
old(484, 'Рисунок 7.3 – Динаміка MAX-запису у вихідному та контрольному прогонах')
old(487, 'Зростання часу checkpoint і читань сторінок WiredTiger збіглося зі спадом темпу. За замірами табл. 7.3 падіння пояснює введення-виведення: на одному шарді за прогін кожен член записав з кешу 15–16 ГБ і прочитав назад близько 7 ГБ. Нові випадкові UUID лягають у випадкові сторінки B-дерев _id, хешованого _id і п\'яти вторинних індексів, і ці сторінки доводиться знову читати з диска. Дані й індекси вже на третій хвилині не вміщаються в кеш, і темп падає з 5 100 до 400–700 док/с.')
para('Пауза не повертає початковий темп: після хвилинної паузи запис відновився з 838 док/с проти 778 до неї, бо база вже наповнена і робочий набір індексів не вміщається в кеш. Короткий приріст дає завершений checkpoint. Контрольний прогін із кешем 0,35 ГБ на шард тримав 1 350,5 док/с, тобто розмір кешу впливає на темп сильніше за паузу.')
para('Отже, відповіді на три питання щодо швидкості запису такі:')
items('Швидкість запису з часом зменшується. У 30-хвилинному MAX-прогоні з кешем 0,25 ГБ стійке сповільнення почалося на 21-й хвилині, а темп упав із середніх 964 до 778 док/с за останні п\'ять хвилин. Причина – індекси _id, хешованого _id і вторинних полів перестають уміщатися в кеш WiredTiger, і сторінки доводиться читати з диска. Уникнути спаду допомагають більший кеш (щонайменше 0,5 ГБ на член), менше вторинних індексів для навантажувального корпусу (cs_ops.py reset --lean-indexes на окремому стенді), батчі, згруповані за шардом, і шарди на окремих машинах.',
      'Після зупинки на середині й повторного запуску темп відновлюється лише частково: 838 док/с після хвилинної паузи проти 778 до неї. Він залежить не від тривалості паузи, а від того, чи вміщається робочий набір індексів у кеш і чи завершився checkpoint. Початковий темп повертають лише очищення load-cs (cs_ops.py purge --compact) або більший кеш.',
      'Один шард на одному хості записує швидше за три (1 262 проти 829 док/с за однакового сумарного кешу), бо три шарди ділять ті самі ядра й диск, а кожна транзакція батча стає розподіленою. На окремих машинах очікуємо зворотне співвідношення (підрозділ 7.3).')

h2('7.5 Читання під активним записом')
para('Фоновий читач із ціллю 200 чит/с спершу працював 60 с без запису, потім 4 хв під MAX-імпортом (табл. 7.4).')
tcap('Таблиця 7.4 – Фонове читання 200 чит/с без запису і під MAX-імпортом')
table(['Стан', 'Чит/с', 'p50, мс', 'p95, мс', 'p95 найгіршої секунди, мс', 'Помилки', 'Повтори'], [
    ['Без запису', '192,9', '3,46', '17,6', '148,9', '0', '≤ 16,8 %'],
    ['MAX-імпорт, 687 док/с', '199,5', '12,6', '94,5', '935,4', 'до 4 за секунду', '≤ 18,5 %'],
], [3, 1.2, 1.2, 1.2, 2.2, 1.8, 1.4], small=True)
para('Під MAX-записом p50 читання зріс у 3,6 раза, p95 – у 5,4 раза. Читання йдуть на SECONDARY, але ці члени застосовують той самий oplog і ділять ті самі ядра з PRIMARY. При помірному записі до 800 док/с (табл. 6.3) p95 читання 100 чит/с не перевищував 51 мс.')

h2('7.6 Стратегії масштабування')
para('Заміри показують, що на одному хості кожен наступний компонент ділить ті самі ядра й диск. Тому стратегії масштабування ми впорядкували за тим, який шар вони розвантажують:')
items('Запис у MongoDB: рознести шарди на окремі машини (профіль deploy/three-host і три VM Azure), групувати документи батча за шардом, щоб транзакція не ставала розподіленою, давати членам щонайменше 0,5 ГБ кешу WiredTiger.',
      'Розмір батча: на низьких темпах малі батчі впираються в кількість транзакцій, тож нижню межу батча варто підняти або збільшити CONTENT_CONCURRENCY.',
      'Пошук без кешу: окремий хост або кілька вузлів Elasticsearch з більшою купою, репліки індексу для читання.',
      'Пошук із кешем: кілька воркерів uvicorn для search_api, бо 110 зап/с обмежує один процес Python.',
      'Читання: додати SECONDARY в шарди або окремі члени для аналітики з тегами read preference.',
      'Генератор: кілька процесів ingestion_worker, коли MongoDB перестане бути найвужчим місцем; RabbitMQ запасу вистачає.')

# =================================================================== 8 ВІДХИЛЕНІ РІШЕННЯ
old(364, '8 АНАЛІЗ ВІДХИЛЕНИХ РІШЕНЬ')
para('Протягом семестру частину рішень прийняли, перевірили на стенді й потім замінили. Розділ зберігає ці рішення разом з причинами відмови. Зведення наведено в табл. 8.1.')
tcap('Таблиця 8.1 – Відхилені рішення')
table(['Рішення', 'Чому розглядали', 'Чому відмовилися', 'Що використано'], [
    ['PostgreSQL для фактів і стану імпорту, партиціювання таблиць', 'зовнішні ключі, ACID, SQL-агрегати', 'дві системи транзакцій і два outbox; факти вже є в документах MongoDB', 'MongoDB (рішення D-mongo-only, 13.12.2026)'],
    ['Neo4j для зв\'язків гравців', 'дані утворюють граф', 'глибина запитів 1–3, тисячі вершин, похідна копія з власним конвеєром', 'агрегації MongoDB'],
    ['Пошук лише засобами MongoDB', 'на один компонент менше', 'немає стемінгу, нечіткого пошуку, ранжування й підсвічування', 'Elasticsearch, MongoDB як резерв'],
    ['Apache Spark для map-reduce', 'класичний інструмент розподіленої обробки', 'копіювання даних і ще один кластер', 'aggregate і mapReduce у MongoDB'],
    ['CTGAN для синтетики', 'популярна модель SDV', 'не завершився за 80 хв', 'TVAESynthesizer'],
    ['Kubernetes', 'промислове розгортання', 'накладні витрати на ноутбуці', 'Docker Compose'],
    ['Реальний краулер', 'додаткові бали', 'бани й ліміти API, час розробки', 'підготовлений файл і генератор load-cs'],
    ['Один документ-лічильник', 'простота', 'WriteConflict між записувачами', '64 слоти лічильника'],
], [3.2, 2.8, 3.8, 2.8], small=True)

h2('8.1 Початкова цільова архітектура')
para('У вересні 2026 року команда спроєктувала шість мікросервісів з поліглотним сховищем. Нижче збережено це обґрунтування, бо воно пояснює, від чого відштовхувалися подальші рішення. Чинну архітектуру описано в розділі 4.')
for i in (132, 133, 135):
    old(i)
old(134, subs=[('(розділ 8)', '(підрозділ 8.3)')])
old(136, subs=[('рис. 1', 'рис. 8.1')])
old(137)
old(138, 'Рисунок 8.1 – Цільова архітектура системи (вересень 2026 року)')
old(139, 'Цільова схема збережена у docs/diagrams/target-modules.mmd. Competition, Identity та Analytics залишаються програмними каркасами.')
olds(141, 145)
old(146, 'Розподіл документів і плани запитів спершу перевірено на стенді cs-sharded з одночленними шардами. Відмовостійкість реплік перевірено пізніше, на стенді cs-sharded-replicated (підрозділ 6.5).')
olds(148, 153)
old(191, 'Предметна область охоплює кілька різних за структурою категорій даних: офіційні результати матчів, текстові матеріали з неоднорідними метаданими і зв\'язки між гравцями та командами. Тому спершу передбачалося поліглотне сховище з окремим рушієм для кожного типу даних:')
old(192, 'У початковому плані кожен тип інформації закріплювався за окремим рушієм:')
old(193, 'PostgreSQL 16 (реляційне ядро competition_service) – відхилено 13 грудня 2026 року:')
olds(194, 197)
old(198, subs=[('дозволяє здійснювати ефективний пакетний запис (bulk write)', 'приймає пакетний запис (bulk write)')])
olds(199, 200)
old(201, subs=[('в розділі 8', 'у підрозділі 8.3')])
olds(202, 204)
old(205, 'Redis – спершу відкладено, на етапі фінальних перевірок реалізовано як кеш пошуку:')
old(206)
old(207, 'Обґрунтування: зниження затримки повторних звернень. Кешування порівнянь команд не реалізовано; Redis кешує результати повнотекстового пошуку (підрозділ 5.6).')

h2('8.2 PostgreSQL і партиціювання таблиць імпорту')
para('Абзаци цього підрозділу описують оцінку вересня–листопада 2026 року, коли PostgreSQL ще входив до стека. Чим закінчилося це рішення, сказано в кінці підрозділу.')
old(365, subs=[('(розділ 7)', '(додаток А.4)')])
old(366)
old(367, subs=[('(розділ 13)', '(підрозділ 4.3)'), ('Вбудоване шардування дозволяє виконати вимогу', 'Вбудоване шардування закриває вимогу')])
olds(368, 369)
old(373, 'Таблиця 8.2 – Відповідність потреб системи засобам RDBMS та NoSQL (оцінка вересня 2026 року)')
old_table(1)
old(374, subs=[('в розділі 9', 'в підрозділі 4.5')])
para('Перший варіант конвеєра, де стан імпорту й outbox Ingestion зберігав PostgreSQL, показано на рис. 8.2.')
old(231)
old(232, 'Рисунок 8.2 – Запис і читання корпусу на етапах 9–12 зі станом імпорту в PostgreSQL')
old(415, 'Завдання етапу 13 вимагало партиціювання і шардування для технології, яка зберігає найбільше даних.')
old(416)
olds(418, 419)
old(420, subs=[('табл. 13.1', 'табл. 8.3')])
old(421, 'Таблиця 8.3 – Перевірка політики очищення партицій')
old_table(5)
old(422)
para('13 грудня 2026 року стан імпорту перенесено в колекції ingestion.replay_jobs, replay_batches і replay_control MongoDB. Причини такі. Outbox і квитанції жили у двох СУБД з різними моделями транзакцій, тож кожна гарантія доставки мала дві реалізації. Таблиці імпорту потрібні лише до підтвердження батчів, а TTL-індекс MongoDB видаляє завершені квитанції без окремої логіки DROP і DETACH партицій. Структуровані факти матчів уже містяться в документах корпусу (template_version = "2"), тому реляційне сховище для них не було потрібне. Для перенесення історії попередньої версії написано імпортер tools/ops/import_replay_history.py з перевіркою конфліктів.')

h2('8.3 Графова база даних Neo4j')
old(370)
old(371, subs=[('(розділ 9)', '(підрозділ 4.5)')])
old(372, 'Тому окрему графову базу даних до стека не додано, а з каркаса видалено заглушки Neo4j. Схожих гравців і команди система рахує агрегаціями MongoDB за статистикою карт, а порт зв\'язків RelationshipReaderAdapter у каркасі analytics_service лишається заглушкою з обмеженим обходом $graphLookup глибиною 2–3. Повернення до графової моделі доцільне лише за появи глибоких обходів на значно більшому обсязі; тоді її можна додати як похідну проєкцію.')

h2('8.4 Пошук засобами MongoDB без Elasticsearch')
para('Методичні вказівки допускають, що для вузької предметної області пошуку вистачить основної бази. До етапу 15 так і було: content_service шукав буквальний фрагмент у заголовку й тексті через $regex без урахування регістру, з екрануванням спецсимволів, обмеженням довжини 200 символів і часу запиту 2 с.')
para('Такий пошук не знаходить словоформ (matches проти match), опечаток і не впорядковує результати за релевантністю. $regex без префікса не використовує індекс і читає всі документи на всіх трьох шардах. Текстовий індекс MongoDB ($text) додає стемінг, але допускає лише один такий індекс на колекцію, не підтримує нечіткий пошук і не повертає підсвічених фрагментів. Тому повнотекстовий пошук перенесли в Elasticsearch, а буквальний пошук MongoDB лишили резервним режимом на час недоступності індексу. Пропускну здатність резервного режиму під навантаженням ми не заміряли.')

old(217, '8.5 Кешування порівнянь команд у Redis')
olds(218, 220)
USED.add(221)
para('є семантично еквівалентними: частки перемог для двох порядків команд рахуються на одній спільній вибірці матчів і пов\'язані співвідношенням (7.1):')
formula(P[221]._p, '(7.1)')
where('де Winrate(A, B) – частка перемог команди A у спільних матчах з командою B.')
para('Тому ключ кешу, побудований із сирих параметрів запиту, дублював би записи, давав зайві промахи кешу (cache miss) і марно витрачав оперативну пам\'ять.')
old(222, 'Для цього планувався детермінований алгоритм нормалізації ключа:')
old(223, 'нормалізація рядків: назви або ідентифікатори команд переводяться в нижній регістр (lowercase), зайві пробіли видаляються;')
retext(224, [('Ідентифікація: Назви', 'ідентифікація: назви'), (').', ');')])
old(225, 'лексикографічне сортування: ідентифікатори впорядковуються за зростанням, тож обидва порядки параметрів дають одну й ту саму пару;')
old(226, 'генерація канонічного ключа: з упорядкованої пари складається рядок ключа, однаковий для обох порядків команд.')
old(227)
old(228, 'За промаху розрахунок мав виконуватися над статистикою analytics_service, а результат записуватися в Redis з обмеженим часом життя. analytics_service лишився каркасом, тому цю схему не реалізовано. Ідею нормалізації ключа перенесено в кеш повнотекстового пошуку (підрозділ 5.6).')

h2('8.6 Інші відхилені варіанти')
para('Spark для розподіленого збору не додавали: aggregate у MongoDB обробляє 100 000 документів за 160–1 468 мс і виконує фази map і combine на шардах, а Spark потребував би копіювання даних і окремого кластера. Kubernetes відкинули через накладні витрати на ноутбуці розробника. Реальний краулер (шлях Б методичних вказівок) замінили підготовленим файлом і генератором: краулер упирається в бани й ліміти API, а на оцінку його якість не впливає. Синтетичні серії й карти згенеровано моделлю TVAE, бо CTGAN на 300 епох не завершився за понад 80 хв.')

# =================================================================== 9 ВИСНОВКИ
old(488, 'ВИСНОВКИ')
para('У курсовій роботі створено розподілену систему збору, зберігання, повнотекстового пошуку й моніторингу даних про турніри та гравців Counter-Strike (варіант 28). Корпус зі 100 000 документів складається з 20 675 реальних записів набору Kaggle і 79 325 синтетичних, згенерованих моделлю TVAE з доменними перевірками. Генератор load-cs додає навантажувальні документи на ходу з темпом від 10 до 100 000 док/с або без обмеження.')
para('Сховище побудовано на MongoDB 7.0 з трьома шардами, кожен із трьох реплік. Хешований ключ _id розподілив документи майже порівну (33 123, 33 420 і 33 457). Запис іде на PRIMARY в транзакціях з w:majority, читання – на SECONDARY через secondaryPreferred. Транзакційний outbox і квитанції батчів дають ідемпотентну доставку через RabbitMQ: повторна доставка, перезапуск воркерів і вибори PRIMARY не призвели до втрат, що підтвердили звірки 42 060, 43 050 і 66 558 документів. Пошук виконує Elasticsearch, а Redis кешує результати за нормалізованим ключем з підтримкою кирилиці й стемінгу.')
para('Заміри показали, де межа системи на одному ноутбуці. Найвужчим місцем виявився запис у MongoDB. Конвеєр у режимі MAX тримає 687 док/с, хоча генератор здатний на 1 584 док/с, а RabbitMQ на 136 513 док/с. Пошук без кешу витримує 30 зап/с за p95 96 мс. З реалістичною часткою повторів виходить ті самі 30 зап/с проти 33,7 за формулою, а з теплим кешем 110 зап/с. Три шарди на одному хості записують повільніше за один (829 проти 1 262 док/с), бо кожна транзакція батча стає розподіленою, а кешу 0,25 ГБ на член не вистачає. Фонове читання 100 чит/с під записом до 800 док/с мало p95 не більше 51 мс.')
para('Під час роботи команда навчилася обирати тип бази за запитами предметної області, проєктувати шард-ключ і перевіряти маршрутизацію через explain, розводити запис і читання між членами набору реплік, будувати ідемпотентні конвеєри з outbox і квитанціями, вимірювати затримку у відкритому циклі і шукати вузьке місце по шарах, а не за загальним темпом. Окремий досвід дали відмови: зависання розподілених транзакцій при малому кеші ми знайшли лише через профілювання операцій на PRIMARY.')
para('Обмеження роботи такі. Усі вузли працюють на одному хості, тож справжнього мережевого розділення стенд не відтворює, а виграш від трьох шардів не проявляється. Профіль для трьох VM Azure підготовлено, але на справжніх машинах не запускали. Elasticsearch має один вузол без реплік. Ролей гравців, призових фондів і посилань на трансляції в джерелі немає. Сервіси competition_service, identity_service і analytics_service лишилися каркасами.')
para('Розвивати систему варто в такому порядку: рознести шарди на окремі машини і повторити заміри 1 проти 3 шардів, групувати батч за шардом, щоб уникнути двофазного коміту, додати вузли Elasticsearch і воркери search_api, підключити додаткове джерело з ролями гравців і призовими, а потім реалізувати аналітичні сервіси на тих самих колекціях MongoDB.')
old(489, 'На захисті послідовно показуються Docker Compose, імпорт і зміна темпу, стан кластера з читанням на SECONDARY, MongoDB explain, порівняння 1 проти N шардів, пошук із кешем, редагування синтетичного документа, журнал із потоком SSE, пауза запису і зупинка PRIMARY шарда. Сирі протоколи збережено в каталозі docs/coursework/stages репозиторію.')

# =================================================================== ПЕРЕЛІК ДЖЕРЕЛ ПОСИЛАННЯ
h1('ПЕРЕЛІК ДЖЕРЕЛ ПОСИЛАННЯ')
para('@@REFS@@')

# =================================================================== ДОДАТОК А
h1('ДОДАТОК А ХРОНОЛОГІЯ ВИКОНАННЯ ЕТАПІВ')
para('Додаток зберігає матеріали попередніх етапів, які описують перші версії каркаса і стенда. Основні дати наведено в табл. А.1.')
tcap('Таблиця А.1 – Хронологія виконання етапів')
table(['Дата', 'Що зроблено'], [
    ['13.09.2026', 'досліджено знімок набору Kaggle (етапи 1–2)'],
    ['14.09.2026', 'складено план приймання за методичними вказівками'],
    ['вересень 2026', 'спроєктовано архітектуру, класи й діаграми (етапи 3–5, 7–9)'],
    ['04.10.2026', 'перший контейнерний стенд з PostgreSQL (етап 6)'],
    ['18.11.2026', 'перевірки відмов на ізольованому стенді cs-acceptance'],
    ['19.11.2026', 'верифікація етапів 13–15: шарди, партиції, map-reduce, Elasticsearch'],
    ['25.11.2026', 'високонавантажений стенд: темп MAX, зупинка шарда, очищення load-cs'],
    ['12.12.2026', 'локальний MAX-прогін до міграції Ingestion'],
    ['13.12.2026', 'стан імпорту перенесено в MongoDB, PostgreSQL прибрано зі стека'],
    ['14.12.2026', 'стенд cs-sharded-replicated: заміри вузьких місць, 289 тестів, генеральна репетиція захисту'],
    ['15.12.2026', 'етапи 15′–21 зведено в додаток А.6, звіт вичитано за ДСТУ 3008:2015, повний прогін 297 тестів'],
], [3, 9])
old(155, 'А.1 Структура модулів')
olds(156, 159)
old(160, 'А.2 Класи та поля')
olds(161, 166)
old(167, 'А.3 Діаграми та перевірки')
olds(168, 174)
old(252, 'А.4 Перший контейнерний стенд')
old(251)
for i in range(253, 363):
    old(i, subs=[('***', '<приховано>')]) if '***' in P[i].text else old(i)
old(363, subs=[('(розділ 16)', '(додаток А.5)')])
h2('А.5 Результати етапів 9–15')
para('Склад основного стенда етапів 9–12 показано на рис. А.1.')
old(386)
old(387, 'Рисунок А.1 – Стенд етапів 9–12')
olds(451, 458)

h2('А.6 Результати етапів 15′–21')
para('Етапи 15′–21 виконано на стенді cs-sharded-replicated у грудні 2026 року. Нижче коротко описано, що дав кожен із них і де в основній частині звіту наведено подробиці.')
para('На етапі 15′ кластер отримав реплікацію. Конфігураційний набір cfg-rs і шарди shard1-rs, shard2-rs та shard3-rs мають по три голосуючі члени, тож кожен набір переживає втрату одного вузла. Запис іде з write concern majority, а Content читає з SECONDARY з readPreference secondaryPreferred і maxStalenessSeconds 90. Під час репетиції захисту після SIGKILL PRIMARY шарда 2 новий PRIMARY з\'явився за 12,8 с, а verify знайшов усі 94 800 підтверджених документів. Для трьох окремих машин підготовано каталог deploy/three-host з профілем sharded-replicated, де на кожному хості працює по одному члену кожного набору. Репетиція цього профілю на одній машині показала, що після зупинки хоста C shard3-rs переходить на хост A і за 25 с приймає 1 887 записів з w:majority, а після повернення C знову стає PRIMARY (підрозділ 6.5).')
para('Етап 16 стосувався міграцій. 13 грудня 2026 року стан імпорту перенесли з PostgreSQL у MongoDB, а історію завершених завдань переносить tools/ops/import_replay_history.py, який без прапорця --apply лише показує план. Шаблони документів мігрує tools/ops/schema_migrate.py з журналом у content.schema_migrations. Індекс Elasticsearch перейшов з cs-documents-v1 на cs-documents-v2 командою search_service.manage recreate з повторною індексацією content_service.reindex, а псевдонім cs-documents лишився тим самим. Корпус між стендами переносить tools/ops/corpus_backup.py, що звіряє кількість документів і SHA-256 архівів. Застосунок на трьох хостах підключається до зовнішніх mongos через EXTERNAL_MONGO_URL.')
para('На етапі 17 частину доступу до MongoDB переведено на ODM Beanie, що працює поверх асинхронного PyMongo. Модель CorpusDocument відкриває картку документа й виконує правку з умовою на версію, тому застаріла версія дає відповідь 409. Модель ReplayJobDocument читає, перелічує й очищає завдання імпорту. Транзакції батчів і агрегації лишилися на PyMongo, бо там потрібні сесії й конвеєри без накладних витрат ODM. Доменні сутності є звичайними dataclass, а перетворення між ними й документами виконують мапери інфраструктурного шару (підрозділ 5.7).')
para('Етап 18 описує транзакційні гарантії. Кожен батч записується однією транзакцією з snapshot і majority, яка охоплює документи, квитанцію, лічильник і подію outbox. Повторний запис з тим самим _id і тією самою контрольною сумою вважається дублікатом, а з іншою відхиляється. Дві транзакції з однаковим _id конфліктують, і друга повторюється після WriteConflict, а транзакції з різними _id не заважають одна одній завдяки 64 слотам лічильника. Песимістичних блокувань немає, тому класичних дедлоків теж немає. Єдине зависання дала розподілена транзакція з двофазним комітом при кеші 0,25 ГБ, від якого захищають більший кеш і обмеження часу. Elasticsearch і Redis оновлюються в кінцевому підсумку через outbox і RabbitMQ (підрозділ 5.7).')
para('Етап 19 додав керовані рівні логування DEBUG, INFO, WARNING і ERROR. Рівень кожного сервісу можна змінити без перезапуску, а на рівні DEBUG модуль contracts/db_tracing.py пише кожну команду MongoDB і кожен запит до Elasticsearch. Сторінка «Журнал» отримує записи наживо через Server-Sent Events з GET /api/v1/logs/stream і фільтрує їх за сервісом, рівнем і текстом. Доступ до журналу дає токен оператора, який можна отримати і за паролем (підрозділ 5.8).')
para('На етапі 20 діаграму класів чинної реалізації винесено на альбомну сторінку (рис. 4.1), а топології MongoDB перемальовано так, щоб було видно запис на PRIMARY і читання з SECONDARY (рис. 4.3). Знімки інтерфейсу зроблено в Edge скриптом tools/documentation/capture_ui_panels.py, а графіки навантаження побудовано з JSON-результатів замірів.')
para('Етап 21 зібрав ризики в табл. 6.2 разом зі способом відновлення для кожного компонента. Регламент відновлення спирається на tools/ops/cs_ops.py: команди shard stop, kill і start, перевірку verify і очищення purge. 15 грудня 2026 року з\'ясувалося, що після SIGKILL член шарда зберігає правильні документи, але може показувати застарілий лічильник колекції, і через це map-reduce рахував 98 353 документи замість 100 000. Тепер shard start після запуску виконує validate на кожному члені, і лічильник збігається з даними. Відмови перевіряють автоматичні тести з RUN_STACK_TESTS, руйнівні сценарії на ізольованому стенді cs-acceptance і генеральна репетиція захисту (підрозділи 6.3 і 6.5).')

print('не перенесено:', [(i, P[i].text[:70]) for i in range(86, 490) if i not in USED and P[i].text.strip()])

# ================================================================ збирання тіла
keep_until = P[86]._p
prefix = []
for child in body:
    if child is keep_until:
        break
    prefix.append(child)
sect = body.sectPr
for child in list(body):
    if child is not sect and child not in prefix:
        body.remove(child)
for el in seq:
    sect.addprevious(el)

# Однакове оформлення заголовків: H1 з нової сторінки, H2 за зразком.
for el in seq:
    style = el.xpath('./w:pPr/w:pStyle/@w:val') if el.tag == qn('w:p') else []
    if style and style[0] in ('1', '2'):
        el.remove(el.pPr)
        el.insert(0, copy.deepcopy(TPL['h1' if style[0] == '1' else 'h2'].pPr))

# Підписи рисунків по центру без відступу, підписи таблиць ліворуч без відступу.
for p in doc.paragraphs:
    t = p.text
    if re.match(r'^Рисунок [\dА]+\.\d+ – ', t):
        p.paragraph_format.first_line_indent = Cm(0)
    if re.match(r'^Таблиця [\dА]+\.\d+ – ', t):
        p.paragraph_format.first_line_indent = Cm(0)
    if re.match(r'^Таблиця [\dА]+\.\d+ – ', t):
        p.paragraph_format.keep_with_next = True  # назва таблиці не відривається від шапки
    for t_el in p._p.iter(qn('w:t')):  # «100 000» не розривається між рядками
        if t_el.text and re.search(r'\d \d{3}', t_el.text):
            t_el.text = re.sub(r'(?<=\d) (?=\d{3}(?!\d))', ' ', t_el.text)
    if p.paragraph_format.first_line_indent is not None and abs(p.paragraph_format.first_line_indent - Cm(1.27)) < 2000:
        p.paragraph_format.first_line_indent = Cm(1.25)


# ================================================================ прохід ДСТУ 3008:2015
from docx.shared import Pt
from docx.text.paragraph import Paragraph
from docx.enum.text import WD_ALIGN_PARAGRAPH

COURIER = 'Courier New'


def _texts(p_el):
    return [t for t in p_el.iter(qn('w:t'))]


def _is_code(p_el):
    fonts = p_el.xpath('./w:r/w:rPr/w:rFonts/@w:ascii')
    return bool(fonts) and all(f == COURIER for f in fonts)


def _sub_runs(p_el, fn) -> bool:
    """Застосовує fn до кожного w:t; якщо заміна зачіпає межу run-ів, переписує абзац одним run-ом."""
    ts = _texts(p_el)
    whole = ''.join(t.text or '' for t in ts)
    target = fn(whole)
    if target == whole:
        return False
    for t in ts:
        if t.text:
            t.text = fn(t.text)
    if ''.join(t.text or '' for t in ts) != target:
        if p_el.findall('.//' + MATH_NS + 'oMath'):
            raise AssertionError(f'посилання розірване між run-ами поруч із формулою: {whole[:80]}')
        set_text(p_el, target)
    return True


def _style(p_el):
    v = p_el.xpath('./w:pPr/w:pStyle/@w:val')
    return v[0] if v else ''


def _insert_at(p_el, index, text):
    pos = 0
    for t in _texts(p_el):
        n = len(t.text or '')
        if pos <= index <= pos + n and n:
            t.text = t.text[:index - pos] + text + t.text[index - pos:]
            return
        pos += n
    raise AssertionError('позиція поза абзацом')


def renumber(document):
    for p in document.paragraphs:
        el = p._p
        if _style(el) in ('1', '2'):
            _sub_runs(el, lambda t: re.sub(r'^\d+(?:\.\d+)?', lambda k: _shift(k.group(0)), t))
        elif not _is_code(el):
            _sub_runs(el, renum_refs)
    for t in document.tables:
        for row in t.rows:
            for cell in row.cells:
                for p in cell.paragraphs:
                    _sub_runs(p._p, renum_refs)


def cite(document):
    ps = document.paragraphs
    start = next(i for i, p in enumerate(ps) if _style(p._p) == '1' and p.text.strip() == 'ВСТУП')
    body_ps = [p for p in ps[start:] if _style(p._p) not in ('1', '2', 'a3') and not _is_code(p._p)
               and not re.match(r'^(Рисунок|Таблиця) ', p.text)]
    for key, anchor in CITE_AT:
        p = next((p for p in body_ps if anchor in p.text), None)
        assert p is not None, f'якір для [{key}] не знайдено: {anchor}'
        text = p.text
        m = re.compile(r'\.(?=\s|$)').search(text, text.index(anchor) + len(anchor))
        _insert_at(p._p, m.start() if m else len(text), f' [[{key}]]')
    order: list[str] = []
    for p in ps[start:]:
        for key in re.findall(r'\[\[(\w+)\]\]', p.text):
            if key not in order:
                order.append(key)
        _sub_runs(p._p, lambda t: re.sub(r'\[\[(\w+)\]\]', lambda k: f'[{order.index(k.group(1)) + 1}]', t))
    assert set(order) == set(REFS), ('джерела без посилань', set(REFS) - set(order))
    holder = next(p for p in document.paragraphs if p.text == '@@REFS@@')
    anchor = holder._p
    for n, key in enumerate(order, 1):
        el = new('text', f'{n}. {REFS[key]}')
        anchor.addnext(el)
        anchor = el
    holder._p.getparent().remove(holder._p)
    return order


def fix_lists(document):
    """Позиції переліку з малої літери, «;» між позиціями і «.» в кінці (п. 7.7.1–7.7.4)."""
    ps = document.paragraphs
    up = re.compile(r'([А-ЯІЇЄҐ])(?=[а-яіїєґ’\'])')
    for i, p in enumerate(ps):
        el = p._p
        if p.style.name != 'List Paragraph' or not p.text.strip() or _is_code(el) or p.text.startswith('GET '):
            continue
        ts = [t for t in _texts(el) if t.text]
        first = ts[0]
        first.text = up.sub(lambda k: k.group(1).lower(), first.text.lstrip(), count=1) if up.match(first.text.lstrip()) else first.text
        head = ''.join(t.text for t in ts)
        colon = head.find(': ')
        if 0 < colon < 70 and up.match(head, colon + 2):  # «Призначення: Збереження…» -> «призначення: збереження…»
            pos = 0
            for t in ts:
                if pos <= colon + 2 < pos + len(t.text):
                    j = colon + 2 - pos
                    t.text = t.text[:j] + t.text[j].lower() + t.text[j + 1:]
                    break
                pos += len(t.text)
        nxt = ps[i + 1] if i + 1 < len(ps) else None
        last = nxt is None or nxt.style.name != 'List Paragraph' or nxt.text.startswith('GET ')
        tail = [t for t in _texts(el) if t.text][-1]
        body_t = tail.text.rstrip()
        if body_t.endswith(':'):
            continue
        if last:
            tail.text = (body_t[:-1] if body_t[-1] in ';,' else body_t) + ('' if body_t.endswith('.') else '.')
        else:
            tail.text = (body_t[:-1] if body_t[-1] in '.,' else body_t) + ('' if body_t.endswith(';') else ';')


def dstu_layout(document):
    st = document.styles
    for name in ('Heading 1', 'Heading 2'):
        st[name].font.bold = True  # п. 7.1.20: розділи напівжирним; підрозділи – так само для однорідності
    pct = lambda t: re.sub(r'(?<=\d)%', '\u00a0%', t)  # п. 7.10.12: «65 %»
    children = list(document.element.body.iterchildren())
    def para(el):
        return Paragraph(el, document._body)
    for k, el in enumerate(children):
        if el.tag != qn('w:p'):
            continue
        p = para(el)
        pf = p.paragraph_format
        prev = children[k - 1] if k else None
        nxt = children[k + 1] if k + 1 < len(children) else None
        style = _style(el)
        text = p.text
        if not _is_code(el):
            _sub_runs(el, pct)
            # дефіс між словами як тире: «роботи - інформаційна» -> «роботи – інформаційна»
            _sub_runs(el, lambda t: re.sub(r'(?<=[а-яіїєґА-ЯІЇЄҐ»)]) - (?=[а-яіїєґА-ЯІЇЄҐ«(])', ' – ', t))
        if style == 'a3':  # «ЗМІСТ»: великими, напівжирним, 14 pt, по центру
            for r in p.runs:
                r.font.size = Pt(14); r.font.bold = True
            pf.alignment = WD_ALIGN_PARAGRAPH.CENTER
            pf.space_before, pf.space_after = Pt(0), Pt(24)
        elif style == '1':
            pf.alignment = WD_ALIGN_PARAGRAPH.CENTER  # дозволено посередині рядка (п. 7.1.20)
            pf.first_line_indent = Cm(0)
            pf.page_break_before = True
            pf.keep_with_next = True
            # відстань до тексту дає порожній рядок blank_lines(), а не інтервал стилю
            pf.space_before, pf.space_after = Pt(0), Pt(0)
        elif style == '2':
            pf.alignment = WD_ALIGN_PARAGRAPH.LEFT
            pf.first_line_indent = Cm(1.25)  # з абзацного відступу (п. 7.1.21)
            pf.keep_with_next = True  # не на останньому рядку сторінки (п. 7.1.25)
            pf.space_before, pf.space_after = Pt(0), Pt(0)
        elif el.xpath('.//a:blip') and not text.strip():
            pf.space_before, pf.space_after = Pt(0), Pt(0)
            pf.keep_with_next = True  # рисунок не відривається від підпису
        elif re.match(r'^Рисунок [\dА]+\.\d+ – ', text):
            pf.alignment = WD_ALIGN_PARAGRAPH.CENTER
            pf.first_line_indent = Cm(0)
            pf.space_before, pf.space_after = Pt(0), Pt(0)  # підпис впритул під рисунком
        elif re.match(r'^(Таблиця [\dА]+\.\d+ – |Продовження таблиці )', text):
            pf.alignment = WD_ALIGN_PARAGRAPH.LEFT
            pf.first_line_indent = Cm(1.25)  # назва таблиці з абзацного відступу (п. 7.6.8)
            pf.space_before, pf.space_after = Pt(0), Pt(0)  # назва впритул над таблицею
            pf.keep_with_next = True
        elif prev is not None and prev.tag == qn('w:tbl') and style not in ('1', '2'):
            pf.space_before = Pt(0)  # після таблиці стоїть порожній рядок blank_lines()
        if style == '1' and text.startswith('ДОДАТОК А '):  # п. 6.2.2: «ДОДАТОК А», під ним назва з великої літери
            title = text[len('ДОДАТОК А '):]
            set_text(el, 'ДОДАТОК А')
            r = el.xpath('./w:r')[-1]
            r.append(OxmlElement('w:br'))
            t = OxmlElement('w:t'); t.text = title[:1] + title[1:].lower(); r.append(t)
    fix_lists(document)
    fix_numbering(document)
    holder = next(i for i, p in enumerate(document.paragraphs) if p.text == 'ПЕРЕЛІК ДЖЕРЕЛ ПОСИЛАННЯ')
    refs = []
    for p in document.paragraphs[holder + 1:]:
        if _style(p._p) == '1':
            break
        p.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.LEFT  # довгі URL без розтягнутих прогалин
        refs.append(p)
    refs[-2].paragraph_format.keep_with_next = True  # останнє джерело не переходить на нову сторінку саме


# ================================================================ прохід POLISH (скіл humanizer)
# Архівні абзаци мали тире-вставки й ярлики «Слово: пояснення». Заміни пишуться у фінальній нумерації
# розділів; пробіл між розрядами чисел тут звичайний, функція сама ставить нерозривний.
POLISH = [
    ('; предметом – архітектура сервісів', ', а предметом є архітектура сервісів'),
    ('TVAESynthesizer – варіаційні автокодувальники', 'TVAESynthesizer, тобто варіаційні автокодувальники'),
    ('), друга – на таблиці карт', '), а друга на таблиці карт'),
    ('Повний шлях читання: UI →', 'Запит читання проходить шлях UI →'),
    ('→ MongoDB та назад.', '→ MongoDB і назад.'),
    ('GET /api/v1/documents/{id} – документ, GET /api/v1/corpus/statistics – показники. '
     'За замовчуванням сторінка містить 20 записів, максимум – 100.',
     'GET /api/v1/documents/{id} повертає один документ, а GET /api/v1/corpus/statistics повертає показники корпусу. '
     'За замовчуванням сторінка містить 20 записів, а найбільша сторінка містить 100.'),
    ('($match і частковий $group – фази map і combine)', '(у фазах map і combine це $match і частковий $group)'),
    ('($mergeCursors, зливний $group і $sort – фаза reduce)', '(у фазі reduce це $mergeCursors, зливний $group і $sort)'),
    ('Приклади запитів наведено в табл. 4.3: медіана семи запитів, ES – час виконання в Elasticsearch, '
     'HTTP – повний запит через Nginx.',
     'Приклади запитів наведено в табл. 4.3. Для кожного запиту взято медіану семи повторів. Стовпець ES показує '
     'час виконання в Elasticsearch, а стовпець HTTP показує повний запит через Nginx.'),
    ("WriteConcern('majority'): у Content це", "WriteConcern('majority'). У Content це"),
    ('_write_transaction, в Ingestion – MongoReplayStore', '_write_transaction, а в Ingestion MongoReplayStore'),
    ('Клієнтський ліміт однієї транзакції – 20 с', 'Клієнтський ліміт однієї транзакції становить 20 с'),
    ('а прогін – 30 зап/с', 'а прогін показав 30 зап/с'),
    ('а для запитів без кешу – окремий хост', 'а для запитів без кешу потрібен окремий хост'),
    ('та третя технологія – повнотекстовий пошук Elasticsearch – є вимогами завдання',
     'та повнотекстовий пошук Elasticsearch як третя технологія є вимогами завдання'),
    ('команди між собою – через серії та карти, серії й карти – з турнірами',
     'команди пов’язані між собою через серії та карти, а серії й карти пов’язані з турнірами'),
    ('а весь корпус – 100 000 документів', 'а весь корпус налічує 100 000 документів'),
    ('Переваги графових СУБД – обхід на довільну глибину без вартості з’єднань, алгоритми найкоротшого шляху та '
     'центральності на мільйонах вершин – проявляються',
     'Переваги графових СУБД, як-от обхід на довільну глибину без вартості з’єднань чи алгоритми найкоротшого шляху '
     'та центральності на мільйонах вершин, проявляються'),
    ('однакові команди – 5 930; рахунок не відповідає формату серії – 3 981',
     'однакові команди (5 930); рахунок не відповідає формату серії (3 981)'),
    ('вбивства команди не узгоджені зі смертями суперника – 156 835; некоректний рахунок раундів – 11 266; '
     'смертей більше, ніж раундів – 1 085',
     'вбивства команди не узгоджені зі смертями суперника (156 835); некоректний рахунок раундів (11 266); '
     'смертей більше, ніж раундів (1 085)'),
    ('Джерело набору: https://', 'Набір даних опубліковано за адресою https://'),
    ('Панель опитує API приблизно раз на секунду: ingestion надає стан завдань, content - збереження, '
     'search - результати пошуку.',
     'Панель опитує API приблизно раз на секунду. Ingestion повідомляє стан завдань, Content повідомляє стан '
     'збереження, а Search повертає результати пошуку.'),
    ('Невідомі значення залишаються невідомими: відсутність', 'Невідомі значення залишаються невідомими. Відсутність'),
    ('розподіленого зберігання: на трьох шардах', 'розподіленого зберігання, бо на трьох шардах'),
    ('Перевірка охопила всі 19 236 серій із картами: порушень', 'Перевірка охопила всі 19 236 серій із картами, і порушень'),
    ('CQRS реалізовано на рівні структури: операції зміни винесено до commands, читання – до queries.', 'CQRS реалізовано на рівні структури, тобто операції зміни винесено до commands, а читання до queries.'),
    ('Увесь мережевий код асинхронний: pymongo', 'Увесь мережевий код асинхронний і використовує pymongo'),
    ('Ці два потоки мають різні вимоги: запис має бути ідемпотентним і транзакційним, читання – швидким', 'Ці два потоки мають різні вимоги. Запис має бути ідемпотентним і транзакційним, а читання швидким'),
    ('RabbitMQ – брокер повідомлень, а не база даних: повідомлення', 'RabbitMQ є брокером повідомлень, а не базою даних, тому повідомлення'),
    ('повноту: сума лічильників груп має дорівнювати', 'повноту, тобто що сума лічильників груп дорівнює'),
    ('Фаза map справді розподілена: для map_pool', 'Фаза map справді розподілена, адже для map_pool'),
    ('Search не читає MongoDB: повну', 'Search не читає MongoDB, тому повну'),
    ('в MongoDB збігається: 20 675', 'в MongoDB збігається і становить 20 675'),
    ('інкременти зливаються: не частіше одного на секунду', 'інкременти зливаються і відбуваються не частіше одного разу на секунду'),
    ('Дедлоків у цій схемі немає: транзакція', 'Дедлоків у цій схемі немає, бо транзакція'),
    ('обмінює пароль на токен: сервер', 'обмінює пароль на токен. Сервер'),
    ('перезапускав PRIMARY шардів: воркер', 'перезапускав PRIMARY шардів, бо воркер'),
    ('Жоден процес не впав: диспетчер', 'Жоден процес не впав, бо диспетчер'),
    ('Далі його обмежує час коміту: розподілена', 'Далі його обмежує час коміту, адже розподілена'),
    ('тест RUN_STACK_TESTS: він перезапускає', 'тест RUN_STACK_TESTS, який перезапускає'),
    ('командою cs_ops.py verify: вона порівнює', 'командою cs_ops.py verify, яка порівнює'),
    ('Redis тут не обмежує: навіть', 'Redis тут не обмежує, бо навіть'),
    ('пояснюється кроком навантаження: між', 'пояснюється кроком навантаження, бо між'),
    ('Окремого заліза вони не додають: дев', 'Окремого заліза вони не додають, бо дев'),
    ('пояснює введення-виведення: на одному', 'пояснює введення-виведення, адже на одному'),
    ('Пауза не повертає початковий темп: після', 'Пауза не повертає початковий темп. Після'),
    ('Аналіз стосується цільової архітектури: на етапі', 'Аналіз стосується цільової архітектури, бо на етапі'),
    ('Обмеження PostgreSQL для проєкту: відсутність', 'PostgreSQL не підходив проєкту через відсутність'),
    ('Його не впроваджено: завдання', 'Його не впроваджено, бо завдання'),
    ('для всіх сховищ: похідні дані', 'для всіх сховищ, тому похідні дані'),
    ('зберігає MongoDB: колекція content.source_documents', 'зберігає MongoDB, де колекція content.source_documents'),
    ('лише зростали: записи не видалялися', 'лише зростали, бо записи не видалялися'),
    ('відсікання партицій: диспетчер', 'відсікання партицій. Диспетчер'),
    ('справді утворюють граф: гравці', 'справді утворюють граф, адже гравці'),
    ('Spark для розподіленого збору не додавали: aggregate', 'Spark для розподіленого збору не додавали, бо aggregate'),
    ('а is_total=False - 10 753.', 'а значення is_total=False мають 10 753.'),
    ('метаданих, Liquipedia - додатковим API-джерелом', 'метаданих, а Liquipedia стала додатковим API-джерелом'),
    ('Основне сховище - PostgreSQL.', 'Його основним сховищем є PostgreSQL.'),
    ('PostgreSQL обрано для структурованих фактів і транзакцій; MongoDB - для текстів із гнучкими метаданими; Elasticsearch - для пошуку', 'PostgreSQL обрано для структурованих фактів і транзакцій, MongoDB для текстів із гнучкими метаданими, а Elasticsearch для пошуку'),
    ('погоджено HTTP, для фонових команд і подій - RabbitMQ.', 'погоджено HTTP, а для фонових команд і подій RabbitMQ.'),
    ('Доставка – щонайменше одноразова;', 'Доставка відбувається щонайменше один раз;'),
    ('чи MongoDB - адаптерами', 'чи MongoDB є адаптерами'),
    ('а читання - PlayerQueryService', 'а читання делегує PlayerQueryService'),
    ('Узгодженістю: дані оновлюються', 'Узгодженістю, бо дані оновлюються'),
    ('Повністю: зовнішні ключі, транзакції', 'Повністю (зовнішні ключі, транзакції)'),
    ('Частково: немає з’єднань і цілісності', 'Частково, бо немає з’єднань і цілісності'),
    ('Повністю: агрегатні функції', 'Повністю (агрегатні функції)'),
    ('Частково: JSONB без шардування', 'Частково (JSONB без шардування)'),
    ('Повністю: документна модель, шардування', 'Повністю (документна модель, шардування)'),
    ('Частково: базовий пошук', 'Частково (базовий пошук)'),
    ('Повністю: інвертований індекс, аналізатори', 'Повністю (інвертований індекс, аналізатори)'),
]


def polish(document):
    nb = lambda t: re.sub(r'(?<=\d) (?=\d{3}(?!\d))', '\u00a0', t)
    paragraphs = list(document.paragraphs) + [p for t in document.tables for r in t.rows for c in r.cells
                                              for p in c.paragraphs]
    for a, b in POLISH:
        a, b = nb(a), nb(b)
        hits = [p for p in paragraphs if a in p.text]
        assert hits, f'POLISH: немає «{a[:70]}»'
        for p in hits:
            _sub_runs(p._p, lambda t: t.replace(a, b))
    for p in document.paragraphs:  # рядок з довгим URL не розтягується по ширині
        if 'https://' in p.text and not re.match(r'^\d+\. ', p.text):
            p.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.LEFT


# ================================================================ порожні рядки навколо заголовків, таблиць і рисунків
# Курсова робота не має реферату (його немає в методичних вказівках): після титулу одразу йде ЗМІСТ.
# Візуальне відділення елементів дають справжні порожні абзаци Times New Roman 14 pt, а не інтервали стилів:
# після заголовка розділу, до і після заголовка підрозділу, перед назвою таблиці й після таблиці, перед рисунком
# і після його підпису. Назва таблиці стоїть впритул над таблицею, підпис рисунка впритул під рисунком.
def _kind(el):
    if el.tag == qn('w:tbl'):
        return 'tbl'
    if el.tag != qn('w:p'):
        return ''
    style = _style(el)
    if style in ('1', '2'):
        return 'h' + style
    text = ''.join(t.text or '' for t in el.iter(qn('w:t')))
    if el.xpath('.//a:blip') and not text.strip():
        return 'img'
    if re.match(r'^Рисунок [\dА]+\.\d+ – ', text):
        return 'fcap'
    if re.match(r'^Таблиця [\dА]+\.\d+ – ', text):
        return 'tcap'
    if not text.strip() and not el.xpath('.//w:sectPr|.//w:fldChar|.//w:instrText|.//m:oMath'):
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


def blank_lines(document, landscape) -> int:
    body_el = document.element.body
    children = [c for c in body_el.iterchildren() if c.tag in (qn('w:p'), qn('w:tbl'))]
    start = next(i for i, c in enumerate(children) if _kind(c) == 'h1')  # ВСТУП: титул і зміст не чіпаємо
    skip = {id(e) for _before, img, cap in landscape for e in (img, cap)}  # альбомний рисунок стоїть сам на сторінці
    added = 0
    for a, b in zip(children[start:], children[start + 1:]):
        ka, kb = _kind(a), _kind(b)
        if ka not in GAP_AFTER and kb not in GAP_BEFORE:
            continue
        if 'empty' in (ka, kb) or kb == 'h1' or id(a) in skip or id(b) in skip:
            continue  # перед розділом стоїть розрив сторінки, порожній рядок там зайвий
        a.addnext(blank_paragraph(keep_next=ka in ('h1', 'h2')))
        added += 1
    return added



def fix_numbering(document):
    """Маркер переліку – тире, нумерація – «1)»; позиція з абзацного відступу 1,25 см (п. 7.7.2, 7.7.4)."""
    numbering = document.part.numbering_part.element
    used = {v for p in document.paragraphs if p.style.name == 'List Paragraph'
            for v in p._p.xpath('./w:pPr/w:numPr/w:numId/@w:val')}
    abstract = {n.find(qn('w:abstractNumId')).get(qn('w:val'))
                for n in numbering.findall(qn('w:num')) if n.get(qn('w:numId')) in used}
    for ab in numbering.findall(qn('w:abstractNum')):
        if ab.get(qn('w:abstractNumId')) not in abstract:
            continue
        for lvl in ab.findall(qn('w:lvl')):
            level = int(lvl.get(qn('w:ilvl')))
            fmt = lvl.find(qn('w:numFmt'))
            text = lvl.find(qn('w:lvlText'))
            if fmt.get(qn('w:val')) == 'bullet':
                text.set(qn('w:val'), '\u2013')
                rpr = lvl.find(qn('w:rPr'))
                if rpr is not None:
                    lvl.remove(rpr)
                rpr = OxmlElement('w:rPr')
                fonts = OxmlElement('w:rFonts')
                for a in ('w:ascii', 'w:hAnsi', 'w:cs'):
                    fonts.set(qn(a), 'Times New Roman')
                rpr.append(fonts)
                lvl.append(rpr)
            elif fmt.get(qn('w:val')) == 'decimal':
                text.set(qn('w:val'), f'%{level + 1})')
            suff = lvl.find(qn('w:suff'))
            if suff is None:
                suff = OxmlElement('w:suff')
                lvl.insert(list(lvl).index(text) + 1, suff)
            suff.set(qn('w:val'), 'space')
            ppr = lvl.find(qn('w:pPr'))
            if ppr is None:
                ppr = OxmlElement('w:pPr'); lvl.append(ppr)
            for x in ppr.findall(qn('w:ind')) + ppr.findall(qn('w:tabs')):
                ppr.remove(x)
            ind = OxmlElement('w:ind')
            ind.set(qn('w:left'), '0'); ind.set(qn('w:firstLine'), str(709 * (level + 1)))
            ppr.append(ind)
    for p in document.paragraphs:
        if p.style.name == 'List Paragraph':
            ppr = p._p.pPr
            for x in ppr.findall(qn('w:ind')):
                ppr.remove(x)
            ind = OxmlElement('w:ind'); ind.set(qn('w:left'), '0')  # перекриває відступ 1,27 см стилю
            lvl = p._p.xpath('./w:pPr/w:numPr/w:ilvl/@w:val')
            ind.set(qn('w:firstLine'), str(709 * (int(lvl[0]) + 1 if lvl else 1)))
            ppr.append(ind)

renumber(doc)
CITED = cite(doc)
dstu_layout(doc)
polish(doc)
format_tables(doc)
format_toc(doc)
BLANKS = blank_lines(doc, LANDSCAPE)
apply_landscape(body)
normalize_dashes(body)
for section in doc.sections:
    for part in (section.header, section.footer, section.first_page_header):
        normalize_dashes(part._element)
doc.save(OUT)
# Далі: python -X utf8 tools/documentation/finalize_report_layout.py – оновлює зміст у Word
# і додає «Продовження таблиці X.Y» там, де таблиця переходить на наступну сторінку.

# ================================================================ перевірки
d = Document(OUT)
bad = [p.text[:60] for p in d.paragraphs if re.search(r"\*\*|##|`|[\U0001F300-\U0001FAFF☀-➿]", p.text)]
shd = sum("w:shd" in c._tc.xml and 'w:fill="auto"' not in c._tc.xml for t in d.tables for r in t.rows for c in r.cells)
hl = sum(r.font.highlight_color is not None for p in d.paragraphs for r in p.runs)
caps = [p.text[:50] for p in d.paragraphs if re.match(r"^(Таблиця|Рисунок) \d", p.text) and " – " not in p.text[:25]]
print('dstu:', bad, shd, hl, caps)
stale = [p.text[:90] for p in d.paragraphs if re.search(
    r'(розділ(?:і|ах|у)? 1[0-9]|розділ(?:і|ах)? 2[01]|рис\. \d+[^.\d]|Рисунок \d+ |табл\. \d+\.\d|Запланована нормалізація|_score)', p.text)]
print('посилання на перевірку:')
for s in stale:
    print('  ', s)
figs = [p.text.split(' – ')[0] for p in d.paragraphs if re.match(r'^Рисунок [\dА]+\.\d+ – ', p.text)]
tabs = [p.text.split(' – ')[0] for p in d.paragraphs if re.match(r'^Таблиця [\dА]+\.\d+ – ', p.text)]
print('джерела:', CITED)
print('рисунки:', figs)
print('таблиці:', tabs, len(d.tables))
print('порожніх рядків:', BLANKS)
all_text = ''.join(t.text or '' for t in d.element.body.iter(qn('w:t')))
print('тире:', {hex(ord(c)): all_text.count(c) for c in '\u2014\u2e3a\u2e3b\u2013'}, '--:', all_text.count('--'))
print('прапорці CLI:', sorted(set(re.findall(r'--[a-zA-Z][a-zA-Z0-9-]*', all_text))), 'лишилось –прапорців:', re.findall(r'(?<![\w\-–′])–[a-zA-Z][a-zA-Z0-9-]*', all_text))
print('слів:', sum(len(p.text.split()) for p in d.paragraphs))
