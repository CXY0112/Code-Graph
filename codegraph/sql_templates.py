"""Bounded string evaluation for SQL templates, without evaluating project code."""

import ast
import re
from dataclasses import dataclass, replace
from itertools import product
from string import Formatter


UNKNOWN = "__codegraph_sql_unknown__"
MAX_VARIANTS = 4
MAX_LENGTH = 512_000


@dataclass(frozen=True)
class Text:
    value: str
    path: str
    span: tuple | None
    dynamic: bool = False


def variants(value):
    if isinstance(value, Text):
        return (value,)
    return value if isinstance(value, tuple) and all(isinstance(item, Text) for item in value) else ()


def alternatives(values):
    candidates = [variants(value) for value in values]
    if not candidates or not all(candidates):
        return None
    texts = {item.value: item for batch in candidates for item in batch}
    if len(texts) == 1:
        return replace(next(iter(texts.values())), dynamic=any(item.dynamic for batch in candidates for item in batch))
    if len(texts) <= MAX_VARIANTS:
        return tuple(replace(item, dynamic=True) for item in texts.values())
    return None


def compose(values, path, position, render="".join):
    options = []
    for value in values:
        if texts := variants(value):
            options.append([(text.value, text.dynamic) for text in texts])
        elif type(value) in {int, float}:
            options.append([(str(value), False)])
        else:
            options.append([(UNKNOWN, True)])
    bound = 1
    for option in options:
        bound *= len(option)
        if bound > MAX_VARIANTS:
            return None
    result = []
    for combination in product(*options):
        pieces = [text for text, _ in combination]
        if sum(map(len, pieces)) > MAX_LENGTH:
            continue
        content = render(pieces)
        if len(content) <= MAX_LENGTH:
            result.append(Text(content, path, position, any(dynamic for _, dynamic in combination)))
    if not result:
        return None
    return result[0] if len(result) == 1 else alternatives(result)


def f_string(node, evaluate, path, position):
    return compose([evaluate(part.value) if isinstance(part, ast.FormattedValue) and part.conversion == -1 and part.format_spec is None
                    else evaluate(part) for part in node.values], path, position)


def format_string(template, call, evaluate, path, position):
    if template.dynamic:
        return None
    keywords = {keyword.arg: keyword.value for keyword in call.keywords}
    result = []
    offset = 0
    try:
        for literal, field, spec, conversion in Formatter().parse(template.value):
            result.append(Text(literal, path, position))
            if field is None:
                continue
            if field == "":
                field = str(offset)
                offset += 1
            arg = call.args[int(field)] if field.isascii() and field.isdecimal() and len(field) < 5 and int(field) < len(call.args) else keywords.get(field)
            result.append(evaluate(arg) if not spec and conversion is None else None)
    except ValueError:
        return None
    return compose(result, path, position)


PERCENT = re.compile(r"%%|%[sdif]")


def percent_string(template, operands, evaluate, path, position):
    if template.dynamic:
        return None
    values = iter(operands.elts if isinstance(operands, ast.Tuple) else (operands,))
    result = []
    cursor = 0
    for token in PERCENT.finditer(template.value):
        result.append(Text(template.value[cursor:token.start()], path, position))
        result.append(Text("%", path, position) if token[0] == "%%" else evaluate(next(values, None)))
        cursor = token.end()
    if not cursor:
        return None
    result.append(Text(template.value[cursor:], path, position))
    return compose(result, path, position)
