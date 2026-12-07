import httpx

from app.main import app
from tests.conftest import personal_workspace, register


async def test_personal_workspace_owner_can_rename_and_delete(client: httpx.AsyncClient) -> None:
    await register(client, "owner@example.com")
    workspace_id = await personal_workspace(client)
    path = f"/api/workspaces/{workspace_id}"
    renamed = await client.patch(path, json={"name": "Архив", "icon": "folder"})
    assert renamed.status_code == 200
    assert renamed.json()["name"] == "Архив"
    assert renamed.json()["icon"] == "folder"
    assert renamed.json()["is_personal"]

    book = await client.post(
        "/api/workbooks",
        json={"workspace_id": workspace_id, "title": "Частная таблица", "template": "blank"},
    )
    assert book.status_code == 201
    book_id = book.json()["id"]

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url=client.base_url) as other:
        await register(other, "other@example.com")
        assert (await other.patch(path, json={"name": "Чужое имя"})).status_code == 404
        assert (await other.delete(path)).status_code == 404

    assert (await client.delete(path)).status_code == 204
    remaining = (await client.get("/api/workspaces")).json()
    assert [workspace["name"] for workspace in remaining] == ["Работа"]
    assert (await client.get(f"/api/workbooks/{book_id}")).status_code == 404
