import logging

import pytest
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)

from custom_components.pesc import const

from .conftest import (
    API_URL,
    AUTH,
    AUTH_URL,
    BASE_URL,
    TRANSACTION_ID,
    calls,
    mock_2fa_required,
    mock_data,
)

SITE_CONFIG = {
    "users": {
        "authentication": {
            "type": {"available": ["EMAIL", "PHONE"], "default": "PHONE"}
        }
    }
}


def _progress_context(hass: HomeAssistant) -> str:
    return str([flow["context"] for flow in hass.config_entries.flow.async_progress()])


NEW_AUTH = {"auth": "auth-2", "access": "access-2", "verified": "verified-2"}


async def _start_user_flow(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker):
    aioclient_mock.get(f"{BASE_URL}/config.json", json=SITE_CONFIG)
    result = await hass.config_entries.flow.async_init(
        const.DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"login_type": "phone"}
    )
    assert result["step_id"] == "auth"

    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"phone": "+70000000000", "password": "secret"}
    )


async def test_user_flow_sms(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    mock_2fa_required(aioclient_mock, ["EMAIL", "PHONE", "FLASHCALL"])
    mock_data(aioclient_mock)
    aioclient_mock.post(
        f"{API_URL}/v7/users/{TRANSACTION_ID}/phone/check/confirmation/send",
        text="+7 (***) ***-00-00",
    )
    aioclient_mock.post(
        f"{API_URL}/v7/users/{TRANSACTION_ID}/phone/check/verification", json=NEW_AUTH
    )

    result = await _start_user_flow(hass, aioclient_mock)
    assert result["step_id"] == "send_code"
    assert "secret" not in _progress_context(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"verify_type": "phone"}
    )
    assert result["step_id"] == "verify_code"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"verify_code": "123 45"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][const.CONF_AUTH] == NEW_AUTH
    assert result["data"][const.CONF_PASSWORD] == "secret"

    verify_url = f"{API_URL}/v7/users/{TRANSACTION_ID}/phone/check/verification"
    assert calls(aioclient_mock, "POST", verify_url)[0][2] == {"code": "12345"}

    headers = calls(aioclient_mock, "POST", AUTH_URL)[0][3]
    assert headers["withTotp"] == "true"


async def test_user_flow_totp(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    mock_2fa_required(aioclient_mock, ["EMAIL", "PHONE", "FLASHCALL", "TOTP"])
    mock_data(aioclient_mock)
    aioclient_mock.post(f"{API_URL}/v1/dfa/{TRANSACTION_ID}/totp/verify", json=NEW_AUTH)

    result = await _start_user_flow(hass, aioclient_mock)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"verify_type": "totp"}
    )
    assert result["step_id"] == "totp_code"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"totp_code": "12"}
    )
    assert result["errors"] == {"totp_code": "invalid_totp"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"totp_code": "123 456"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][const.CONF_AUTH] == NEW_AUTH
    totp_url = f"{API_URL}/v1/dfa/{TRANSACTION_ID}/totp/verify"
    assert calls(aioclient_mock, "POST", totp_url)[0][2] == {"code": "123456"}


async def test_user_flow_unsupported_types(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    mock_2fa_required(aioclient_mock, ["PIGEON"])

    result = await _start_user_flow(hass, aioclient_mock)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unsupported_verify_types"


@pytest.mark.parametrize(
    ("login_type", "username"),
    [("phone", " "), ("phone", "123"), ("email", "abc")],
)
async def test_auth_invalid_username_shows_error(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    login_type: str,
    username: str,
) -> None:
    aioclient_mock.get(f"{BASE_URL}/config.json", json=SITE_CONFIG)
    result = await hass.config_entries.flow.async_init(
        const.DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"login_type": login_type}
    )
    assert result["step_id"] == "auth"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {login_type: username, "password": "secret"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "auth"
    assert result["errors"] == {login_type: "invalid_username"}


async def test_totp_profile_error_not_invalid_code(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    mock_2fa_required(aioclient_mock, ["TOTP"])
    aioclient_mock.post(f"{API_URL}/v1/dfa/{TRANSACTION_ID}/totp/verify", json=NEW_AUTH)
    aioclient_mock.get(
        f"{API_URL}/v6/users/current",
        status=400,
        json={"code": "1024", "message": "Профиль недоступен", "cause": ""},
    )

    result = await _start_user_flow(hass, aioclient_mock)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"verify_type": "totp"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"totp_code": "123456"}
    )

    assert "totp_code" not in result["errors"]
    assert result["errors"]["base"].startswith("Профиль недоступен")


