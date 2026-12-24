# Default ReAct planner

ReAct is the default when original-message history is enabled. The history
and state flags still control activation. Set `PILOT_REACT_ENABLED=false`
to use the previous planner on the same source. Existing receipts still
replay. No new database, credentials or history retention are required.

## How a turn works

The model sees the current message, the existing 24-hour conversation context,
pending reviews, configured sources and a short tool list. Each step can return
one tool call or a final Thai reply. The next request includes the call and
its observation. There is no separate critic or requirement to publish reasoning.

| Capability | When to use it |
| --- | --- |
| `act` | Inspect sources, compute a read with SQL or answer from a specific result. |
| `recall_owner` | Recover the exact wording and timestamp behind an available owner reference, including a citation in a rolling summary. |
| `resolve_temporal` | Load on demand for date and time arithmetic. |
| `prepare_expenses`, `prepare_calendar_events` | Prepare reviews for supported domains. |
| `patch_pending_records` | Change fields on an offered pending record. |
| `select_tool` | Load one additional configured schema by name. Selecting a different tool replaces it for the rest of this turn. |

For example, a SQL query can fail on a missing column. The agent sees the
diagnostic, chooses a replacement column and can reuse the cached source.
It can answer in plain text, select a result with `act` or prepare a requested
draft. A repeated identical domain call returns a reminder to use the previous
observation. It never invokes that handler twice. Different attempts can
produce the same error without ending the turn.

The planner has up to eight model steps including format corrections. The
existing deadline and usage limits may stop it earlier. Loading a specialist
costs a step. The runtime still handles explicit controls, provider failures,
review delivery, confirmation, versions and replay. A successful review ends
the turn. A combined read and preparation can therefore end with just a review.

Each model step can contain any number of reasoning items. The parser skips
them and validates the entire response, including any trailing tool calls.
Token limits and the one-call-per-step rule still apply.

Conversational answers use plain text. The renderer removes common Markdown formatting
from generated prose and templates before inserting verified display values.
Expense reviews show the resolved date. A null date field alone cannot tell
us whether the owner said “วันนี้” or left the date open.

## Draft contracts

For “BTS สองเที่ยว เที่ยวละ 60 บวกค่าธรรมเนียมเที่ยวละ 1 บาท” the model may propose
two payments of 61 THB for review. It chooses the grouping, amounts and date
interpretation. The server no longer requires a quote for every number.

```json
{
  "entries": [
    {"item":"BTS","amount":"61","date":null,"note":null,"reuse_previous_amount":false},
    {"item":"BTS","amount":"61","date":null,"note":null,"reuse_previous_amount":false}
  ],
  "append":false,
  "only_if_absent":false
}
```

A null expense date uses Bangkok today. An explicit ISO date can be in the
future. A missing amount stays unresolved unless a requested previous-price
lookup supplies it. Append targets the last delivered eligible review.

For Calendar, `prepare_calendar_events` takes an `events` list with `title`,
`date`, `start`, `end`, `end_date` and `all_day`. Times use Bangkok HH:MM.
Use null for missing fields and for clocks on a single all-day event.
Message references identify the request that produced a proposal. They do
not certify that each value appeared in it.

To edit a pending record, send `draft_ref` and `records`. Each record has
a `record_ref` and a list of `changes` containing `field` and `value`. The
server binds the version from the offered view and rechecks it against live
state. An edited review needs a new confirmation. Configured table tools
and specialist operations retain their own field and access requirements.

## LINE confirmation cards

The server builds expense and appointment previews from draft fields with
`review_cards.py`. Expense totals use decimal arithmetic and count repeated
payments separately. Calendar previews show Bangkok dates and times, including
all-day and overnight appointments, plus verified conflicts. Large reviews
can use the complete compact layout. The renderer never removes rows to fit.

A correction such as `กาแฟจริง ๆ 55 บาท` uses the model to identify the
record and changed fields. The next card carries new controls. The server
checks the delivered version again before a save or cancellation. Cancelling
a calendar set discards only pending appointments. Rendering a review or a
successful receipt needs no extra model call. Clarifications can still use
the configured reply composer.

Run `python -m pytest tests/test_react_review_cards.py` for signed webhook
tests with simulated delivery and provider effects.

## What is checked

Direct text gets transport and format checks only. The model can give an
incorrect answer or describe an action inaccurately. A direct reply does
not create a verified result reference. For a follow-up that needs structured
scope, prefer `act` with `intent=respond`. It binds plain text to a specific
executed result and preserves its follow-up metadata. Neither path verifies
the meaning of the prose. Check the entire review before confirming, including dates, quantities and
repeated rows. Misinterpretations can pass format validation. Catalog choices,
provider limits, ownership, stale versions and confirmation still apply.

The [ReAct paper](https://arxiv.org/abs/2210.03629) motivates choosing the
next action after observing a result. [REMem](https://arxiv.org/html/2602.13530v1)
uses iterative retrieval over time-aware episodic memory. This implementation
borrows the retrieval idea using the existing owner journal. It has no graph,
embedding index or cross-day memory store.

Run `python -m pytest tests/test_react_agent.py` for synthetic regression
cases. These check the harness with scripted model responses. Measure real
task completion, correction turns, latency and unsupported claims separately
before enabling it for live traffic.

## Reproducing a blocked reply

In the synthetic October spending fixture, both planners received the same
successful sum and the same direct text on the second call. The previous
planner returned a clarification because it required a final tool selection.
ReAct returned the text. The first request in this fixture went from nine
tools to five and from 44,841 to 16,407 UTF-8 bytes using Python's default JSON
spacing. These are fixture measurements, not token, latency or accuracy estimates.

Run from the checkout with the test environment active.

```sh
PYTHONPATH=src:tests python - <<'PY'
import json
from test_unified_query import harness
from test_intent_actions import read as legacy_read
from test_react_agent import read
from test_calendar_mvp import response

for enabled in (False, True):
    h = harness()
    h.app.react_enabled = enabled
    result = h.send('เดือนตุลาคม รวมเท่าไร', read() if enabled else legacy_read(), response(text='รวม 99.30 บาทครับ'))
    first = h.model.requests[0]
    print(enabled, result.status, len(first['tools']),
          len(json.dumps(first, ensure_ascii=False).encode()))
PY
```
