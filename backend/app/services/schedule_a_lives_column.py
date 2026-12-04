"""Find covered-lives maxima using preserved text columns, not nearby numbers."""
from dataclasses import dataclass
from datetime import datetime
import re


_HEADER = re.compile(
    r"(?:approx(?:imate)?\.?\s*(?:#|number|no\.?)?\s*(?:of\s+)?)?"
    r"(?:persons?\s+covered|(?:number\s+of\s+)?people\s+covered(?:\s+as\s+of\s+(?:the\s+)?end\s+of(?:\s+(?:policy\s+|plan\s+)?year)?)?|group\s+covered|(?:employee\s+)?lives(?:\s+covered)?|"
    r"employee\s+count|subscribers?\s*/\s*members?)\s*:?", re.I)
_COUNT = re.compile(r"(?:\d+|\d{1,3}(?:,\d{3})+)\Z")
_WRAPPED_COVERED_HEADER = re.compile(r"\bpersons?\s+covered\s+at\s+(?:the\s+)?end\b", re.I)
_POLICY_YEAR_HEADER = re.compile(r"\bpolicy\s+or\s+contract\s+year\b", re.I)
_FROM_TO_HEADER = re.compile(r"\(f\)\s*from\s*:?.*\(g\)\s*to\b", re.I)
_NUMERIC_DATE = r"[0-9]{1,2}/[0-9]{1,2}/[0-9]{4}"
_COVERAGE_ROW = re.compile(
    rf"(?<!\S)(?P<count>[0-9,]+)\s{{2,}}{_NUMERIC_DATE}\s+{_NUMERIC_DATE}\s*$"
)
_SPLIT_COVERAGE_HEADING = re.compile(
    r"\bapproximate\s+number\s+of\s+persons\s+covered\s+(?:at|@)\s+end\s+of\s+policy\s+or\s*$", re.I,
)
_SPLIT_PERIOD_HEADING = re.compile(r"\bpolicy\s*/\s*contract\s+year\s*$", re.I)
_SPLIT_COUNT_CELL = re.compile(r"contract\s+year[ \t]+[-\u2013\u2014]{1,2}[ \t]+(?P<count>[\d,]+)[ \t]*", re.I)
_SPLIT_DATE_LABELS = re.compile(r"[ \t]*from[ \t]+thru[ \t]*", re.I)
_SPLIT_DATES = re.compile(rf"[ \t]*(?P<start>{_NUMERIC_DATE})[ \t]+(?P<end>{_NUMERIC_DATE})[ \t]*")
_BEGIN_END_LIVES = re.compile(r'\bNumber\s+of\s+covered\s+lives\s*:[ \t]*Beginning[ \t]*:[ \t]*'
    r'(?P<begin>\d+(?:,\d{3})*)[ \t]+Ending[ \t]*:[ \t]*(?P<end>\d+(?:,\d{3})*)(?![\d.])',re.I)


def beginning_ending_counts(text):
    return {(m['begin'].replace(',',''),m['end'].replace(',','')) for m in _BEGIN_END_LIVES.finditer(text or '')}



@dataclass(frozen=True)
class LivesColumnSelection:
    value: str
    page: int
    row: int
    source_text: str
    counts: tuple[str, ...]
    contracts: tuple[str, ...]
    ambiguous: bool = False


