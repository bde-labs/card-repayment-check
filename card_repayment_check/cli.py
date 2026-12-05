"""Atomic command line interface."""
from __future__ import annotations

import json
import sys
from collections.abc import Sequence
from decimal import localcontext
from pathlib import Path
from typing import Any
from .schema import InputError, parse
from .engine import check


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    json_mode = False
    files: list[str] = []
    for arg in args:
        if arg == '--json':
            json_mode = True
        elif arg.startswith('-'):
            print(f'error: unknown option {arg}', file=sys.stderr)
            return 2
        else:
            files.append(arg)
    if not files:
        print('error: at least one file is required', file=sys.stderr)
        return 2
    records = []
    try:
        with localcontext() as ctx:
            ctx.prec = 34
            for name in files:
                parsed, array = parse(Path(name).read_text(encoding='utf-8'))
                for index, record in enumerate(parsed, 1):
                    record_id = record['id'] if record['id'] is not None else f'#{index}' if array else None
                    records.append((name, record_id, record))
            findings = []
            for name, record_id, record in records:
                for finding in check(record):
                    findings.append({'file': name, 'record_id': record_id, **finding})
    except (OSError, UnicodeError, InputError, ArithmeticError, ValueError) as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2
    if json_mode:
        print(json.dumps({'files': files, 'findings': findings, 'summary': {'files': len(files), 'records': len(records), 'errors': len(findings)}}, ensure_ascii=False))
    else:
        for f in findings:
            prefix = f"[{f['record_id']}] " if f['record_id'] is not None else ''
            print(f"{f['file']}: {f['check_id']} {f['severity']}: {prefix}{f['message']}")
    return 1 if findings else 0
