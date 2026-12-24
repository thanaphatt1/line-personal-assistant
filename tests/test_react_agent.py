"""Synthetic owner turns through the real request builder and dispatcher."""
import json

import pytest

from line_assistant.history_cloud_run import HistoryConfig
from line_assistant.react_agent import MAX_STEPS
from line_assistant.runtime_config import ConfigError
from test_calendar_factory import values
from test_calendar_mvp import response
from test_calendar_text_confirmation_v13 import turn
from test_unified_query import source
from test_plain_read_answers import PlainHosted, answer
from test_unified_query import harness as query_harness


def read(sql='SELECT SUM(amount) AS total FROM e'):
    return call('act', {'request': {'intent': 'read', 'sources': [source()], 'sql': sql}})


def harness():
    h = query_harness()
    h.app.react_enabled = True
    return h


def call(name, args):
    def choose(body):
        value = response(name, args)
        value['output'][0]['call_id'] = 'step_' + str(len(body['input']))
        return value
    return choose


def observation(body):
    return json.loads(body['input'][-1]['output'])


def test_read_then_direct_answer_and_replay():
    h = harness()
    event = h.event('เดือนตุลาคม รวมเท่าไร')
    h.model.values = [read(), response(text='รวม 99.30 บาทครับ')]
    result = h.app.handle(event)
    assert result.message == 'รวม 99.30 บาทครับ'
    assert h.app.handle(event).message == result.message
    first, second = h.model.requests
    assert len(first['tools']) <= 7 and second['tool_choice'] == 'auto'
    assert observation(second)['ok'] and '99.3' in second['input'][-1]['output']
    assert not h.sheets.write_log and not h.provider.posts


def test_plain_result_selection_preserves_followup():
    h = harness()
    result = h.send('เดือนตุลาคม รวมเท่าไร', read(), answer('รวม 99.30 บาทครับ'))
    assert result.data['read_query']['answer_context']['requires_fresh_read']
    assert result.status == 'answer' and '99.30' in result.message
    assert not h.sheets.write_log and not h.provider.posts


def test_same_error_different_arguments_then_change_approach():
    h = harness()
    result = h.send('เดือนตุลาคม รวมเท่าไร', call('act', {'request': {}}),
                    call('act', {'request': {'intent': 'wrong'}}), read(), response(text='99.30 บาทครับ'))
    assert result.status == 'answer' and '99.30' in result.message
    assert observation(h.model.requests[1])['error'] == observation(h.model.requests[2])['error']
    assert not h.sheets.write_log


def test_recall_only_visible_owner_and_no_extra_history_copy():
    h = harness()
    h.send('ค่าเดินทาง', response(text='ครับ'))
    ref = h.app._current['source_ref']
    result = h.send('เมื่อกี้', call('recall_owner', {'source_ref': 'foreign'}),
                    call('recall_owner', {'source_ref': ref}), response(text='ค่าเดินทางครับ'))
    assert result.status == 'answer' and 'ค่าเดินทาง' in result.message
    assert not observation(h.model.requests[-2])['ok']
    assert observation(h.model.requests[-1])['episode']['text'] == 'ค่าเดินทาง'
    assert not any(row.get('tool') == 'recall_owner' for row in h.state.history)


def test_tool_loading_is_turn_local():
    h = harness()
    h.send('ดูร่าง', call('select_tool', {'name': 'read_calendar_drafts'}), response(text='ครับ'))
    h.send('ต่อไป', response(text='ครับ'))
    assert ['read_calendar_drafts' in {t['name'] for t in b['tools']} for b in h.model.requests] == [False, True, False]


def test_format_feedback_and_bounded_loop():
    h = harness()
    result = h.send('ทดสอบ', *[response('commit', {}) for _ in range(MAX_STEPS)])
    assert result.data['planning_stopped'] == 'step_limit'
    assert len(h.model.requests) == MAX_STEPS
    assert json.loads(h.model.requests[1]['input'][0]['content'])['agent_turn']['format_error'] == 'unknown_tool'
    assert not h.state.actions and not h.app.trace


