import re
from decimal import Decimal
from apps.staff_console.http import ConsoleError

MAX_MONEY = Decimal('9999999999.99')


def positive_decimal(value, places, maximum):
    if not isinstance(value, str) or len(value) > 32 or not re.fullmatch(r'[0-9]+(?:\.[0-9]{1,' + str(places) + r'})?', value):
        raise ConsoleError('invalid_amount', '金额须为正数Decimal字符串且精度合规')
    amount = Decimal(value)
    if amount <= 0 or amount > maximum:
        raise ConsoleError('amount_out_of_range', '金额超出允许范围')
    return amount


def identifier(value):
    if type(value) is not int or value <= 0 or value > 9223372036854775807:
        raise ConsoleError('invalid_target', '对象ID必须为正整数')
    return value


def text(value, maximum, required=True):
    if not isinstance(value, str) or len(value) > maximum or (required and not value.strip()) or any(ord(c) < 32 for c in value):
        raise ConsoleError('invalid_request', '凭证或原因格式不正确')
    return value


def reference(value, maximum, required=True):
    text(value, maximum, required)
    if value != value.strip():
        raise ConsoleError('invalid_request', '单号不能含首尾空白')
    return value


def evidence_list(value, required=False):
    from apps.staff_console.audit import strict_uuid
    if not isinstance(value, list) or len(value) > 10 or (required and not value):
        raise ConsoleError('invalid_evidence', '截图列表缺失或格式不正确')
    for item in value:
        strict_uuid(item)
    if len(set(value)) != len(value):
        raise ConsoleError('invalid_evidence', '截图重复')
    return value
