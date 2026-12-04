"""Current model contract: explicit groups/quotes, no sentence regrouping."""
from copy import deepcopy
from decimal import Decimal
import json
import socket

import pytest

from line_assistant.expense_proposals import Proposal
from line_assistant import expense_evidence, expense_sources  # load original aliases before patching
from line_assistant.history_context import source_ref
from line_assistant.history_persistence import history_snapshot, restore_history
from test_catalog_names_v09 import harness
from test_history_first import response
from test_raw_history import context
from test_pending_records import expense_patch, patch


@pytest.fixture(autouse=True)
def offline_and_no_group_parser(monkeypatch):
    def deny(*a, **k): raise AssertionError('Current proposals must not use network or old grouping grammar')
    monkeypatch.setattr(socket.socket, 'connect', deny)
    monkeypatch.setattr(socket.socket, 'connect_ex', deny)
    for module, names in [('expense_sources', ['clauses']),
                          ('expense_evidence', ['occurrences', 'assign', 'expand_counted_entries'])]:
        for name in names: monkeypatch.setattr('line_assistant.' + module + '.' + name, deny)


def q(text, occurrence=0, ref='CURRENT'):
    return {'source_ref': ref, 'text': text, 'occurrence': occurrence}


def group(ref, name, portion, *, item=None, source='CURRENT'):
    return {'group_ref': ref, 'item': item or name,
        'item_source': q(name, ref=source), 'sources': [q(portion, ref=source)]}


def record(ref, amount, *, occurrence=0, date=None, source='CURRENT', **kw):
    return {'group_ref': ref, 'amount': amount,
        'amount_source': q(str(amount), occurrence, source) if amount is not None else None,
        'reuse_previous_amount':False,
        'date_source': q(date, ref=source) if date else None,
        'date_value': None, 'date_ambiguous':False, 'date_ref': None, 'note': None, 'note_source': None, **kw}


def proposal(groups, entries, *, counts=(), context_numbers=()):
    return {'draft_ref': None, 'draft_version': None, 'groups': groups, 'entries': entries,
        'counts': list(counts), 'context_numbers': list(context_numbers), 'only_if_absent': False}


def call(args, *, inspect=None):
    def decide(body):
        c = context(body)
        def refs(v):
            if isinstance(v, dict): return {k: c['current_source_ref'] if k == 'source_ref' and x == 'CURRENT' else refs(x) for k, x in v.items()}
            if isinstance(v, list): return [refs(x) for x in v]
            return v
        value = refs(deepcopy(args))
        # All scripted current-protocol calls must match the actual active
        # strict schema, unlike legacy compatibility test helpers.
        offered = next(t for t in body['tools'] if t['name'] == 'prepare_expenses')
        if 'records' in offered['parameters']['properties']:
            value.setdefault('records', None)
        assert set(value) == set(offered['parameters']['properties'])
        assert all(set(e) == set(offered['parameters']['properties']['entries']['items']['properties']) for e in value['entries'])
        if inspect: inspect(body, value)
        return response(name='prepare_expenses', args=value)
    return decide


def send(h, text, args):
    return h.send(text, call(args), call(args), response(text='synthetic stopped failure'))


def mixed(separator=', ', join=' แล้วก็ '):
    first = 'Metro ' + separator.join(['61', '61', '19'])
    second = 'Shuttle 27'
    text = 'เมื่อวาน ' + first + join + second
    args = proposal([group('a', 'Metro', first), group('b', 'Shuttle', second)],
        [record('a', 61, occurrence=0, date='เมื่อวาน'), record('a', 61, occurrence=1, date='เมื่อวาน'),
         record('a', 19, date='เมื่อวาน'), record('b', 27, date='เมื่อวาน')])
    return text, args


@pytest.mark.parametrize('separator', [', ', ',', ' บาท ', 'บาท', ' / ', '\n', ' แล้วราคาอีกยอด ', ' → '])
@pytest.mark.parametrize('join', [' แล้วก็ ', ' | ', '\n'])
def test_llm_boundaries_handle_lists_without_a_connector_grammar(separator, join):
    h = harness(('Metro', 'Shuttle')); text, args = mixed(separator, join)
    result = send(h, text, args)
    assert result.status == 'preview', result
    rows = h.draft()['entries']
    assert [(e['item'], e['amount']) for e in rows] == [('Metro', '61'), ('Metro', '61'), ('Metro', '19'), ('Shuttle', '27')]
    assert {e['date'] for e in rows} == {'2026-10-15'}
    assert [text[slice(*e['amount_occurrence']['span'])] for e in rows] == ['61', '61', '19', '27']
    assert len(h.port.requests) == 1 and not h.sheets.entries
    event = h.event(result.data['confirm_command'])
    assert h.service.handle(event).status == 'recorded' and len(h.sheets.entries) == 4
    assert h.service.handle(deepcopy(event)).status == 'recorded' and len(h.sheets.entries) == 4


