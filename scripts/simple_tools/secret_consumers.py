"""Append one row to the Secret Consumers tab of the fleet references workbook (AFC-1119).

Append-only:  the one write is ``spreadsheets.values.append`` on that tab with
``valueInputOption=RAW`` and ``insertDataOption=INSERT_ROWS``, so a cell that starts with ``=``
stays text and no existing row moves.  Nothing here updates a range or overwrites a cell:  the
client has one read and one append, and no other method.

The caller names fields by the tab's own header row, read at call time, so a renamed or reordered
header is never a silent wrong-column write.  The fleet Google service account is the one
peer_actions.py already resolves (GOOGLE_SHEETS_SA, read through a scoped service token only and
never printed), and a field that repeats a secret this process holds is refused.

Python 3.11+, standard library only.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from . import peer_actions as PEER
from . import secretscan

NAME = "secret_consumers_log"
TAB_TITLE = "Secret Consumers"
TAB_RANGE = f"'{TAB_TITLE}'"
HEADER_RANGE = f"{TAB_RANGE}!1:1"
ENV_SPREADSHEET_ID = "SECRET_CONSUMERS_SPREADSHEET_ID"
# The default is the fleet's references workbook, the one scripts/sheet-read.mjs reads;  a runtime
# may name another with SECRET_CONSUMERS_SPREADSHEET_ID.
DEFAULT_SPREADSHEET_ID = "1fyp76U-GnlRbm5GeevnPY5WxPekxualMiZW5M-5VlSY"
SHEETS_API = "https://sheets.googleapis.com/v4/spreadsheets"
USER_AGENT = "simple-secret-consumers/1.0"
TEXT_MAX = 4000
NAME_MAX = 120
SHOWN_MAX = 60
FIELDS_MAX = 64
# The whole argument object is bounded before it is traversed:  total UTF-8 bytes, nesting depth,
# and value count, counted iteratively in _check_args_limits.  The caps sit above anything the
# content rules accept (64 fields of a 120-character name and a 4000-character value, in the
# widest encoding), so they refuse only what no valid call could contain.
ARGS_BYTES_MAX = 2 * 1024 * 1024
ARGS_DEPTH_MAX = 8
ARGS_NODES_MAX = 512
# The arguments the tool takes, and the type of each.  The inputs are closed, as the served schema
# says (additionalProperties false).
ARGUMENT_TYPES = {"fields": "object", "dry_run": "boolean", "idempotency_key": "string"}
# The rule the served schema's own check uses for a name that is safe to repeat to the caller.
_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9_]{1,40}$")
# Only HTTP 429 is retried.  A refused request wrote nothing, so asking again is safe;  any other
# failure of an append is reported, never retried.
MAX_ATTEMPTS = PEER.MAX_RETRY_ATTEMPTS
API_TIMEOUT_S = PEER.API_TIMEOUT_S
EXPLICIT_TTL_S = 24 * 3600.0
IMPLICIT_TTL_S = 600.0
# What ECMAScript trim() removes, BOM included, so both transports trim a value the same way.
_TRIM = (
    "\u0009\u000a\u000b\u000c\u000d\u0020\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006"
    "\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
)
_SPACE_RE = re.compile(r"[\s\ufeff]+")
_CONTROL_RE = re.compile(r"[\u0000-\u001f\u007f-\u009f]")


class SecretConsumersError(Exception):
    """A failure the caller sees as {code, message, retryable, ...extra}."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        extra: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.extra = dict(extra or {})


class _Unreachable(Exception):
    """The request got no answer at all."""


def header_key(text: Any) -> str:
    """A header, or a field name, as one matching key:  whitespace collapsed and trimmed, case-insensitive."""
    return _SPACE_RE.sub(" ", "" if text is None else str(text)).strip().lower()


