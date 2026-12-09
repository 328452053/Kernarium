#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later

"""Compare Python ASTs and the statements carrying lint and type directives."""

import ast
import io
from pathlib import Path
import re
import runpy
import tokenize

COMMON = runpy.run_path(str(Path(__file__).with_name("verify-common.py")))
DIRECTIVE = re.compile(r"#\s*(?:noqa\b|type:\s*ignore\b|ruff:\s*noqa\b)", re.I)


def signature(data):
    tree = ast.parse(data, type_comments=True)
    # TypeIgnore.lineno is a field rather than an AST position attribute.
    for entry in tree.type_ignores:
        entry.lineno = 0
    statements = [(index, node) for index, node in enumerate(ast.walk(tree))
                  if isinstance(node, ast.stmt)]
    directives = []
    for token in tokenize.tokenize(io.BytesIO(data).readline):
        if token.type != tokenize.COMMENT or not DIRECTIVE.match(token.string):
            continue
        line, col = token.start
        containing = [(index, node) for index, node in statements
                      if node.lineno <= line <= node.end_lineno
                      and (line > node.lineno or col >= node.col_offset)]
        owner = max(containing, default=(None, None), key=lambda pair: pair[0])[0]
        if owner is None:
            following = [(node.lineno, index) for index, node in statements
                         if node.lineno > line]
            owner = min(following, default=(None, None))[1]
        directives.append((owner, bool(token.line[:col].strip()), token.string))
    shebang = data.split(b"\n", 1)[0] if data.startswith(b"#!") else None
    return ast.dump(tree, include_attributes=False), directives, shebang


if __name__ == "__main__":
    COMMON["main"](lambda before, after, args: signature(before) == signature(after))
