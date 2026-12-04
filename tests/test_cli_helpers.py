from pydmp.cli import _config, _render


def test_fmt_ddmmyy_valid_and_invalid() -> None:
    assert _render._fmt_ddmmyy("010125") == "01 Jan 2025"
    assert _render._fmt_ddmmyy("000000") == ""
    assert _render._fmt_ddmmyy(None) == ""
    assert _render._fmt_ddmmyy("bad") == ""


def test_normalize_config_shapes() -> None:
    # panel mapping
    raw = {"panel": {"host": "h", "account": "1", "remote_key": "SECRETKEY", "port": "", "timeout": 5}}
    cfg = _config._normalize_config(raw)
    assert cfg is not None
    assert cfg.port > 0
    assert "SECRETKEY" not in repr(cfg)

    # top-level mapping
    raw2 = {"host": "h", "account": "1", "remote_key": "SECRETKEY"}
    cfg2 = _config._normalize_config(raw2)
    assert cfg2 is not None
    assert cfg2.host == "h"
    assert "SECRETKEY" not in repr(cfg2)

    # list shape
    raw3 = [raw2]
    cfg3 = _config._normalize_config(raw3)
    assert cfg3 is not None
    assert cfg3.account == "1"
    assert "SECRETKEY" not in repr(cfg3)
