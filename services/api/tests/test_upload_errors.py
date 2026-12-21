import httpx
from docchat_api.main import create_app
from docchat_api.settings import ApiSettings
from httpx import ASGITransport, AsyncClient


async def test_upload_is_refused_when_storage_is_unavailable() -> None:
    settings = ApiSettings(
        dev_auth_enabled=True,
        database_url="postgresql+psycopg://unused:unused@127.0.0.1:1/unused",
        redis_url="redis://127.0.0.1:1/0",
        storage_url="http://127.0.0.1:1",
    )
    app = create_app(settings)
    transport = ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=transport, base_url="http://test") as client,
    ):
        response = await client.post(
            "/documents", headers={"X-User-Id": "a"}, files={"file": ("a.pdf", b"%PDF-1.7")}
        )
    assert response.status_code == httpx.codes.SERVICE_UNAVAILABLE
    assert response.json()["detail"]["code"] == "storage_unavailable"
