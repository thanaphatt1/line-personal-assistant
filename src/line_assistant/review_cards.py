"""Render ReAct reviews from the exact pending values and existing postbacks."""
from decimal import Decimal
import json

from .conversation_ui import ReviewTooLarge, render_actions, utf16_limit
from .reply_display import appointment_parts, day, money
from .state import Result

INK = '#19343A'
MUTED = '#50656B'
GREEN = '#087554'
BLUE = '#2857A5'


def text(value, *, size='sm', color=INK, **style):
    return {'type': 'text', 'text': value, 'size': size, 'color': color, 'wrap': True, **style}


def pair(label, value, **style):
    return {'type': 'box', 'layout': 'horizontal', 'spacing': 'md', 'contents': [
        text(label, flex=5, **style), text(value, flex=4, align='end', weight='bold')]}


def warning(value):
    return {'type': 'box', 'layout': 'vertical', 'backgroundColor': '#FFF3DA',
            'cornerRadius': 'md', 'paddingAll': 'md', 'contents': [text(value, color='#754309')]}


def expenses(data):
    entries = data['tool_result']['entries']
    total = sum(Decimal(str(e['amount'])) for e in entries)
    title = f'รายจ่าย {len(entries)} รายการ'
    body = [text(title, size='xl', weight='bold')]
    lines = [title]
    previous = None
    for entry in entries:
        if entry['date'] != previous:
            previous = entry['date']
            lines.append(day(previous))
            body.append(text(lines[-1], color=GREEN, weight='bold', margin='lg'))
        amount = money(entry['amount']) + ' บาท'
        lines.append(f"{entry['item']} {amount}")
        body.append(pair(entry['item'], amount))
        details = []
        if entry.get('note'):
            details.append('หมายเหตุ ' + entry['note'])
        if resolution := entry.get('item_resolution'):
            details.append(f"เลือกชื่อเดิม {resolution['from']} → {resolution['to']}")
        if mapping := entry.get('mapping'):
            category = ' / '.join(filter(None, [mapping['category'], mapping.get('subcategory')]))
            details.append('เพิ่มชื่อใหม่ในหมวด ' + category)
        for detail in details:
            body.append(text(detail, color=MUTED, size='xs', margin='xs'))
            lines.append(detail)
    value = money(total) + ' บาท'
    body.extend([{'type': 'separator', 'margin': 'lg'}, pair('ยอดรวม', value, weight='bold')])
    lines.append('ยอดรวม ' + value)
    for notice in data.get('review_notices', []):
        lines.append(notice)
        body.append(warning(notice))
    if any(e.get('mapping') for e in entries):
        lines.append('เมื่อยืนยัน จะเพิ่มชื่อใหม่ใน Database และบันทึกรายจ่ายด้วย')
        body.append(warning(lines[-1]))
    return GREEN, body, lines, 'พิมพ์ชื่อรายการและยอดใหม่เพื่อแก้ไข'


def appointments(data):
    batch = data.get('calendar_batch_view')
    events = batch['events'] if batch else [data['calendar_view']]
    inactive = {'cancelled': 'ยกเลิกร่างแล้ว', 'recorded': 'สร้างแล้ว'}
    count = sum(e.get('status') not in inactive for e in events)
    lines = [f'นัดหมายใหม่ {count} รายการ', 'ปฏิทิน ' + data['calendar_label']]
    body = [text(lines[0], size='xl', weight='bold'), text(lines[1], color=MUTED)]
    notices = data['calendar_notices']
    for event in events:
        title = event['facts']['title'] or event['source_unit']['text']
        if len(events) > 1:
            title = f"{event['ordinal']}. {title}"
        body.append({'type': 'separator', 'margin': 'lg'})
        if event.get('status') in inactive:
            lines.append(title + ' · ' + inactive[event['status']])
            body.append(text(lines[-1], color=MUTED))
            continue
        period, hours = appointment_parts(event['start'], event['end'], event.get('all_day', False))
        lines.extend([title, period])
        body.extend([text(title, size='md', weight='bold'), text(period, color=MUTED)])
        if hours:
            lines.append(hours)
            body.append(text(hours, size='lg', color=BLUE, weight='bold', margin='xs'))
        for note in (notices.get(event['draft_ref'], []) if batch else notices):
            lines.append(note)
            body.append(warning(note))
    for note in data.get('calendar_batch_notices', []):
        lines.append(note)
        body.append(warning(note))
    hint = 'พิมพ์ลำดับนัดและเวลาที่ต้องการแก้ไข' if count > 1 else 'พิมพ์วันหรือเวลาใหม่เพื่อแก้ไข'
    return BLUE, body, lines, hint


def render(result):
    """Keep controls at the top level of the footer for delivery verification."""
    data = result.data
    original = data['line_message']
    buttons = original['contents']['footer']['contents']
    if data.get('domain') == 'calendar':
        color, body, lines, hint = appointments(data)
    else:
        color, body, lines, hint = expenses(data)
        if len(data['tool_result']['entries']) > 1:
            cancel = buttons[1]
            action = {**cancel['action'], 'label': 'ยกเลิกทั้งชุด', 'displayText': 'ยกเลิกทั้งชุด'}
            buttons = [buttons[0], {**cancel, 'action': action}]
    lines.append('รอยืนยัน · ' + hint)
    body.insert(0, text('รอยืนยัน', color=color, weight='bold', size='xs'))
    body.append(text(hint, color=MUTED, margin='lg'))
    message = '\n'.join(lines)
    primary = {**buttons[0], 'style': 'primary', 'color': GREEN}
    flex = {'type': 'flex', 'altText': utf16_limit(message, 400), 'contents': {
        'type': 'bubble',
        'body': {'type': 'box', 'layout': 'vertical', 'spacing': 'sm', 'contents': body},
        'footer': {'type': 'box', 'layout': 'vertical', 'spacing': 'sm',
                   'contents': [primary, *buttons[1:]]}}}
    # Compact large batches without dropping rows, warnings, totals or controls.
    if len(json.dumps(flex, ensure_ascii=False, separators=(',', ':')).encode()) > 30000:
        try:
            flex = render_actions(message, [button['action'] for button in buttons])
        except ReviewTooLarge:
            return result  # Original full review already passed the size check.
        flex['contents']['footer']['contents'][0] = primary
    return Result(result.status, message, {**data, 'line_message': flex})