def test_actual_tool_schema_is_closed_required_and_only_offers_new_protocol():
    from line_assistant.expense_proposals import definition
    tool = definition([{'date_ref': 'date_example'}]); p = tool['parameters']
    def check(v):
        if isinstance(v, dict):
            if v.get('type') == 'object':
                assert v['additionalProperties'] is False and set(v['required']) == set(v['properties'])
            for child in v.values(): check(child)
        elif isinstance(v, list):
            for child in v: check(child)
    check(p)
    assert not {'source_refs', 'field_sources', 'item_text', 'date_text'} & set(p['properties']['entries']['items']['properties'])
    assert p['properties']['entries']['items']['properties']['date_ref']['enum'] == [None, 'date_example']
    h = harness(('Metro',)); args = proposal([group('g', 'Metro', 'Metro 61')], [record('g', 61)])
    def inspect(body, values):
        assert len([t for t in body['tools'] if t['name'] == 'prepare_expenses']) == 1
        Proposal.model_validate(values)
        assert next(t for t in body['tools'] if t['name'] == 'prepare_expenses')['parameters'] == definition()['parameters']
    assert h.send('Metro 61', call(args, inspect=inspect)).status == 'preview'


@pytest.mark.parametrize('mutate,code', [
    (lambda p: p['entries'].pop(2), 'expense_unaccounted_number'),
    (lambda p: p['entries'][1]['amount_source'].update(occurrence=0), 'expense_amount_reused_without_count'),
    (lambda p: p['entries'][0].update(amount=62), 'expense_amount_mismatch'),
    (lambda p: p['entries'][0]['amount_source'].update(text='6'), 'expense_partial_numeric_quote'),
    (lambda p: p['entries'][0]['amount_source'].update(text='99'), 'expense_quote_not_found'),
    (lambda p: p['entries'][0]['amount_source'].update(source_ref='msg_unavailable'), 'source_not_in_visible_context'),
    (lambda p: p['entries'][0].update(group_ref='missing'), 'expense_unknown_group'),
    (lambda p: p['groups'][1]['sources'][0].update(text='Metro 61, 61, 19 แล้วก็ Shuttle 27'), 'expense_groups_overlap'),
    (lambda p: p['entries'][2].update(group_ref='b'), 'expense_field_outside_group'),
    (lambda p: p['entries'][0].update(note='invented', note_source=q('Metro')), 'expense_field_overlap'),
])
def test_invalid_proposal_repairs_before_any_review_or_state_change(mutate, code):
    h = harness(('Metro', 'Shuttle')); text, args = mixed(); mutate(args)
    result = send(h, text, args)
    assert result.status != 'preview' and not h.sheets.entries and not h.state.drafts
    assert any(s['result'].get('error') == code for s in h.service.trace), h.service.trace
    if code.startswith('expense_'):
        assert result.data['tool_result']['validation_feedback']['kind'] == 'model_arguments'
        assert 'ยังบอกไม่ได้' not in result.data['tool_result']['validation_feedback']['facts'].get('reason', '')
    assert h.service._literal_expense is None if hasattr(h.service, '_literal_expense') else True


def test_missing_amount_is_a_partial_fact_but_never_silently_drops_a_visible_amount():
    h = harness(('Metro',)); args = proposal([group('g', 'Metro', 'Metro')], [record('g', None)])
    result = send(h, 'จด Metro ให้หน่อย', args)
    assert result.status == 'clarification' and h.draft()['entries'][0]['amount'] is None
    assert h.draft()['entries'][0]['date'] == '2026-10-16' and h.draft()['review'] is None
    other = harness(('Metro',)); result = send(other, 'Metro 61', args)
    assert not other.state.drafts and result.status != 'preview'


@pytest.mark.parametrize('count', ['3', '๓', 'สาม'])
def test_explicit_repetition_is_model_selected_and_has_distinct_ordinals(count):
    h = harness(('Metro',)); text = 'Metro ครั้งละ 61 บาท ' + count + ' ครั้ง'
    args = proposal([group('g', 'Metro', text)], [record('g', 61) for _ in range(3)],
        counts=[{'source': q(count), 'entries': [0, 1, 2], 'kind': 'occurrences'}])
    result = send(h, text, args)
    assert result.status == 'preview', result
    assert [e['amount_occurrence']['ordinal'] for e in h.draft()['entries']] == [0, 1, 2]
    assert len({e['amount_occurrence']['occurrence_ref'] for e in h.draft()['entries']}) == 3


