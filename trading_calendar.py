"""Generate the BF trading-calendar .ics, the feed you subscribe to in Google Calendar.

WHICH RULE THIS MIRRORS (2026-11-10). The gate that runs on the box is the v2
decision seam, `BFEngine.Holiday.cs` `PrepareModelDay` -> `HolidayDrop.Decide`:

    HolidayDrop.Decide(day, IsNoCashOpen, IsCashClosed, IsHalfSession, BesideModel,
                       DropNoCashOpen, DropPreExpiry)

The DEPLOYED strategy has both flags FALSE, read back from its own startup config
line in `C:\\ProgramData\\stage\\bf-v2-report.log`:

    ... coreNoHolidayGate=false ... dropPreExpiry=false dropNoCashOpen=false ...

So the live strategy drops exactly three classes, which are also the FROZEN ORACLE's
three (`headline.CFG` drop = ("no_cash_open", "half", "beside") where `classify`
takes no_cash_open from `cash_closed`, a real NYSE closure):

    MODE "live" (default)   closed, half, beside.            <- the box and the oracle
    MODE "reason"           live + no-cash-open + pre-expiry. <- BFCalendar.NoTradeReason

The two extra classes in `NoTradeReason` (Columbus Day, Veterans Day; and dte<=4 to a
quarterly expiry) are the OLD C# live rule, kept behind flags the operator has left
off. MEASURED, they are not worth a filter (bucko-freedom/scripts/columbus_veterans.py,
on the 1,245 adopted trades): the eleven Columbus/Veterans sessions that produced a
trade carry THIRTEEN trades, E=+0.002R, day-bootstrap 95% interval [-0.613, +0.749].
Dropping them moves R/month by -0.00 and the headline ratio by -0.009 (7.29 R/mo,
0.965 against 0.956): no gain, and it is inside the random-session band (p=0.078 on
the matched null, R removed +0.02 against a random-eleven median of +7.92).

    python scripts/calendar/trading_calendar.py --out scripts/calendar/trading-calendar.ics
    python scripts/calendar/trading_calendar.py --selftest
"""
from __future__ import annotations

import argparse
import sys
from collections.abc import Iterator
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

TZID = "America/New_York"
WIN_START = (9, 30)
WIN_END = (10, 30)
CAL_NAME = "BF Trading"
CAL_DESC = ("When the BF strategy trades. Trading days carry the 09:30-10:30 ET fill "
            "window. Skipped days are all-day markers with the reason in the "
            "description. Roll-week markers are informational, never a skipped day.")
HORIZON_BACK_DAYS = 90
FIRST_YEAR, LAST_YEAR = 2015, 2060
MODES = ("live", "reason")


# ---------------------------------------------------------------- calendar math
def nth_weekday(y: int, mo: int, dow: int, n: int) -> date:
    d = date(y, mo, 1)
    return d + timedelta(days=(dow - d.weekday()) % 7 + 7 * (n - 1))


def last_weekday(y: int, mo: int, dow: int) -> date:
    nxt = date(y + (mo == 12), (mo % 12) + 1, 1)
    d = nxt - timedelta(days=1)
    return d - timedelta(days=(d.weekday() - dow) % 7)


def observed(d: date) -> date:
    """Saturday holidays observe the Friday, Sunday holidays the Monday."""
    if d.weekday() == 5:
        return d - timedelta(days=1)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


def new_years_day(y: int) -> date | None:
    """The New Year's Day closure, or None: a Saturday 1 January observes nothing.

    Every other holiday rolls a Saturday back to the Friday. New Year does not
    cross the year boundary: 1 January 2028 is a Saturday and the NYSE prints no
    closure that year, so Friday 31 December 2027 is a full session.
    """
    d = date(y, 1, 1)
    if d.weekday() == 5:
        return None
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


