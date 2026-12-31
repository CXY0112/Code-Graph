"""Recognize static Cypher patterns and writes to their bound variables."""

import re


TOKEN = re.compile(
    r"(?P<comment>//[^\n]*|/\*.*?\*/)|(?P<string>'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\")|"
    r"(?P<quoted>`(?:``|[^`])*`)|(?P<word>[^\W\d]\w*)|(?P<symbol>\S)", re.DOTALL
)
OPEN = {"(": ")", "[": "]", "{": "}"}
CLOSE = frozenset(OPEN.values())
PATTERNS = {"MATCH": ("read",), "CREATE": ("write",), "MERGE": ("read", "write")}
MUTATIONS = {"SET", "REMOVE", "DELETE"}
BOUNDARIES = {"WHERE", "RETURN", "WITH", "UNWIND", "CALL", "FOREACH", "UNION", "LIMIT", "SKIP",
              "ORDER", "YIELD", "CONSTRAINT", "INDEX", "USE", "SHOW", "INSERT"}


def top_level(tokens):
    stack = []
    start = 0
    for index, token in enumerate(tokens):
        value = token[0]
        if value in OPEN:
            if not stack:
                start = index
            stack.append(OPEN[value])
        elif value in CLOSE:
            if not stack or value != stack.pop():
                raise ValueError("Unbalanced Cypher pattern")
            if not stack:
                yield tokens[start], tokens[start + 1:index], token[3]
        elif not stack:
            yield token, [], token[3]
    if stack:
        raise ValueError("Unbalanced Cypher pattern")


def statements(text):
    tokens = [(match[0], match.lastgroup, match.start(), match.end()) for match in TOKEN.finditer(text)
              if match.lastgroup != "comment"]
    batch = []
    for token, group, end in top_level(tokens):
        if token[0] == ";":
            if batch:
                yield batch[0][0][2], batch[-1][2], batch
            batch = []
        else:
            batch.append((token, group, end))
    if batch:
        # The parse uses interior tokens, while the evidence includes the closing delimiter.
        yield batch[0][0][2], tokens[-1][3], batch


def identifier(token):
    word, kind, *_ = token
    if kind == "quoted":
        return word[1:-1].replace("``", "`")
    return word if kind == "word" else None


def pattern_labels(tokens):
    labels = []
    previous = ""
    for token, _, _ in top_level(tokens):
        value, *_ = token
        if previous in {":", "&", "|"} and (name := identifier(token)):
            labels.append(name)
        if value in {"{", "(", "WHERE", "$", "!"}:
            break
        previous = value
    return labels


def accesses(batch):
    bindings = {}
    result = []
    clause = ""
    previous = ""
    for position, (token, group, _) in enumerate(batch):
        value, kind, *_ = token
        keyword = value.upper() if kind == "word" else value
        if previous in {".", ":", "$"}:
            pass
        elif (keyword in PATTERNS and previous != "ON") or keyword in MUTATIONS:
            clause = keyword
        elif keyword in BOUNDARIES:
            clause = ""
            if keyword in {"WITH", "UNION", "USE"}:
                bindings.clear()
        elif clause in PATTERNS and value in {"(", "["} and (value == "(" or previous == "-"):
            resource = "neo4j-label" if value == "(" else "neo4j-relationship"
            names = [(resource, (name,)) for name in pattern_labels(group)]
            variable = identifier(group[0]) if group else None
            if variable and names:
                bindings.setdefault(variable, set()).update(names)
            for direction in PATTERNS[clause]:
                result.extend((direction, subtype, name) for subtype, name in names)
        elif clause in MUTATIONS and previous in {*MUTATIONS, ","} and (variable := identifier(token)):
            result.extend(("write", subtype, names) for subtype, names in sorted(bindings.get(variable, ())))
            if clause in {"SET", "REMOVE"} and position + 2 < len(batch) and batch[position + 1][0][0] == ":":
                label = identifier(batch[position + 2][0])
                if label:
                    result.append(("write", "neo4j-label", (label,)))
        previous = keyword
    return result