def header_text(cell: Any) -> str:
    """A header cell as a caller may see it:  one line, bounded, never a control character."""
    # Text or a number only:  a boolean is no header, as on the hosted transport (and in Python it
    # would otherwise pass as an int).
    if isinstance(cell, bool) or not isinstance(cell, (str, int, float)):
        return ""
    text = _SPACE_RE.sub(" ", _CONTROL_RE.sub(" ", str(cell))).strip()
    return text[:NAME_MAX]


def shown(name: str) -> str:
    return name[:SHOWN_MAX] + ("…" if len(name) > SHOWN_MAX else "")


def _shown_headers(headers: Iterable[str]) -> list[str]:
    """A list of headers safe to repeat to the caller:  one line each, and never credential-shaped."""
    return [
        shown(header_text(header)) for header in headers if header and not secretscan.scan(header)
    ]


def column_letter(index: int) -> str:
    """1 -> A, 17 -> Q, 28 -> AB."""
    out = ""
    while index > 0:
        index, rem = divmod(index - 1, 26)
        out = chr(65 + rem) + out
    return out


def scan_fields(entries: Iterable[Mapping[str, str]], known: Iterable[str]) -> None:
    """Every field against what this call holds:  the scan list only grows as credentials load.

    The scanner is the one the Zulip post tools use (secretscan).  The refusal names the position,
    never the text.
    """
    known = tuple(known)
    for entry in entries:
        kind = secretscan.scan(entry["name"], known) or secretscan.scan(entry["text"], known)
        if kind:
            raise SecretConsumersError(
                "refused_secret",
                "refusing to append:  %s looks like it contains %s" % (entry["at"], kind),
            )


def _field_types(fields: Mapping[Any, Any]) -> None:
    """Every name and every value of ``fields`` is text, before any content rule is applied.

    A refusal names the position, never the name:  a name may be credential-shaped.
    """
    for index, (name, value) in enumerate(fields.items()):
        if not isinstance(name, str):
            raise SecretConsumersError(
                "invalid_argument", "argument 'fields' has a name that is not of type string"
            )
        if not isinstance(value, str):
            raise SecretConsumersError(
                "invalid_argument", "argument 'fields[%d]' must be of type string" % index
            )


def _utf8_len(text: str) -> int:
    """The UTF-8 length of a string, or an invalid_argument refusal for text that cannot be
    encoded, such as an unpaired surrogate."""
    try:
        return len(text.encode("utf-8"))
    except UnicodeEncodeError:
        raise SecretConsumersError(
            "invalid_argument", "arguments must be valid Unicode text"
        ) from None


def _check_args_limits(args: Any) -> None:
    """The argument object within its size limits, counted iteratively and before anything
    traverses it:  an oversized, deeply nested or sprawling value is refused by its size alone.
    A container that is reached again (a cycle, or one reference used twice) is refused as a
    cycle the moment it is seen again.
    """
    total_bytes = 0
    nodes = 0
    seen = set()
    stack = [(args, 1)]
    while stack:
        value, depth = stack.pop()
        if depth > ARGS_DEPTH_MAX:
            raise SecretConsumersError(
                "invalid_argument",
                "arguments must be nested at most %d levels deep" % ARGS_DEPTH_MAX,
            )
        if isinstance(value, (dict, list)):
            if id(value) in seen:
                raise SecretConsumersError("invalid_argument", "arguments must not contain a cycle")
            seen.add(id(value))
        nodes += 1
        if nodes > ARGS_NODES_MAX:
            raise SecretConsumersError(
                "invalid_argument", "arguments must contain at most %d values" % ARGS_NODES_MAX
            )
        if isinstance(value, str):
            total_bytes += _utf8_len(value)
            if total_bytes > ARGS_BYTES_MAX:
                raise SecretConsumersError(
                    "invalid_argument", "arguments must be at most %d bytes" % ARGS_BYTES_MAX
                )
        elif isinstance(value, dict):
            # The budget is spent as children are queued, so a wide map never grows the
            # pending stack past it.
            queued = 0
            for key, item in value.items():
                queued += 1
                if nodes + queued > ARGS_NODES_MAX:
                    raise SecretConsumersError(
                        "invalid_argument",
                        "arguments must contain at most %d values" % ARGS_NODES_MAX,
                    )
                if isinstance(key, str):
                    total_bytes += _utf8_len(key)
                    if total_bytes > ARGS_BYTES_MAX:
                        raise SecretConsumersError(
                            "invalid_argument",
                            "arguments must be at most %d bytes" % ARGS_BYTES_MAX,
                        )
                stack.append((item, depth + 1))
        elif isinstance(value, (list, tuple)):
            if nodes + len(value) > ARGS_NODES_MAX:
                raise SecretConsumersError(
                    "invalid_argument", "arguments must contain at most %d values" % ARGS_NODES_MAX
                )
            for item in value:
                stack.append((item, depth + 1))


