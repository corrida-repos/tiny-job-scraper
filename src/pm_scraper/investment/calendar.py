"""Exchange session dates for verified market identifier codes."""
from functools import lru_cache


@lru_cache(maxsize=256)
def next_session(exchange, day):
    import exchange_calendars as calendars

    if exchange not in calendars.get_calendar_names():
        return None
    try:
        calendar = calendars.get_calendar(exchange)
        session = calendar.date_to_session(day.isoformat(), direction='next')
        return session.date()
    except (ValueError, KeyError):
        return None
