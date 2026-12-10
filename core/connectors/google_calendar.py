"""Google Calendar through the official client (google-api-python-client + google-auth[-oauthlib]).

Files (in the data folder, never committed):
* ``google_credentials.json``      - the OAuth "Desktop app" client downloaded from Google Cloud Console;
* ``google_calendar_token.json``   - the user's token, written by ``python -m core.features.calendar setup``.

Every package is optional: ``missing_packages()`` says what is absent and nothing here raises at import time.
Network calls go through one small class whose ``service`` can be injected, so tests never reach Google.

Reads the event fields with a singleEvents/orderBy list call and refreshes an expired token before a call.
"""
from __future__ import annotations

import importlib
import logging
import os
from datetime import datetime

from core.connectors.ics_calendar import CalEvent

logger = logging.getLogger("Flexie.Calendar")

SCOPES = ["https://www.googleapis.com/auth/calendar.events"]
CREDENTIALS_FILE = "google_credentials.json"
TOKEN_FILE = "google_calendar_token.json"

_RUNTIME_PKGS = {"googleapiclient.discovery": "google-api-python-client",
                 "google.oauth2.credentials": "google-auth",
                 "google.auth.transport.requests": "google-auth"}
_SETUP_PKGS = {"google_auth_oauthlib.flow": "google-auth-oauthlib"}


def missing_packages(for_setup: bool = False) -> list[str]:
    need = dict(_RUNTIME_PKGS)
    if for_setup:
        need.update(_SETUP_PKGS)
    missing: list[str] = []
    for mod, pip_name in need.items():
        try:
            importlib.import_module(mod)
        except Exception:  # noqa: BLE001
            if pip_name not in missing:
                missing.append(pip_name)
    return missing


def is_configured(token_path: str) -> bool:
    return bool(token_path) and os.path.isfile(token_path) and not missing_packages()


def _aware(dt: datetime) -> datetime:
    return dt.astimezone() if dt.tzinfo is None else dt


def _parse_google_time(obj: dict) -> tuple[datetime | None, bool]:
    if not isinstance(obj, dict):
        return None, False
    if obj.get("dateTime"):
        txt = str(obj["dateTime"]).replace("Z", "+00:00")
        try:
            d = datetime.fromisoformat(txt)
        except ValueError:
            return None, False
        return (d.astimezone().replace(tzinfo=None) if d.tzinfo else d), False
    if obj.get("date"):
        try:
            return datetime.strptime(obj["date"], "%Y-%m-%d"), True
        except ValueError:
            return None, False
    return None, False


def event_from_google(item: dict) -> CalEvent | None:
    start, all_day = _parse_google_time(item.get("start") or {})
    end, _ = _parse_google_time(item.get("end") or {})
    if start is None:
        return None
    if end is None:
        end = start
    attendees = [a.get("displayName") or a.get("email", "") for a in item.get("attendees") or [] if isinstance(a, dict)]
    return CalEvent(title=item.get("summary") or "(no title)", start=start, end=end, uid=str(item.get("id", "")),
                    location=item.get("location", "") or "", attendees=[a for a in attendees if a],
                    description=item.get("description", "") or "", all_day=all_day, source="google")


def event_to_google(ev: CalEvent) -> dict:
    body: dict = {"summary": ev.title}
    if ev.all_day:
        body["start"] = {"date": ev.start.strftime("%Y-%m-%d")}
        body["end"] = {"date": ev.end.strftime("%Y-%m-%d")}
    else:
        body["start"] = {"dateTime": _aware(ev.start).isoformat()}
        body["end"] = {"dateTime": _aware(ev.end).isoformat()}
    if ev.location:
        body["location"] = ev.location
    if ev.description:
        body["description"] = ev.description
    emails = [a for a in ev.attendees or [] if "@" in str(a)]
    if emails:
        body["attendees"] = [{"email": a} for a in emails]
    return body


def load_credentials(token_path: str):
    """The saved user credentials, refreshed (and re-saved) when expired. Raises when unusable."""
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    creds = Credentials.from_authorized_user_file(token_path, SCOPES)
    if not creds.valid:
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
            try:
                with open(token_path, "w", encoding="utf-8") as f:
                    f.write(creds.to_json())
            except OSError as e:
                logger.debug("could not re-save refreshed token: %s", e)
        else:
            raise RuntimeError("the Google token is no longer valid; run the calendar setup again")
    return creds


class GoogleCalendar:
    name = "Google Calendar"
    kind = "google"

    def __init__(self, token_path: str, calendar_id: str = "primary", service=None):
        self.token_path = token_path
        self.calendar_id = calendar_id
        self._service = service

    def service(self):
        if self._service is None:
            from googleapiclient.discovery import build
            creds = load_credentials(self.token_path)
            self._service = build("calendar", "v3", credentials=creds, cache_discovery=False)
        return self._service

    def list_events(self, start: datetime, end: datetime) -> list[CalEvent]:
        resp = self.service().events().list(
            calendarId=self.calendar_id, timeMin=_aware(start).isoformat(), timeMax=_aware(end).isoformat(),
            singleEvents=True, orderBy="startTime", maxResults=50).execute()
        out = []
        for item in (resp or {}).get("items", []) or []:
            if item.get("status") == "cancelled":
                continue
            ev = event_from_google(item)
            if ev is not None:
                out.append(ev)
        return sorted(out, key=lambda e: e.start)

    def add_event(self, ev: CalEvent) -> CalEvent:
        body = event_to_google(ev)
        created = self.service().events().insert(
            calendarId=self.calendar_id, body=body,
            sendUpdates="all" if body.get("attendees") else "none").execute()
        ev.uid = str((created or {}).get("id", ev.uid))
        ev.source = "google"
        return ev


def run_setup(credentials_path: str, token_path: str) -> str:
    """Installed-app OAuth flow: opens the browser, the user signs in, the token is saved. Returns a message."""
    missing = missing_packages(for_setup=True)
    if missing:
        return ("Google Calendar setup needs these Python packages: " + ", ".join(missing)
                + ". Install them with: pip install " + " ".join(missing))
    if not os.path.isfile(credentials_path):
        return ("No Google OAuth client file found at " + credentials_path + ". In Google Cloud Console, enable the "
                "Google Calendar API, create an OAuth client ID of type 'Desktop app', download its JSON and save it "
                "there, then run this setup again.")
    from google_auth_oauthlib.flow import InstalledAppFlow
    flow = InstalledAppFlow.from_client_secrets_file(credentials_path, SCOPES)
    creds = flow.run_local_server(port=0, open_browser=True)
    with open(token_path, "w", encoding="utf-8") as f:
        f.write(creds.to_json())
    return "Google Calendar is connected. Flexie will use it from now on."
