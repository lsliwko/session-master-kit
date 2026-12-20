"""Collect aggregate top-three comparisons for documents agents found useful."""
import hmac
import os
import secrets

from smk.base import platform_compat as PC
from smk.base.errors import KitError

_WINDOW = 256
_COUNTERS = ("eligible", "wins", "ties", "losses")


def _path(state):
    """Keep the totals outside the index so read-only snapshots can participate."""
    return os.path.join(state, "docs-usefulness.json")


def _sign(row, payload):
    """Bind the compact rank pairs to the issuing project without retaining them."""
    return hmac.digest(bytes.fromhex(row["key"]), payload.encode("ascii"), "sha256").hex()[:24]


def _ranks(rows):
    """Score the first occurrence of a file in the top three returned sections."""
    ranks = {}
    for i, row in enumerate(rows[:3], 1):
        ranks.setdefault(row[0], i)
    return ranks


def offer(state, project, keyword, hybrid, limit):
    """Return an optional report command when the paired search can be counted."""
    if limit < 3 or not hybrid or os.environ.get("SMK_SEARCH_NO_METRICS"):
        return ""
    try:
        bm, mix = _ranks(keyword), _ranks(hybrid)
        # Each hexadecimal digit holds two ranks from 0 to 3. Zero means outside the top three.
        pairs = "".join(format(4 * bm.get(r[0], 0) + mix.get(r[0], 0), "x") for r in hybrid)

        def issue(data):
            """Shift the fixed-size replay window without saving search or result data."""
            if project not in data:
                data[project] = dict.fromkeys(_COUNTERS, 0)
                data[project].update(key=secrets.token_hex(32), used=0)
            row = data[project]
            row["eligible"] += 1
            row["used"] = (row["used"] << 1) & ((1 << _WINDOW) - 1)
            return data

        row = PC.state_files().update_json(_path(state), issue, wait=0.1, fsync=False)[project]
        payload = str(row["eligible"]) + "." + pairs
        flag = " --project " + project if project != "home" else ""
        return ("If a document helped, you can report its result number (N starts at 1).\n"
                "python3 -I session-master-kit/doc-search.py" + flag + " useful " + payload + "." + _sign(row, payload) + " N")
    except Exception:
        return ""


def report(state, project, token, number):
    """Accept one response per issued token, including out-of-order responses from parallel workers."""
    def accept(data):
        """Check and consume the token under the same lock as the aggregate update."""
        row = data[project]
        serial, pairs, signature = token.split(".")
        if not hmac.compare_digest(signature, _sign(row, serial + "." + pairs)) or not 1 <= number <= len(pairs):
            raise ValueError
        age = row["eligible"] - int(serial)
        if not 0 <= age < _WINDOW:
            raise KitError("Docs report expired.")
        if row["used"] & (1 << age):
            raise KitError("Docs report already recorded.")
        row["used"] |= 1 << age
        keyword, hybrid = divmod(int(pairs[number - 1], 16), 4)
        row["ties" if bool(keyword) == bool(hybrid) else "wins" if hybrid else "losses"] += 1
        return data

    try:
        PC.state_files().update_json(_path(state), accept)
    except (KeyError, TypeError, ValueError, AttributeError):
        raise KitError("Invalid Docs report token or result number.") from None
    except OSError:
        raise KitError("Cannot save Docs report.") from None


def summary(state, project=None):
    """Expose counters only, separating unreported searches from evaluated outcomes."""
    data = PC.state_files().read_json(_path(state), {}, dict)
    rows = list(data.values()) if project in (None, "all") else [data.get(project, {})]
    if not all(isinstance(r, dict) and all(type(r.get(k)) is int and r[k] >= 0 for k in _COUNTERS) for r in rows):
        return None
    totals = {k: sum(r[k] for r in rows) for k in _COUNTERS}
    if not totals["eligible"]:
        return None
    reports = totals["wins"] + totals["ties"] + totals["losses"]
    return dict(totals, reports=reports, coverage_pct=round(100 * reports / totals["eligible"], 1))