def lives_column_selections(pages: list[tuple[int, str]]) -> list[LivesColumnSelection]:
    selections = []
    for page, text in pages:
        lines = _joined_benefit_headers(text.splitlines())
        if total := _labelled_ending_total(page, text):
            selections.append(total)
        for index, header in enumerate(lines):
            if benefit := _benefit_lives_selection(page, lines, index):
                selections.append(benefit)
                continue
            inline=_BEGIN_END_LIVES.search(header)
            if inline and re.search(r'INSURANCE\s+INFORMATION',text,re.I) and re.search(r'FORM\s+5500[^\w\n]*SCHEDULE\s+A\b',text,re.I):
                contracts=tuple(sorted(set(re.findall(r'(?im)^\s*Policy\s+Number\s*:[ \t]*(\S+)[ \t]*$',text))))
                value=inline['end'].replace(',','')
                selections.append(LivesColumnSelection(value,page,index+1,
                    f'Counts in covered-lives column: {value}\n'+header,(value,),contracts,len(contracts)!=1))
                continue
            if wrapped := (_wrapped_coverage_selection(page, lines, index)
                    or _split_coverage_selection(page, lines, index)):
                selections.append(wrapped)
            cells = list(re.finditer(r"\S.*?(?=\s{2,}|$)", header))
            # Unaligned OCR/paragraphs do not establish a numeric column.
            if len(cells) < 2:
                if _HEADER.fullmatch(header.strip()):
                    nearby = lines[index + 1:index + 5]
                    if any(len(re.findall(r"(?<![A-Za-z0-9])\d[\d,]*(?:\.\d+)?(?![A-Za-z0-9])", row)) > 1
                           for row in nearby):
                        selections.append(LivesColumnSelection("", page, index + 1,
                            "Column positions cannot be verified:\n" + header + "\n" + "\n".join(nearby),
                            (), (), True))
                continue
            for position, cell in enumerate(cells):
                if not _HEADER.fullmatch(cell.group().strip()):
                    continue
                start = cell.start()
                end = cells[position + 1].start() if position + 1 < len(cells) else None
                policy_position = next((i for i, item in enumerate(cells)
                    if re.fullmatch(r"(?:policy|contract)(?:\s*(?:/|or)\s*policy)?\s+(?:number|no\.?|id|#)", item.group().strip(), re.I)), None)
                counts, source_rows, unreadable_rows, contracts = [], [], [], set()
                incomplete = False
                for offset, line in enumerate(lines[index + 1:], index + 1):
                    if not line.strip():
                        if counts:
                            break
                        # At most two wrapped header lines before data.
                        if offset > index + 2:
                            break
                        continue
                    parts = list(re.finditer(r"\S.*?(?=\s{2,}|$)", line))
                    if counts and not re.search(r"\s{2,}", line.strip()):
                        break
                    value = line[start:end].strip()
                    if value.lower() in {"covered", "count", "members", "persons"}:
                        continue
                    if re.search(r"\btotal\b", line, re.I) and not value:
                        break
                    # Cell slicing must not accept the trailing digit of a value
                    # which actually started in an adjacent column.
                    crossing = start > 0 and len(line) > start and not line[start - 1].isspace() and not line[start].isspace()
                    if not crossing and _COUNT.fullmatch(value):
                        counts.append(value.replace(",", ""))
                        source_rows.append((offset + 1, line))
                        if policy_position is not None:
                            pstart = cells[policy_position].start()
                            pend = cells[policy_position + 1].start() if policy_position + 1 < len(cells) else None
                            contract = line[pstart:pend].strip()
                            if contract:
                                contracts.add(contract.casefold())
                    elif len(parts) >= 2:
                        # Do not turn a partly unreadable table into a claimed
                        # authoritative maximum of only the readable rows.
                        incomplete = True
                        unreadable_rows.append(line)
                if not counts:
                    if incomplete:
                        selections.append(LivesColumnSelection("", page, index + 1,
                            header + "\nUnreadable covered-lives rows:\n" + "\n".join(unreadable_rows),
                            (), tuple(sorted(contracts)), True))
                    continue
                highest = max(counts, key=int)
                selected_row = next(row for (row, _line), value in zip(source_rows, counts) if value == highest)
                evidence = ("Highest lives-covered count selected: " + highest + "\n"
                            + "Counts in covered-lives column: " + ", ".join(counts) + "\n"
                            + header + "\n" + "\n".join(line for _, line in source_rows))
                if unreadable_rows:
                    evidence += "\nUnreadable covered-lives rows:\n" + "\n".join(unreadable_rows)
                selections.append(LivesColumnSelection(highest, page, selected_row, evidence,
                    tuple(counts), tuple(sorted(contracts)), incomplete or len(contracts) > 1))
    return selections