def checked_args(args: Any) -> dict[str, Any]:
    """The caller's whole argument object, validated before any value of it is read.

    Nothing is read from ``args`` before this runs, and every value the tool uses comes from what it
    returns.  The size limits of _check_args_limits run before anything traverses the object.  The
    inputs are closed, as the served schema says:  a value of the wrong type, or a name
    the tool does not take, is ``invalid_argument`` naming the argument or the position, never the
    value.  ``fields`` is a dict of strings here;  its content rules (one line, the length, the
    names, the secret scan) follow in checked_fields, on what this returns.
    """
    _check_args_limits(args)
    if not isinstance(args, dict):
        raise SecretConsumersError("invalid_argument", "arguments must be of type object")
    unknown = [name for name in args if name not in ARGUMENT_TYPES]
    if unknown:
        shown = ", ".join(
            "'%s'" % name
            if isinstance(name, str) and _SAFE_NAME_RE.match(name)
            else "(name not shown)"
            for name in unknown
        )
        raise SecretConsumersError(
            "invalid_argument",
            "unknown argument %s; this tool takes %s" % (shown, ", ".join(sorted(ARGUMENT_TYPES))),
        )
    # A JSON null is a value of the wrong type, not an absent argument, as the served schema reads it.
    if "fields" in args:
        if not isinstance(args["fields"], dict):
            raise SecretConsumersError(
                "invalid_argument", "argument 'fields' must be of type object"
            )
        if len(args["fields"]) > FIELDS_MAX:
            raise SecretConsumersError(
                "invalid_argument", "argument 'fields' must have at most %d properties" % FIELDS_MAX
            )
        _field_types(args["fields"])
    # Exact:  1 and "true" are not a flag, and bool is an int in Python.
    if "dry_run" in args and type(args["dry_run"]) is not bool:
        raise SecretConsumersError("invalid_argument", "argument 'dry_run' must be of type boolean")
    if "idempotency_key" in args and not isinstance(args["idempotency_key"], str):
        raise SecretConsumersError(
            "invalid_argument", "argument 'idempotency_key' must be of type string"
        )
    return {
        "fields": args.get("fields"),
        "dry_run": args.get("dry_run"),
        "idempotency_key": args.get("idempotency_key"),
    }


def checked_fields(fields: Any, known: Iterable[str] = ()) -> list[dict[str, str]]:
    """The caller's `fields` before any request:  an object of at most FIELDS_MAX single-line strings.

    A name or a value that looks like a credential is refused against what the process already
    holds, before any request or output.
    """
    if fields is None:
        return []
    if not isinstance(fields, dict):
        raise SecretConsumersError("invalid_argument", "argument 'fields' must be of type object")
    if len(fields) > FIELDS_MAX:
        raise SecretConsumersError(
            "invalid_argument", "argument 'fields' must have at most %d properties" % FIELDS_MAX
        )
    _field_types(fields)
    entries: list[dict[str, str]] = []
    for index, (name, value) in enumerate(fields.items()):
        at = "fields[%d]" % index
        text = value.replace("\r\n", "\n").replace("\r", "\n").strip(_TRIM)
        if len(text) > TEXT_MAX:
            raise SecretConsumersError(
                "invalid_argument", "argument '%s' must be at most %d characters" % (at, TEXT_MAX)
            )
        if "\n" in text:
            raise SecretConsumersError(
                "invalid_argument", "argument '%s' must be a single line" % at
            )
        key = header_key(name)
        if not key:
            raise SecretConsumersError("invalid_argument", "argument 'fields' has an empty name")
        if len(name) > NAME_MAX:
            raise SecretConsumersError(
                "invalid_argument",
                "argument 'fields' has a name longer than %d characters" % NAME_MAX,
            )
        scan_fields([{"name": name, "text": text, "at": at}], known)
        entries.append({"name": name, "key": key, "text": text, "at": at})
    return entries