def test_factory_flag_and_signed_webhook():
    config = values()
    config.pop('PILOT_REACT_ENABLED')
    assert HistoryConfig.from_mapping(config).react_enabled
    assert not HistoryConfig.from_mapping({**config, 'PILOT_REACT_ENABLED': 'false'}).react_enabled
    with pytest.raises(ConfigError):
        HistoryConfig.from_mapping({**values(), 'PILOT_REACT_ENABLED': 'yes'})
    api = PlainHosted()
    api.extra_config = {'PILOT_REACT_ENABLED': 'true'}
    result, _ = turn(api, 'แก้ยังไง', response(text='ต้องการแก้รายการไหนครับ'))
    assert result.message == 'ต้องการแก้รายการไหนครับ' and result.data['react_reply']
    assert len(api.model_bodies) == 1 and not api.google.sheet_writes


def test_read_then_prepare_calendar_requires_separate_owner_confirmation():
    from test_calendar_multiline_metadata import LAYOUTS, TITLE
    from test_response_realization import generated
    api = PlainHosted()
    api.extra_config = {'PILOT_REACT_ENABLED': 'true'}
    api.voice = generated

    def propose(body):
        value = response('prepare_calendar_events', {'events': [
            {'title': TITLE, 'date': '2026-11-07', 'start': '12:00', 'end': '13:00',
             'end_date': None, 'all_day': False}]})
        value['output'][0]['call_id'] = 'preview'
        return value

    result, _ = turn(api, 'เดือนตุลาคม รวมเท่าไร\n' + LAYOUTS[0].format(title=TITLE), read(), propose)
    assert result.status == 'preview' and not api.calendar.posts
    saved, _ = turn(api, result.data['confirm_command'])
    assert saved.status == 'created' and api.calendar.posts == 1


def test_duplicate_read_becomes_observation_without_reexecution(monkeypatch):
    h = harness()
    reads = []
    original = h.sheets.saved_entries
    monkeypatch.setattr(h.sheets, 'saved_entries', lambda *args: reads.append(args) or original(*args))

    def repeat(body):
        value = read()(body)
        value['output'][0]['call_id'] = 'again'
        return value

    result = h.send('เดือนตุลาคม รวมเท่าไร', read(), repeat, response(text='99.30 บาทครับ'))
    assert result.status == 'answer' and '99.30' in result.message and len(reads) == 1
    assert observation(h.model.requests[-1])['error'] == 'already_attempted'


def payment(amount, *, append=False, day=None):
    return call('prepare_expenses', {'entries': [{'item': 'BTS', 'amount': amount, 'date': day,
                 'note': None, 'reuse_previous_amount': False}], 'append': append, 'only_if_absent': False})


def test_fix_expense_format_without_executing_bad_amount():
    h = harness()
    result = h.send('BTS 61', payment('61.001'), payment(61))
    assert observation(h.model.requests[1])['error'] == 'invalid_tool_arguments'
    assert result.status == 'preview' and '61' in result.message
    assert not h.sheets.write_log and len(h.state.drafts) == 1


def test_bad_sql_can_be_replanned_from_the_cached_source(monkeypatch):
    h = harness()
    reads = []
    original = h.sheets.saved_entries
    monkeypatch.setattr(h.sheets, 'saved_entries', lambda *args: reads.append(args) or original(*args))

    def corrected(body):
        value = read()(body)
        value['output'][0]['call_id'] = 'corrected'
        return value

    result = h.send('เดือนตุลาคม รวมเท่าไร', read('SELECT missing FROM e'), corrected,
                    response(text='99.30 บาทครับ'))
    assert 'missing' in observation(h.model.requests[1])['sql_diagnostic']
    assert 'finish_query_analysis' not in json.dumps(h.model.requests[1]['tools'])
    assert result.status == 'answer' and '99.30' in result.message and len(reads) == 1


def test_transport_failure_does_not_trigger_a_retry():
    h = harness()

    def unavailable(body):
        raise TimeoutError

    result = h.send('ทดสอบ', unavailable, response(text='unexpected'))
    assert result.status == 'model_unavailable' and len(h.model.requests) == 1


def test_incomplete_source_cannot_be_offered_as_a_complete_total(monkeypatch):
    from line_assistant.transport import NotReady
    h = harness()

    def unavailable(*args):
        raise NotReady('synthetic provider detail')

    monkeypatch.setattr(h.sheets, 'saved_entries', unavailable)
    result = h.send('เดือนตุลาคม รวมเท่าไร', read())
    assert result.data['tool_result']['error_code'] == 'query_incomplete_source'
    assert not h.app._intent_responses and len(h.model.requests) == 1
    assert 'synthetic provider detail' not in result.message