@pytest.mark.parametrize('kind,indexes', [('batch', [0, 1]), ('occurrences', [0]), ('occurrences', [0, 0])])
def test_invalid_count_cannot_authorize_duplicate_amount(kind, indexes):
    h = harness(('Metro',)); text = 'Metro 61 บาท 2 ครั้ง'
    args = proposal([group('g', 'Metro', text)], [record('g', 61), record('g', 61)],
        counts=[{'source': q('2'), 'entries': indexes, 'kind': kind}])
    assert send(h, text, args).status != 'preview' and not h.state.drafts


@pytest.mark.parametrize('amount,quote_text', [('1240.50', '1,240.50'), ('61', '๖๑'), ('61', 'หกสิบเอ็ด'),
    ('61', '61 บาท')])
def test_numeric_evidence_normalizes_without_inferring_its_payment_role(amount, quote_text):
    h = harness(('Metro',)); text = 'Metro ' + quote_text
    args = proposal([group('g', 'Metro', text)], [record('g', amount, amount_source=q(quote_text))])
    result = send(h, text, args)
    assert result.status == 'preview' and Decimal(h.draft()['entries'][0]['amount']) == Decimal(amount)


@pytest.mark.parametrize('text,excerpt,amount,code', [
    ('Metro 61 บาท', '1 บาท', 1, 'expense_partial_numeric_quote'),
    ('Metro 61.50 บาท', '50 บาท', 50, 'expense_partial_numeric_quote'),
    ('Metro − 61 บาท', '61 บาท', 61, 'expense_partial_numeric_quote'),
    ('Metro หกสิบเอ็ดบาท', 'สิบเอ็ดบาท', 11, 'expense_partial_numeric_quote'),
    ('Metro 61 บาท 2 รอบ', '61 บาท 2 รอบ', 61, 'expense_numeric_quote_required'),
])
def test_numeric_excerpt_rejects_partial_signed_or_multiple_numbers(text, excerpt, amount, code):
    h = harness(('Metro',))
    args = proposal([group('g', 'Metro', text)], [record('g', amount, amount_source=q(excerpt))])
    assert send(h, text, args).status == 'clarification'
    assert h.service.trace[0]['result']['error'] == code
    assert not h.state.drafts and not h.sheets.entries


def test_contextual_numeric_quotes_distinguish_date_count_and_repeated_payments():
    from fastapi.testclient import TestClient
    from test_production_history import Hosted

    api = Hosted()
    for row, name in enumerate(('Metro', 'Shuttle', 'Scooter'), 25):
        for col, value in enumerate((name, 'Transportation', ''), 1):
            api.google.cells[('Database', row, col)] = value
    text = 'วันที่ 12 มี Metro 67 2 รอบ Shuttle 31 Shuttle 33 Scooter 21 บาท'
    args = proposal([
        group('rail', 'Metro', 'Metro 67 2 รอบ'),
        group('van', 'Shuttle', 'Shuttle 31 Shuttle 33'),
        group('bike', 'Scooter', 'Scooter 21 บาท'),
    ], [record(ref, amount, date='วันที่ 12', amount_source=q(excerpt))
        for ref, amount, excerpt in [('rail', 67, 'Metro 67'), ('rail', 67, '67'),
                                    ('van', 31, 'Shuttle 31'), ('van', 33, 'Shuttle 33'),
                                    ('bike', 21, '21 บาท')]],
        counts=[{'source': q('2 รอบ'), 'entries': [0, 1], 'kind': 'occurrences'}])

    with TestClient(api.app(raw_history_enabled=True)) as client:
        review, _ = api.send_text(client, text, call(args))
    assert review.status == 'preview', review
    assert not api.google.sheet_writes
    rows = review.data['tool_result']['entries']
    assert [(r['item'], r['amount'], r['date']) for r in rows] == [
        ('Metro', '67', '2026-10-12'), ('Metro', '67', '2026-10-12'),
        ('Shuttle', '31', '2026-10-12'), ('Shuttle', '33', '2026-10-12'),
        ('Scooter', '21', '2026-10-12')]
    proofs = [r['amount_occurrence'] for r in rows]
    assert [text[slice(*p['span'])] for p in proofs] == ['67', '67', '31', '33', '21']
    assert len({p['occurrence_ref'] for p in proofs}) == 5

    with TestClient(api.app(raw_history_enabled=True)) as client:
        saved, event = api.send_text(client, review.data['confirm_command'])
    assert saved.status == 'recorded' and len(saved.data['entries']) == 5
    with TestClient(api.app(raw_history_enabled=True)) as client:
        assert api.send(client, deepcopy(event)).status_code == 200
    assert api.google.sheet_writes == 1


