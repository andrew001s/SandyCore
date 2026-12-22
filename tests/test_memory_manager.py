import unittest
from unittest.mock import patch, MagicMock
from app.services import long_memory as mem


class Manager(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.user = MagicMock(user_id="manager")
        self.disk = {
            "manager": [dict(category="creator", key="juego", text="Juego Zelda")]
        }
        mem._cache.clear()
        self.addCleanup(mem._cache.clear)
        self.enterContext(patch.object(mem.billing, "configured", return_value=False))
        self.enterContext(
            patch.object(
                mem.store,
                "read",
                side_effect=lambda owner: (1, self.disk.get(owner, [])),
            )
        )

        async def write(owner, rev, rows):
            self.disk[owner] = rows
            return True

        self.enterContext(patch.object(mem.store, "write", write))

    async def test_01_legacy(self):
        first = (await mem.entries("manager"))[0]["id"]
        mem._cache.clear()
        self.assertTrue(first)
        self.assertEqual(first, (await mem.entries("manager"))[0]["id"])

    async def test_02_new(self):
        await mem.save(
            "other", {"long_memory": {"enabled": True}}, [("voice", "Mi juego es Halo")]
        )
        self.assertIs(self.disk["other"][0]["active"], True)

    async def test_03_list(self):
        from app.controllers.http import gemini_router as api

        rows = await api.list_memories(self.user)
        self.assertEqual(rows[0]["text"], "Juego Zelda")
        self.assertNotIn("key", rows[0])
        self.assertTrue(rows[0]["active"])

    async def test_04_foreign(self):
        from fastapi import HTTPException
        from app.controllers.http import gemini_router as api

        entry = (await api.list_memories(self.user))[0]
        with self.assertRaises(HTTPException) as error:
            await api.update_memory(
                entry["id"],
                api.MemoryChange(text="Juego Halo"),
                MagicMock(user_id="other"),
            )
        self.assertEqual(error.exception.status_code, 404)
        self.assertEqual(self.disk["manager"][0]["text"], "Juego Zelda")

    async def test_05_edit(self):
        from app.controllers.http import gemini_router as api

        entry = (await api.list_memories(self.user))[0]
        await api.update_memory(
            entry["id"], api.MemoryChange(text=" Juego Halo "), self.user
        )
        self.assertEqual(self.disk["manager"][0]["text"], "Juego Halo")

    async def test_06_invalid(self):
        from app.controllers.http import gemini_router as api
        from fastapi import HTTPException

        entry = (await api.list_memories(self.user))[0]
        for text in ("   ", "x" * 181, "mi contraseña es test"):
            with self.assertRaises(HTTPException) as error:
                await api.update_memory(
                    entry["id"], api.MemoryChange(text=text), self.user
                )
            self.assertEqual(error.exception.status_code, 422)

    async def test_07_switch(self):
        from app.controllers.http import gemini_router as api

        entry = (await api.list_memories(self.user))[0]
        for state in (False, True):
            await api.update_memory(
                entry["id"], api.MemoryChange(active=state), self.user
            )
            self.assertIs(self.disk["manager"][0]["active"], state)
            self.assertEqual(self.disk["manager"][0]["text"], entry["text"])

    async def test_08_context(self):
        self.disk["manager"][0]["active"] = False
        self.assertEqual(
            await mem.context("manager", {"long_memory": {"enabled": True}}, "juego"),
            "",
        )

    async def test_09_learning(self):
        self.disk["manager"][0]["active"] = False
        await mem.save(
            "manager",
            {"long_memory": {"enabled": True}},
            [("voice", "Mi juego es Halo")],
        )
        self.assertFalse(self.disk["manager"][0]["active"])
        self.assertEqual(self.disk["manager"][0]["text"], "Juego Zelda")

    async def test_10_delete(self):
        from app.controllers.http import gemini_router as api

        self.disk["manager"].append(
            dict(category="creator", key="color", text="Color azul")
        )
        entry = (await api.list_memories(self.user))[0]
        await api.delete_memory(entry["id"], self.user)
        self.assertEqual([r["text"] for r in self.disk["manager"]], ["Color azul"])

    async def test_11_freed(self):
        from app.controllers.http import gemini_router as api

        entry = (await api.list_memories(self.user))[0]
        result = await api.delete_memory(entry["id"], self.user)
        self.assertEqual(result["count"], 0)

    async def test_12_retained(self):
        from app.controllers.http import gemini_router as api

        entry = (await api.list_memories(self.user))[0]
        result = await api.update_memory(
            entry["id"], api.MemoryChange(active=False), self.user
        )
        self.assertEqual(result["count"], 1)

    async def test_13_shared(self):
        from app.controllers.http import gemini_router as api

        entry = (await api.list_memories(self.user))[0]
        await api.update_memory(
            entry["id"], api.MemoryChange(text="Juego Halo"), self.user
        )
        for name in ("Leo", "Sol"):
            settings = {
                "long_memory": {"enabled": True},
                "persona_profile": {"name": name},
            }
            self.assertIn("Juego Halo", await mem.context("manager", settings, "juego"))

    async def test_14_plans(self):
        from fastapi import FastAPI
        from httpx import ASGITransport, AsyncClient
        from app.controllers.http import gemini_router as api

        app = FastAPI()
        app.include_router(api.router)
        app.dependency_overrides[api.verify_clerk_session] = lambda: self.user
        path = "/ai/memory/permanent"
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            for plan, limit in (("free", 50), ("plus", 500)):
                self.user.user_id = plan
                self.disk[plan] = [
                    dict(category="creator", key=str(i), text="Juego Zelda")
                    for i in range(limit)
                ]
                with patch.object(
                    mem.billing, "configured", return_value=True
                ), patch.object(
                    mem.billing, "rpc", return_value={"watermark_free": plan == "plus"}
                ):
                    self.assertEqual((await client.get(path)).json()["plan"], plan)
                    rows = (await client.get(path + "/entries")).json()
                    self.assertEqual(len(rows), limit)
                    url = path + "/entries/" + rows[-1]["id"]
                    self.assertEqual(
                        (await client.patch(url, json={"active": False})).json()[
                            "count"
                        ],
                        limit,
                    )
                    self.assertEqual(
                        (await client.delete(url)).json()["count"], limit - 1
                    )
                    self.assertEqual(
                        (await client.get(path)).json()["count"], limit - 1
                    )