async def test_reauth_relogin_keeps_verified(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
    setup_calls: list,
) -> None:
    caplog.set_level(logging.DEBUG, logger="custom_components.pesc")
    config_entry.add_to_hass(hass)
    mock_data(aioclient_mock)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    aioclient_mock.post(AUTH_URL, json={"auth": "auth-2", "access": "access-2"})

    result = await config_entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"password": "new-secret"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert config_entry.data[const.CONF_AUTH] == {
        "auth": "auth-2",
        "access": "access-2",
        "verified": AUTH["verified"],
    }
    assert config_entry.data[const.CONF_PASSWORD] == "new-secret"
    assert AUTH["verified"] not in caplog.text
    assert "new-secret" not in caplog.text
    assert "auth-2" not in caplog.text
    assert len(setup_calls) == 2
    assert "update listener" not in caplog.text

    headers = calls(aioclient_mock, "POST", AUTH_URL)[0][3]
    assert headers["Auth-verification"] == AUTH["verified"]


async def test_reauth_second_factor(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    config_entry: MockConfigEntry,
) -> None:
    config_entry.add_to_hass(hass)
    mock_data(aioclient_mock)
    mock_2fa_required(aioclient_mock, ["EMAIL", "PHONE", "FLASHCALL"])
    aioclient_mock.post(
        f"{API_URL}/v7/users/{TRANSACTION_ID}/phone/check/confirmation/send",
        text="+7 (***) ***-00-00",
    )
    aioclient_mock.post(
        f"{API_URL}/v7/users/{TRANSACTION_ID}/phone/check/verification", json=NEW_AUTH
    )

    result = await config_entry.start_reauth_flow(hass)
    assert "secret" not in _progress_context(hass)
    assert AUTH["verified"] not in _progress_context(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"password": "secret"}
    )
    assert result["step_id"] == "send_code"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"verify_type": "phone"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"verify_code": "12345"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert config_entry.data[const.CONF_AUTH] == NEW_AUTH


async def test_reauth_falls_back_to_login(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    config_entry: MockConfigEntry,
) -> None:
    config_entry.add_to_hass(hass)
    mock_data(aioclient_mock)
    aioclient_mock.post(
        f"{API_URL}/v7/users/{TRANSACTION_ID}/phone/check/confirmation/send",
        text="+7 (***) ***-00-00",
    )
    aioclient_mock.post(
        f"{API_URL}/v7/users/{TRANSACTION_ID}/phone/check/verification", json=NEW_AUTH
    )
    responses = [
        AiohttpClientMockResponse(
            "post",
            AUTH_URL,
            status=403,
            json={"code": "3", "message": "Неверный логин/пароль", "cause": ""},
        ),
        AiohttpClientMockResponse(
            "post",
            AUTH_URL,
            status=424,
            json={"transactionId": TRANSACTION_ID, "types": ["PHONE"]},
        ),
    ]

    async def auth_side_effect(method, url, data):
        return responses.pop(0)

    aioclient_mock.post(AUTH_URL, side_effect=auth_side_effect)

    result = await config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"password": "secret"}
    )
    assert result["step_id"] == "send_code"
    assert len(calls(aioclient_mock, "POST", AUTH_URL)) == 2

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"verify_type": "phone"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"verify_code": "12345"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert config_entry.data[const.CONF_AUTH] == NEW_AUTH


async def test_totp_rejected_by_server(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    mock_2fa_required(aioclient_mock, ["TOTP"])
    aioclient_mock.post(
        f"{API_URL}/v1/dfa/{TRANSACTION_ID}/totp/verify",
        status=400,
        json={"code": "1024", "message": "Неправильный код", "cause": ""},
    )

    result = await _start_user_flow(hass, aioclient_mock)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"verify_type": "totp"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"totp_code": "123456"}
    )

    assert result["errors"] == {"totp_code": "invalid_totp"}


async def test_reauth_wrong_password(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    config_entry: MockConfigEntry,
) -> None:
    config_entry.add_to_hass(hass)
    aioclient_mock.post(
        AUTH_URL,
        status=403,
        json={"code": "3", "message": "Неверный логин/пароль", "cause": ""},
    )

    result = await config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"password": "wrong"}
    )

    assert result["errors"]["base"].startswith("Неверный логин/пароль")
