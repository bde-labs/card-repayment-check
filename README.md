# card-repayment-check

Offline checker for synthetic credit card statement repayment disclosures and excess payment allocations.

[![Checks](https://github.com/bde-labs/card-repayment-check/actions/workflows/checks.yml/badge.svg)](https://github.com/bde-labs/card-repayment-check/actions/workflows/checks.yml) ![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue) ![Zero Dependencies](https://img.shields.io/badge/dependencies-none-brightgreen) ![MIT License](https://img.shields.io/badge/license-MIT-green)

## Quickstart

Run directly with `uvx` or install with `pipx` (Python 3.9+, zero dependencies):

```sh
# Run without installing on your own synthetic statement JSON
uvx --from git+https://github.com/bde-labs/card-repayment-check card-repayment-check path/to/statements.json

# Or install as a CLI command
pipx install git+https://github.com/bde-labs/card-repayment-check
card-repayment-check --json path/to/statements.json

# Or clone the repository and run on the bundled sample
git clone https://github.com/bde-labs/card-repayment-check.git && cd card-repayment-check
python3 -B -m card_repayment_check --json samples/valid.json
```

The bundled sample exits 0:

```json
{"files": ["samples/valid.json"], "findings": [], "summary": {"files": 1, "records": 5, "errors": 0}}
```

## Overview

This offline checker recomputes synthetic credit card statement disclosures and excess payment allocations. It is **not financial, legal, or credit advice; checks one declared method on synthetic inputs only**. Do not use real account data.

Run `python3 -B -m card_repayment_check [--json] FILE...` from this directory. Inputs are JSON statement objects or nonempty arrays. See `samples/valid.json` for examples. Text mode prints findings only; JSON mode prints a structured report. Exit status is 0 for no findings, 1 for findings, and 2 for invalid input or usage. All files are validated before output.

Each statement declares its days-per-month convention (`365/12` over a 365-day year or `30` over a 360-day year), promotional rate switch, and half-up year rounding. The minimum payment simulation uses the declared percentage and floor, applying payments to the lowest APR first. The 36-month payment uses a balance-weighted rate and promotional term. Allocation places qualifying deferred-interest balances first, then allocates by descending APR. The checker implements the declared model of 12 CFR 1026.7(b)(12), Appendix M1 and M2, and 12 CFR 1026.53; it does not cover every permitted issuer method.

A stated `pay36` may come from any cent amount within 10% of the computed amount. With cent rounding, `pay36` must be such an amount and `total36` must be 36 times it. With whole-dollar rounding the cents behind the stated `pay36` are not disclosed, also when the stated dollar equals the computed one. `pay36` is valid only if some cent amount within 10% of the computed amount rounds to it, and `total36` may be 36 times any such amount, rounded. The finding then shows the allowed range, for example `1278 to 1314`.

Run `bash check` to execute the offline tests.

## Contributing

Bug reports and feature requests are welcome in [Issues](https://github.com/bde-labs/card-repayment-check/issues). Questions and general discussion belong in [Discussions](https://github.com/bde-labs/card-repayment-check/discussions).
