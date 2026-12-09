"""Local minimisation and approximate date interpretation. No provider calls.

This is pseudonymisation, not guaranteed anonymisation. The survivor must review
this copy and can supply additional terms to hide before requesting extraction.
"""
import calendar
import re
from datetime import date, timedelta

CONTACT_PATTERNS = [
    r'[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}',
    r'https?://[^\s<>]+',
    r'(?<!\w)@[\w.\-]{2,}',
    r'(?<!\w)\+?\d[\d ()\-]{7,}\d(?!\w)',
    r'\b\d+\s+(?:[A-Z][\w-]+\s+){1,5}(?:Street|Road|Avenue|Close|Drive|Lane)\b',
]
PERSON_CONTEXT = re.compile(r'\b(?i:my name is|named|called|person was|sender was)\s+([A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2})')
DATE_LIKE = re.compile(r'\d{4}-\d{2}-\d{2}|\d{1,2}[/-]\d{1,2}[/-]\d{2,4}')


def reduce_story(text, known_terms=()):
    spans = []
    terms = [term.strip() for term in known_terms if term and len(term.strip()) >= 2]
    terms.extend(match.group(1) for match in PERSON_CONTEXT.finditer(text))
    for term in sorted(set(terms), key=len, reverse=True):
        for match in re.finditer(r'(?<!\w)' + re.escape(term) + r'(?!\w)', text, re.I):
            spans.append((match.start(), match.end()))
    for pattern in CONTACT_PATTERNS:
        for match in re.finditer(pattern, text):
            if not DATE_LIKE.fullmatch(match.group().strip()):
                end=match.end()
                if pattern in (CONTACT_PATTERNS[1], CONTACT_PATTERNS[2]):
                    while end>match.start() and text[end-1] in '.,;:!?': end-=1
                spans.append((match.start(), end))
    # Merge overlapping spans so a hidden full name cannot be partly restored.
    merged = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]: merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else: merged.append((start, end))
    mapping, by_value, parts, cursor = {}, {}, [], 0
    for start, end in merged:
        value = text[start:end]
        token = by_value.get(value.casefold())
        if token is None:
            token = f'⟦PRIVATE_{len(mapping)+1}⟧'
            mapping[token] = value
            by_value[value.casefold()] = token
        parts.extend([text[cursor:start], token]); cursor = end
    parts.append(text[cursor:])
    return ''.join(parts), mapping


def restore_quote(text, mapping):
    for token, value in mapping.items(): text = text.replace(token, value)
    if '⟦' in text or '⟧' in text: raise ValueError('partial_private_token')
    return text


def month_shift(anchor, delta):
    year, month = divmod(anchor.year * 12 + anchor.month - 1 + delta, 12)
    return date(year, month + 1, min(anchor.day, calendar.monthrange(year, month + 1)[1]))


