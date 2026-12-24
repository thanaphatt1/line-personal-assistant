"""Synthetic signed LINE requests, including cold restarts between edits and taps."""
from copy import deepcopy
import json

from fastapi.testclient import TestClient
import pytest

from line_assistant.line_api import rendered_message, visible_text
from test_calendar_text_confirmation_v13 import turn
from test_plain_read_answers import PlainHosted
from test_react_agent import call, edit_first


def hosted():
    api = PlainHosted()
    api.extra_config = {'PILOT_REACT_ENABLED': 'true'}
    return api


def expenses(*amounts):
    return call('prepare_expenses', {'entries': [
        {'item': 'กาแฟ', 'amount': amount, 'date': None, 'note': None, 'reuse_previous_amount': False}
        for amount in amounts], 'append': False, 'only_if_absent': False})


def meetings(*days, all_day=False):
    return call('prepare_calendar_events', {'events': [
        {'title': 'ประชุมทีม', 'date': f'2026-11-{day:02}', 'start': None if all_day else '13:00',
         'end': None if all_day else '14:00', 'end_date': None, 'all_day': all_day} for day in days]})


def controls(result):
    assert result.status == 'preview'
    card = rendered_message(result)
    assert card['type'] == 'flex' and len(json.dumps(card, ensure_ascii=False).encode()) < 30000
    assert 'รอยืนยัน' in visible_text(result) and 'แก้ไข' in visible_text(result)
    primary, cancel = card['contents']['footer']['contents']
    assert primary['style'] == 'primary' and cancel['style'] == 'secondary'
    assert all(b['action']['type'] == 'postback' for b in [primary, cancel])
    return primary['action']['data'], cancel['action']['data']


def replay(api, event):
    with TestClient(api.app()) as client:
        assert api.send(client, deepcopy(event)).status_code == 200


def test_expense_edit_replaces_controls_and_tap_writes_once():
    api = hosted()
    first, _ = turn(api, 'กาแฟ 42.50 บาท', expenses('42.50'))
    old, _ = controls(first)
    changed, _ = turn(api, 'จริง ๆ กาแฟแก้วนี้ห้าสิบห้าบาท', edit_first([{'field': 'amount', 'value': '55'}]))
    save, _ = controls(changed)
    assert save != old and '55 บาท' in visible_text(changed) and '42.50' not in visible_text(changed)
    assert turn(api, old, postback=True)[0].status == 'stale'
    assert api.google.sheet_writes == 0
    receipt, event = turn(api, save, postback=True)
    assert receipt.status == 'recorded' and '55 บาท' in receipt.message
    replay(api, event)
    assert api.google.sheet_writes == 1 and len(api.model_bodies) == 2 and not api.voice_bodies


def test_expense_decimal_total_duplicate_rows_and_cancellation():
    api = hosted()
    review, _ = turn(api, 'กาแฟ 42.50 สองแก้ว อีกแก้ว 15.30', expenses('42.50', '42.50', '15.30'))
    save, cancel = controls(review)
    body = visible_text(review)
    assert rendered_message(review)['contents']['footer']['contents'][1]['action']['label'] == 'ยกเลิกทั้งชุด'
    assert body.count('42.50 บาท') == 2 and '100.30 บาท' in body
    assert turn(api, cancel, postback=True)[0].status == 'cancelled'
    assert turn(api, save, postback=True)[0].status == 'stale'
    assert not api.google.sheet_writes and len(api.model_bodies) == 1


def test_calendar_edit_cold_tap_and_replay():
    api = hosted()
    first, _ = turn(api, 'ประชุมทีม 7 พ.ย. 2026 บ่ายโมงถึงบ่ายสอง', meetings(7))
    old, _ = controls(first)
    changed, _ = turn(api, 'เลื่อนเป็นบ่ายสามถึงสี่โมงแทน', edit_first([
        {'field': 'time_text', 'value': '15:00'}, {'field': 'end_time_text', 'value': '16:00'}]))
    save, _ = controls(changed)
    assert 'ชุดนัด' not in json.dumps(rendered_message(changed), ensure_ascii=False)
    assert '15:00–16:00' in visible_text(changed) and '13:00' not in visible_text(changed)
    assert turn(api, old, postback=True)[0].status == 'stale'
    assert not api.calendar.posts
    receipt, event = turn(api, save, postback=True)
    assert receipt.status == 'created'
    replay(api, event)
    assert api.calendar.posts == 1 and len(api.model_bodies) == 2 and not api.voice_bodies


