"""Offline estimates from final Chat Completions responses, one object per line."""
import argparse
import json
import re
import sys
from collections import Counter
from contextlib import nullcontext
from decimal import Decimal, Inexact, localcontext
from hashlib import sha256

LIMIT = 4 * 1024 * 1024
PRICE = re.compile(r"[0-9]{1,12}(?:\.[0-9]{1,18})?")
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,199}")


def require(ok):
    if not ok:
        raise ValueError("invalid data")


def unique_fields(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs))
    return obj


def reject_constant(_):
    raise ValueError("non-finite number")


def decode(raw):
    return json.loads(raw.decode("utf-8"), object_pairs_hook=unique_fields,
                      parse_constant=reject_constant)


def prices(raw):
    """Read a strict UTF-8 rate table, using decimal strings to avoid float rounding."""
    require(len(raw) <= LIMIT)
    table = decode(raw)
    require(isinstance(table, dict) and table)
    result = {}
    for name, rates in table.items():
        require(MODEL.fullmatch(name) and isinstance(rates, dict))
        require({"input", "output"} <= rates.keys() <= {"input", "output", "cached_input"})
        require(all(isinstance(v, str) and PRICE.fullmatch(v) for v in rates.values()))
        result[name] = {k: Decimal(v) for k, v in rates.items()}
    return result


def tokens(n):
    require(type(n) is int and 0 <= n <= 10**15)
    return n


def extract(row):
    require(isinstance(row, dict))
    name, identifier = row.get("model"), row.get("id")
    require(isinstance(name, str) and name.strip())
    require(identifier is None or (isinstance(identifier, str) and identifier.strip()))
    usage = row.get("usage")
    if usage is None:
        raise LookupError
    require(isinstance(usage, dict))
    prompt = tokens(usage.get("prompt_tokens"))
    completion = tokens(usage.get("completion_tokens"))
    if "total_tokens" in usage:
        require(tokens(usage["total_tokens"]) == prompt + completion)
    details = usage.get("prompt_tokens_details")
    require(details is None or isinstance(details, dict))
    cached = (details or {}).get("cached_tokens")
    if cached is not None:
        require(tokens(cached) <= prompt)
    return identifier, name, prompt, completion, cached


def lines(source):
    """Bound memory even if an export contains a single huge line."""
    number = 0
    while raw := source.readline(LIMIT + 1):
        number += 1
        if len(raw) > LIMIT:
            while raw and not raw.endswith(b"\n"):
                raw = source.readline(LIMIT + 1)
            yield number, None
        elif raw.strip():
            yield number, raw


def bucket():
    return dict(requests=0, prompt_tokens=0, completion_tokens=0,
                known_cached_tokens=0, prompt_tokens_without_cache_detail=0,
                priced_requests=0, input_usd=Decimal(0), cached_input_usd=Decimal(0),
                output_usd=Decimal(0))


def add(b, prompt, completion, cached, rate):
    b["requests"] += 1
    b["prompt_tokens"] += prompt
    b["completion_tokens"] += completion
    b["known_cached_tokens"] += cached or 0
    if cached is None:
        b["prompt_tokens_without_cache_detail"] += prompt
    if rate is None:
        return "unknown_model"
    cached_rate = rate.get("cached_input", rate["input"])
    if cached is None and prompt and cached_rate != rate["input"]:
        return "missing_cache_detail"
    cached = cached or 0
    b["priced_requests"] += 1
    b["input_usd"] += (prompt - cached) * rate["input"] / 1_000_000
    b["cached_input_usd"] += cached * cached_rate / 1_000_000
    b["output_usd"] += completion * rate["output"] / 1_000_000


def money(n):
    text = format(n, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def summarize(source, rates):
    """Read a binary JSONL stream and return a JSON-ready report without raw records."""
    counts, seen, groups = Counter(), {}, {}
    counts["rows"] = 0
    lines_by_reason = {}

    def note(reason, number):
        counts[reason] += 1
        sample = lines_by_reason.setdefault(reason, [])
        if len(sample) < 10:
            sample.append(number)

    with localcontext() as ctx:
        ctx.prec = 80
        ctx.traps[Inexact] = True
        for number, raw in lines(source):
            counts["rows"] += 1
            if raw is None:
                note("oversized", number)
                continue
            try:
                identifier, name, prompt, completion, cached = extract(decode(raw))
            except LookupError:
                note("missing_usage", number)
                continue
            except (ValueError, RecursionError):
                note("invalid", number)
                continue
            if identifier is not None:
                key = sha256(identifier.encode("utf-8", "surrogatepass")).digest()
                # A collision in a response ID must not silently change a bill.
                value = (sha256(name.encode("utf-8", "surrogatepass")).digest(),
                         prompt, completion, cached)
                if key in seen:
                    note("duplicates" if seen[key] == value else "conflicts", number)
                    continue
                seen[key] = value
            else:
                note("without_id", number)
            label = name if name in rates else "[unpriced]"
            if label not in groups:
                groups[label] = bucket()
            reason = add(groups[label], prompt, completion, cached, rates.get(name))
            if reason:
                note(reason, number)

        totals = bucket()
        for b in groups.values():
            for field, value in b.items():
                totals[field] += value
        for b in [*groups.values(), totals]:
            costs = ["input_usd", "cached_input_usd", "output_usd"]
            amount = sum(b[k] for k in costs)
            for k in costs:
                b[k] = money(b[k])
            b["subtotal_usd"] = money(amount)
        complete = bool(groups) and not any(counts[k] for k in (
            "invalid", "missing_usage", "oversized", "conflicts", "unknown_model",
            "missing_cache_detail"))
        subtotal = totals.pop("subtotal_usd")
        return {"complete": complete, "counts": dict(counts), "models": groups,
                "totals": totals, "sample_lines": lines_by_reason,
                "subtotal_usd": subtotal, "total_usd": subtotal if complete else None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prices", required=True, help="local JSON rates per million tokens")
    parser.add_argument("file", nargs="?", default="-", help="JSONL file, defaults to stdin")
    args = parser.parse_args()
    try:
        with open(args.prices, "rb") as file:
            rates = prices(file.read(LIMIT + 1))
        with (nullcontext(sys.stdin.buffer) if args.file == "-" else open(args.file, "rb")) as source:
            result = summarize(source, rates)
    except (OSError, ValueError, RecursionError):
        print("Cannot load prices or read input. Check file access and rate schema.", file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True, indent=2))
    return 0 if result["complete"] else 1


if __name__ == "__main__":
    sys.exit(main())
