"""Exchange session dates for verified market identifier codes."""
from datetime import timedelta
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


@lru_cache(maxsize=1024)
def session_bounds(exchange, day):
    import exchange_calendars as calendars

    calendar = calendars.get_calendar(exchange)
    return (calendar.session_open(day.isoformat()).to_pydatetime(),
            calendar.session_close(day.isoformat()).to_pydatetime())


def last_sessions(exchange, day, count):
    import exchange_calendars as calendars

    calendar = calendars.get_calendar(exchange)
    end = calendar.date_to_session(day.isoformat(), direction='previous')
    return tuple(session.date() for session in calendar.sessions_window(end, -count))


def sessions_between(exchange, start, end):
    day = next_session(exchange, start)
    while day and day <= end:
        yield day
        day = next_session(exchange, day + timedelta(days=1))