def independence_half(y: int) -> date | None:
    """The Independence Day half session, or None: it is 3 July itself.

    4 July on a Saturday closes on the Friday, so 3 July IS that closure and the
    year has no half session at all (2020, 2026, 2037). The old rule stepped one
    day back from the observed closure and marked 2 July instead.
    """
    d = date(y, 7, 3)
    if d.weekday() >= 5 or d == observed(date(y, 7, 4)):
        return None
    return d


def good_friday(year: int) -> date:
    """Anonymous Gregorian computus, then back up two days from Easter Sunday."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    lterm = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * lterm) // 451
    month = (h + lterm - 7 * m + 114) // 31
    day = ((h + lterm - 7 * m + 114) % 31) + 1
    return date(year, month, day) - timedelta(days=2)


def closures(y: int) -> dict[date, str]:
    """Named NYSE/Nasdaq closures -- the C# BuildClosed set, with names for display."""
    out: dict[date, str] = {
        nth_weekday(y, 1, 0, 3): "Martin Luther King Jr Day",
        nth_weekday(y, 2, 0, 3): "Washington's Birthday",
        good_friday(y): "Good Friday",
        last_weekday(y, 5, 0): "Memorial Day",
        observed(date(y, 7, 4)): "Independence Day",
        nth_weekday(y, 9, 0, 1): "Labor Day",
        nth_weekday(y, 11, 3, 4): "Thanksgiving",
        observed(date(y, 12, 25)): "Christmas",
    }
    new_year = new_years_day(y)
    if new_year is not None:
        out[new_year] = "New Year's Day"
    if y >= 2022:
        out[observed(date(y, 6, 19))] = "Juneteenth"
    return out


def no_cash_open(y: int) -> dict[date, str]:
    """The C# BuildNoCashOpen set: futures trade, the old rule stood down anyway."""
    return {
        nth_weekday(y, 10, 0, 2): "Columbus Day",
        observed(date(y, 11, 11)): "Veterans Day",
    }


def half_sessions(y: int) -> dict[date, str]:
    """13:15 ET early closes -- the C# BuildHalf set."""
    out: dict[date, str] = {}
    july3 = independence_half(y)
    if july3 is not None:
        out[july3] = "day before Independence Day"
    out[nth_weekday(y, 11, 3, 4) + timedelta(days=1)] = "day after Thanksgiving"
    # 24 December only while it is a weekday AND is not the observed Christmas
    # closure: when 25 December is a Saturday the Friday IS the closure (2021,
    # 2027, 2032, 2038, 2049, 2055, 2060), so there is no session to close early.
    xmas_eve = date(y, 12, 24)
    if xmas_eve.weekday() < 5 and xmas_eve != observed(date(y, 12, 25)):
        out[xmas_eve] = "Christmas Eve"
    return out


def days_to_quarterly_expiry(day: date) -> int:
    """Calendar days to the next 3rd Friday of Mar / Jun / Sep / Dec."""
    for add in range(200):
        d = day + timedelta(days=add)
        if d.month in (3, 6, 9, 12) and d.weekday() == 4 and 15 <= d.day <= 21:
            return add
    return 999


def quarterly_month(day: date) -> str:
    d = day + timedelta(days=days_to_quarterly_expiry(day))
    return d.strftime("%b %Y")


ROLL_MONTHS = (3, 6, 9, 12)
ROLL_SUMMARY = "Roll week (quarterly)"


def quarter_code(y: int, mo: int) -> str:
    """The repo's MM-YY contract name, the form BFCalendar.FrontQuarterCode prints."""
    return f"{mo:02d}-{y % 100:02d}"


def roll_weeks(start: date, end: date) -> Iterator[tuple[date, date, date, str, str]]:
    """Yield (monday, friday, expiry, expiring, rolling) per roll week inside the span.

    The roll week is the Monday to Friday week BEFORE the week holding the third
    Friday of Mar / Jun / Sep / Dec: front-month volume migrates to the next
    quarterly contract across it, about eight days before that expiry Friday.
    """
    for y in range(start.year - 1, end.year + 2):
        for mo in ROLL_MONTHS:
            expiry = nth_weekday(y, mo, 4, 3)
            monday = expiry - timedelta(days=expiry.weekday() + 7)
            friday = monday + timedelta(days=4)
            if start <= monday and friday <= end:
                yield (monday, friday, expiry, quarter_code(y, mo),
                       quarter_code(y + (mo == 12), (mo % 12) + 3))