@pytest.mark.parametrize('multiline', [False, True])
@pytest.mark.parametrize('backend', ['sheets', 'firestore'])
def test_signed_seven_payment_batch_preserves_counts_date_and_replay(multiline, backend):
    from fastapi.testclient import TestClient
    from expense_storage_hosted import StorageHosted

    api = StorageHosted(backend)
    for row, name in enumerate(('Rail', 'Bike', 'Shuttle', 'Kiosk'), 25):
        for column, value in enumerate((name, 'Transportation', ''), 1):
            api.google.cells[('Database', row, column)] = value
    if backend == 'firestore':
        api.seed_business_fixture()

    if multiline:
        portions = ['Rail 64 2 เที่ยว', 'Bike 24 และ 31', 'Shuttle 31 และ 34', 'Kiosk 9']
        count = '2 เที่ยว'
        bike_second, van_second = 'และ 31', 'และ 34'
    else:
        portions = ['Rail 64 สองรอบ', 'Bike 24 Bike 31', 'Shuttle 31 Shuttle 34', 'Kiosk 9 บาท']
        count = 'สองรอบ'
        bike_second, van_second = 'Bike 31', 'Shuttle 34'
    text = 'วันที่ 12 มี ' + ('\n' if multiline else ' ').join(portions)
    expected = [('Rail', 64, '64'), ('Rail', 64, '64'), ('Bike', 24, 'Bike 24'),
                ('Bike', 31, bike_second), ('Shuttle', 31, 'Shuttle 31'),
                ('Shuttle', 34, van_second), ('Kiosk', 9, 'Kiosk 9')]
    args = proposal([group(name, name, portion) for name, portion in zip(('Rail', 'Bike', 'Shuttle', 'Kiosk'), portions)],
        [record(name, amount, date='วันที่ 12', amount_source=q(excerpt)) for name, amount, excerpt in expected],
        counts=[{'source': q(count), 'entries': [0, 1], 'kind': 'occurrences'}])

    with TestClient(api.app()) as client:
        preview, _ = api.turn(client, text, call(args))
    assert preview.status == 'preview' and api.expense_writes == 0, preview
    entries = preview.data['tool_result']['entries']
    assert [(e['item'], e['amount'], e['date']) for e in entries] == [
        (name, str(amount), '2026-10-12') for name, amount, _ in expected]
    assert len({e['amount_occurrence']['occurrence_ref'] for e in entries}) == 7
    with TestClient(api.app()) as client:
        saved, event = api.turn(client, preview.data['confirm_command'])
    assert saved.status == 'recorded' and len(saved.data['entries']) == 7
    with TestClient(api.app()) as client:
        assert api.send(client, deepcopy(event)).status_code == 200
    assert api.expense_writes == 1


def test_numeric_item_names_and_literal_notes_are_separate_from_money():
    h = harness(('Bus 56',)); text = 'Bus 56 61 บาท note จุดที่ 9'
    args = proposal([group('g', 'Bus 56', 'Bus 56 61 บาท')],
        [record('g', 61, note='จุดที่ 9', note_source=q('จุดที่ 9'))])
    result = send(h, text, args)
    assert result.status == 'preview', result
    row = h.draft()['entries'][0]
    assert (row['item'], row['amount'], row['note']) == ('Bus 56', '61', 'จุดที่ 9')


def test_explicit_nonpayment_numbers_are_disclosed_in_the_bound_review():
    h = harness(('Metro',)); text = 'รายการก่อนที่ 2 เพิ่ม Metro 61'
    args = proposal([group('g', 'Metro', 'Metro 61')], [record('g', 61)],
        context_numbers=[{'source': q('2'), 'reason': 'อ้างถึงลำดับรายการก่อนหน้า'}])
    result = send(h, text, args)
    assert result.status == 'preview' and 'ไม่ได้ลงเป็นยอดรายจ่าย: 2' in result.message
    assert result.data['review_notices'] and h.draft()['entries'][0]['context_numbers']


def test_repair_feedback_locates_the_uncovered_number_and_same_turn_can_fix_it():
    h = harness(('Metro', 'Shuttle')); text, args = mixed(); wrong = deepcopy(args); wrong['entries'].pop(2)
    def repair(body):
        feedback = json.loads(body['input'][-1]['output'])['repair_feedback']
        assert feedback['error_code'] == 'expense_unaccounted_number'
        assert any("'19'" in v and '[' in v for v in feedback['required_inputs'])
        return call(args)(body)
    result = h.send(text, call(wrong), repair)
    assert result.status == 'preview' and len(h.draft()['entries']) == 4 and len(h.port.requests) == 2
    assert not h.sheets.entries and h.service._literal_expense is None


