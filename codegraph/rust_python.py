"""Recognize explicit Rust commands that execute an inline Python script."""

import ast
from bisect import bisect_right
import json
import re
import textwrap

from .lsp import source_range


TOKEN = re.compile(
    r'(?P<raw>r(?P<fence>#{0,32})".*?"(?P=fence))|(?P<string>"(?:\\.|[^"\\])*")|'
    r"(?P<char>'(?:\\.|[^'\\\r\n])')|(?P<comment>//[^\r\n]*|/\*)|(?P<other>r#[A-Za-z_]\w*|[A-Za-z_]\w*|::|[^\s])",
    re.DOTALL,
)
COMMENT_END = re.compile(r"/\*|\*/")
BRACKETS = {"(": ")", "[": "]", "{": "}"}
PYTHON = re.compile(r"(?:^|[/\\])python(?:\d(?:\.\d+)*)?(?:\.exe)?$", re.IGNORECASE)


def tokens(text):
    cursor = 0
    while match := TOKEN.search(text, cursor):
        cursor = match.end()
        value = match[0]
        if match.lastgroup != "comment":
            yield value, match.start(), cursor
        elif value == "/*":
            depth = 1
            for close in COMMENT_END.finditer(text, cursor):
                depth += 1 if close[0] == "/*" else -1
                if not depth:
                    cursor = close.end()
                    break
            if depth:
                return


def string(token):
    if token.startswith('"'):
        try:
            return json.loads(token)
        except ValueError:
            return None
    if token.startswith(("r#", 'r"')):
        quote = token.find('"')
        if quote >= 1:
            return token[quote + 1:len(token) - quote]
    return None


def subexpressions(words, start):
    stack = [BRACKETS[words[start]]]
    items = []
    offset = start + 1
    for index in range(offset, len(words)):
        word = words[index]
        if word in BRACKETS:
            stack.append(BRACKETS[word])
        elif word == stack[-1]:
            stack.pop()
            if not stack:
                if index > offset:
                    items.append((offset, index))
                return items, index + 1
        elif word == "," and len(stack) == 1:
            items.append((offset, index))
            offset = index + 1
    return [], len(words)


def arguments(words, cursor):
    args = []
    while cursor + 2 < len(words) and words[cursor] == "." and words[cursor + 2] == "(":
        method = words[cursor + 1]
        items, cursor = subexpressions(words, cursor + 2)
        if method in {"status", "output", "spawn"} and not items:
            return args
        if method == "args" and len(items) == 1 and words[items[0][0]] == "[":
            items, end = subexpressions(words, items[0][0])
            if end != cursor - 1:
                return []
            args.extend(items)
        elif method == "arg" and len(items) == 1:
            args.extend(items)
        elif method not in {"env", "envs", "env_remove", "env_clear", "current_dir", "stdin", "stdout", "stderr"}:
            return []
    return []


def scripts(path, text, symbols):
    lexical = list(tokens(text))
    words = [token[0] for token in lexical]
    offsets = [0, *(match.end() for match in re.finditer("\n", text))]
    lines = text.splitlines()

    def position(char):
        line = bisect_right(offsets, char) - 1
        column = len(text[offsets[line]:char].encode("utf-16-le")) // 2
        return {"line": line, "character": column}

    def token_span(start, end):
        return {"start": position(lexical[start][1]), "end": position(lexical[end - 1][2])}

    uri = (symbols.root / path).as_uri()
    imported = any(words[pos:pos + 7] in (['use', 'std', '::', 'process', '::', 'Command', ';'],
                                          ['use', 'tokio', '::', 'process', '::', 'Command', ';'])
                   for pos, word in enumerate(words) if word == "use")
    constants = {}
    for pos, word in enumerate(words):
        if word != "const" or pos + 4 >= len(words):
            continue
        for end in range(pos + 2, min(len(words) - 2, pos + 13)):
            if words[end] in {";", "{"}:
                break
            if words[end] == "=" and words[end + 2] == ";" and string(words[end + 1]) is not None:
                owner = symbols.enclosing(uri, token_span(pos, pos + 1))
                if owner:
                    key = owner["id"], words[pos + 1]
                    constants[key] = end + 1 if key not in constants else None
                break

    for pos, word in enumerate(words):
        if word != "Command" or words[pos + 1:pos + 4] != ["::", "new", "("]:
            continue
        qualified = words[max(0, pos - 4):pos] in (["std", "::", "process", "::"], ["tokio", "::", "process", "::"])
        if not qualified and (not imported or pos and words[pos - 1] == "::"):
            continue
        items, cursor = subexpressions(words, pos + 3)
        if len(items) != 1 or items[0][1] - items[0][0] != 1:
            continue
        program = string(words[items[0][0]])
        if program is None or not PYTHON.search(program):
            continue
        args = arguments(words, cursor)
        if (len(args) < 2 or any(end - start != 1 for start, end in args[:2])
                or string(words[args[0][0]]) != "-c"):
            continue
        command = token_span(pos - 4 if qualified else pos, cursor)
        owner = symbols.enclosing(uri, command)
        if not owner:
            continue
        payload = args[1][0]
        if string(words[payload]) is None:
            constant = words[payload]
            payload = constants.get((owner["id"], constant), constants.get((f"f:{path}", constant)))
            if payload is None or payload >= pos:
                continue
        script = string(words[payload])
        try:
            if not ast.parse(textwrap.dedent(script)).body:
                continue
        except (SyntaxError, ValueError, RecursionError):
            continue
        yield owner, source_range(lines, command), source_range(lines, token_span(payload, payload + 1)), program