class Calendar:
    """The live decision, or the old NoTradeReason, over a span of years."""

    def __init__(self, years: range, mode: str = "live"):
        if mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}: {mode!r}")
        self.mode = mode
        self.closed: dict[date, str] = {}
        self.nocash: dict[date, str] = {}
        self.half: dict[date, str] = {}
        for y in years:
            self.closed.update(closures(y))
            self.nocash.update(no_cash_open(y))
            self.half.update(half_sessions(y))

    def no_trade(self, d: date) -> tuple[str, str] | None:
        """(short title, long reason) or None. Mirrors HolidayDrop.Decide in "live"."""
        if self.mode == "reason" and d in self.nocash:
            name = self.nocash[d]
            return (f"No trade - {name}",
                    f"{name}: the old C# rule treated this as a no-cash-open day. The "
                    f"NYSE is actually open on {name}; the deployed strategy keeps the "
                    f"session, so this marker only appears in reason mode.")
        if d in self.closed:
            name = self.closed[d]
            return (f"No trade - {name}",
                    f"{name}: exchange holiday. The 09:30 ET cash open this model is "
                    f"built on does not happen; measured -0.231R against +0.599R.")
        if d in self.half:
            name = self.half[d]
            return (f"No trade - half session ({name})",
                    f"{name}: half session, 13:15 ET close. Thin, excluded from the "
                    f"backtest.")
        for cand, direction in ((d - timedelta(days=1), "day after"),
                                (d + timedelta(days=1), "day before")):
            if cand in self.closed:
                return (f"No trade - beside {self.closed[cand]}",
                        f"Beside a closure ({direction} {self.closed[cand]}). Thin, "
                        f"excluded from the backtest.")
        if self.mode == "reason":
            dte = days_to_quarterly_expiry(d)
            if dte <= 4:
                when = "today" if dte == 0 else f"{dte} day{'s' if dte != 1 else ''} out"
                return (f"No trade - quarterly expiry in {dte}d"
                        if dte else "No trade - quarterly expiry day",
                        f"Front-month volume runs 22-28% of normal at 2-4 days out and "
                        f"1-2% on expiry day ({quarterly_month(d)} expiry is {when}). "
                        f"The deployed strategy keeps this session; marker is reason-mode only.")
        return None


# ------------------------------------------------------------------- ics writing
def esc(text: str) -> str:
    """RFC 5545 TEXT escaping: backslash, semicolon, comma, newline."""
    return (text.replace("\\", "\\\\").replace(";", "\\;")
                .replace(",", "\\,").replace("\r\n", "\\n").replace("\n", "\\n")
                .replace("\r", "\\n"))


def fold(line: str) -> str:
    """RFC 5545 folding: continuation lines, 75 octets max, never split a UTF-8 char."""
    raw = line.encode("utf-8")
    if len(raw) <= 75:
        return line
    parts, cur = [], b""
    for ch in line:
        b = ch.encode("utf-8")
        if len(cur) + len(b) > 74:
            parts.append(cur)
            cur = b          # keep the character that started this new line
        else:
            cur += b
    parts.append(cur)
    return "\r\n ".join(p.decode("utf-8") for p in parts)


VTIMEZONE = """BEGIN:VTIMEZONE
TZID:America/New_York
X-LIC-LOCATION:America/New_York
BEGIN:DAYLIGHT
TZOFFSETFROM:-0500
TZOFFSETTO:-0400
TZNAME:EDT
DTSTART:19700308T020000
RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=2SU
END:DAYLIGHT
BEGIN:STANDARD
TZOFFSETFROM:-0400
TZOFFSETTO:-0500
TZNAME:EST
DTSTART:19701101T020000
RRULE:FREQ=YEARLY;BYMONTH=11;BYDAY=1SU
END:STANDARD
END:VTIMEZONE""".split("\n")