def test_unknown_name_can_be_enrolled_and_pending_fields_patched_without_grouping():
    h = harness(('Metro',)); text = 'ร้านทดสอบใหม่ 61'
    args = proposal([group('g', 'ร้านทดสอบใหม่', text)], [record('g', 61)])
    result = send(h, text, args)
    assert result.status == 'clarification' and not h.draft()['review']
    result = h.send('จัดเข้าหมวดเดินทาง', patch({0: [('category', 'Transportation', 'เดินทาง')]}))
    assert result.status == 'preview', result
    result = h.send('เปลี่ยนเป็นเมื่อวานแล้วแก้ยอดเป็น 63', patch({0: [('date_text', 'เมื่อวาน', 'เมื่อวาน'), ('amount', '63', '63')]}))
    assert result.status == 'preview', result
    row = h.draft()['entries'][0]
    assert (row['date'], row['amount'], row['mapping']['category']) == ('2026-10-15', '63', 'Transportation')
    assert not h.sheets.entries


def test_original_evidence_survives_history_roundtrip_and_fresh_confirmation():
    h = harness(('Metro', 'Shuttle')); text, args = mixed()
    result = send(h, text, args); before = deepcopy(h.draft())
    assert result.status == 'preview'
    restore_history(h.state, history_snapshot(h.state), h.service.settings.owner_id)
    assert h.draft() == before
    assert all(e['source_quote'] == text and e['fact_sources']['amount'] == [source_ref('history-1')] for e in before['entries'])
    confirmed = h.service.handle(h.event(result.data['confirm_command']))
    assert confirmed.status == 'recorded' and len(h.sheets.entries) == 4


def test_signed_cold_factory_save_and_replay_use_new_protocol():
    from fastapi.testclient import TestClient
    from test_production_history import Hosted
    api = Hosted()
    for i, name in enumerate(['Metro', 'Shuttle'], 25):
        for col, value in enumerate([name, 'Transportation', ''], 1): api.google.cells[('Database', i, col)] = value
    text, args = mixed()
    with TestClient(api.app(raw_history_enabled=True)) as client:
        reviewed, _ = api.send_text(client, text, call(args))
    assert reviewed.status == 'preview', reviewed
    assert not api.google.sheet_writes
    with TestClient(api.app(raw_history_enabled=True)) as client:
        saved, event = api.send_text(client, reviewed.data['confirm_command'])
    assert saved.status == 'recorded' and api.google.sheet_writes == 1
    with TestClient(api.app(raw_history_enabled=True)) as client:
        assert api.send(client, deepcopy(event)).status_code == 200
    assert api.google.sheet_writes == 1


def test_missing_amount_offer_remains_available_through_the_pending_schema():
    from test_previous_expense_prices import PriceHosted, turn
    api = PriceHosted(); args = proposal([group('g', 'Spotify', 'Spotify')], [record('g', None)])
    offered, _ = turn(api, 'จด Spotify ให้หน่อย', call(args))
    assert offered.status == 'clarification', offered
    assert offered.data['tool_result']['entries'][0]['previous_price']['state'] == 'offered'
    def accept(body):
        c = context(body); view = c['pending_records'][0]; row = view['records'][0]
        choice = next(f for f in row['fields'] if f['name'] == 'previous_price_ref')['choices'][0]
        return expense_patch({'draft_ref': view['draft_ref'], 'draft_version': view['version'],
            'records': [{'record_ref': row['record_ref'], 'changes': [{'field': 'previous_price_ref', 'value': choice,
                'source_text': 'ใช้ยอดเดิม', 'source_ref': c['current_source_ref'], 'temporal_ref': None}]}]})
    reviewed, _ = turn(api, 'ใช้ยอดเดิม', accept)
    assert reviewed.status == 'preview', reviewed
    row = reviewed.data['tool_result']['entries'][0]
    assert row['previous_price']['state'] == 'accepted' and row['amount'] == '169.00'
    assert not api.google.sheet_writes


def test_name_and_prices_can_come_from_different_original_messages():
    h = harness(('Metro',))
    h.send('รายการที่พูดถึงคือ Metro', response(text='synthetic context'))
    previous = h.service._current['source_ref']
    g = group('g', 'Metro', 'Metro', source=previous)
    g['sources'].append(q('61, 61, 19'))
    args = proposal([g], [record('g', 61), record('g', 61, occurrence=1), record('g', 19)])
    result = send(h, 'จดอันข้างบน 61, 61, 19', args)
    assert result.status == 'preview', result
    assert len(h.draft()['entries']) == 3 and not h.sheets.entries
    assert all(e['fact_sources']['item'] == [previous] for e in h.draft()['entries'])


