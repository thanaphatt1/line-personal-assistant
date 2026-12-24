"""Explicitly opted-in real-model evaluation. Only aggregate checks leave the harness."""
import argparse
import logging
import os
from pathlib import Path
import sys

import httpx

from react_outcomes import CASES, evaluate
from semantic_harness import AttemptFailure
from line_assistant.model_api import MODEL_ID, PLANNER_MAX_OUTPUT_TOKENS
from line_assistant.raw_history import tokens_bound

MAX_CALLS = 60
MAX_TOKENS = 500_000


class LiveModel:
    def __init__(self, client, key):
        self.client = client
        self.key = key
        self.calls = self.tokens = 0
        self.failed = False

    def __call__(self, body):
        if self.failed:
            raise RuntimeError('Previous request failed')
        self.failed = True
        limit = body.get('max_output_tokens')
        if (body.get('model') != MODEL_ID or body.get('store') is not False
                or type(limit) is not int or not 0 < limit <= PLANNER_MAX_OUTPUT_TOKENS
                or self.calls >= MAX_CALLS or self.tokens + tokens_bound(body) + limit > MAX_TOKENS):
            raise ValueError('Request outside evaluation limits')
        self.calls += 1
        response = self.client.post('https://api.openai.com/v1/responses', json=body,
                                    headers={'Authorization': 'Bearer ' + self.key})
        response.raise_for_status()
        value = response.json()
        usage = value['usage']
        for field, bound in [('input_tokens', tokens_bound(body)), ('output_tokens', limit)]:
            count = usage[field]
            if type(count) is not int or not 0 <= count <= bound:
                raise ValueError('Unexpected token usage')
            self.tokens += count
        if value['model'] != MODEL_ID:
            raise ValueError('Unexpected model')
        self.failed = False
        return value


def report(model):
    lines = [f'## Thai ReAct evaluation ({MODEL_ID})', '',
             '| Scenario | Turns passed | Failed checks | Elapsed ms |', '|---|---:|---|---:|']
    passed = 0
    for name, case in CASES.items():
        try:
            turns = evaluate(name, model)['turns']
        except AttemptFailure as error:
            turns = error.partial['turns']
            model.failed = True
        failures = [f"{t['turn']}. {key}" for t in turns for key, ok in t['scores'].items() if not ok]
        successes = sum(all(t['scores'].values()) for t in turns)
        if model.failed or len(turns) != len(case):
            failures.append('incomplete run')
        elapsed = round(sum(t['observation']['elapsed_ms'] for t in turns))
        lines.append(f"| {name} | {successes}/{len(case)} | {', '.join(failures) or '—'} | {elapsed} |")
        passed += not failures
        if model.failed:
            break
    lines.extend(['', f'Passed {passed}/{len(CASES)} conversations. Requests attempted {model.calls}. '
                  f'Confirmed input and output tokens {model.tokens}.',
                  'Synthetic providers only. A failed request may have unreported usage.'])
    return passed == len(CASES), '\n'.join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', required=True, action='store_true', help='Authorize paid model calls')
    parser.parse_args()
    key = os.environ.pop('OPENAI_API_KEY', '').strip()
    if not key:
        parser.error('Missing OPENAI_API_KEY for manual evaluation')
    logging.disable(logging.CRITICAL)
    with httpx.Client(timeout=30, trust_env=False, follow_redirects=False) as client:
        ok, summary = report(LiveModel(client, key))
    print(summary)
    if path := os.environ.get('GITHUB_STEP_SUMMARY'):
        with Path(path).open('a', encoding='utf8') as stream:
            print(summary, file=stream)
    return 0 if ok else 1


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception:
        sys.exit('Evaluation aborted. Request and response details withheld.')