def header_row(values: Any) -> list[str]:
    """The first row of the tab, trailing empty cells dropped."""
    first = values[0] if isinstance(values, list) and values and isinstance(values[0], list) else []
    headers = [header_text(cell) for cell in first]
    while headers and headers[-1] == "":
        headers.pop()
    return headers


def map_fields(headers: list[str], entries: list[dict[str, str]]) -> dict[str, Any]:
    """`fields` against the live header row:  the positional row, and each field with its column.

    A name that matches no header is `unknown_field` and lists the real ones;  a name that matches
    two headers, or two names for one header, is `ambiguous_field` or `invalid_argument`, never a
    guess.
    """
    if not headers:
        raise SecretConsumersError(
            "not_configured",
            "the first row of the %s tab is empty, so there is no header to map fields to"
            % TAB_TITLE,
        )
    columns_of: dict[str, list[int]] = {}
    for index, header in enumerate(headers):
        key = header_key(header)
        if key:
            columns_of.setdefault(key, []).append(index)
    row = [""] * len(headers)
    taken: dict[int, str] = {}
    columns: list[dict[str, str]] = []
    for entry in entries:
        name, text = entry["name"], entry["text"]
        at = columns_of.get(header_key(name))
        if not at:
            raise SecretConsumersError(
                "unknown_field",
                "no header of the %s tab matches '%s'; headers lists the real ones"
                % (TAB_TITLE, shown(name)),
                extra={"field": shown(name), "headers": _shown_headers(headers)},
            )
        if len(at) > 1:
            letters = [column_letter(index + 1) for index in at]
            raise SecretConsumersError(
                "ambiguous_field",
                "the header '%s' appears more than once in the %s tab (columns %s), so no column was chosen"
                % (shown(name), TAB_TITLE, ", ".join(letters)),
                extra={"field": shown(name), "columns": letters},
            )
        index = at[0]
        if index in taken:
            raise SecretConsumersError(
                "invalid_argument",
                "two fields map to the %s header '%s' (%s):  '%s' and '%s'"
                % (
                    TAB_TITLE,
                    shown(headers[index]),
                    column_letter(index + 1),
                    shown(taken[index]),
                    shown(name),
                ),
            )
        taken[index] = name
        row[index] = text
        columns.append(
            {"column": column_letter(index + 1), "header": shown(headers[index]), "value": text}
        )
    return {"headers": list(headers), "row": row, "columns": columns}


def tab_facts(values: Any) -> dict[str, Any]:
    """The header row and how many rows under it hold any text."""

    def filled(cell: Any) -> bool:
        return cell.strip(_TRIM) != "" if isinstance(cell, str) else cell is not None

    rows = values if isinstance(values, list) else []
    return {
        "headers": header_row(rows),
        "row_count": sum(
            1 for row in rows[1:] if isinstance(row, list) and any(filled(cell) for cell in row)
        ),
    }


def spreadsheet_id(env: Mapping[str, str] | None = None) -> str:
    source = os.environ if env is None else env
    value = str(source.get(ENV_SPREADSHEET_ID) or DEFAULT_SPREADSHEET_ID).strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise SecretConsumersError("invalid_argument", "%s is invalid" % ENV_SPREADSHEET_ID)
    return value


def _quote(range_: str) -> str:
    # The characters encodeURIComponent leaves alone, so both transports build the same URL.
    return urllib.parse.quote(range_, safe="!~*'()")


