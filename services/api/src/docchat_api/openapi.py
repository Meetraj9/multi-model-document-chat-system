import json
import sys
from collections.abc import Mapping
from typing import Any

from docchat_core.events import ANSWER_EVENTS, INGESTION_EVENTS
from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi
from pydantic import BaseModel
from pydantic.json_schema import JsonSchemaMode, models_json_schema

_REF = "#/components/schemas/{model}"
_STREAMS = {
    "/documents/{document_id}/events": ("DocumentStreamEvent", INGESTION_EVENTS),
    "/conversations/{conversation_id}/messages/{message_id}/events": (
        "AnswerStreamEvent",
        ANSWER_EVENTS,
    ),
}


def _frame(name: str, model: type[BaseModel]) -> dict[str, Any]:
    return {
        "type": "object",
        "required": ["event", "data"],
        "properties": {
            "event": {"const": name},
            "id": {"type": "string"},
            "data": {"$ref": _REF.format(model=model.__name__)},
        },
    }


def _stream(events: Mapping[str, type[BaseModel]]) -> dict[str, Any]:
    return {"oneOf": [_frame(name, model) for name, model in events.items()]}


def describe(app: FastAPI) -> dict[str, Any]:
    """The API's schema, with the events each stream sends: `event` names the type of `data`."""
    if app.openapi_schema:
        return app.openapi_schema
    schema = get_openapi(title=app.title, version=app.version, routes=app.routes)
    models: list[tuple[type[BaseModel], JsonSchemaMode]] = [
        (model, "serialization") for _, events in _STREAMS.values() for model in events.values()
    ]
    _, definitions = models_json_schema(models, ref_template=_REF)
    components: dict[str, Any] = schema["components"]["schemas"]
    for name, definition in definitions.get("$defs", {}).items():
        components.setdefault(name, definition)
    for path, (name, events) in _STREAMS.items():
        components[name] = _stream(events)
        content = schema["paths"][path]["get"]["responses"]["200"]["content"]
        content["text/event-stream"]["itemSchema"] = {"$ref": _REF.format(model=name)}
    app.openapi_schema = schema
    return schema


def main() -> None:
    from docchat_api.main import create_app  # main imports this module

    json.dump(create_app().openapi(), sys.stdout, indent=2)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
