# Evaluating the ReAct assistant

## On every pull request and push

The **Check ReAct outcomes on synthetic Thai conversations** step in
[CI](../.github/workflows/ci.yml) sends signed webhooks to the history-enabled
app. It uses scripted model replies and in-memory substitutes for LINE, Sheets,
Calendar and Firestore. Run the same checks locally after installing
`requirements-ci.txt`.

```sh
python -m pytest tests/test_react_outcomes.py
```

The [scenario definitions and checks](../scripts/react_outcomes.py) are shared
with the manual run. Each conversation starts from fresh fixtures on
16 October 2026 in Bangkok. Follow-ups reuse the same assistant state.

| Task | Expected outcome |
| --- | --- |
| TA calendar | Seven October appointments, then dates and 09:00–10:00 times grouped by subject |
| Fares | Two separate 61-baht BTS payments and one 20-baht bus payment on 15 October |
| Edit | Change 61 to 70 baht and move the same review from 16 to 13 October |
| Filtered spending | 130.30 baht for October, then 50.30 after excluding 2 October |
| Append | Keep rice at 55 baht and add tea at 25 in the same review |
| Enrollment | Ask about adding the item, offer Lifestyle, then preview 490 baht with that category |
| Hypothetical | Answer 80 baht without opening a draft |
| Calendar batch | Preview two meetings on 7 and 8 November from 13:00 to 14:00 |

Every turn checks delivery, plain text and zero business writes. Reads require
a fresh provider read and a completed result. Expense entries are compared as
multisets so order can change and duplicate payments still count. The checks
accept both direct and result-linked answers. The scripted suite also tries
a failed SQL query followed by a correction, and verifies that incorrect
answers and unexpected writes fail.

## Manual real-model evaluation

1. Review the revision on `main` and its offline CI result. The manual run uses
   paid OpenAI requests. It needs an existing GitHub Actions secret named
   `OPENAI_API_KEY` suitable for development. Never put the key in source,
   workflow inputs or logs.
2. In GitHub Actions, select **Thai ReAct evaluation**, choose **Run workflow**
   and select **main**. The [workflow](../.github/workflows/thai-evaluation.yml)
   has no push, pull request or schedule trigger. Only the evaluation step
   receives the key. Missing credentials fail before any request.
3. Open the run summary. Review all eight rows and the 14 turn outcomes.
   A failed check lists its turn and name. A failed request stops the run.
   Skipped conversations do not earn credit. Any failure returns a nonzero
   exit code. Compare results across revisions using the same fixtures.

For a local paid run with a development key already in the environment, use
`python scripts/evaluate_react_thai.py --live`. Running pytest never enables
this option. The client sends the runtime request to the OpenAI Responses API
with storage disabled. All business integrations remain synthetic. The runner
limits each run to 60 requests and reserves space for the next request within
500,000 total input and output tokens. The report gives confirmed token usage,
not a bill. A failed request may consume unreported tokens.

The summary omits prompts, replies, credentials and provider records.
The automatic checks recognize common Thai date, time and currency formats.
Equivalent wording can fail, and a matching number can hide incorrect reasoning.
Treat this small sample as regression evidence. Keep the
[broader semantic controls](../benchmarks/intent-v2/README.md) for independent
query and effect checks.

## Test audit

The pre-change snapshot at `e554bd5` had 170 test modules. An AST scan of
`assert` expressions in `tests/test_*.py` found 150 equalities on the length
of model requests or bodies, 29 literal message equalities and 760 assertions
referencing write logs, Sheet writes or Calendar posts. These categories overlap.
Nine test modules explicitly opted out of ReAct in at least one fixture.

The review separated user outcomes from protocol contracts. ReAct follow-up
and repair checks now allow variations in wording. Tests for exact rendering,
delivery replay, retry bounds, no retry after transport failure, authorization,
24-hour recall expiry and stale confirmations remain. Legacy fixtures still
exercise the previous planner used for recovery. The full offline suite, signed
package startup, dependency audit and Firestore emulator jobs remain enabled.