@pytest.mark.parametrize('cancel', [True, False])
def test_batch_buttons_do_not_need_a_model(cancel):
    api = hosted()
    preview, _ = turn(api, 'ประชุมทีม 7 และ 8 พ.ย. 2026 ทั้งวัน', meetings(7, 8, all_day=True))
    save, discard = controls(preview)
    assert visible_text(preview).count('ทั้งวัน') == 2
    result, event = turn(api, discard if cancel else save, postback=True)
    assert result.status == ('cancelled' if cancel else 'created')
    replay(api, event)
    if cancel:
        assert turn(api, save, postback=True)[0].status == 'stale'
    assert api.calendar.posts == (0 if cancel else 2)
    assert not api.voice_bodies and len(api.model_bodies) == 1


def test_batch_edit_retains_other_event_and_rejects_old_cancel():
    api = hosted()
    first, _ = turn(api, 'ประชุมทีม 7 กับ 8 พ.ย. 2026 บ่ายโมงถึงบ่ายสอง', meetings(7, 8))
    _, old_cancel = controls(first)
    changed, _ = turn(api, 'นัดแรกขอเลื่อนเป็นวันที่เก้าแทนนะ',
                      edit_first([{'field': 'date_text', 'value': '2026-11-09'}]))
    save, _ = controls(changed)
    assert '9 พ.ย. 2026' in visible_text(changed) and '8 พ.ย. 2026' in visible_text(changed)
    assert turn(api, old_cancel, postback=True)[0].status == 'stale'
    assert not api.calendar.posts
    assert turn(api, save, postback=True)[0].status == 'created'
    assert api.calendar.posts == 2 and len(api.model_bodies) == 2


def test_calendar_conflict_replaces_review_before_writing():
    from test_read_queries import event
    api = hosted()
    preview, _ = turn(api, 'ประชุมทีม 7 พ.ย. 2026 บ่ายโมงถึงบ่ายสอง', meetings(7))
    save, _ = controls(preview)
    api.calendar.events['busy'] = event('busy', '2026-11-07T13:00:00+07:00', '2026-11-07T13:30:00+07:00')
    updated, _ = turn(api, save, postback=True)
    new_save, _ = controls(updated)
    assert 'ทับ' in visible_text(updated) and new_save != save
    assert not api.calendar.posts and len(api.model_bodies) == 1


def test_react_large_review_keeps_every_amount_and_total():
    api = hosted()
    amounts = list(range(30, 55))
    preview, _ = turn(api, 'กาแฟ ' + ' '.join(map(str, amounts)), expenses(*amounts))
    controls(preview)
    rows = visible_text(preview).splitlines()
    assert all(f'{amount} บาท' in rows for amount in amounts)
    assert '1,050 บาท' in rows
    assert not api.google.sheet_writes and len(api.model_bodies) == 1


def test_calendar_overnight_and_batch_overlap_are_visible():
    api = hosted()
    event = dict(title='ประชุมดึก', date='2026-11-07', start='23:30',
                 end_date='2026-11-08', end='00:30', all_day=False)
    other = dict(event, title='ตรวจงาน', start='23:45')
    preview, _ = turn(api, 'ประชุมดึก 7 พ.ย. 23:30 และตรวจงาน 23:45 ถึง 00:30 ของวันที่ 8',
                      call('prepare_calendar_events', {'events': [event, other]}))
    controls(preview)
    content = visible_text(preview)
    assert '7 พ.ย. 2026 23:30' in content and '8 พ.ย. 2026 00:30' in content
    assert 'เวลาในชุดทับกัน' in content
    assert not api.calendar.posts and len(api.model_bodies) == 1


def test_failed_delivery_blocks_calendar_batch_actions():
    api = hosted()
    api.reject_reply = True
    preview, _ = turn(api, 'ประชุมทีม 7 และ 8 พ.ย. 2026', meetings(7, 8))
    save, cancel = controls(preview)
    api.reject_reply = False
    for payload in [save, cancel]:
        assert turn(api, payload, postback=True)[0].status == 'stale'
    assert not api.calendar.posts and len(api.model_bodies) == 1


def test_compact_layout_never_drops_a_payment_or_a_notice():
    from line_assistant.review_cards import render
    from line_assistant.conversation_ui import render_actions
    from line_assistant.state import Result

    actions = [dict(type='postback', label=name, displayText=name, data=name) for name in ('save', 'cancel')]
    entries = [dict(item=f'รายการ {i}', amount='12.50', date='2026-10-16') for i in range(110)]
    result = render(Result('preview', 'ตรวจสอบ', {
        'tool_result': {'entries': entries}, 'review_notices': ['ตรวจสอบยอดที่อาจซ้ำ'],
        'line_message': render_actions('ตรวจสอบ', actions)}))
    body = visible_text(result)
    assert body.count('12.50 บาท') == 110 and '1,375 บาท' in body and 'ตรวจสอบยอดที่อาจซ้ำ' in body
    assert controls(result) == ('save', 'cancel')