def append_url(spreadsheet_id: str, width: int) -> str:
    """The append URL:  the table's own width, from the live header."""
    return "%s/%s/values/%s:append?valueInputOption=RAW&insertDataOption=INSERT_ROWS" % (
        SHEETS_API,
        spreadsheet_id,
        _quote("%s!A:%s" % (TAB_RANGE, column_letter(width))),
    )


def _uncertain(what: str, status: int | None = None) -> SecretConsumersError:
    return SecretConsumersError(
        "outcome_unknown",
        "Google Sheets %s, so the row may or may not have been appended to the %s tab.  "
        "It was not retried.  Read the tab before appending again." % (what, TAB_TITLE),
        extra={"status": status} if status is not None else None,
    )


def _is_cell(cell: Any) -> bool:
    """One cell of a table Google Sheets answers with:  text, a number, a boolean, or empty."""
    return cell is None or type(cell) in (str, int, float, bool)


def _is_table(values: Any) -> bool:
    """Whether ``values`` is a table as Google Sheets answers one:  rows, each an array of cells.

    Checked at the response boundary, before any row is mapped or counted.
    """
    return isinstance(values, list) and all(
        isinstance(row, list) and all(_is_cell(cell) for cell in row) for row in values
    )


def _opener() -> urllib.request.OpenerDirector:
    # The Peer-Actions Registry opener:  TLS verified, and a redirect is never followed.
    return PEER._http_opener()