def _joined_benefit_headers(lines: list[str]) -> list[str]:
    """Join a rightmost lives heading printed above three labelled columns.

    PDF layout readers can order the taller lives heading before the other
    cells. Only this explicit, aligned four-column schema is joined. Data and
    column positions are untouched, so incomplete rows still fail closed.
    """
    result = list(lines)
    for index in range(len(lines) - 2):
        heading = lines[index]
        if not _HEADER.fullmatch(heading.strip()):
            continue
        cells = list(re.finditer(r"\S.*?(?=\s{2,}|$)", lines[index + 1]))
        if [re.sub(r'\s+', ' ', cell.group()).casefold() for cell in cells] != [
                'policy number', 'type of benefit', 'premium applied']:
            continue
        start = len(heading) - len(heading.lstrip())
        if start < cells[-1].end() + 2:
            continue
        continuation = lines[index + 2]
        if (continuation.strip().casefold() != 'covered'
                or abs(len(continuation) - len(continuation.lstrip()) - start) > 2):
            continue
        result[index] = ''
        result[index + 1] = lines[index + 1].rstrip().ljust(start) + heading.strip() + ' Covered'
        result[index + 2] = ''
    return result


def _benefit_lives_selection(page, lines, index):
    cells = list(re.finditer(r"\S.*?(?=\s{2,}|$)", lines[index]))
    if (len(cells) != 4 or [cell.group().casefold() for cell in cells[:3]] != [
            'policy number', 'type of benefit', 'premium applied']
            or not _HEADER.fullmatch(cells[3].group().strip())):
        return None
    # A centred heading can overlap the right-aligned premium amount in a text
    # layout. Read the complete typed row rather than slicing that amount.
    row_pattern = re.compile(r'^\s*(?P<contract>[A-Z0-9][A-Z0-9/-]*)\s{2,}'
        r'(?P<benefit>[A-Z][A-Z0-9/-]*)\s{2,}'
        r'\$\s*(?:\d+|\d{1,3}(?:,\d{3})+)\.\d{2}\s{2,}'
        r'(?P<count>\d+(?:,\d{3})*)\s*$', re.I)
    total_pattern = re.compile(r'^\s*Total\s+\$\s*(?:\d+|\d{1,3}(?:,\d{3})+)\.\d{2}\s*$', re.I)
    counts, contracts, rows, incomplete = [], set(), [], False
    for offset, line in enumerate(lines[index + 1:], index + 1):
        if not line.strip():
            if counts or incomplete:
                following = next((row for row in lines[offset + 1:] if row.strip()), '')
                if row_pattern.fullmatch(following) or ('$' in following and not total_pattern.fullmatch(following)):
                    incomplete = True
                break
            continue
        if line.strip().casefold() == 'covered': continue
        if total_pattern.fullmatch(line): break
        match = row_pattern.fullmatch(line)
        if match and match.start('count') >= cells[3].start():
            counts.append(match['count'].replace(',', ''))
            contracts.add(match['contract'].casefold())
            rows.append(line)
        elif re.search(r'\s{2,}', line.strip()):
            incomplete = True
            rows.append(line)
        else:
            if '$' in line:
                incomplete = True
                rows.append(line)
            break
    if not counts and not incomplete: return None
    highest = max(counts, key=int) if counts else ''
    quote = ('Highest lives-covered count selected: ' + highest + '\n'
        + 'Counts in covered-lives column: ' + ', '.join(counts) + '\n'
        + lines[index] + '\n' + '\n'.join(rows))
    return LivesColumnSelection(highest, page, index + 1, quote, tuple(counts),
        tuple(sorted(contracts)), incomplete or len(contracts) != 1)


