"""Small bounded KiCad s-expression reader; never evaluates input as code."""
from __future__ import annotations


class ParseError(ValueError):
    pass


class Quoted(str):
    """A string token which must remain quoted when written."""


def q(value):
    return Quoted(str(value))


def parse(text, *, max_depth=128, max_nodes=500_000):
    if isinstance(text, bytes):
        text = text.decode('utf-8-sig')
    if '\x00' in text:
        raise ParseError('NUL character in KiCad text')
    stack, root, count, i = [], None, 0, 0
    length = len(text)
    while i < length:
        ch = text[i]
        if ch.isspace() or ch == '\ufeff':
            i += 1
            continue
        if ch == ';':
            end = text.find('\n', i)
            i = length if end < 0 else end+1
            continue
        if ch == '(':
            count += 1
            if count > max_nodes or len(stack) >= max_depth:
                raise ParseError('KiCad expression is too large or too deeply nested')
            node = []
            if stack:
                stack[-1].append(node)
            elif root is not None:
                raise ParseError('Multiple top-level KiCad expressions')
            else:
                root = node
            stack.append(node)
            i += 1
            continue
        if ch == ')':
            if not stack:
                raise ParseError('Unexpected closing parenthesis')
            stack.pop()
            i += 1
            continue
        if not stack:
            raise ParseError('Text outside the KiCad expression')
        if ch == '"':
            i += 1
            parts = []
            while i < length and text[i] != '"':
                if text[i] == '\\':
                    i += 1
                    if i == length:
                        raise ParseError('Unterminated string escape')
                    escaped = text[i]
                    parts.append({'n':'\n', 'r':'\r', 't':'\t', '"':'"', '\\':'\\'}.get(escaped, '\\'+escaped))
                else:
                    parts.append(text[i])
                i += 1
            if i == length:
                raise ParseError('Unterminated quoted string')
            atom = Quoted(''.join(parts))
            i += 1
        else:
            start = i
            while i < length and not text[i].isspace() and text[i] not in '();"':
                i += 1
            if i == start:
                raise ParseError('Unexpected quote within an unquoted token')
            atom = text[start:i]
        count += 1
        if count > max_nodes:
            raise ParseError('KiCad expression has too many tokens')
        stack[-1].append(atom)
    if stack:
        raise ParseError('Unclosed KiCad expression')
    if root is None or not root:
        raise ParseError('Empty KiCad expression')
    return root


loads = parse


def _atom(value):
    value = str(value)
    return '"'+value.replace('\\','\\\\').replace('"','\\"').replace('\n','\\n').replace('\r','\\r').replace('\t','\\t')+'"'


def dumps(node, *, indent=2):
    def write(value, depth):
        if not isinstance(value, list):
            if isinstance(value, Quoted) or not str(value) or any(c.isspace() or c in '();"' for c in str(value)):
                return _atom(value)
            return str(value)
        if not value:
            return '()'
        if not any(isinstance(v,list) for v in value):
            return '('+' '.join(write(v,depth+1) for v in value)+')'
        parts, inline = [], []
        for v in value:
            if isinstance(v,list):
                if inline:
                    parts.append(' '.join(inline)); inline=[]
                parts.append(write(v,depth+1))
            else:
                inline.append(write(v,depth+1))
        if inline:
            parts.append(' '.join(inline))
        return '('+parts[0]+''.join('\n'+' '*(indent*(depth+1))+p for p in parts[1:])+')'
    return write(node,0)+'\n'


def head(node):
    return str(node[0]) if isinstance(node,list) and node else ''


def children(node,key):
    return [v for v in node[1:] if isinstance(v,list) and head(v)==key]


def child(node,key,default=None):
    return next(iter(children(node,key)),default)
