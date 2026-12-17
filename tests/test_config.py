from truthlint.config import load_config


def test_invalid_value_names_key_and_value(tmp_path):
    (tmp_path / ".truthlint.toml").write_text('min_severity = "hgh"')

    error = load_config(tmp_path)[2]

    assert "min_severity" in error  # which setting was wrong?
    assert "hgh" in error  # what did the user type?


def test_wrong_type_names_key_and_value(tmp_path):
    (tmp_path / ".truthlint.toml").write_text('disable = "TL101"')

    error = load_config(tmp_path)[2]

    assert "disable" in error
    assert "'TL101'" in error