def _labelled_ending_total(page, text):
    """Read a numbered ending-persons total, not employee benefit-row counts."""
    flat=re.sub(r'\s+',' ',text).strip()
    if not re.search(r'Schedule\s+A\s*\(Form\s*5500\)',flat,re.I):return None
    starts=list(re.finditer(r'Section\s+1\s*:\s*Coverage\b',flat,re.I))
    ends=list(re.finditer(r'Section\s+2\s*:',flat,re.I))
    if len(starts)!=1 or len(ends)!=1 or starts[0].end()>=ends[0].start():return None
    header=flat[starts[0].end():ends[0].start()]
    groups=re.findall(r'Group\s+Number\s*:\s*([A-Z0-9/-]+)',flat[:starts[0].start()],re.I)
    contracts=re.findall(r'\(D\)\s*Contract\s+or\s+([A-Z0-9/-]+)',header,re.I)
    counts=re.findall(r'Total\s*\(E\)\s*(\d+(?:,\d{3})*)(?![\d,.])',header,re.I)
    eins=re.findall(r'\(B\)\s*EIN\s*:\s*(\d{2}-\d{7})\b',header,re.I)
    naics=re.findall(r'\(C\)\s*NAIC\s+Code\s*:\s*(\d{5})\b',header,re.I)
    periods=re.findall(r'\(F\)\s*From\s*(?:\(F\)\s*)?(\d{4}-\d{2}-\d{2})\s*'
        r'\(G\)\s*To\s*(?:\(G\)\s*)?(\d{4}-\d{2}-\d{2})',header,re.I)
    if any(len(values)!=1 for values in (groups,contracts,counts,eins,naics,periods)):return None
    if groups[0].casefold()!=contracts[0].casefold():return None
    if not all(re.search(pattern,header,re.I) for pattern in (
            r'ID\s+Number',r'Approx\.?\s*no\.?\s*of\s*Persons\s+cov\.',
            # In one printed layout the total cell and wrapped contract label
            # are interleaved between the right-column At/End label lines.
            r'At\s+(?:Total\s*\(E\)\s*\d+(?:,\d{3})*\s+ID\s+Number\s+)?End\s+of\s+Policy\s+Year',
            r'Combined\s+Numbers',r'Policy\s+or\s+Contract\s+Year')):
        return None
    try:
        if datetime.strptime(periods[0][0],'%Y-%m-%d')>datetime.strptime(periods[0][1],'%Y-%m-%d'):return None
    except ValueError:return None
    count=counts[0].replace(',','')
    quote=f'Counts in covered-lives column: {count}\nGroup Number: {groups[0]}\n'+flat[starts[0].start():ends[0].start()]
    return LivesColumnSelection(count,page,0,quote,(count,),(contracts[0].casefold(),))


def _wrapped_coverage_selection(
    page: int, lines: list[str], index: int,
) -> LivesColumnSelection | None:
    """Read the count on a labelled coverage row preceding the From/To dates."""
    covered = _WRAPPED_COVERED_HEADER.search(lines[index])
    typed_header = re.search(r'\(e\)\s*Approximate\s+number\s+of\s+persons', lines[index], re.I)
    if (covered is None and typed_header is None) or index + 2 >= len(lines):
        return None
    if typed := _typed_coverage_selection(page, lines, index):
        return typed
    if covered is None:
        return None
    headers = lines[max(index - 1, 0):index + 2]
    if not any(_POLICY_YEAR_HEADER.search(header) for header in headers):
        return None
    from_to = _FROM_TO_HEADER.search(lines[index + 1])
    if from_to is None:
        return None
    row_index = index + 2
    if not lines[row_index].strip() and row_index + 1 < len(lines):
        row_index += 1
    row = lines[row_index]
    match = _COVERAGE_ROW.search(row)
    if match is None or not _COUNT.fullmatch(match["count"]):
        return None
    if not covered.start() <= match.start("count") < match.end("count") <= from_to.start():
        return None
    count = match["count"].replace(",", "")
    evidence = "\n".join([f"Counts in covered-lives column: {count}", *headers, row])
    return LivesColumnSelection(count, page, row_index + 1, evidence, (count,), ())