def date_window(phrase, anchor):
    """Ranges retain uncertainty; never pretend that 'a few months' is a day."""
    if not phrase: return dict(precision='unknown', start=None, end=None)
    text = phrase.strip().casefold()
    text = re.sub(r'\s+back$', ' ago', text)
    text = re.sub(r'\bnights?\b', 'days', text)
    def result(precision, start, end): return dict(precision=precision, start=start.isoformat(), end=end.isoformat())
    for pattern in ('%Y-%m-%d', '%d %B %Y', '%d %b %Y', '%B %d, %Y', '%b %d, %Y'):
        from datetime import datetime
        try:
            exact = datetime.strptime(phrase.strip(), pattern).date()
            return result('day', exact, exact)
        except ValueError: pass
    if text in ('today', 'this morning', 'this afternoon', 'this evening', 'tonight'):
        return result('day', anchor, anchor)
    if re.fullmatch(r'yesterday(?: morning| afternoon| evening| night)?',text): return result('day', anchor-timedelta(days=1), anchor-timedelta(days=1))
    if text == 'last month':
        previous=month_shift(anchor,-1)
        return result('month',previous.replace(day=1),previous.replace(day=calendar.monthrange(previous.year,previous.month)[1]))
    if text == 'last year': return result('year',date(anchor.year-1,1,1),date(anchor.year-1,12,31))
    if re.fullmatch(r'(?:maybe |about |roughly |approximately )?(?:a few|few|a couple of) (?:days|weeks|months|years) ago', text):
        return dict(precision='range',start=None,end=None)
    if text in ('a few weeks ago','few weeks ago','a couple of weeks ago'):
        return dict(precision='range',start=None,end=None)
    if text in ('a few months ago','few months ago','a couple of months ago'):
        return dict(precision='range',start=None,end=None)
    words={'one':1,'two':2,'three':3,'four':4,'five':5,'six':6,'seven':7,'eight':8,'nine':9,'ten':10,'a':1,'an':1}
    match=re.fullmatch(r'(?:about |maybe |roughly |approximately )?(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten|a|an) (day|week|month|year)s? ago',text)
    if match:
        value=int(match[1]) if match[1].isdigit() else words[match[1]]
        if value < 1 or value > 90: return dict(precision='unknown',start=None,end=None)
        unit=match[2]
        if text.startswith(('about ','maybe ','roughly ','approximately ')) or unit=='week':
            return dict(precision='range',start=None,end=None)
        if unit=='day':
            target=anchor-timedelta(days=value)
            return result('day',target,target)
        if unit=='month':
            target=month_shift(anchor,-value)
            return result('month',target.replace(day=1),target.replace(day=calendar.monthrange(target.year,target.month)[1]))
        if anchor.year-value>0: return result('year',date(anchor.year-value,1,1),date(anchor.year-value,12,31))
    return dict(precision='unknown',start=None,end=None)

TIME_PHRASES = re.compile(
    r'\b(?:\d{4}-\d{2}-\d{2}|\d{1,2} (?:January|February|March|April|May|June|July|August|September|October|November|December) \d{4}'
    r'|(?:maybe |about |roughly |approximately )?(?:a few|few|a couple of|\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten|a|an) (?:days?|nights?|weeks?|months?|years?) (?:ago|back)'
    r'|yesterday(?: morning| afternoon| evening| night)?|this morning|this afternoon|this evening|today|tonight|last month|last year)\b', re.I)


def source_time_phrases(text):
    return [match.group() for match in TIME_PHRASES.finditer(text)]


def ordering_hint(phrase, anchor):
    """Tentative sort position only. Never becomes an asserted event date.

'A few' uses a rough position for arranging review cards, not a date range or
probability. These cards always keep order_uncertain=True for human correction.
"""
    window=date_window(phrase,anchor)
    if window['start']:
        start=date.fromisoformat(window['start']);end=date.fromisoformat(window['end'])
        return (start.toordinal()+end.toordinal())/2
    if not phrase:return None
    text=re.sub(r'^(?:maybe|about|roughly|approximately)\s+','',phrase,flags=re.I)
    text=re.sub(r'\s+back$', ' ago', text, flags=re.I)
    text=re.sub(r'\bnights?\b', 'days', text, flags=re.I)
    if text!=phrase:return ordering_hint(text,anchor)
    if re.fullmatch(r'(?:a few|few|a couple of) days ago',text,re.I):return (anchor-timedelta(days=3 if 'few' in text.casefold() else 2)).toordinal()
    if re.fullmatch(r'(?:a few|few|a couple of) years ago',text,re.I):return month_shift(anchor,-36).toordinal()
    if re.fullmatch(r'(?:a few|few|a couple of) weeks ago',text,re.I):return (anchor-timedelta(weeks=3)).toordinal()
    if re.fullmatch(r'(?:a few|few|a couple of) months ago',text,re.I):return month_shift(anchor,-3).toordinal()
    match=re.fullmatch(r'(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten|a) weeks? ago',text,re.I)
    if match:
        words={'one':1,'two':2,'three':3,'four':4,'five':5,'six':6,'seven':7,'eight':8,'nine':9,'ten':10,'a':1}
        value=int(match[1]) if match[1].isdigit() else words[match[1].casefold()]
        return (anchor-timedelta(weeks=value)).toordinal()
    return None