class SheetsClient:
    """Google Sheets for the Secret Consumers tab:  one read of a range and one append, nothing else.

    `opener` and `sleep` are injected in tests.  HTTP 429 is asked again after Google's
    Retry-After, up to MAX_ATTEMPTS;  the caller sees the last refusal.
    """

    def __init__(
        self,
        *,
        spreadsheet_id: str,
        token_provider: Callable[[], str],
        opener: Any | None = None,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self.spreadsheet_id = spreadsheet_id
        self._token_provider = token_provider
        self._opener = opener if opener is not None else _opener()
        self._sleep = sleep or time.sleep

    def _request(self, url: str, method: str, body: bytes | None) -> tuple[bool, int | None, Any]:
        """(ok, status, data).  `status` is None when a request was answered, since urllib raises
        for every non-2xx status itself;  `data` is the parsed body of a 2xx, else None."""
        request = urllib.request.Request(
            url,
            data=body,
            method=method,
            headers={
                "Authorization": "Bearer %s" % self._token_provider(),
                "Content-Type": "application/json",
                "User-Agent": USER_AGENT,
            },
        )
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                with self._opener.open(request, timeout=API_TIMEOUT_S) as response:
                    raw = response.read()
            except urllib.error.HTTPError as exc:
                if exc.code == 429 and attempt < MAX_ATTEMPTS:
                    headers = dict(exc.headers.items()) if exc.headers else {}
                    self._sleep(PEER._retry_after(headers, attempt))
                    continue
                return False, exc.code, None
            except (urllib.error.URLError, http.client.HTTPException, OSError, TimeoutError) as exc:
                raise _Unreachable(type(exc).__name__) from None
            try:
                return True, None, json.loads(raw)
            except ValueError:
                return True, None, None
        raise AssertionError("unreachable")

    def read(self, range_: str) -> list[Any]:
        """A read of the tab.  A read writes nothing, so every failure of it is a plain failure."""
        url = "%s/%s/values/%s" % (SHEETS_API, self.spreadsheet_id, _quote(range_))
        failed = "sheets_read_failed"
        try:
            ok, status, data = self._request(url, "GET", None)
        except _Unreachable:
            raise SecretConsumersError(
                failed,
                "could not reach Google Sheets reading the %s tab" % TAB_TITLE,
                retryable=True,
            ) from None
        if not ok:
            raise SecretConsumersError(
                failed,
                "Google Sheets answered HTTP %d reading the %s tab" % (status, TAB_TITLE),
                retryable=status == 429 or (status is not None and status >= 500),
            )
        if not isinstance(data, dict):
            raise SecretConsumersError(
                failed,
                "Google Sheets answered without a readable body reading the %s tab" % TAB_TITLE,
                retryable=True,
            )
        values = data.get("values")
        # An empty range comes back with no `values` at all;  anything else that is not a table of
        # rows, each an array of scalars and empty cells, is a failure.
        if values is None:
            return []
        if not _is_table(values):
            raise SecretConsumersError(
                failed,
                "Google Sheets answered without a table reading the %s tab" % TAB_TITLE,
                retryable=True,
            )
        return values

    def append(self, row: list[str]) -> dict[str, Any]:
        """The one write:  values.append with RAW and INSERT_ROWS.  Sent once.

        HTTP 429 that outlasts its retries is a refusal (nothing was written);  a 5xx, a lost answer
        or a 2xx with no receipt is `outcome_unknown`.
        """
        body = json.dumps({"values": [row]}, separators=(",", ":")).encode()
        try:
            ok, status, data = self._request(
                append_url(self.spreadsheet_id, len(row)), "POST", body
            )
        except _Unreachable:
            raise _uncertain("did not answer the append") from None
        if status == 429:
            raise SecretConsumersError(
                "sheets_write_failed", "Google Sheets quota retries exhausted", retryable=True
            )
        if status is not None and status >= 500:
            raise _uncertain("answered HTTP %d" % status, status)
        if not ok:
            raise SecretConsumersError(
                "sheets_write_failed", "Google Sheets answered HTTP %d" % status
            )
        updates = data.get("updates") if isinstance(data, dict) else None
        updated_range = updates.get("updatedRange") if isinstance(updates, dict) else None
        if not isinstance(updated_range, str) or not updated_range:
            raise _uncertain("answered without a receipt for the append")
        updated_rows = updates.get("updatedRows")
        return {
            "updated_range": updated_range,
            "updated_rows": updated_rows if type(updated_rows) is int else None,
        }


def open_client(
    spreadsheet_id: str,
    entries: list[dict[str, str]],
    env: Mapping[str, str] | None = None,
    known: list[str] | None = None,
) -> SheetsClient:
    """The client for one call.  The service account is the Peer-Actions Registry's (the same
    Infisical folder and the same scoped token);  every secret it loads joins `known` before the
    header is read, and the access token joins it before anything is sent."""
    if known is None:
        known = []
    sa = PEER.load_service_account_json(env, known=known)
    scan_fields(entries, known)
    cache: dict[str, Any] = {}

    def token() -> str:
        if "value" not in cache or cache["exp"] <= time.time():
            cache["value"] = PEER._google_access_token(sa)
            cache["exp"] = time.time() + 3000
        scan_fields(entries, [*known, cache["value"]])
        return cache["value"]

    return SheetsClient(spreadsheet_id=spreadsheet_id, token_provider=token)


def plan(client: SheetsClient, entries: list[dict[str, str]]) -> dict[str, Any]:
    """The live header, and the caller's fields placed in it."""
    return map_fields(header_row(client.read(HEADER_RANGE)), entries)


def describe(client: SheetsClient) -> dict[str, Any]:
    """The live header and the row count:  what a call with no fields returns."""
    return tab_facts(client.read(TAB_RANGE))


def idem_key(explicit: str | None, seat: str, row: list[str]) -> tuple[str, float]:
    """The idempotency row this append runs under, in the store the Zulip posts and the recall
    writes already use.  An explicit key lasts a day;  without one the same row from the same seat
    is one append for ten minutes.  The prefixes are this tool's own, so no key meets another row."""
    if explicit:
        return "k:secret-consumers:%s" % explicit, EXPLICIT_TTL_S
    fingerprint = json.dumps(
        [NAME, seat, row], ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return "i:secret-consumers:%s" % hashlib.sha256(
        fingerprint.encode("utf-8")
    ).hexdigest(), IMPLICIT_TTL_S
