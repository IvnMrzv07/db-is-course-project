"""Фінальна верстка звіту у Word після restructure_final_report.py (лише Windows з Microsoft Word).

    python -X utf8 tools/documentation/finalize_report_layout.py [--pdf artifacts/report.pdf]

python-docx не знає, де Word розриває сторінки, тому цей крок виконує сам Word через COM (PowerShell):
1. оновлює поле змісту (TOC) і примусово ставить у ньому Times New Roman 14 pt;
2. проходить таблиці по черзі; якщо рядок таблиці починається на наступній сторінці, ділить таблицю
   перед цим рядком, вставляє абзац «Продовження таблиці X.Y» з розривом сторінки і повторює шапку;
   якщо на нову сторінку переходить лише останній рядок, разом із ним переноситься попередній;
3. прибирає порожній рядок-роздільник, який потрапив на перший рядок сторінки (там він нічого не відділяє);
4. ще раз оновлює зміст (номери сторінок змінилися) і поля, зберігає DOCX і, за потреби, PDF для перегляду.
Потім звіт проходить перевірки скілу dstu-docx.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from docx import Document

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / 'Звіт з курсової роботи Кіберспортивні турніри та гравці.docx'
PREFIX = 'Продовження таблиці'

# Скрипт PowerShell лише з ASCII: Windows PowerShell 5.1 читає файл без BOM у кодовій сторінці ANSI.
WORD_SCRIPT = r'''
param([string]$Docx, [string]$Prefix, [string]$Pdf, [string]$Json)
$ErrorActionPreference = 'Stop'
$word = New-Object -ComObject Word.Application
$word.Visible = $false
$word.DisplayAlerts = 0
$log = @()
try {
  $doc = $word.Documents.Open($Docx, $false, $false)
  foreach ($toc in $doc.TablesOfContents) { $toc.Update() }
  $doc.Repaginate()
  $i = 1
  while ($i -le $doc.Tables.Count) {
    $t = $doc.Tables.Item($i)
    $n = $t.Rows.Count
    $split = 0
    if ($n -ge 3) {
      $prev = $t.Rows.Item(1).Range.Information(3)
      for ($r = 2; $r -le $n; $r++) {
        $p = $t.Rows.Item($r).Range.Information(3)
        if ($p -gt $prev) { $split = $r; break }
        $prev = $p
      }
      # a lone last row is not left on the next page: the previous row moves with it
      if ($split -eq $n -and $n -ge 4) { $split = $n - 1 }
    }
    if ($split -ge 3) {
      # number of the table from the caption or an earlier continuation line above it
      $para = $t.Range.Paragraphs.Item(1).Previous(1)
      $number = ''
      while ($para -ne $null) {
        $m = [regex]::Match($para.Range.Text, '^\s*[\u0422\u041f]\S*\s(?:\S+\s)?((?:[0-9]+|\u0410)\.[0-9]+)')
        if ($m.Success) { $number = $m.Groups[1].Value; break }
        $para = $para.Previous(1)
      }
      $cols = $t.Rows.Item(1).Cells.Count
      $head = @()
      for ($c = 1; $c -le $cols; $c++) { $txt = $t.Cell(1, $c).Range.Text; $head += $txt.Substring(0, $txt.Length - 2) }
      $new = $t.Split($split)
      $gap = $new.Range.Paragraphs.Item(1).Previous(1)
      $gap.Range.InsertBefore("$Prefix $number")
      $gap = $new.Range.Paragraphs.Item(1).Previous(1)
      $gap.Format.PageBreakBefore = -1
      $gap.Format.FirstLineIndent = 35.45  # 1.25 cm: paragraph indent (DSTU 3008:2015, 7.6.9)
      $gap.Format.LeftIndent = 0
      $gap.Format.Alignment = 0
      $gap.Format.KeepWithNext = -1
      $gap.Format.SpaceBefore = 0
      $gap.Format.SpaceAfter = 0
      $gap.Range.Font.Bold = 0
      $gap.Range.Font.Size = 14
      $gap.Range.Font.Name = 'Times New Roman'
      $row = $new.Rows.Add($new.Rows.Item(1))
      for ($c = 1; $c -le $cols; $c++) {
        $cell = $new.Cell(1, $c)
        $cell.Range.Text = $head[$c - 1]
        $cell.Range.Font.Bold = -1
        $cell.Range.ParagraphFormat.Alignment = 1
      }
      $new.Rows.Item(1).HeadingFormat = -1
      $new.Rows.Item(2).HeadingFormat = 0
      $log += @{ table = $i; row = $split; number = $number }
      $doc.Repaginate()
    }
    $i++
  }
  # an empty separator line that lands on the first line of a page separates nothing: remove it
  $doc.Repaginate()
  $first = 0
  foreach ($h in $doc.Paragraphs) {
    if ($h.OutlineLevel -eq 1 -and $h.Range.Text.Trim().Length -gt 0) { $first = $h.Range.Start; break }
  }
  $removed = @()
  $q = $doc.Paragraphs.Item(1)
  while ($q -ne $null) {
    $nextq = $q.Next(1)
    if ($q.Range.Start -gt $first -and $q.Range.Text -eq "`r" -and $q.Range.InlineShapes.Count -eq 0 `
        -and $q.Range.Fields.Count -eq 0 -and -not $q.Range.Information(12) -and $q.Range.Information(10) -eq 1) {
      $removed += $q.Range.Information(3)
      $q.Range.Delete() | Out-Null
      $doc.Repaginate()
    }
    $q = $nextq
  }
  $doc.Fields.Update() | Out-Null
  foreach ($toc in $doc.TablesOfContents) {
    $toc.Update()
    $toc.Range.Font.Name = 'Times New Roman'
    $toc.Range.Font.Size = 14
  }
  $pages = $doc.ComputeStatistics(2)
  $count = $doc.Tables.Count
  $doc.Save()
  if ($Pdf) { $doc.ExportAsFixedFormat($Pdf, 17) }
  $doc.Close()
  @{ pages = $pages; splits = $log; tables = $count; page_top_blanks_removed = $removed } | ConvertTo-Json -Depth 4 | Out-File -Encoding utf8 $Json
} finally {
  $word.Quit()
}
'''


def run_word(pdf: Path | None) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        script = Path(tmp) / 'layout.ps1'
        script.write_text(WORD_SCRIPT, encoding='ascii')
        result_path = Path(tmp) / 'result.json'
        subprocess.run(['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(script),
                        '-Docx', str(OUT), '-Prefix', PREFIX, '-Pdf', str(pdf or ''), '-Json', str(result_path)],
                       check=True, timeout=1800)
        return json.loads(result_path.read_text(encoding='utf-8-sig'))


def checks() -> None:
    d = Document(OUT)
    bad = [p.text[:60] for p in d.paragraphs if re.search(r"\*\*|##|`|[\U0001F300-\U0001FAFF☀-➿]", p.text)]
    shd = sum("w:shd" in c._tc.xml and 'w:fill="auto"' not in c._tc.xml for t in d.tables for r in t.rows for c in r.cells)
    hl = sum(r.font.highlight_color is not None for p in d.paragraphs for r in p.runs)
    caps = [p.text[:50] for p in d.paragraphs if re.match(r"^(Таблиця|Рисунок) \d", p.text) and " – " not in p.text[:25]]
    print('dstu:', bad, shd, hl, caps)
    sizes = {}
    for t in d.tables:
        for s in re.findall(r'<w:sz w:val="(\d+)"', t._tbl.xml):
            sizes[int(s) / 2] = sizes.get(int(s) / 2, 0) + 1
    print('кегль у таблицях, pt:', dict(sorted(sizes.items())))
    print('продовження:', [p.text for p in d.paragraphs if p.text.startswith(PREFIX)])
    print('секції:', [(s.orientation, round(s.page_width.cm, 1)) for s in d.sections])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--pdf', type=Path, help='зберегти також PDF для перегляду сторінок')
    options = parser.parse_args()
    result = run_word(options.pdf.resolve() if options.pdf else None)
    print(json.dumps(result, ensure_ascii=False))
    checks()
    return 0


if __name__ == '__main__':
    sys.exit(main())
