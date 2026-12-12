"""Closed grants and opaque credentials. Actor binding is stored on the key, never in a scope."""

import re
from datetime import datetime
from enum import StrEnum
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field


class ApiScope(StrEnum):
    READ_USERS = "accounts/read-users"
    EXPORT_USERS = "accounts/export-users"
    ISSUE_SPORT_TOKEN = "accounts/issue-sport-token"
    IMPORT_SCHEDULE = "schedule/import-schedule"
    SCHEDULE_AI_TOOLS = "schedule/ai-tools"
    SCHEDULE_ASSISTANT_S2S = "schedule-assistant/s2s"
    SCHEDULE_ASSISTANT_AI_TOOLS = "schedule-assistant/ai-tools"
    ROOM_BOOKING_S2S = "room-booking/s2s"
    ROOM_BOOKING_BOOK_FOR_USER = "room-booking/book-for-user"
    ROOM_BOOKING_AI_TOOLS = "room-booking/ai-tools"
    EVENTS_S2S = "events/s2s"
    EVENTS_AI_TOOLS = "events/ai-tools"
    CLUBS_S2S = "clubs/s2s"
    CLUBS_AI_TOOLS = "clubs/ai-tools"
    MAPS_AI_TOOLS = "maps/ai-tools"
    MUSIC_ROOM_S2S = "music-room/s2s"
    MUSIC_ROOM_BOT = "music-room/bot"
    MUSIC_ROOM_AI_TOOLS = "music-room/ai-tools"
    MUSIC_ROOM_BOT_S2S = "music-room-bot/s2s"
    PRINTERS_BOT = "printers/bot"
    WHEN2MEET_AI_TOOLS = "when2meet/ai-tools"


class ApiKeyKind(StrEnum):
    SERVICE = "svc"
    DEVELOPMENT = "svc_dev"
    ROOM_TV = "tv"


class KeyExpiration(StrEnum):
    AUTO = "auto"
    THREE_MONTHS = "in-3-month"


def validate_subject(value: str) -> str:
    if re.fullmatch(r"[0-9A-Fa-f]{24}", value):
        raise ValueError("An audit label must not be a user ID")
    return value


Subject = Annotated[
    str, Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._:/-]+$"), AfterValidator(validate_subject)
]


class ServiceKeyInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sub: Subject
    scopes: list[ApiScope] = Field(min_length=1)
    expiration: KeyExpiration = KeyExpiration.AUTO


class DevelopmentKeyInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sub: Subject
    scopes: list[ApiScope] = Field(min_length=1)
    expires_at: datetime


class KeyView(BaseModel):
    id: str
    kind: ApiKeyKind
    sub: str
    act_sub: str | None
    scopes: list[ApiScope]
    issued_by: str
    created_at: datetime
    expires_at: datetime
    revoked_at: datetime | None = None
    last_used_at: datetime | None = None
    room_id: str | None = None


class IssuedKey(BaseModel):
    api_key: str
    key: KeyView