def roll_event(stamp: str, monday: date, friday: date, expiry: date,
               expiring: str, rolling: str) -> list[str]:
    """One all-day informational marker for a quarterly roll week."""
    desc = (f"Quarterly roll week: front-month volume migrates to the next contract "
            f"this week, about eight days before expiry. {expiring} rolls into "
            f"{rolling} ahead of the {expiry:%Y-%m-%d} expiry Friday. The roll week is "
            f"the weaker of the quarterly weeks: +0.335R across the sample, its "
            f"out-of-sample half at +0.149R against +0.50R for the other weeks. No gate "
            f"drops it, so this marker is informational. A market closure inside the week "
            f"is still a closure.")
    return ["BEGIN:VEVENT", f"UID:bf-roll-{monday:%Y%m%d}@bf-calendar",
            f"DTSTAMP:{stamp}", f"DTSTART;VALUE=DATE:{monday:%Y%m%d}",
            f"DTEND;VALUE=DATE:{friday + timedelta(days=1):%Y%m%d}",
            f"SUMMARY:{ROLL_SUMMARY}", f"DESCRIPTION:{esc(desc)}",
            "TRANSP:TRANSPARENT", "SEQUENCE:0", "END:VEVENT"]


def build(start: date, end: date, mode: str = "live",
          stamp: datetime | None = None,
          roll_marks: bool = True) -> tuple[str, int, int]:
    cal = Calendar(range(start.year - 1, end.year + 2), mode)
    # DTSTAMP is derived from the window, not from the clock: a daily refresh then
    # produces byte-identical output, so the feed only commits when its CONTENT
    # changes. Google refetches on its own schedule regardless of DTSTAMP.
    if stamp is None:
        stamp = datetime(start.year, start.month, start.day, tzinfo=timezone.utc)
    stamp = stamp.strftime("%Y%m%dT%H%M%SZ")

    lines = ["BEGIN:VCALENDAR", "VERSION:2.0",
             "PRODID:-//trading//bf-calendar 3.0.9.1//EN",
             "X-BF-VERSION:3.0.9.1",
             "CALSCALE:GREGORIAN",
             "METHOD:PUBLISH", f"X-WR-CALNAME:{CAL_NAME}",
             f"X-WR-CALDESC:{esc(CAL_DESC)}", f"X-WR-TIMEZONE:{TZID}",
             "REFRESH-INTERVAL;VALUE=DURATION:PT12H", "X-PUBLISHED-TTL:PT12H",
             "SOURCE;VALUE=URI:https://jayc-codes.github.io/bf-calendar/trading-calendar.ics"
             ] + VTIMEZONE

    trade = no = 0
    d = start
    while d <= end:
        if d.weekday() < 5:
            reason = cal.no_trade(d)
            if reason is None:
                trade += 1
                ds = f"{d:%Y%m%d}T{WIN_START[0]:02d}{WIN_START[1]:02d}00"
                de = f"{d:%Y%m%d}T{WIN_END[0]:02d}{WIN_END[1]:02d}00"
                lines += ["BEGIN:VEVENT", f"UID:bf-trade-{d:%Y%m%d}@bf-calendar",
                          f"DTSTAMP:{stamp}", f"DTSTART;TZID={TZID}:{ds}",
                          f"DTEND;TZID={TZID}:{de}", "SUMMARY:Trading Window",
                          "DESCRIPTION:BF fill window 09:30-10:30 ET. One trade per pair "
                          "per session, win lose or scratch.",
                          "TRANSP:TRANSPARENT", "SEQUENCE:0", "END:VEVENT"]
            else:
                no += 1
                short, long_reason = reason
                nxt = d + timedelta(days=1)
                lines += ["BEGIN:VEVENT", f"UID:bf-notrade-{d:%Y%m%d}@bf-calendar",
                          f"DTSTAMP:{stamp}", f"DTSTART;VALUE=DATE:{d:%Y%m%d}",
                          f"DTEND;VALUE=DATE:{nxt:%Y%m%d}", f"SUMMARY:{esc(short)}",
                          f"DESCRIPTION:{esc(long_reason)}",
                          "TRANSP:TRANSPARENT", "SEQUENCE:0", "END:VEVENT"]
        d += timedelta(days=1)

    if roll_marks:
        for week in roll_weeks(start, end):
            lines += roll_event(stamp, *week)

    lines.append("END:VCALENDAR")
    # ONE fold pass, at the end: folding a line that is already folded corrupts it.
    return "\r\n".join(fold(line) for line in lines) + "\r\n", trade, no


