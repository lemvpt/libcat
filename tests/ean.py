"""EAN and ASIN handling of "Fill from reference", offline (web answers are stubbed): python tests/ean.py"""
import json, os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ['DATA_DIR'] = os.environ['LIBRARY_ROOT'] = tempfile.mkdtemp()
from app import importer as I

asked, answers, fails = [], {}, []
def http_get(url, delay=0, tries=0):
    asked.append(url)
    return next(((st, json.dumps(b)) for k, (st, b) in answers.items() if k in url), (404, ''))
I.http_get = http_get

def check(name, ok, extra=''):
    print('ok  ' if ok else 'FAIL', name, '' if ok else extra)
    if not ok: fails.append(name)

def look(q, **a):
    asked.clear(); answers.clear(); answers.update({k.replace('_', '.'): v for k, v in a.items()})
    return I.lookup_reference(q)

book = {'ISBN:9780141036144': {'title': 'Nineteen eighty-four'}}
for q in ('9780141036144', 'EAN: 978-0-14-103614-4', 'EAN13 9780141036144', 'ISBN-13: 978-0-14-103614-4', 'ISBN 0-14-103614-1', '0141036141', '9780141036144 51299'):
    r, s = look(q, openlibrary_org=(200, book))
    check(f'book: {q}', r and r['isbn'] == '9780141036144' and len(asked) == 1, (r, s, asked))
r, s = look('9770028083095', crossref_org=(200, {'message': {'title': 'Nature', 'publisher': 'Springer'}}))
check('magazine: ISSN from the EAN', r == {'title': 'Nature', 'publisher': 'Springer'} and '0028-0836' in asked[0], (r, asked))
check('ISSN ending in X', I.ean_issn('9772434561000') == '2434-561X')
for q in ('UPC 761568001853', '761568001853 00111'):
    r, s = look(q, upcitemdb_com=(200, {'items': [{'title': 'B.P.R.D. 2', 'category': 'Media > Books > Comic Books'}]}))
    check(f'product: {q}', r == {'title': 'B.P.R.D. 2', 'type': 'comic'} and '0761568001853' in asked[-1], (r, asked))
r, s = look('761568001853', upcitemdb_com=(429, {}))
check('daily limit is explained', r is None and 'try again later' in s, s)
r, s = look('5051892007009'); check('not found', r is None and s == 'EAN 5051892007009 not found', s)
r, s = look('9780141036145'); check('wrong check digit is told, nothing sent', r is None and 'check the digits' in s and not asked, (s, asked))

for q in ('ASIN: 0141036141', 'https://www.amazon.co.uk/Nineteen-Eighty-Four/dp/0141036141/ref=sr_1_1?x=1'):
    r, s = look(q, openlibrary_org=(200, book)); check(f'printed book: {q[:40]}', r and r['isbn'] == '9780141036144', (r, s))
gr = [{'bookTitleBare': 'Atomic Habits: An Easy Way', 'author': {'name': 'James Clear'}}]
for q in ('B07D23CFGR', 'asin b07d23cfgr', 'https://www.amazon.com/Atomic-Habits-ebook/dp/B07D23CFGR?th=1', 'https://www.amazon.es/gp/product/B07D23CFGR/', 'amazon.com/dp/B07D23CFGR'):
    r, s = look(q, goodreads_com=(200, gr))
    check(f'Kindle: {q[:50]}', r == {'type': 'book', 'title': 'Atomic Habits', 'subtitle': 'An Easy Way', 'authors': ['Clear, James']}, (r, s))
r, s = look('B08G9PRS1K', audible_com=(200, {'product': {'title': 'Project Hail Mary', 'authors': [{'name': 'Andy Weir'}], 'release_date': '2021-05-04', 'language': 'english'}}))
check('audiobook', r == {'type': 'audiobook', 'title': 'Project Hail Mary', 'authors': ['Weir, Andy'], 'year': 2021, 'language': 'en'}, r)
r, s = look('B0ZZZZZZZ9'); check('unknown ASIN', r is None and s.startswith('ASIN B0ZZZZZZZ9 not found'), s)
check('Amazon is never asked', not any('amazon.' in u for u in asked), asked)
print('\nFAILURES: ' + ', '.join(fails) if fails else '\n all passed'); sys.exit(bool(fails))
