from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


class ClientRegistration(BaseModel):
    """Client metadata of the dynamic registration request (RFC 7591), unknown fields are ignored."""

    model_config = ConfigDict(extra="ignore")

    redirect_uris: list[str] = Field(min_length=1, max_length=10)
    client_name: Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)] | None = None
    grant_types: list[str] | None = None
    response_types: list[str] | None = None
    token_endpoint_auth_method: str | None = None


class ClientRegistrationResponse(BaseModel):
    client_id: str
    client_id_issued_at: int
    client_name: str | None
    redirect_uris: list[str]
    grant_types: list[str]
    response_types: list[str]
    token_endpoint_auth_method: str


class ConsentRequest(BaseModel):
    client_name: str | None
    "Name the app gave itself at registration, not verified"
    redirect_uri: str
    redirect_target: str
    "Where the user will be returned: a hostname, `localhost` for a loopback address or `<scheme>:` for an app scheme"
    scopes: list[str]
    expires_at: datetime


class RedirectTo(BaseModel):
    redirect_to: str
    "URL of the app to send the user to"


class ConnectedApp(BaseModel):
    id: str
    client_name: str | None
    scopes: list[str]
    created_at: datetime
    last_used_at: datetime
