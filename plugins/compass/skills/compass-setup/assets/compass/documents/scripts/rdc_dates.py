"""Calendar dates and human-readable RDC timestamps in Japan Standard Time."""

import re
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone


JST = timezone(timedelta(hours=9), "JST")
_DAY = re.compile(r"[0-9]{4}(?P<separator>[/-])[0-9]{2}(?P=separator)[0-9]{2}")
DATE_TOKEN = re.compile(
    r"(?<![A-Za-z0-9_./\\=?&%#@:+-])" + _DAY.pattern
    + r"(?:(?P<clock>[T ](?P<hms>[0-9]{2}:[0-9]{2}(?::[0-9]{2})?)(?:[.,][0-9]+)?)"
    r"(?: ?(?P<zone>Z|UTC|JST|[+-][0-9]{2}(?::?[0-5][0-9])?))?|(?![T ][0-9]{2}:[0-9]{2}))"
    r"(?![A-Za-z0-9_/\\:+=?&%#@-]|\.[A-Za-z0-9_])", re.I,
)
# Match references as a whole before looking inside them. Localized path or URL segments can
# contain Japanese text directly adjacent to a date, where punctuation guards alone are insufficient.
_FIELD_TOKENS = re.compile(
    r"(?P<reference>(?:(?<![A-Za-z0-9_.+~-])(?:[A-Za-z][A-Za-z0-9+.-]*://|www\.|[A-Za-z]:[\\/]|"
    r"[A-Za-z_.~][A-Za-z0-9_.-]*[\\/])|\\\\|(?<![\w./\\])/(?![ /]))[^\s<>`「」『』（）【】。、]+)|"
    + DATE_TOKEN.pattern, re.I,
)


def jst_today() -> date:
    return datetime.now(JST).date()


def iso_date(value: str | date) -> str:
    """Validate a date-only value and return the stable form used in comparisons and evidence."""
    if isinstance(value, date) and not isinstance(value, datetime):
        return value.isoformat()
    if not isinstance(value, str) or not _DAY.fullmatch(value):
        raise ValueError("日付は YYYY/MM/DD または YYYY-MM-DD で指定する")
    return date.fromisoformat(value.replace("/", "-")).isoformat()


def _local_value(value: str | date) -> date:
    if isinstance(value, str):
        text = value.strip()
        day = iso_date(text[:10])
        if len(text) == 10:
            return date.fromisoformat(day)
        match = DATE_TOKEN.fullmatch(text)
        if not match:
            raise ValueError("日時を読み取れない")
        zone = (match["zone"] or "JST").upper()
        if zone in {"Z", "UTC"}:
            zone = "+00:00"
        elif zone == "JST":
            zone = "+09:00"
        elif ":" not in zone:
            zone = zone[:3] + ":" + (zone[3:] or "00")
        # Fractions do not affect the displayed minute. A colon in the offset also works on Python 3.10.
        value = datetime.fromisoformat(f"{day}T{match['hms']}{zone}")
    if isinstance(value, datetime):
        # A human-entered time without a zone already uses the project's Japanese clock.
        if value.utcoffset() is None:
            value = value.replace(tzinfo=JST)
        return value.astimezone(JST)
    if isinstance(value, date):
        return value
    raise ValueError("日付を読み取れない")


def _display(value: str | date | None, *, include_time: bool) -> str:
    if value is None:
        return ""
    try:
        local = _local_value(value)
    except (ValueError, OverflowError):
        # Free-text deadlines retain exactly what the author recorded.
        return str(value)
    if isinstance(local, datetime):
        day = local.date().isoformat().replace("-", "/")
        return f"{day} {local.hour:02}:{local.minute:02}" if include_time else day
    return local.isoformat().replace("-", "/")


def display_datetime(value: str | date | None) -> str:
    """Show an instant to the minute, or a calendar date at the precision supplied."""
    return _display(value, include_time=True)


def display_date(value: str | date | None) -> str:
    """Show only the Japanese calendar day of a date or a timestamp."""
    return _display(value, include_time=False)


def display_date_field(value: str, *, utc_if_unspecified: bool = False,
                       format_token: Callable[[str, str], str] | None = None) -> str:
    """Format date tokens in a known date field. A ledger can annotate each changed token for replay."""
    def substitute(match: re.Match) -> str:
        original = match.group()
        if match["reference"]:
            return original
        token = original
        if utc_if_unspecified and match["clock"] and not match["zone"]:
            token += "+00:00"
        shown = display_datetime(token)
        if shown == token or shown == original:
            return original
        return format_token(original, shown) if format_token is not None else shown

    return _FIELD_TOKENS.sub(substitute, value)
