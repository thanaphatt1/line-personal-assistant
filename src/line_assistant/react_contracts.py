"""Model proposals for review. The host supplies identities, versions and consent."""
from datetime import date
from decimal import Decimal
from typing import Annotated

from pydantic import Field, field_validator, model_validator

from .language import money_string
from .table_workflow import schema
from .tables import Strict
from .tool_errors import PlanningError

Day = Annotated[str, Field(pattern=r'^(19|20|21)[0-9]{2}-[0-9]{2}-[0-9]{2}$')]
Clock = Annotated[str, Field(pattern=r'^([01][0-9]|2[0-3]):[0-5][0-9]$')]


def valid_day(value):
    if value is not None:
        if not isinstance(value, str):
            raise ValueError('date_format')
        day = date.fromisoformat(value)
        if day.isoformat() != value or not 1900 <= day.year <= 2100:
            raise ValueError('date_range')
    return value


class Edit(Strict):
    field: str
    value: str | int | bool | None


class Changes(Strict):
    record_ref: str
    changes: list[Edit] = Field(min_length=1, max_length=40)


class DraftEdit(Strict):
    draft_ref: str
    records: list[Changes] = Field(min_length=1, max_length=8)


def patch(host, args):
    from .pending_records import apply
    plan = DraftEdit.model_validate(args)
    view = host._pending_record_views.get(plan.draft_ref)
    if not view:
        raise PlanningError('patch_unoffered_draft')
    bound = plan.model_dump()
    bound['draft_version'] = view['version']
    for record in bound['records']:
        for change in record['changes']:
            limit = 2000 if view['domain'] == 'table' else 100
            change.update(source_ref=host._current['source_ref'], source_text=host._current['text'][:limit])
    return apply(host, bound, expense=view['domain'] == 'expense')


class Payment(Strict):
    item: str = Field(min_length=1, max_length=200)
    amount: str | int | float | None = Field(description='Positive THB, at most two decimals. Null if missing.')
    date: Day | None = Field(description='Bangkok YYYY-MM-DD. Resolve explicit dates including วันนี้. Null defaults to today when omitted.')
    note: str | None = Field(max_length=300)
    reuse_previous_amount: bool = False

    _day = field_validator('date')(valid_day)

    @field_validator('amount')
    @classmethod
    def amount_format(cls, value):
        if value is None:
            return None
        try:
            return money_string(Decimal(str(value)))
        except ArithmeticError:
            raise ValueError('invalid_amount') from None

    @model_validator(mode='after')
    def one_amount(self):
        if self.amount is not None and self.reuse_previous_amount:
            raise ValueError('conflicting_amount')
        return self


class Payments(Strict):
    entries: list[Payment] = Field(min_length=1)
    append: bool = False
    only_if_absent: bool = False


class Appointment(Strict):
    title: str = Field(min_length=1, max_length=200)
    date: Day | None
    start: Clock | None
    end: Clock | None
    end_date: Day | None
    all_day: bool

    _days = field_validator('date', 'end_date')(valid_day)

    @model_validator(mode='after')
    def check_range(self):
        if self.all_day and (self.start or self.end or self.end_date):
            raise ValueError('single_day_without_clocks')
        if self.end_date and not self.end:
            raise ValueError('end_clock_required')
        return self


class Appointments(Strict):
    events: list[Appointment] = Field(min_length=1, max_length=8)


def definition(name, model, description):
    return {'name': name, 'type': 'function', 'strict': True,
            'description': description, 'parameters': schema(model)}


def draft_tools(definitions, pending):
    names = {t['name'] for t in definitions}
    result = [t for t in definitions if t['name'] not in {
        'prepare_expenses', 'prepare_calendar_events', 'prepare_calendar_event', 'patch_pending_records'}]
    if 'prepare_expenses' in names:
        result.append(definition('prepare_expenses', Payments,
            'Prepare payments for review. One entry per occurrence. Use append only to add to the last '
            'delivered review. Use reuse_previous_amount only for a requested lookup with amount null.'))
    if 'prepare_calendar_events' in names:
        result.append(definition('prepare_calendar_events', Appointments,
            'Prepare new appointments for review. Use Bangkok YYYY-MM-DD and HH:MM, null for missing '
            'values. Use end_date only when different. All-day events take no clocks.'))
    if pending:
        tool = definition('patch_pending_records', DraftEdit,
            'Apply natural-language corrections to the offered expense or appointment review. '
            'Select the matching record by item, title or displayed ordinal. Change only requested fields. '
            'For a moved time range update time_text and end_time_text. Omit unchanged records.')
        tool['parameters']['properties']['draft_ref']['enum'] = list(pending)
        result.append(tool)
    return result


def payments(host, args):
    from .expense_proposals import append_review
    plan = Payments.model_validate(args)
    target = append_review(host) if plan.append else None
    if plan.append and (not target or plan.only_if_absent or
                        host._request_views.get(target['draft_ref']) != host._view(target)):
        raise PlanningError('expense_append_review_required')
    current = host._current
    entries = []
    contexts = []
    for payment in plan.entries:
        entries.append({'item': payment.item, 'amount': payment.amount, 'note': payment.note,
                        'source_refs': [current['source_ref']]})
        contexts.append({'agent_proposal': True, 'date': payment.date,
                         'reuse_previous_amount': payment.reuse_previous_amount,
                         'fields': {key: current for key in ('item', 'amount', 'note')
                                    if getattr(payment, key) is not None}})
    before = host._literal_expense
    try:
        host._literal_expense = contexts
        output = host._prepare({'entries': entries, 'only_if_absent': plan.only_if_absent}, append_target=target)
        return host.previous_prices.observe(output)
    finally:
        host._literal_expense = before


def appointment(flow, event):
    from .calendar_proposals import apply, blank
    current = flow.h._current
    row = {**current, 'text': current['text'][:100]}
    fields = {'title': event.title, 'date_text': event.date, 'time_text': event.start,
              'end_time_text': event.end, 'end_date_text': event.end_date, 'all_day': event.all_day}
    evidence = {key: {**row, 'value': value, 'agent_proposal': True}
                for key, value in fields.items() if value is not None}
    draft = apply(flow, blank(flow, None), evidence, [current['source_ref']])
    return draft, {**row, 'span': [0, len(row['text'])]}
