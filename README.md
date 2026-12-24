# LINE Personal Assistant

A personal assistant for Thai conversations on LINE. Ask about spending, look up
appointments, or prepare changes to Google Sheets, Google Calendar and configured
tables. **You review and confirm each change before the assistant saves it.**

[How ReAct works](docs/react-agent.md) · [Local setup](#run-locally) · [Configuration](docs/configuration.md) · [Deployment](docs/deployment.md)

## A conversation on LINE

The assistant uses the last 24 hours of conversation to understand follow-ups.
It reads current records when you ask a new question about saved data.

```text
You    เดือนตุลาคม 2026 จ่าย BTS รวมกี่บาท
Bot    เดือนตุลาคม 2026 จ่าย BTS รวม 130.30 บาทครับ

You    ถ้าไม่รวมวันที่ 2 ล่ะ
Bot    ถ้าไม่รวมวันที่ 2 ตุลาคม ยอด BTS เดือนตุลาคม 2026 คือ 50.30 บาทครับ
```

Add to a pending review or correct it in Thai. LINE shows the revised
amounts and total in a Flex card. Tap **บันทึก** on the latest card to save.

```text
You    จดข้าว 55 บาทวันนี้
You    ชาอีก 25 บาทด้วย
You    ชาจริง ๆ 30 บาท

Bot    รอยืนยัน
       รายจ่าย 2 รายการ
       16 ต.ค. 2026
       ข้าว             55 บาท
       ชา              30 บาท
       ยอดรวม          85 บาท

       [ บันทึก ]  [ ยกเลิกทั้งชุด ]
```

For appointments, type a correction like `เลื่อนนัดแรกเป็นบ่ายสามถึงสี่โมง`
and check the revised times before tapping confirm. An earlier card cannot
save the edited draft. These examples use synthetic records, a Bangkok date
of 16 October 2026 and a shortened text view of the final card.
See the [behavior guide](docs/behavior.md) for other workflows.

## How the assistant works

The history-enabled assistant uses [ReAct](docs/react-agent.md) by default.
The model chooses a tool, inspects its result and decides whether to answer,
retry with corrected inputs, ask a question or prepare a review.

- **Memory.** The model can recall the original wording of an earlier message
  within the rolling 24-hour window. Pending work and saved records have their
  own storage rules.
- **Reads.** The assistant can filter, group and join configured sources with
  read-only SQL in temporary SQLite tables. LINE replies use plain text.
- **Changes.** The server validates proposals, delivers a dated preview where
  applicable and checks confirmation against the current review. Receipts help
  prevent duplicate writes when a webhook is replayed.

The agent has up to eight model steps per turn. A single response can contain
many reasoning items and at most one tool call. Time and token limits still
apply. The model can misinterpret a request, so check amounts, dates and names
in the review. Set `PILOT_REACT_ENABLED=false` to use the previous planner.

## Run locally

Use Python 3.11 or later from the repository root. The local FastAPI app uses
deterministic mocks and requires no credentials. It makes no live model calls.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.lock
python -m pip install --no-deps -e .
python -m uvicorn line_assistant.main:app --host 127.0.0.1 --port 8000
```

Open [the local health endpoint](http://127.0.0.1:8000/health) to check the server.
The signed history-enabled service uses a separate [Cloud Run entry point](docs/deployment.md).

## Test the agent

Install the test dependencies in the same environment. The first test command
exercises ReAct with scripted model responses. The second runs the offline suite.

```sh
python -m pip install -r requirements-ci.txt
python -m pytest tests/test_react_outcomes.py
python -m pytest tests -p no:cacheprovider
```

CI checks eight Thai conversations with scripted replies. The
[manual evaluation guide](docs/react-evaluation.md) explains how to run the
same scenarios with a real model and interpret the results. Paid inference
requires a separate manual run.

## Project guides

| Topic | Guides |
| --- | --- |
| Runtime | [Architecture](docs/architecture.md) · [Request flow](docs/system-flow.md) · [Action traces](docs/action-traces.md) |
| Data | [Storage](docs/storage-backends.md) · [Table setup](docs/tables.md) · [Read queries](docs/read-queries.md) |
| Operations | [Configuration](docs/configuration.md) · [Deployment](docs/deployment.md) · [Security](SECURITY.md) |
| Development | [Contributor setup](docs/development.md) · [Documentation index](docs/index.md) |

Optional integrations require configuration. GitHub CI runs checks on pushes.
Production deployment is a separate step.

## License

No license has been selected.