def _typed_coverage_selection(page, lines, index):
    """Use a fully labelled six-cell row when wrapped headers shift columns.

    EIN, NAIC, contract, count and the two dates must all have their printed
    roles. No nearby number or unlabelled maximum supplies the count.
    """
    row_pattern=re.compile(r'^\s*(?P<ein>\d{2}-\d{7})\s+(?P<naic>\d{5})\s+'
        r'(?P<contract>[A-Z0-9][A-Z0-9/_-]*)\s+(?P<count>\d+(?:,\d{3})*)\s+'
        rf'(?P<start>{_NUMERIC_DATE})\s+(?P<end>{_NUMERIC_DATE})\s*$',re.I)
    rows=[]
    for row_index in range(index+1,min(len(lines),index+7)):
        line=lines[row_index]
        if re.match(r'^\s*[2-9][.)]?\s+Insurance\b',line,re.I):break
        if match:=row_pattern.fullmatch(line):rows.append((row_index,match))
    if not rows:return None
    first_row=rows[0][0]
    header=' '.join(lines[max(0,index-3):first_row])
    if not all(re.search(pattern,header,re.I) for pattern in (
            r'\(b\)\s*EIN\b',r'\(c\)\s*NAIC',r'\(d\)\s*Contract\s+or',
            r'\(e\)\s*Approximate\s+number\s+of\s+persons',
            r'covered\s+at\s+(?:the\s+)?end\s+of\s+policy\s+or\s+contract',
            r'policy\s+or\s+contract\s+year',r'\(f\)\s*From',r'\(g\)\s*To')):
        return None
    for _,match in rows:
        try:
            if datetime.strptime(match['start'],'%m/%d/%Y')>datetime.strptime(match['end'],'%m/%d/%Y'):return None
        except ValueError:return None
    counts=tuple(match['count'].replace(',','') for _,match in rows)
    contracts=tuple(sorted({match['contract'].casefold() for _,match in rows}))
    quote='\n'.join(lines[max(0,index-3):rows[-1][0]+1])
    return LivesColumnSelection(counts[0],page,first_row+1,
        'Counts in covered-lives column: '+', '.join(counts)+'\n'+quote,
        counts,contracts,len(rows)!=1 or len(contracts)!=1)


def _split_coverage_selection(page: int, lines: list[str], index: int) -> LivesColumnSelection | None:
    """Read a benefit count whose dates are printed on the next row."""
    header = lines[index]
    if index + 2 >= len(lines) or not re.match(r"^\s*type of benefit:", header, re.I):
        return None
    period = _SPLIT_PERIOD_HEADING.search(header)
    if period is None:
        return None
    covered = _SPLIT_COVERAGE_HEADING.search(header[:period.start()])
    if covered is None:
        return None
    row, date_row = lines[index + 1:index + 3]
    if not row[:covered.start()].strip() or not _SPLIT_DATE_LABELS.fullmatch(row[period.start():]):
        return None
    count_cell = _SPLIT_COUNT_CELL.fullmatch(row[covered.start():period.start()].strip())
    dates = _SPLIT_DATES.fullmatch(date_row[period.start():])
    if count_cell is None or not _COUNT.fullmatch(count_cell['count']) or dates is None:
        return None
    try:
        if datetime.strptime(dates['start'], '%m/%d/%Y') > datetime.strptime(dates['end'], '%m/%d/%Y'):
            return None
    except ValueError:
        return None
    count = count_cell['count'].replace(',', '')
    evidence = '\n'.join((f'Counts in covered-lives column: {count}', header, row, date_row[period.start():]))
    return LivesColumnSelection(count, page, index + 2, evidence, (count,), ())
