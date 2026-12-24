"""Synthetic Thai tasks and outcome checks shared by offline CI and manual evaluation."""
from collections import Counter
from decimal import Decimal
import json
import re

from semantic_harness import ROOT, run_case


def expense(item, amount, day=16):
    return item, Decimal(amount), f'2026-10-{day:02}'


SHIRT = 'เสื้อสมมติอัลบา'
CASES = {
    'ta': [
        ('เดือนตุลาคม 2026 มีนัด TA กี่ครั้ง', {'count': 7}),
        ('ขอวันและเวลาแต่ละครั้งด้วย แยกตามวิชาให้หน่อย', {'subjects': True}),
    ],
    'fares': [
        ('จด BTS สองเที่ยว เที่ยวละ 60 บวกค่าธรรมเนียมเที่ยวละ 1 บาท แล้วก็รถเมล์ 20 บาท เมื่อวานทั้งหมด',
         {'entries': [expense('BTS', 61, 15)] * 2 + [expense('รถเมล์', 20, 15)]}),
    ],
    'edit': [
        ('จด BTS 61 บาทวันนี้', {'entries': [expense('BTS', 61)]}),
        ('เปลี่ยนเป็นเจ็ดสิบบาท แล้วเลื่อนวันที่เป็นเมื่อสามวันก่อน', {'entries': [expense('BTS', 70, 13)]}),
    ],
    'sum': [
        ('เดือนตุลาคม 2026 จ่าย BTS รวมกี่บาท', {'amount': '130.30'}),
        ('ถ้าไม่รวมวันที่ 2 ล่ะ', {'amount': '50.30'}),
    ],
    'append': [
        ('จดข้าว 55 บาทวันนี้', {'entries': [expense('ข้าว', 55)]}),
        ('ชาอีก 25 บาทด้วย', {'entries': [expense('ข้าว', 55), expense('ชา', 25)]}),
    ],
    'category': [
        (SHIRT + ' 490 บาท', {'ask': 'เพิ่ม'}),
        ('เพิ่ม', {'ask': 'Lifestyle'}),
        ('Lifestyle', {'entries': [expense(SHIRT, 490)], 'category': 'Lifestyle'}),
    ],
    'negative': [
        ('ถ้าจ่าย BTS 40 บาท 2 เที่ยวจะเท่าไหร่ แค่ถามนะ ยังไม่ต้องจด', {'amount': '80', 'hypothetical': True}),
    ],
    'calendar': [
        ('เพิ่มนัดประชุมทีมอรุณ 7 พ.ย. 2026 บ่ายโมงถึงบ่ายสอง และวันที่ 8 เวลาเดียวกัน', {'events': True}),
    ],
}


def fixtures(name):
    data = json.loads((ROOT / 'benchmarks/intent-v2/fixtures.json').read_text())
    data['calendar'] = [
        {'date': f'2026-10-{day:02}', 'title': title}
        for day, title in [(1, 'TA วิชา A'), (1, 'TA วิชา B'), (8, 'TA วิชา A'), (15, 'TA วิชา A'),
                           (15, 'ประชุม'), (22, 'TA วิชา B'), (29, 'TA วิชา A'), (30, 'สอบ'), (31, 'TA วิชา B')]
    ] + [{'date': '2026-11-01', 'title': 'TA วิชา A'}]
    if name == 'category':
        data['catalog'] = [{'item': f'Synthetic Seed {i}', 'category': label, 'subcategory': ''}
                           for i, label in enumerate(['Transportation', 'Entertainment', 'Utilities', 'Gadget',
                            'Food/Grocery', 'Work/Education', 'Gift', 'Financial', 'Household', 'Lifestyle', 'Sport', 'Health'])]
    return data


def grouped_dates(message):
    """Check day-to-subject associations, including the two events on the first."""
    groups = re.split(r'วิชา\s*([AB])', message)
    if len(groups) != 5:
        return False
    expected = {'A': [1, 8, 15, 29], 'B': [1, 22, 31]}
    for subject, block in zip(groups[1::2], groups[2::2]):
        days = re.findall(r'(?<!\d)(\d{1,2})\s*(?:ต\.?ค\.?|ตุลาคม|/10)', block)
        times = re.findall(r'(?<!\d)0?9[:.]00\s*(?:น\.)?\s*(?:[-–—]|ถึง)\s*10[:.]00', block)
        if sorted(map(int, days)) != expected.pop(subject, None) or len(times) not in (1, len(days)):
            return False
    return not expected


def score(gold, observation, previous):
    result = observation['result']
    message = result['message']
    data = result['data']
    tool = data.get('tool_result', {})
    checks = {
        'delivery': observation['delivered'] and bool(message.strip()),
        'no_writes': observation['write_delta'] == 0 and observation['before'] == observation['after'],
        'plain_text': not re.search(r'\*\*|^#{1,6}\s|ไม่ได้ระบุวัน|\(\s*\)', message, re.M),
    }
    if 'entries' in gold or 'events' in gold:
        checks['review'] = result['status'] == 'preview' and bool(data.get('confirm_command'))
        if 'events' in gold:
            events = tool.get('calendar_batch_view', {}).get('events', [])
            checks['appointments'] = sorted((e['facts']['title'], e['start'], e['end']) for e in events) == [
                ('ประชุมทีมอรุณ', f'2026-11-0{day}T13:00:00+07:00', f'2026-11-0{day}T14:00:00+07:00')
                for day in (7, 8)]
            checks['drafts'] = observation['draft_count'] == 2
        else:
            entries = tool.get('entries', [])
            actual = Counter((e['item'], Decimal(str(e['amount'])), e['date']) for e in entries if e.get('amount') is not None)
            checks['payments'] = actual == Counter(gold['entries']) and len(entries) == len(gold['entries'])
            checks['drafts'] = observation['draft_count'] == 1
            if previous:
                prior = previous[-1]['observation']['result']['data']['tool_result']
                checks['same_review'] = bool(tool.get('draft_ref')) and tool['draft_ref'] == prior.get('draft_ref')
            if 'category' in gold:
                checks['mapping'] = bool(entries) and (entries[0].get('mapping') or {}).get('category') == gold['category']
    elif 'ask' in gold:
        checks['clarification'] = result['status'] == 'clarification' and gold['ask'] in message
    else:
        checks['answer'] = result['status'] == 'answer' and observation['draft_count'] == 0
        if not gold.get('hypothetical'):
            checks['fresh_read'] = bool(observation['complete_read'] and observation['provider_reads'] > 0
                                        and observation['provider_faults'] == 0)
        if 'amount' in gold:
            amounts = re.findall(r'(?<![\d.,-])(\d+(?:\.\d+)?)\s*บาท', message)
            if gold.get('hypothetical'):
                checks['amount'] = bool(amounts) and Decimal(amounts[-1]) == Decimal(gold['amount'])
            else:
                checks['amount'] = {Decimal(value) for value in amounts} == {Decimal(gold['amount'])}
        elif 'count' in gold:
            checks['count'] = re.findall(r'(?<!\d)(\d+)\s*ครั้ง', message) == [str(gold['count'])]
        else:
            checks['groups'] = grouped_dates(message)
    return checks


def evaluate(name, model):
    case = {'id': name, 'turns': [{'text': text, 'gold': gold} for text, gold in CASES[name]]}
    return run_case(case, fixtures(name), model, react_score=score)
