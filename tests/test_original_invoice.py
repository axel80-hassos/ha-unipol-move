"""Regression tests for the original invoice, without contacting UnipolMove."""
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.components.http.const import KEY_HASS_USER
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers.http import KEY_HASS

from custom_components.unipol_move import api, pdf_view

PDF = b"%PDF-1.4\nexample\n%%EOF"


def response(status=200, chunks=(PDF,)):
    async def stream(_size):
        for chunk in chunks:
            yield chunk

    resp = SimpleNamespace(status=status, content=SimpleNamespace(iter_chunked=stream))
    ctx = MagicMock()
    ctx.__aenter__ = AsyncMock(return_value=resp)
    ctx.__aexit__ = AsyncMock(return_value=False)
    return ctx


class TestInvoiceApi(IsolatedAsyncioTestCase):
    def setUp(self):
        self.session = MagicMock()
        self.client = api.UnipolMoveApi(self.session, "test", "test", "CONTRACT")
        self.client._logged_in = True
        self.client._report_headers = AsyncMock(return_value={"Content-Type": "application/json"})
        self.client.login = AsyncMock()

    async def test_original_pdf(self):
        self.session.get.return_value = response()
        self.assertEqual(await self.client.get_invoice_pdf("document"), PDF)
        args, kwargs = self.session.get.call_args
        self.assertTrue(args[0].endswith("/CONTRACT/fatture/id/document"))
        self.assertFalse(kwargs["allow_redirects"])
        self.assertNotIn("Content-Type", kwargs["headers"])
        self.client.login.assert_not_awaited()

    async def test_relogin(self):
        self.session.get.side_effect = [response(401), response()]
        self.assertEqual(await self.client.get_invoice_pdf("document"), PDF)
        self.client.login.assert_awaited_once()

    async def test_non_pdf_redirect_and_size(self):
        for reply in [response(302), response(chunks=(b"not a PDF",))]:
            self.session.get.return_value = reply
            with self.assertRaises(api.UnipolMoveApiError):
                await self.client.get_invoice_pdf("document")
        self.session.get.return_value = response(chunks=(PDF, PDF))
        with patch.object(api, "MAX_INVOICE_PDF_BYTES", len(PDF)):
            with self.assertRaises(api.UnipolMoveApiError):
                await self.client.get_invoice_pdf("document")

    async def test_invalid_identifier(self):
        for invalid in ["", ".", "..", None]:
            with self.assertRaises(api.UnipolMoveApiError):
                await self.client.get_invoice_pdf(invalid)
        self.session.get.assert_not_called()


class TestInvoiceView(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.entity = "sensor.renamed_invoice_history"
        self.download = AsyncMock(return_value=PDF)
        coord = SimpleNamespace(
            data=SimpleNamespace(official=[{"numero": "123", "id_documento": "doc"}]),
            api=SimpleNamespace(get_invoice_pdf=self.download),
        )
        self.entry = SimpleNamespace(domain="unipol_move", state=ConfigEntryState.LOADED,
                                     unique_id="account", runtime_data=coord)
        self.hass = SimpleNamespace(config_entries=SimpleNamespace(async_get_entry=MagicMock(return_value=self.entry)))
        self.registered = SimpleNamespace(platform="unipol_move", config_entry_id="entry",
                                          unique_id="account_storico_fatture")
        registry = SimpleNamespace(async_get=MagicMock(return_value=self.registered))
        self.registry = patch.object(pdf_view.er, "async_get", return_value=registry)
        self.registry.start()
        self.addCleanup(self.registry.stop)
        self.user = SimpleNamespace(is_active=True, permissions=SimpleNamespace(check_entity=MagicMock(return_value=True)))
        self.request = MagicMock()
        self.request.app = {KEY_HASS: self.hass}
        self.request.get.return_value = self.user
        self.view = pdf_view.UnipolMoveInvoiceView()

    async def test_can_download_without_movements(self):
        resp = await self.view.get(self.request, self.entity, "123")
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.body, PDF)
        self.assertIn("attachment", resp.headers["Content-Disposition"])
        self.user.permissions.check_entity.assert_called_once_with(self.entity, POLICY_READ)
        self.download.assert_awaited_once_with("doc")

    async def test_denied_and_unknown(self):
        self.user.permissions.check_entity.return_value = False
        self.assertEqual((await self.view.get(self.request, self.entity, "123")).status, 403)
        self.user.permissions.check_entity.return_value = True
        self.assertEqual((await self.view.get(self.request, self.entity, "999")).status, 404)
        self.registered.unique_id = "other_storico_fatture"
        self.assertEqual((await self.view.get(self.request, self.entity, "123")).status, 404)
        self.download.assert_not_awaited()

    async def test_missing_document_and_portal_error(self):
        self.download.side_effect = api.UnipolMoveApiError("private upstream message")
        resp = await self.view.get(self.request, self.entity, "123")
        self.assertEqual(resp.status, 502)
        self.assertNotIn("private", resp.text)
        self.entry.runtime_data.data.official[0]["id_documento"] = None
        self.assertEqual((await self.view.get(self.request, self.entity, "123")).status, 404)