def test_repeated_call_id_is_repaired_before_dispatch():
    h = harness()
    duplicate = response('act', {'request': {'intent': 'inspect', 'source': 'all'}})
    duplicate['output'][0]['call_id'] = 'step_1'
    result = h.send('เดือนตุลาคม รวมเท่าไร', read(), duplicate, response(text='99.30 บาทครับ'))
    assert result.status == 'answer' and '99.30' in result.message and len(h.app.trace) == 1
    final = h.model.requests[-1]['input']
    assert len(final) == 3
    assert json.loads(final[0]['content'])['agent_turn']['format_error'] == 'duplicate_call_id'


def test_compact_tools_bind_owner_and_repeated_payments_are_preserved():
    h = harness()
    item = {'item': 'BTS', 'amount': '61', 'date': '2026-10-15', 'note': None,
            'reuse_previous_amount': False}
    r = h.send('เมื่อวานรถไฟฟ้าสองเที่ยว เที่ยวละ 60 บวกเพิ่ม 1 บาท',
               call('prepare_expenses', {'entries': [item, item], 'append': False, 'only_if_absent': False}))
    assert r.status == 'preview' and not h.sheets.write_log
    assert [e['amount'] for e in r.data['tool_result']['entries']] == ['61', '61']
    tools = {t['name']: t['parameters']['properties'] for t in h.model.requests[0]['tools']}
    assert set(tools['prepare_expenses']) == {'entries', 'append', 'only_if_absent'}
    assert set(tools['prepare_calendar_events']) == {'events'}
    assert 'source_refs' not in json.dumps(tools['act'])
    event = h.event(r.data['confirm_command'])
    saved = h.app.handle(event)
    assert saved.status == 'recorded' and h.app.handle(event) == saved
    assert len(h.sheets.write_log) == 2  # One row per payment, including replay.


def edit_first(changes):
    def edit(body):
        view = json.loads(body['input'][0]['content'])['pending_records'][0]
        return call('patch_pending_records', {'draft_ref': view['draft_ref'], 'records': [
            {'record_ref': view['records'][0]['record_ref'], 'changes': changes}]})(body)
    return edit


def test_edit_uses_offered_version_and_revokes_previous_confirmation():
    h = harness()
    first = h.send('BTS 61', payment(61))
    revised = h.send('เปลี่ยนเป็นเจ็ดสิบ เมื่อสามวันก่อน', edit_first([
        {'field': 'amount', 'value': '70'}, {'field': 'date_text', 'value': '2026-10-13'}]))
    assert revised.status == 'preview'
    row = revised.data['tool_result']['entries'][0]
    assert (row['amount'], row['date']) == ('70', '2026-10-13')
    assert h.send(first.data['confirm_command']).status != 'recorded'
    assert not h.sheets.write_log


def test_append_uses_last_delivered_preview():
    h = harness()
    first = h.send('BTS 61 วันนี้', payment(61))
    assert first.status == 'preview' and 'ไม่ได้ระบุวัน' not in first.message
    second = h.send('อีกเที่ยว 20', payment(20, append=True))
    assert second.status == 'preview' and 'ไม่ได้ระบุวัน' not in second.message
    assert [e['amount'] for e in second.data['tool_result']['entries']] == ['61', '20']
    assert len(h.state.drafts) == 1 and not h.sheets.write_log


def test_invalid_calendar_date_can_be_corrected_without_publishing_a_bad_draft():
    h = harness()

    def plan(day):
        return call('prepare_calendar_events', {'events': [{'title': 'ประชุม', 'date': day,
                    'start': None, 'end': None, 'end_date': None, 'all_day': True}]})

    r = h.send('ประชุมสิ้นเดือนทั้งวัน', plan('2026-10-32'), plan('2026-10-31'))
    assert r.status == 'preview' and not h.provider.posts
    assert len(h.state.calendar_drafts) == 1
    assert observation(h.model.requests[1])['error'] == 'invalid_tool_arguments'
    assert h.send(r.data['confirm_command']).status == 'created' and h.provider.posts == 1


def test_unoffered_write_field_cannot_bypass_review():
    h = harness()
    result = h.send('BTS 20', call('prepare_expenses', {'entries': [{'item': 'BTS', 'amount': 20,
                    'date': None, 'note': None}], 'confirm': True}), response(text='โปรดตรวจสอบครับ'))
    assert result.status == 'answer' and not h.state.drafts and not h.sheets.write_log
    assert observation(h.model.requests[1])['invalid_fields'] == ['confirm']


