import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from homenas import apps as apps_mod


def test_apps_catalog_and_allowlisted_downloads(tmp_path, monkeypatch):
    fin_dir = tmp_path / "fin"
    (fin_dir / "apk").mkdir(parents=True)
    (fin_dir / "release.json").write_text(json.dumps({
        "applicationId": "com.relos.personalfinance",
        "versionCode": 112,
        "versionName": "0.16.37",
        "sizeBytes": 4,
        "sha256": "deadbeef",
    }), encoding="utf-8")
    (fin_dir / "apk" / "android-fin-app-112-deadbeef.apk").write_bytes(b"APK1")

    sf_dir = tmp_path / "seafile"
    sf_dir.mkdir()
    (sf_dir / "release.json").write_text(json.dumps({
        "packageName": "com.seafile.seadroid2",
        "versionCode": 476,
        "versionName": "4.0.32",
        "bytes": 4,
        "sha256": "cafebabe",
    }), encoding="utf-8")
    (sf_dir / "seafile-476.apk").write_bytes(b"APK2")

    ppt_dir = tmp_path / "aippt"
    (ppt_dir / "downloads").mkdir(parents=True)
    (ppt_dir / "package.json").write_text(json.dumps({"name": "ai-ppt-agent", "version": "0.1.0"}), encoding="utf-8")
    (ppt_dir / "downloads" / "app-release.apk").write_bytes(b"APK3")

    monkeypatch.setattr(apps_mod, "FIN_DIR", fin_dir)
    monkeypatch.setattr(apps_mod, "SEAFILE_UPDATES_DIR", sf_dir)
    monkeypatch.setattr(apps_mod, "AIPPT_DIR", ppt_dir)

    catalog = apps_mod.list_apps()
    by_id = {item["id"]: item for item in catalog["apps"]}
    assert by_id["fin"]["version"] == "v0.16.37 (build 112)"
    assert by_id["seafile"]["version"] == "v4.0.32 (build 476)"
    assert by_id["aippt"]["version"] == "v0.1.0"
    assert apps_mod.resolve_download("fin-android")[1] == "local-ledger-0.16.37.apk"
    assert apps_mod.resolve_download("seafile-android")[1] == "seafile-android-4.0.32.apk"
    assert apps_mod.resolve_download("aippt-android")[1] == "aippt-0.1.0.apk"
    assert apps_mod.resolve_download("../etc/passwd") is None