def test_followup_after_failed_batch_can_select_historical_sibling_without_keyword_guard():
    h = harness(('Metro', 'Shuttle')); text, original = mixed(); wrong = deepcopy(original)
    wrong['entries'][1]['amount_source']['occurrence'] = 0
    result = send(h, text, wrong)
    assert result.status != 'preview' and not h.state.drafts
    previous = h.service._current['source_ref']
    args = deepcopy(original)
    def change_refs(v):
        if isinstance(v, dict):
            if v.get('source_ref') == 'CURRENT': v['source_ref'] = previous
            for child in v.values(): change_refs(child)
        elif isinstance(v, list):
            for child in v: change_refs(child)
    change_refs(args)
    # Repeated new source numbers need their own evidence; select current
    # Metro facts and the referenced sibling/date from the original request.
    args['groups'][0]['sources'] = [q('Metro 61 บาท 61 บาท 19 บาท')]
    args['groups'][0]['item_source'] = q('Metro')
    for i, n in enumerate([61, 61, 19]): args['entries'][i]['amount_source'] = q(str(n), 1 if i == 1 else 0)
    result = send(h, 'Metro 61 บาท 61 บาท 19 บาท ที่คุยเมื่อกี้', args)
    assert result.status == 'preview', result
    assert [(e['item'], e['amount']) for e in h.draft()['entries']] == [('Metro', '61'), ('Metro', '61'), ('Metro', '19'), ('Shuttle', '27')]
    assert not h.sheets.entries


def test_new_payment_can_reuse_recorded_literal_facts_but_needs_new_consent():
    h = harness(('Metro',)); text = 'Metro 61'
    args = proposal([group('g', 'Metro', text)], [record('g', 61)])
    first = send(h, text, args); previous = h.service._current['source_ref']
    assert h.send(first.data['confirm_command']).status == 'recorded'
    args = proposal([group('g', 'Metro', text, source=previous)],
        [record('g', 61, source=previous, date_source=q('วันที่ 12'))])
    second = send(h, 'ลงยอดนั้นอีกครั้งวันที่ 12', args)
    assert second.status == 'preview', second
    assert len(h.sheets.entries) == 1 and second.data['confirm_command'] != first.data['confirm_command']
    assert second.data['tool_result']['entries'][0]['date'] == '2026-10-12'
    assert h.send(second.data['confirm_command']).status == 'recorded' and len(h.sheets.entries) == 2


def test_model_can_select_an_offered_date_without_a_fixed_reference_phrase():
    h = harness(('Metro', 'Shuttle'))
    args = proposal([group('g', 'Metro', 'Metro 61')], [record('g', 61, date='เมื่อวาน')])
    first = send(h, 'เมื่อวาน Metro 61', args)
    assert h.send(first.data['confirm_command']).status == 'recorded'
    args = proposal([group('g', 'Shuttle', 'Shuttle 27')], [record('g', 27)])
    def choose_date(body, values):
        values['entries'][0]['date_ref'] = context(body)['date_references'][0]['date_ref']
    result = h.send('แล้วก็ Shuttle 27 อีกเที่ยว', call(args, inspect=choose_date))
    assert result.status == 'preview', result
    assert result.data['tool_result']['entries'][0]['date'] == '2026-10-15'
    assert 'ใช้วันที่เดียวกับรายจ่ายที่ยืนยันก่อนหน้า' in result.message
    assert len(h.sheets.entries) == 1


def test_groups_can_be_interleaved_without_requiring_adjacent_prices():
    h = harness(('Metro', 'Shuttle'))
    text = 'Metro จ่าย 61 / Shuttle จ่าย 27 / ส่วนอีก 19 เป็นของชื่อแรก'
    a = group('a', 'Metro', 'Metro จ่าย 61'); a['sources'].append(q('ส่วนอีก 19 เป็นของชื่อแรก'))
    args = proposal([a, group('b', 'Shuttle', 'Shuttle จ่าย 27')],
        [record('a', 61), record('b', 27), record('a', 19)])
    result = send(h, text, args)
    assert result.status == 'preview', result
    assert [(e['item'], e['amount']) for e in h.draft()['entries']] == [('Metro', '61'), ('Shuttle', '27'), ('Metro', '19')]
    assert not h.sheets.entries


