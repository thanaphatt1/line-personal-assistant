"""Score the same synthetic conversations as the manual run through signed webhooks."""
from copy import deepcopy
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from react_outcomes import CASES, SHIRT, evaluate, score
from line_assistant import response_realization
from test_calendar_mvp import response
from test_response_realization import generated
from test_react_agent import call, edit_first, read
from test_plain_read_answers import answer
from test_unified_query import source


def prepare(*payments, append=False, date='2026-10-16'):
    entries = [dict(item=item, amount=str(amount), note=None, date=date, reuse_previous_amount=False)
               for item, amount in payments]
    return call('prepare_expenses', dict(entries=entries, append=append, only_if_absent=False))


def change(**fields):
    return edit_first([{'field': k, 'value': v} for k, v in fields.items()])


def calendar_read(columns):
    calendar = source()
    calendar['source'] = 'calendar'
    calendar['parameters'].update(filter_text=None, purpose='appointments', count_unit='events', upcoming=False)
    return call('act', {'request': {'intent': 'read', 'sources': [calendar],
                 'sql': f"SELECT {columns} FROM e WHERE title LIKE 'TA %'"}})


def scripted(name, *, direct=False, retry=False):
    total = "SELECT decimal_sum(amount) AS total FROM e WHERE item='BTS'"
    events = [dict(title='ประชุมทีมอรุณ', date=f'2026-11-0{day}', start='13:00', end='14:00',
                   all_day=False, end_date=None) for day in (7, 8)]
    groups = '\n'.join('วิชา ' + subject + '\n' + '\n'.join(f'{d} ต.ค. 09:00–10:00' for d in days)
                       for subject, days in [('B', [1, 22, 31]), ('A', [1, 8, 15, 29])])
    actions = {
        'sum': [read(total), 'ยอด **130.30 บาท**', read(total + " AND date <> '2026-10-02'"), 'เหลือ 50.3 บาทครับ'],
        'ta': [calendar_read('COUNT(*)'), 'มี 7 ครั้งครับ', calendar_read('title,start,end'), groups],
        'negative': ['40 บาท x 2 = 80 บาท'],
        'append': [prepare(('ข้าว', 55)), prepare(('ชา', 25), append=True, date=None)],
        'edit': [prepare(('BTS', 61)), change(amount='70', date_text='2026-10-13')],
        'fares': [prepare(('BTS', 61), ('BTS', 61), ('รถเมล์', 20), date='2026-10-15')],
        'calendar': [call('prepare_calendar_events', {'events': events})],
        'category': [prepare((SHIRT, 490)), change(catalog_action='new'), change(category='Lifestyle')],
    }[name]
    if retry:
        actions.insert(0, read('SELECT missing_column FROM e'))

    def model(body):
        if body['instructions'] == response_realization.INSTRUCTIONS:
            return generated(body)
        action = actions.pop(0)
        if isinstance(action, str):
            if direct or name == 'negative':
                return response(text=action)
            action = answer(action)
        value = action(body)
        value['output'][0]['call_id'] = f'call_{len(actions)}'
        return value
    return model


@pytest.mark.parametrize('name', CASES)
def test_thai_outcomes(name):
    turns = evaluate(name, scripted(name))['turns']
    assert len(turns) == len(CASES[name])
    for turn in turns:
        assert all(turn['scores'].values()), (turn['scores'], turn['observation']['result']['message'])


@pytest.mark.parametrize('direct,retry', [(True, False), (False, True), (True, True)])
def test_equivalent_paths_and_error_recovery(direct, retry):
    turns = evaluate('sum', scripted('sum', direct=direct, retry=retry))['turns']
    assert all(all(turn['scores'].values()) for turn in turns)


def test_reject_wrong_total_even_when_delivered_and_read_succeeded():
    turn = evaluate('sum', scripted('sum'))['turns'][1]
    obs = deepcopy(turn['observation'])
    obs['result']['message'] = 'ยอด 150.30 บาท'
    assert not score(CASES['sum'][1][1], obs, [])['amount']


def test_reject_merged_payments_and_side_effects():
    obs = evaluate('fares', scripted('fares'))['turns'][0]['observation']
    entries = obs['result']['data']['tool_result']['entries']
    entries.pop(0)
    entries[0]['amount'] = '122'
    obs['write_delta'] = 1
    checks = score(CASES['fares'][0][1], obs, [])
    assert not checks['payments'] and not checks['no_writes']


def test_manual_client_enforces_limits_without_network(monkeypatch):
    import httpx
    import evaluate_react_thai as live

    requests = []

    def fake(request):
        requests.append(request)
        assert str(request.url) == 'https://api.openai.com/v1/responses'
        return httpx.Response(200, json=response(text='synthetic'))

    body = {'model': live.MODEL_ID, 'store': False, 'max_output_tokens': 1024}
    with httpx.Client(transport=httpx.MockTransport(fake)) as client:
        for invalid in ({'model': 'other'}, {'store': True}, {'max_output_tokens': 999999}):
            with pytest.raises(ValueError):
                live.LiveModel(client, 'synthetic')({**body, **invalid})
        model = live.LiveModel(client, 'synthetic')
        model(body)
        assert model.tokens == 1100
        monkeypatch.setattr(live, 'MAX_CALLS', 1)
        with pytest.raises(ValueError):
            model(body)
        monkeypatch.setattr(live, 'MAX_TOKENS', 1)
        with pytest.raises(ValueError):
            live.LiveModel(client, 'synthetic')(body)
        assert len(requests) == 1


def test_manual_report_aborts_without_retry_or_response_details():
    from evaluate_react_thai import report

    class Failure:
        calls = tokens = 0
        failed = False

        def __call__(self, body):
            self.calls += 1
            raise RuntimeError('private detail')

    model = Failure()
    ok, summary = report(model)
    assert not ok and model.calls == 1 and 'incomplete run' in summary
    assert 'private detail' not in summary and 'เดือนตุลาคม' not in summary


def test_manual_report_offline_with_synthetic_model(monkeypatch):
    import evaluate_react_thai as live
    from types import SimpleNamespace

    monkeypatch.setattr(live, 'evaluate', lambda name, model: evaluate(name, scripted(name)))
    ok, summary = live.report(SimpleNamespace(failed=False, calls=0, tokens=0))
    assert ok and 'Passed 8/8' in summary and 'เดือนตุลาคม' not in summary


def test_wrong_subject_grouping_fails_with_same_dates_and_count():
    obs = evaluate('ta', scripted('ta'))['turns'][1]['observation']
    text = obs['result']['message']
    obs['result']['message'] = text.replace('วิชา B', 'วิชา A')
    assert not score(CASES['ta'][1][1], obs, [])['groups']


def test_correct_amount_without_a_complete_read_fails():
    obs = evaluate('sum', scripted('sum', direct=True))['turns'][0]['observation']
    obs['complete_read'] = False
    assert not score(CASES['sum'][0][1], obs, [])['fresh_read']


def test_manual_evaluation_requires_opt_in_and_key(monkeypatch):
    from evaluate_react_thai import main

    monkeypatch.delenv('OPENAI_API_KEY', raising=False)
    for argv in (['evaluate'], ['evaluate', '--live']):
        monkeypatch.setattr(sys, 'argv', argv)
        with pytest.raises(SystemExit) as stop:
            main()
        assert stop.value.code == 2
