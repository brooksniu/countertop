from countertop.main import units


def test_services_use_a_full_path(tmp_path, monkeypatch):
    program = tmp_path / "my env/countertop"
    program.parent.mkdir()
    program.write_text("#!/bin/sh\n")
    program.chmod(0o755)
    monkeypatch.chdir(tmp_path)
    for text in units("my env/countertop").values():
        assert f'ExecStart="{program}" ' in text


def test_services_never_stop_trying():
    for text in units("countertop").values():
        unit, service = text.split("[Service]")
        assert "StartLimitIntervalSec=0" in unit and "Restart=always" in service
