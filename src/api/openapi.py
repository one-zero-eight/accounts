"""Document Accounts credentials from the same dependencies that check them."""

from fastapi import FastAPI
from fastapi.routing import APIRoute, iter_route_contexts

from src.api.dependencies import _get_admin_dep, _get_uid_from_session, session_scheme
from src.modules.tokens.dependencies import Accept, current_user_id
from src.modules.tokens.gateway import development_token


def accepted_credentials(route) -> list[str]:
    if route.endpoint is development_token:
        return ["Session", "DevelopmentKey"]
    pending = [route.dependant]
    while pending:
        dep = pending.pop()
        if isinstance(dep.call, Accept):
            return dep.call.options
        if dep.call is _get_admin_dep:
            return ["AdminSession"]
        if dep.call is current_user_id:
            return ["Session", "LegacyUserJWT"]
        if dep.call is _get_uid_from_session or dep.call is session_scheme:
            return ["Session"]
        pending.extend(dep.dependencies)
    return []


def configure_auth_schema(app: FastAPI) -> None:
    original = app.openapi

    def openapi():
        if app.openapi_schema is not None:
            return app.openapi_schema
        schema = original()
        for route in iter_route_contexts(app.routes):
            if not isinstance(route.original_route, APIRoute) or not route.include_in_schema:
                continue
            options = accepted_credentials(route)
            if not options:
                continue
            for method in route.methods or ():
                operation = schema["paths"][route.path_format][method.lower()]
                operation["x-accepts"] = options
                if "Session" not in options and "AdminSession" not in options:
                    operation["security"] = [{"Bearer": []}]
        return schema

    app.openapi = openapi
