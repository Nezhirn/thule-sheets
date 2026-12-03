import uuid

import httpx

from tests.conftest import personal_workspace, register


async def test_default_workspace(client: httpx.AsyncClient) -> None:
    await register(client, "default@example.com")
    workspaces = (await client.get("/api/workspaces")).json()
    work = next(w for w in workspaces if not w["is_personal"])
    assert all(w["is_default"] is False for w in workspaces)

    response = await client.put("/api/workspaces/default", json={"workspace_id": work["id"]})
    assert response.status_code == 200
    assert response.json()["workspace_id"] == work["id"]

    workspaces = (await client.get("/api/workspaces")).json()
    assert [w["id"] for w in workspaces if w["is_default"]] == [work["id"]]

    cleared = await client.put("/api/workspaces/default", json={"workspace_id": None})
    assert cleared.status_code == 200
    assert cleared.json()["workspace_id"] is None
    assert all(w["is_default"] is False for w in (await client.get("/api/workspaces")).json())


async def test_default_workspace_requires_membership(client: httpx.AsyncClient) -> None:
    await register(client, "owner@example.com")
    personal = await personal_workspace(client)
    other = await client.put("/api/workspaces/default", json={"workspace_id": personal})
    assert other.status_code == 200

    await client.post("/api/auth/logout")
    await register(client, "stranger@example.com")
    response = await client.put(
        "/api/workspaces/default", json={"workspace_id": str(uuid.uuid4())}
    )
    assert response.status_code == 404
    response = await client.put("/api/workspaces/default", json={"workspace_id": personal})
    assert response.status_code == 404
