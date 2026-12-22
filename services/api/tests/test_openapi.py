import json
from pathlib import Path

from docchat_api.main import create_app
from docchat_api.settings import ApiSettings

from .conftest import ISSUER

PUBLISHED = Path(__file__).parents[3] / "web" / "openapi.json"


def test_the_web_application_uses_the_current_schema() -> None:
    app = create_app(
        ApiSettings(
            database_url="postgresql+psycopg://unused:unused@127.0.0.1:1/unused",
            auth_issuer=ISSUER,
            auth_jwks_url="https://identity.example/keys",
        )
    )
    assert json.loads(PUBLISHED.read_text()) == app.openapi(), (
        "Run `uv run python -m docchat_api.openapi > web/openapi.json` "
        "and `npm run api:types` in web/"
    )


def test_streams_name_the_type_of_each_event() -> None:
    schema = json.loads(PUBLISHED.read_text())
    frames = schema["components"]["schemas"]["AnswerStreamEvent"]["oneOf"]
    claim = next(frame for frame in frames if frame["properties"]["event"]["const"] == "claim")
    assert claim["properties"]["data"] == {"$ref": "#/components/schemas/ClaimEvent"}