def default_window(today: date | None = None) -> tuple[date, date]:
    """A window that only moves once a month, so a daily refresh commits only then."""
    today = today or date.today()
    back = today - timedelta(days=HORIZON_BACK_DAYS)
    return date(back.year, back.month, 1), date(today.year + 2, 12, 31)


# --------------------------------------------------------------------- selftest
# Golden sets dumped from the COMPILED C#: BFCalendar.cs + HolidayDrop.cs, driven the
# way BFEngine.Holiday.cs drives them with the DEPLOYED flags (false/false). Any drift
# between this feed and the box shows up here.
GOLDEN_TRADE = """
2026-11-06 2026-11-09 2026-11-10 2026-11-11 2026-11-12 2026-11-13
2026-11-16 2026-11-17 2026-11-18 2026-11-19 2026-11-20 2026-11-23
2026-11-24 2026-11-30 2026-12-01 2026-12-02 2026-12-03 2026-12-04
2026-12-07 2026-12-08 2026-12-09 2026-12-10 2026-12-11 2026-12-14
2026-12-15 2026-12-16 2026-12-17 2026-12-18 2026-12-21 2026-12-22
2026-12-23 2026-12-28 2026-12-29 2026-12-30 2027-01-04 2027-01-05
2027-01-06 2027-01-07 2027-01-08 2027-01-11 2027-01-12 2027-01-13
2027-01-14 2027-01-15 2027-01-20 2027-01-21 2027-01-22 2027-01-25
2027-01-26 2027-01-27 2027-01-28 2027-01-29 2027-02-01 2027-02-02
2027-02-03 2027-02-04
"""
GOLDEN_SKIP = """
2026-11-25 2026-11-26 2026-11-27 2026-12-24 2026-12-25 2026-12-31
2027-01-01 2027-01-18 2027-01-19
"""