@pytest.mark.parametrize('typed_save', [False, True])
def test_additional_payment_extends_delivered_review_and_saves_the_whole_batch_once(typed_save):
    h = harness(('Metro', 'Shuttle', 'Coffee', 'Software'))
    text = 'Metro 35 Shuttle 143 Coffee 166.50'
    initial = proposal(
        [group('a', 'Metro', 'Metro 35'), group('b', 'Shuttle', 'Shuttle 143'),
         group('c', 'Coffee', 'Coffee 166.50')],
        [record('a', 35), record('b', 143), record('c', '166.50')])
    first = send(h, text, initial)
    assert first.status == 'preview', first
    before = deepcopy(h.draft())

    args = proposal([group('d', 'Software', 'Software 699')], [record('d', 699)])
    args.update(draft_ref=before['draft_ref'], draft_version=before['version'])
    def inspect(body, values):
        assert context(body)['expense_append_target'] == {
            'draft_ref': values['draft_ref'], 'draft_version': values['draft_version']}
        assert 'patch_pending_records' not in {t['name'] for t in body['tools']}
    appended = h.send('Software 699 ด้วย', call(args, inspect=inspect))
    assert appended.status == 'preview', appended
    assert len(h.state.drafts) == 1 and not h.sheets.entries
    assert h.draft()['version'] == before['version'] + 1
    assert h.draft()['entries'][:3] == before['entries']
    assert sum(Decimal(e['amount']) for e in h.draft()['entries']) == Decimal('1043.50')

    if not typed_save:
        assert h.send(first.data['confirm_command']).status == 'stale'
    event = h.event('บันทึก' if typed_save else appended.data['confirm_command'])
    assert h.service.handle(event).status == 'recorded'
    assert h.service.handle(deepcopy(event)).status == 'recorded'
    assert len(h.sheets.entries) == 4


@pytest.mark.parametrize('target', ['background', 'stale_version', 'interrupted'])
def test_append_rejects_review_that_is_no_longer_the_current_target(target):
    h = harness(('Metro', 'Shuttle', 'Software'))
    first = proposal([group('a', 'Metro', 'Metro 35')], [record('a', 35)])
    assert send(h, 'Metro 35', first).status == 'preview'
    background = deepcopy(h.draft())
    second = proposal([group('b', 'Shuttle', 'Shuttle 143')], [record('b', 143)])
    result = send(h, 'Shuttle 143', second)
    assert result.status == 'preview'
    latest = result.data['tool_result']
    args = proposal([group('c', 'Software', 'Software 699')], [record('c', 699)])
    args.update(draft_ref=latest['draft_ref'], draft_version=latest['draft_version'])
    if target == 'background':
        args.update(draft_ref=background['draft_ref'], draft_version=background['version'])
    elif target == 'stale_version':
        args['draft_version'] += 1
    else:
        h.send('พักก่อน', response(text='ได้ครับ'))
    before = deepcopy(h.state.drafts)
    result = send(h, 'Software 699 ด้วย', args)
    assert result.data['tool_result']['error'] == 'expense_append_review_required'
    assert h.state.drafts == before and not h.sheets.entries


def test_signed_webhook_appends_after_cold_restore_and_bare_save_commits_both():
    from test_previous_expense_prices import PriceHosted, turn
    from fastapi.testclient import TestClient

    api = PriceHosted()
    def saved_rows():
        return sorted((row, value) for (tab, row, col), value in api.google.cells.items()
                      if tab == 'All Expenses' and row > 1 and col == 2)

    before = saved_rows()
    initial = proposal([group('a', 'Spotify', 'Spotify 35')], [record('a', 35)])
    first, _ = turn(api, 'Spotify 35', call(initial))
    assert first.status == 'preview', first
    shown = first.data['tool_result']
    args = proposal([group('b', 'YouTube', 'YouTube 699')], [record('b', 699)])
    args.update(draft_ref=shown['draft_ref'], draft_version=shown['draft_version'])
    appended, _ = turn(api, 'YouTube 699 ด้วย', call(args))
    assert appended.status == 'preview', appended
    assert len(api.drafts()) == 1 and saved_rows() == before
    assert [row['amount'] for row in appended.data['tool_result']['entries']] == ['35', '699']
    saved, event = turn(api, 'บันทึก')
    assert saved.status == 'recorded'
    after = saved_rows()
    assert [value for _, value in after[len(before):]] == ['Spotify', 'YouTube']
    with TestClient(api.app()) as web:
        assert api.send(web, deepcopy(event)).status_code == 200
    assert saved_rows() == after


def test_repairing_a_new_payment_cannot_switch_to_an_existing_draft():
    h = harness(('Metro', 'Software'))
    initial = proposal([group('a', 'Metro', 'Metro 35')], [record('a', 35)])
    assert send(h, 'Metro 35', initial).status == 'preview'
    before = deepcopy(h.draft())
    corrected = proposal([group('b', 'Software', 'Software 699')], [record('b', 699)])
    incorrect = deepcopy(corrected)
    incorrect['entries'][0]['amount'] = 698
    corrected.update(draft_ref=before['draft_ref'], draft_version=before['version'])

    result = h.send('Software 699', call(incorrect), call(corrected))
    assert result.status != 'preview'
    assert h.draft() == before and len(h.state.drafts) == 1 and not h.sheets.entries


