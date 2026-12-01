"""Ethiopian calendar arithmetic shared by the seed and quarter commands.

Rows always store Gregorian dates; the Ethiopian copy is derived from those
dates here. Naming a quarter's months from its own start date is what keeps the
seeded demo on the right months — hand-typed names drift as soon as the quarter
moves to another season.
"""

from __future__ import annotations

from datetime import date, timedelta

# (English, Amharic, Afaan Oromoo) in calendar order. Afaan Oromoo keeps the
# Ethiopian month names and only spells them with Oromo orthography, because the
# language has no separate set of names for the thirteen months.
MONTHS: list[tuple[str, str, str]] = [
    ("Meskerem", "መስከረም", "Meskerem"),
    ("Tikimt", "ጥቅምት", "Tikimt"),
    ("Hidar", "ህዳር", "Hidar"),
    ("Tahsas", "ታህሳስ", "Tahsas"),
    ("Tir", "ጥር", "Tir"),
    ("Yekatit", "የካቲት", "Yekatit"),
    ("Megabit", "መጋቢት", "Megabit"),
    ("Miazia", "ሚያዝያ", "Miazia"),
    ("Ginbot", "ግንቦት", "Ginbot"),
    ("Sene", "ሰኔ", "Sene"),
    ("Hamle", "ሃምሌ", "Hamle"),
    ("Nehase", "ነሃሴ", "Nehase"),
    ("Pagume", "ጳጉሜ", "Pagume"),
]

EPOCH = 1723856
WEEKS_PER_QUARTER = 12
WEEKS_PER_MONTH = 4


def to_ethiopian(value: date) -> tuple[int, int, int]:
    """Gregorian date to (year, month, day) in the Ethiopian calendar."""

    a = (14 - value.month) // 12
    y = value.year + 4800 - a
    m = value.month + 12 * a - 3
    jdn = (
        value.day
        + (153 * m + 2) // 5
        + 365 * y
        + y // 4
        - y // 100
        + y // 400
        - 32045
    )
    r = (jdn - EPOCH) % 1461
    n = (r % 365) + 365 * (r // 1460)
    year = 4 * ((jdn - EPOCH) // 1461) + r // 365 - r // 1460
    return year, n // 30 + 1, n % 30 + 1


def from_ethiopian(year: int, month: int, day: int) -> date:
    """(year, month, day) in the Ethiopian calendar to a Gregorian date."""

    jdn = EPOCH + 365 + 365 * (year - 1) + year // 4 + 30 * month + day - 31
    a = jdn + 32044
    b = (4 * a + 3) // 146097
    c = a - (146097 * b) // 4
    d = (4 * c + 3) // 1461
    e = c - (1461 * d) // 4
    m = (5 * e + 2) // 153
    return date(
        100 * b + d - 4800 + m // 10,
        m + 3 - 12 * (m // 10),
        e - (153 * m + 2) // 5 + 1,
    )


def month_of(value: date) -> tuple[str, str, str]:
    """The Ethiopian month that contains `value`."""

    _, month, _ = to_ethiopian(value)
    return MONTHS[month - 1]


def next_months(start: date, count: int = 3) -> list[tuple[str, str, str]]:
    """`count` consecutive months beginning with the one containing `start`.

    The Ethiopian year has thirteen months (Pagume is the short one), so the
    wrap is at 13: a cycle that starts in Nehase runs Nehase, Pagume, Meskerem.
    """

    _, month, _ = to_ethiopian(start)
    return [MONTHS[(month - 1 + offset) % 13] for offset in range(count)]


def add_months(value: date, count: int) -> date:
    """Day 1 of the Ethiopian month `count` months after the one holding `value`."""

    year, month, _ = to_ethiopian(value)
    month += count
    while month > 13:
        month -= 13
        year += 1
    return from_ethiopian(year, month, 1)


def month_start(value: date) -> date:
    """Day 1 of the Ethiopian month that contains `value`."""

    year, month, _ = to_ethiopian(value)
    return from_ethiopian(year, month, 1)


def month_end(value: date) -> date:
    """The last day of the Ethiopian month that contains `value`.

    Pagume holds five or six days, so the end is always "the day before the next
    month begins" and never 30 days of arithmetic.
    """

    return add_months(value, 1) - timedelta(days=1)


def quarter_months(start: date) -> list[tuple[str, str, str]]:
    """The three months a twelve-week cycle covers, read off its dates.

    Weeks follow the months (1-7, 8-14, 15-21, 22-30), so a cycle that opens on
    the first day of a month covers that month and the two after it.
    """

    return next_months(start)