def selftest() -> int:
    """Pin the feed to the compiled C# decision the box runs."""
    start, end = date(2026, 11, 6), date(2027, 2, 4)
    cal = Calendar(range(start.year - 1, end.year + 2), "live")
    got_trade, got_skip = [], []
    d = start
    while d <= end:
        if d.weekday() < 5:
            (got_skip if cal.no_trade(d) else got_trade).append(d.isoformat())
        d += timedelta(days=1)
    fails = []
    if got_trade != GOLDEN_TRADE.split():
        fails.append(f"trading days differ\n  got  {got_trade}\n  want {GOLDEN_TRADE.split()}")
    if got_skip != GOLDEN_SKIP.split():
        fails.append(f"skipped days differ\n  got  {got_skip}\n  want {GOLDEN_SKIP.split()}")

    # The two classes the deployed flags turn off: live KEEPS them, reason DROPS them.
    reason = Calendar(range(2025, 2029), "reason")
    for pin in (date(2026, 11, 11), date(2026, 10, 12), date(2026, 12, 18)):
        if cal.no_trade(pin) is not None:
            fails.append(f"{pin} skipped in live mode; the deployed flags keep it")
        if reason.no_trade(pin) is None:
            fails.append(f"{pin} kept in reason mode; BFCalendar.NoTradeReason drops it")
    # ...and the model's own three classes must drop in BOTH modes.
    for pin in (date(2026, 11, 26), date(2026, 11, 27), date(2026, 11, 25)):
        if cal.no_trade(pin) is None or reason.no_trade(pin) is None:
            fails.append(f"{pin} must be skipped in both modes")

    # The two exchange-calendar rules corrected 2026-12-01. The golden sets above were
    # dumped from the C# BEFORE that correction and cover a window where neither rule
    # bites (1 January 2027 is a Friday), so they stay byte-identical; this block is the
    # correction itself, pinned by hand against the NYSE's Holidays & Trading Hours page.
    fixed = Calendar(range(2023, 2030), "live")
    for pin, want_no_trade in ((date(2027, 12, 31), False), (date(2027, 12, 30), False),
                               (date(2027, 12, 24), True), (date(2023, 1, 2), True)):
        got = fixed.no_trade(pin) is not None
        if got != want_no_trade:
            fails.append(f"{pin}: no_trade={got}, want {want_no_trade}")
    # A closure may never land on a weekend: an observance rule that rolled a Saturday
    # holiday back past its Friday, or a Sunday one forward past its Monday, would file
    # one here. This is the check the single 2028-01-01 pin could not make, because a
    # Saturday 1 January was never mapped onto itself by any rule in the first place.
    weekend_closed = sorted(d for y in range(FIRST_YEAR, LAST_YEAR + 1)
                            for d in closures(y) if d.weekday() >= 5)
    if weekend_closed:
        fails.append(f"closure on a weekend: {weekend_closed[:5]}")
    # 4 July 2026 is a Saturday, so 3 July is the closure and 2026 has NO Independence Day
    # half session. 2 July is still skipped, but beside that closure, not as a half session.
    if date(2026, 7, 2) in fixed.half:
        fails.append("2026-07-02 is not a half session: 2026 has none, 3 July is the closure")
    if date(2028, 7, 3) not in fixed.half:
        fails.append("2028-07-03 must be an Independence Day half session")

    for f in fails:
        print("FAIL", f)
    print(f"selftest: {len(got_trade)} trading days, {len(got_skip)} skipped, "
          f"{len(fails)} failure(s)")
    return 1 if fails else 0


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--from", dest="start", default=None)
    p.add_argument("--to", dest="end", default=None)
    p.add_argument("--out", default="scripts/calendar/trading-calendar.ics")
    p.add_argument("--mode", choices=MODES, default="live",
                   help="live: the deployed decision (closures, half, beside). "
                        "reason: BFCalendar.NoTradeReason, which also drops Columbus/Veterans "
                        "and the expiry week (the flags the box has off).")
    p.add_argument("--roll-marks", dest="roll_marks", action="store_true", default=True,
                   help="emit the informational quarterly roll-week markers (default).")
    p.add_argument("--no-roll-marks", dest="roll_marks", action="store_false",
                   help="omit the roll-week markers.")
    p.add_argument("--selftest", action="store_true")
    a = p.parse_args()

    if a.selftest:
        return selftest()

    start, end = default_window()
    if a.start:
        start = datetime.strptime(a.start, "%Y-%m-%d").date()
    if a.end:
        end = datetime.strptime(a.end, "%Y-%m-%d").date()

    ics, trade, no = build(start, end, a.mode, roll_marks=a.roll_marks)
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(ics, encoding="utf-8", newline="")
    print(f"{out}: {trade + no} weekdays ({trade} Trading Window, {no} No trade)")
    if a.roll_marks:
        print(f"  {ics.count('UID:bf-roll-')} roll-week marker(s)")
    print(f"  {start} .. {end}, {WIN_START[0]:02d}:{WIN_START[1]:02d}-"
          f"{WIN_END[0]:02d}:{WIN_END[1]:02d} {TZID}, mode={a.mode}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