def test_append_keeps_the_entire_review_beyond_the_old_limit():
    h = harness(('Metro', 'Software'))
    amounts = range(11, 32)
    text = 'Metro ' + ' '.join(str(amount) for amount in amounts)
    initial = proposal([group('a', 'Metro', text)], [record('a', amount) for amount in amounts])
    assert send(h, text, initial).status == 'preview'
    before = deepcopy(h.draft())
    extra = proposal([group('b', 'Software', 'Software 699')], [record('b', 699)])
    extra.update(draft_ref=before['draft_ref'], draft_version=before['version'])
    result = send(h, 'Software 699 ด้วย', extra)
    assert result.status == 'preview'
    assert h.draft()['entries'][:-1] == before['entries']
    assert h.draft()['entries'][-1]['amount'] == '699' and not h.sheets.entries


@pytest.mark.parametrize('backend', ['sheets', 'firestore'])
def test_signed_full_day_review_saves_more_than_twenty_in_one_write(backend):
    from fastapi.testclient import TestClient
    from expense_storage_hosted import StorageHosted

    api = StorageHosted(backend)
    amounts = list(range(30, 55))
    payments = 'กาแฟ ' + ' '.join(str(amount) for amount in amounts)
    text = 'วันที่ 12 ' + payments
    args = proposal([group('coffee', 'กาแฟ', payments)],
        [record('coffee', amount, date='วันที่ 12') for amount in amounts])

    def confirm_extended_arguments(_body, value):
        assert len(json.dumps(value, ensure_ascii=False).encode()) > 8192

    with TestClient(api.app()) as client:
        preview, _ = api.turn(client, text, call(args, inspect=confirm_extended_arguments))
    assert preview.status == 'preview' and api.expense_writes == 0, preview
    assert [int(entry['amount']) for entry in preview.data['tool_result']['entries']] == amounts
    with TestClient(api.app()) as client:
        saved, event = api.turn(client, 'บันทึก')
    assert saved.status == 'recorded' and len(saved.data['refs']) == len(amounts)
    with TestClient(api.app()) as client:
        assert api.send(client, deepcopy(event)).status_code == 200
    assert api.expense_writes == 1


def test_reset_keeps_saved_expenses_and_revokes_the_old_button_after_restart():
    from fastapi.testclient import TestClient
    from expense_storage_hosted import StorageHosted

    api = StorageHosted('sheets')
    def coffee(amount):
        text = f'กาแฟ {amount}'
        return text, call(proposal([group('coffee', 'กาแฟ', text)], [record('coffee', amount)]))

    with TestClient(api.app()) as client:
        api.turn(client, *coffee(49))
        assert api.turn(client, 'ยืนยัน')[0].status == 'recorded'
        draft, _ = api.turn(client, *coffee(57))
    button = draft.data['line_message']['contents']['footer']['contents'][0]['action']['data']
    with TestClient(api.app()) as client:
        reset, event = api.turn(client, 'reset')
        assert reset.status == 'cancelled'
    with TestClient(api.app()) as client:
        assert api.send(client, deepcopy(event)).status_code == 200
        assert api.turn(client, button, postback=True)[0].status == 'stale'
    assert api.expense_writes == 1
    assert all(d['status'] == 'recorded' for d in api.snapshot()['history24']['current']['drafts'].values())


@pytest.mark.parametrize('status,expected', [('prepared', 'cancelled'), ('executing', 'uncertain'), ('uncertain', 'uncertain')])
def test_reset_only_cancels_actions_proven_not_to_have_started(status, expected):
    from line_assistant.service import ProviderFailure

    h = harness(('Metro',))
    review = send(h, 'Metro 42', proposal([group('rail', 'Metro', 'Metro 42')], [record('rail', 42)]))
    confirm = h.event(review.data['confirm_command'])

    def pause(phase, key):
        if phase == 'prepared':
            raise ProviderFailure('Synthetic interruption before the provider')

    h.service.phase_hook = pause
    with pytest.raises(ProviderFailure):
        h.service.handle(confirm)
    key = h.state.claims[confirm['webhookEventId']].action_key
    h.state.actions[key].status = status
    h.service.response_realization_enabled = True
    model_calls = len(h.port.requests)
    assert h.send('เริ่มใหม่').status == expected
    if status == 'prepared':
        assert h.service.handle(deepcopy(confirm)).status == 'cancelled'
        assert h.state.actions[key].status == 'completed' and not h.state.drafts
    else:
        assert h.state.actions[key].status == status and h.state.drafts
    assert not h.sheets.entries and len(h.port.requests) == model_calls
