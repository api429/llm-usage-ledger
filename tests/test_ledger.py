import io
import json
import subprocess
import sys
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import ledger

ROOT = Path(__file__).resolve().parents[1]
RATES = ledger.prices((ROOT / "examples/prices.json").read_bytes())


def event(model="demo-chat", key="a", prompt=10, completion=1, cached=4):
    usage = dict(prompt_tokens=prompt, completion_tokens=completion)
    if cached is not None:
        usage["prompt_tokens_details"] = {"cached_tokens": cached}
    return dict(id=key, model=model, usage=usage)


def report(*rows, rates=RATES):
    raw = b"\n".join(r if isinstance(r, bytes) else json.dumps(r).encode() for r in rows)
    return ledger.summarize(io.BytesIO(raw), rates)


def cli(*args, raw=b""):
    return subprocess.run([sys.executable, "-B", "ledger.py", "--prices", "examples/prices.json", *args],
                          cwd=ROOT, input=raw, capture_output=True)


class LedgerTests(unittest.TestCase):
    def test_cached_is_part_of_prompt(self):
        r = report(event())
        self.assertEqual(r["total_usd"], "0.000022")
        b = r["models"]["demo-chat"]
        self.assertEqual((b["prompt_tokens"], b["known_cached_tokens"]), (10, 4))
        self.assertEqual(b["input_usd"], "0.000012")
        self.assertEqual(b["cached_input_usd"], "0.000002")
        self.assertEqual(b["output_usd"], "0.000008")

    def test_flat_price_also_applies_to_cache(self):
        r = report(event("demo-mini"), event("demo-mini", "b", cached=None))
        self.assertEqual(r["total_usd"], "0.0000028")
        self.assertEqual(r["models"]["demo-mini"]["prompt_tokens_without_cache_detail"], 10)

    def test_missing_is_distinct_from_zero(self):
        r = report(event(cached=None), event(key="b", cached=0))
        self.assertEqual(r["counts"]["missing_cache_detail"], 1)
        self.assertEqual(r["subtotal_usd"], "0.000028")
        self.assertIsNone(r["total_usd"])
        self.assertEqual(r["models"]["demo-chat"]["priced_requests"], 1)

    def test_zero_prompt_requires_no_cache_breakdown(self):
        self.assertEqual(report(event(prompt=0, cached=None))["total_usd"], "0.000008")

    def test_tiny_prices_do_not_round_to_zero(self):
        rates = ledger.prices(b'{"demo-chat":{"input":"0.000000000000000001","output":"0"}}')
        r = report(event(prompt=1, cached=1), rates=rates)
        self.assertEqual(Decimal(r["total_usd"]), Decimal("1e-24"))
        self.assertNotIn("e", r["total_usd"])

    def test_free_is_distinct_from_unknown(self):
        rates = ledger.prices(b'{"demo-chat":{"input":"0","output":"0"}}')
        self.assertEqual(report(event(), rates=rates)["total_usd"], "0")
        r = report(event("other"), rates=rates)
        self.assertIsNone(r["total_usd"])
        self.assertEqual(r["models"]["[unpriced]"]["prompt_tokens"], 10)

    def test_totals_keep_unpriced_tokens_visible(self):
        r = report(event(), event("demo-mini", "b"), event("unknown", "c"), event())
        t = r["totals"]
        self.assertEqual(t["requests"], 3)
        self.assertEqual(t["priced_requests"], 2)
        self.assertEqual(t["prompt_tokens"], 30)
        self.assertEqual(t["completion_tokens"], 3)
        self.assertEqual(r["subtotal_usd"], "0.0000234")
        self.assertIsNone(r["total_usd"])

    def test_duplicate_metadata_irrelevant(self):
        r = report(event(), dict(event(), choices=[{"message": "different"}]))
        self.assertEqual(r["counts"]["duplicates"], 1)
        self.assertEqual(r["total_usd"], "0.000022")

    def test_conflicting_id_never_silent(self):
        for other in [event("demo-mini"), event(cached=None), event(completion=2)]:
            r = report(event(), other)
            self.assertEqual(r["counts"]["conflicts"], 1)
            self.assertIsNone(r["total_usd"])
            self.assertEqual(r["subtotal_usd"], "0.000022")

    def test_missing_ids_are_independent(self):
        r = report(event(key=None), event(key=None))
        self.assertEqual(r["counts"]["without_id"], 2)
        self.assertEqual(r["total_usd"], "0.000044")

    def test_invalid_or_partial_rows_do_not_claim_an_id(self):
        r = report(event(prompt=-2), dict(event(), usage=None), event())
        self.assertEqual(r["counts"], {"rows": 3, "invalid": 1, "missing_usage": 1})
        self.assertEqual(r["subtotal_usd"], "0.000022")
        self.assertIsNone(r["total_usd"])

    def test_malformed_data(self):
        cases = [b"\xff", b"{}", b"[", [], b'{"id":0,"id":1}', b'{"x":NaN}',
                 event(cached=11), event(cached=True), event(completion=-1), event(prompt=1.5),
                 event(key=" "), event(prompt=10**16), event(model=42), event(key=1),
                 dict(event(), usage=dict(event()["usage"], total_tokens=999)),
                 dict(event(), usage=dict(event()["usage"], prompt_tokens_details=[]))]
        for bad in cases:
            with self.subTest(row=bad):
                self.assertEqual(report(bad)["counts"]["invalid"], 1)

    def test_malformed_rates(self):
        for raw in [b"{}", b"null", b'{"x":{"input":"0"}}', b'{"x":{"input":"0","output":0}}',
                    b'{"x":{"input":"2","output":"1e-4"}}', b'{"x":{"input":"-1","output":"2"}}',
                    b'{"x":{"input":"1","output":"2","cache":"0"}}',
                    b'{"x":{"input":"1","input":"2","output":"3"}}']:
            with self.assertRaises(ValueError):
                ledger.prices(raw)

    def test_samples_are_bounded_and_include_blank_lines_in_positions(self):
        r = report(b"", event(), b" ", *([event()] * 40))
        self.assertEqual(r["counts"]["duplicates"], 40)
        self.assertEqual(r["sample_lines"]["duplicates"], list(range(4, 14)))

    def test_huge_line_drains_then_recovers(self):
        with patch.object(ledger, "LIMIT", 300):
            r = report(b"x" * 902, event())
        self.assertEqual(r["counts"], {"rows": 2, "oversized": 1})
        self.assertEqual(r["subtotal_usd"], "0.000022")

    def test_stdin_crlf_and_privacy(self):
        row = dict(event("PRIVATE_MODEL", "PRIVATE_ID"), messages=["PRIVATE_INPUT"],
                   choices=["PRIVATE_OUTPUT"], extra="PRIVATE_KEY")
        p = cli(raw=b"\r\n" + json.dumps(row).encode() + b"\r\nPRIVATE_BAD")
        self.assertEqual(p.returncode, 1)
        self.assertNotIn(b"PRIVATE", p.stdout + p.stderr)
        self.assertEqual(json.loads(p.stdout)["counts"]["unknown_model"], 1)

    def test_cli_complete_and_partial(self):
        for name, code, expected in [("usage", 0, "0.0026"), ("partial", 1, "0.0004")]:
            p = cli("examples/" + name + ".jsonl")
            self.assertEqual(p.returncode, code)
            self.assertEqual(json.loads(p.stdout)["subtotal_usd"], expected)

    def test_flat_rate_equals_explicit_cache_rate_when_detail_absent(self):
        rates = ledger.prices(b'{"demo-chat":{"input":"0.25","cached_input":"0.250","output":"1"}}')
        self.assertEqual(report(event(cached=None), rates=rates)["total_usd"], "0.0000035")

    def test_escaped_unknown_model_names_are_never_rendered(self):
        row = event(model="private\nmodel")
        r = report(row, event(model="another", key="b"))
        self.assertEqual(list(r["models"]), ["[unpriced]"])
        self.assertEqual(r["sample_lines"]["unknown_model"], [1, 2])
        self.assertNotIn("private", json.dumps(r))

    def test_read_error_and_empty_capture(self):
        p = cli("MISSING_PRIVATE_FILENAME")
        self.assertEqual(p.returncode, 2)
        self.assertNotIn(b"PRIVATE", p.stderr)
        self.assertIsNone(json.loads(cli().stdout)["total_usd"])
