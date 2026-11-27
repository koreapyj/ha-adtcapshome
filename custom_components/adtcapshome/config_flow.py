from __future__ import annotations

from collections.abc import Mapping
import logging
import os
from typing import Any

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_PASSWORD, CONF_TOKEN
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
import voluptuous as vol

from . import resolve_archive_dir
from .api import AdtAuthError, AdtCapsHomeClient, AdtError
from .archive import TemplateError, validate_template
from .const import (
    CONF_ARCHIVE_ENABLED,
    CONF_ARCHIVE_MEDIA_DIR,
    CONF_ARCHIVE_RETENTION_DAYS,
    CONF_ARCHIVE_SUBPATH,
    CONF_ARCHIVE_TEMPLATE,
    CONF_SCAN_INTERVAL,
    CONF_USER_ID,
    DEFAULT_ARCHIVE_RETENTION_DAYS,
    DEFAULT_ARCHIVE_TEMPLATE,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
)
from .coordinator import AdtConfigEntry

_LOGGER = logging.getLogger(__name__)

_PASSWORD = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))
PASSWORD_SCHEMA = vol.Schema(
    {vol.Required(CONF_USER_ID): TextSelector(), vol.Required(CONF_PASSWORD): _PASSWORD}
)
REAUTH_PASSWORD_SCHEMA = vol.Schema({vol.Required(CONF_PASSWORD): _PASSWORD})
TOKEN_SCHEMA = vol.Schema({vol.Required(CONF_TOKEN): _PASSWORD})


class AdtConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def _async_login(
        self, errors: dict[str, str], *, user_id: str | None = None,
        password: str | None = None, token: str | None = None,
    ) -> dict[str, Any] | None:
        client = AdtCapsHomeClient(async_create_clientsession(self.hass), token)
        try:
            if token:
                info = await client.async_login()
            else:
                info = await client.async_login_password(user_id or "", password or "")
        except AdtAuthError as err:
            _LOGGER.debug("Login refused: %s", err)
            errors["base"] = "invalid_auth"
            return None
        except AdtError as err:
            _LOGGER.debug("Login failed: %s", err)
            errors["base"] = "cannot_connect"
            return None
        if not client.token or not info.get("user_id"):
            errors["base"] = "no_token"
            return None
        return {CONF_USER_ID: str(info["user_id"]), CONF_TOKEN: client.token}

    async def _async_finish(self, data: dict[str, Any]) -> ConfigFlowResult:
        await self.async_set_unique_id(data[CONF_USER_ID])
        if self.source == "reauth":
            self._abort_if_unique_id_mismatch(reason="wrong_account")
            return self.async_update_reload_and_abort(self._get_reauth_entry(), data=data)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(title=data[CONF_USER_ID], data=data)

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_show_menu(step_id="user", menu_options=["password", "token"])

    async def async_step_password(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        reauth = self.source == "reauth"
        if user_input is not None:
            user_id = (
                self._get_reauth_entry().data[CONF_USER_ID] if reauth else user_input[CONF_USER_ID]
            )
            data = await self._async_login(
                errors, user_id=user_id, password=user_input[CONF_PASSWORD]
            )
            if data is not None:
                return await self._async_finish(data)
        schema = REAUTH_PASSWORD_SCHEMA if reauth else PASSWORD_SCHEMA
        return self.async_show_form(
            step_id="password",
            data_schema=self.add_suggested_values_to_schema(
                schema, {k: v for k, v in (user_input or {}).items() if k != CONF_PASSWORD}
            ),
            errors=errors,
        )

    async def async_step_token(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            data = await self._async_login(errors, token=user_input[CONF_TOKEN].strip())
            if data is not None:
                return await self._async_finish(data)
        return self.async_show_form(step_id="token", data_schema=TOKEN_SCHEMA, errors=errors)

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return self.async_show_menu(
            step_id="reauth_confirm",
            menu_options=["password", "token"],
            description_placeholders={CONF_USER_ID: self._get_reauth_entry().data[CONF_USER_ID]},
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: AdtConfigEntry) -> AdtOptionsFlow:
        return AdtOptionsFlow()


class AdtOptionsFlow(OptionsFlow):
    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        media_dirs = list(self.hass.config.media_dirs)

        if user_input is not None:
            user_input[CONF_SCAN_INTERVAL] = int(user_input[CONF_SCAN_INTERVAL])
            user_input[CONF_ARCHIVE_RETENTION_DAYS] = int(user_input[CONF_ARCHIVE_RETENTION_DAYS])
            user_input[CONF_ARCHIVE_SUBPATH] = (user_input.get(CONF_ARCHIVE_SUBPATH) or "").strip()
            user_input[CONF_ARCHIVE_TEMPLATE] = (
                user_input.get(CONF_ARCHIVE_TEMPLATE) or DEFAULT_ARCHIVE_TEMPLATE
            ).strip()
            try:
                validate_template(user_input[CONF_ARCHIVE_TEMPLATE])
            except TemplateError:
                errors[CONF_ARCHIVE_TEMPLATE] = "invalid_template"
            if user_input.get(CONF_ARCHIVE_ENABLED):
                base = resolve_archive_dir(
                    self.hass,
                    user_input.get(CONF_ARCHIVE_MEDIA_DIR),
                    user_input[CONF_ARCHIVE_SUBPATH],
                )
                if base is None:
                    errors[CONF_ARCHIVE_SUBPATH] = "invalid_folder"
                elif not await self.hass.async_add_executor_job(
                    lambda: base.is_dir() and os.access(base, os.W_OK)
                ):
                    errors[CONF_ARCHIVE_SUBPATH] = "folder_not_writable"
            if not errors:
                return self.async_create_entry(data=user_input)

        schema = vol.Schema(
            {
                vol.Required(CONF_SCAN_INTERVAL, default=DEFAULT_SCAN_INTERVAL): NumberSelector(
                    NumberSelectorConfig(
                        min=MIN_SCAN_INTERVAL,
                        max=MAX_SCAN_INTERVAL,
                        step=1,
                        unit_of_measurement="s",
                        mode=NumberSelectorMode.BOX,
                    )
                ),
                vol.Required(CONF_ARCHIVE_ENABLED, default=False): BooleanSelector(),
                vol.Optional(
                    CONF_ARCHIVE_MEDIA_DIR, default=media_dirs[0] if media_dirs else ""
                ): SelectSelector(
                    SelectSelectorConfig(options=media_dirs, mode=SelectSelectorMode.DROPDOWN)
                ),
                vol.Optional(CONF_ARCHIVE_SUBPATH): TextSelector(),
                vol.Optional(CONF_ARCHIVE_TEMPLATE, default=DEFAULT_ARCHIVE_TEMPLATE): TextSelector(),
                vol.Required(
                    CONF_ARCHIVE_RETENTION_DAYS, default=DEFAULT_ARCHIVE_RETENTION_DAYS
                ): NumberSelector(
                    NumberSelectorConfig(
                        min=0, max=3650, step=1, unit_of_measurement="d", mode=NumberSelectorMode.BOX
                    )
                ),
            }
        )
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                schema, user_input or self.config_entry.options
            ),
            errors=errors,
        )
