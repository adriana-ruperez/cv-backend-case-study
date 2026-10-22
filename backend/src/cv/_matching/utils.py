import re
import unicodedata

from src.cv._matching.views import EmploymentEvidence, PersonEvidence


def normalized_tokens(value: str | None) -> tuple[str, ...]:
    if not value:
        return ()
    decomposed = unicodedata.normalize("NFKD", value.casefold())
    cleaned = "".join(
        " " if unicodedata.category(char).startswith(("P", "S")) else char
        for char in decomposed
        if not unicodedata.combining(char)
    )
    return tuple(cleaned.split())


def normalized_text(value: str | None) -> str:
    return " ".join(normalized_tokens(value))


def normalized_email(value: str | None) -> str | None:
    cleaned = value.strip().casefold() if value else ""
    return cleaned or None


def normalized_phone(value: str | None) -> str | None:
    if not value or not value.strip():
        return None
    raw = re.sub(r"[\s().-]", "", value.strip())
    if raw.startswith("+"):
        digits = raw[1:]
        return f"+{digits}" if digits.isdigit() else None
    if raw.startswith("00"):
        digits = raw[2:]
        return f"+{digits}" if digits.isdigit() else None
    return raw if raw.isdigit() else None


def names_compatible(first: PersonEvidence, second: PersonEvidence) -> bool | None:
    first_given = normalized_tokens(first.first_name)
    first_surname = normalized_tokens(first.last_name)
    second_given = normalized_tokens(second.first_name)
    second_surname = normalized_tokens(second.last_name)
    if not all((first_given, first_surname, second_given, second_surname)):
        return None
    return (
        set(first_surname) == set(second_surname)
        and first_given[0] == second_given[0]
        and (set(first_given) <= set(second_given) or set(second_given) <= set(first_given))
    )


def people_match(first: PersonEvidence, second: PersonEvidence) -> bool:
    if first.date_of_birth and second.date_of_birth and first.date_of_birth != second.date_of_birth:
        return False
    name_match = names_compatible(first, second)
    if name_match is False:
        return False
    email = normalized_email(first.email)
    phone = normalized_phone(first.phone)
    matching_email = email is not None and email == normalized_email(second.email)
    matching_phone = phone is not None and phone == normalized_phone(second.phone)
    return (name_match is True and (matching_email or matching_phone)) or (
        name_match is None and matching_email and matching_phone
    )


def _month_index(year: int, month: int) -> int:
    return year * 12 + month


def clear_period_separation(first: EmploymentEvidence, second: EmploymentEvidence) -> bool:
    def bounds(item: EmploymentEvidence) -> tuple[int | None, int | None]:
        start = _month_index(item.start_year, item.start_month or 1) if item.start_year is not None else None
        end = _month_index(item.end_year, item.end_month or 12) if item.end_year is not None else None
        return start, end

    first_start, first_end = bounds(first)
    second_start, second_end = bounds(second)
    return bool(
        (first_end is not None and second_start is not None and second_start - first_end > 2)
        or (second_end is not None and first_start is not None and first_start - second_end > 2)
    )


def dates_agree_for_fast_path(first: EmploymentEvidence, second: EmploymentEvidence) -> bool:
    fields = ("start_year", "start_month", "end_year", "end_month")
    comparable = False
    for field in fields:
        first_value = getattr(first, field)
        second_value = getattr(second, field)
        if first_value is not None and second_value is not None:
            comparable = True
            if first_value != second_value:
                return False
    return comparable and not clear_period_separation(first, second)


def exact_employment_match(first: EmploymentEvidence, second: EmploymentEvidence) -> bool:
    employer = normalized_text(first.employer)
    title = normalized_text(first.title)
    return bool(
        employer
        and title
        and employer == normalized_text(second.employer)
        and title == normalized_text(second.title)
        and dates_agree_for_fast_path(first, second)
    )