def test_default_signed_history_round_trip_without_planner_flag(monkeypatch):
    from test_calendar_factory import Hosted
    config = values()
    del config['PILOT_REACT_ENABLED']
    monkeypatch.setattr('test_calendar_factory.values', lambda enabled: config)
    api = Hosted()
    entry = {'item': 'กาแฟ', 'amount': '42.50', 'date': None, 'note': None, 'reuse_previous_amount': False}
    review, _ = turn(api, 'กาแฟสี่สิบสองบาทครึ่ง', call('prepare_expenses', {
        'entries': [entry], 'append': False, 'only_if_absent': False}))
    assert review.status == 'preview' and not api.google.sheet_writes
    ctx = json.loads(api.model_bodies[0]['input'][0]['content'])
    assert ctx['agent_turn']['steps_left'] == MAX_STEPS and ctx['history_window_hours'] == 24
    saved, _ = turn(api, review.data['confirm_command'])
    assert saved.status == 'recorded' and api.google.sheet_writes == 1


def test_expired_owner_message_is_unavailable_to_recall():
    from datetime import timedelta
    h = harness()
    h.send('ข้อความเก่า', response(text='ครับ'))
    ref = h.app._current['source_ref']
    h.now += timedelta(hours=24)
    h.send('เมื่อวาน', call('recall_owner', {'source_ref': ref}), response(text='ขอรายละเอียดครับ'))
    assert observation(h.model.requests[-1])['error'] == 'owner_source_unavailable'
    assert 'ข้อความเก่า' not in h.model.requests[-1]['input'][0]['content']


def test_reasoning_items_do_not_limit_serial_calls_or_hide_invalid_tail():
    from line_assistant.history_first import parse_response, PlannerResponseError
    from line_assistant.tool_loop import parse, LoopBlocked

    value = response('act', {'request': {}})
    value['output'][:0] = [{'type': 'reasoning'} for _ in range(80)] + [
        {'type': 'message', 'status': 'completed', 'content': []}]
    assert parse_response(value, allowed_tools={'act'})['call'] == parse(value, names={'act'})
    for item in (value['output'][-1], {'type': 'unknown'}):
        malformed = {**value, 'output': [*value['output'], item]}
        with pytest.raises(PlannerResponseError):
            parse_response(malformed, allowed_tools={'act'})
        with pytest.raises(LoopBlocked):
            parse(malformed, names={'act'})


@pytest.mark.parametrize('direct', [True, False])
def test_line_plain_text_for_both_answer_paths(direct):
    h = harness()
    message = '### **ยอดรวม**\n* BTS_A__B__C **99.30 บาท** ครับ'
    final = response(text=message) if direct else answer(message)
    if direct:
        final['output'][:0] = [{'type': 'reasoning'} for _ in range(81)]
    result = h.send('เดือนตุลาคม รวมเท่าไร', read(), final)
    assert result.message == 'ยอดรวม\n• BTS_A__B__C 99.30 บาท ครับ'
    assert len(h.model.requests) == 2


def test_plain_line_text_preserves_arithmetic_and_rechecks_empty_answer():
    from line_assistant.plain_read_answers import text

    assert text('40 * 2 = **80 บาท**') == '40 * 2 = 80 บาท'
    with pytest.raises(ValueError):
        text('** **')


def test_preview_formats_template_without_rewriting_owner_values():
    from line_assistant.answer_composition import joined

    template = '**{{c1}}** ({{c2}})'
    assert joined(template, {'c1': 'รถเมล์', 'c2': ''}) == 'รถเมล์'
    assert joined(template, {'c1': 'BTS', 'c2': '**A** ()'}) == 'BTS (**A** ())'


def test_missing_previous_range_returns_date_fields_for_retry():
    h = harness()
    previous = source()
    previous['parameters'].update(date_mode='previous', start_date=None)
    sql = "SELECT SUM(amount) AS total FROM e WHERE date <> '2026-10-02'"
    invalid = call('act', {'request': {'intent': 'read', 'sources': [previous], 'sql': sql}})
    result = h.send('เดือนตุลาคม ไม่รวมวันที่ 2 ล่ะ', invalid, read(sql), response(text='ได้แล้วครับ'))
    feedback = observation(h.model.requests[1])
    assert feedback['error'] == 'date_required'
    assert 'start_date' in feedback['invalid_fields']
    assert observation(h.model.requests[2])['ok'] and result.status == 'answer'
    assert not h.sheets.write_log
