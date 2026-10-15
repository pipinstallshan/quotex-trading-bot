import importlib.util
import os
import sys
import uuid


def _load_bot_config(tmp_env):
    root = os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(root, "bot_config.py")
    name = f"_bot_config_test_{uuid.uuid4().hex}"
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    old = dict(os.environ)
    try:
        os.environ.clear()
        os.environ.update(old)
        os.environ.update(tmp_env)
        assert spec and spec.loader
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.modules.pop(name, None)
        os.environ.clear()
        os.environ.update(old)


def test_risk_defaults_are_on():
    m = _load_bot_config({})
    assert m.RISK.daily_loss_limit == 10.0
    assert m.RISK.max_consecutive_losses == 6
    assert m.RISK.min_balance == 20.0


def test_risk_limits_can_be_disabled_with_zero_or_off():
    m0 = _load_bot_config({
        "BOT_DAILY_LOSS_LIMIT": "0",
        "BOT_MAX_CONSECUTIVE_LOSSES": "0",
        "BOT_MIN_BALANCE": "0",
    })
    assert m0.RISK.daily_loss_limit is None
    assert m0.RISK.max_consecutive_losses is None
    assert m0.RISK.min_balance is None

    moff = _load_bot_config({
        "BOT_DAILY_LOSS_LIMIT": "off",
        "BOT_MAX_CONSECUTIVE_LOSSES": "off",
        "BOT_MIN_BALANCE": "off",
    })
    assert moff.RISK.daily_loss_limit is None
    assert moff.RISK.max_consecutive_losses is None
    assert moff.RISK.min_balance is None


def test_risk_limits_env_override_values():
    m = _load_bot_config({
        "BOT_DAILY_LOSS_LIMIT": "12.5",
        "BOT_MAX_CONSECUTIVE_LOSSES": "9",
        "BOT_MIN_BALANCE": "33.0",
    })
    assert m.RISK.daily_loss_limit == 12.5
    assert m.RISK.max_consecutive_losses == 9
    assert m.RISK.min_balance == 33.0

