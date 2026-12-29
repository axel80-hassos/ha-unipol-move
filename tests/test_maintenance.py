"""Il sito in manutenzione non deve sembrare una password sbagliata. Nessun contatto con UnipolMove."""
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.exceptions import ConfigEntryAuthFailed

from custom_components.unipol_move import api, config_flow, coordinator

MAINTENANCE = """<!DOCTYPE html>
<html lang="it"><head><meta charset="UTF-8">
<title>Sito in manutenzione - UnipolMove</title></head><body>Torneremo presto</body></html>"""
OTHER_HTML = "<html><head><title>UnipolMove</title></head></html>"


def response(text, status=200, ctype="text/html"):
    resp = SimpleNamespace(
        status=status, headers={"Content-Type": ctype}, text=AsyncMock(return_value=text),
        read=AsyncMock(return_value=text.encode()),
    )
    ctx = MagicMock()
    ctx.__aenter__ = AsyncMock(return_value=resp)
    ctx.__aexit__ = AsyncMock(return_value=False)
    return ctx


class TestMaintenance(IsolatedAsyncioTestCase):
    def setUp(self):
        self.session = MagicMock()
        self.session.cookie_jar.__iter__.side_effect = lambda: iter(self.cookies)
        self.cookies = []
        self.client = api.UnipolMoveApi(self.session, "test", "test", "CONTRACT")
        self.client._api_headers = AsyncMock(return_value={})
        self.client._report_headers = AsyncMock(return_value={})

    async def raised(self, coro):
        with self.assertRaises(api.UnipolMoveApiError) as ctx:
            await coro
        return ctx.exception

    async def test_login_maintenance_is_not_auth(self):
        self.session.post.return_value = response(MAINTENANCE)
        err = await self.raised(self.client.login())
        self.assertNotIsInstance(err, api.UnipolMoveAuthError)
        self.assertIn("manutenzione", str(err))
        self.assertFalse(self.client._logged_in)

    async def test_rejected_login_is_still_auth(self):
        for reply in (response("", 401), response("", 403), response("{}"), response(OTHER_HTML)):
            self.session.post.return_value = reply
            self.assertIsInstance(await self.raised(self.client.login()), api.UnipolMoveAuthError)

    async def test_good_login(self):
        self.cookies = [SimpleNamespace(key="MRHSession")]
        self.session.post.return_value = response("")
        await self.client.login()
        self.assertTrue(self.client._logged_in)

    async def test_every_endpoint(self):
        self.session.get.side_effect = lambda *a, **k: response(self.page)
        self.session.post.side_effect = lambda *a, **k: response(self.page)
        calls = (
            lambda: self.client._get_movements_page(1, 1, "ULTIMO_ANNO", "0"),
            self.client._get_invoices,
            lambda: self.client._post_report({}),
        )
        for call in calls:
            self.page = MAINTENANCE
            self.assertNotIsInstance(await self.raised(call()), api.UnipolMoveAuthError)
            self.page = OTHER_HTML
            self.assertIsInstance(await self.raised(call()), api.UnipolMoveAuthError)

    async def test_coordinator_keeps_data(self):
        self.session.post.return_value = response(MAINTENANCE)
        data = coordinator.UnipolMoveData()
        coord = SimpleNamespace(api=self.client, data=data, _load=None)
        coord._stale_or_fail = lambda err: coordinator.UnipolMoveCoordinator._stale_or_fail(coord, err)
        update = getattr(
            coordinator.UnipolMoveCoordinator, "_async_update_data_locked",
            coordinator.UnipolMoveCoordinator._async_update_data,
        )
        self.assertIs(await update(coord), data)
        self.assertTrue(data.stale)
        self.session.post.return_value = response("", 403)
        with self.assertRaises(ConfigEntryAuthFailed):
            await update(coord)

    async def test_config_flow_message(self):
        flow = config_flow.UnipolMoveConfigFlow()
        flow.hass = MagicMock()
        with patch.object(config_flow, "new_session", return_value=self.session):
            self.session.post.return_value = response(MAINTENANCE)
            self.assertEqual(await flow._validate("a", "b", "CONTRACT"), "cannot_connect")
            self.session.post.return_value = response("", 403)
            self.assertEqual(await flow._validate("a", "b", "CONTRACT"), "invalid_auth")
