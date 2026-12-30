import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from homenas.updates import (
    apply_mihomo_update,
    check_updates,
    is_newer_version,
    rollback_mihomo_update,
    select_mihomo_amd64_asset,
)


def test_version_comparison_handles_tags_and_unknowns():
    assert is_newer_version("v1.19.35", "v1.19.33") is True
    assert is_newer_version("v1.19.33", "v1.19.33") is False
    assert is_newer_version("v1.19.32", "v1.19.33") is False
    assert is_newer_version("1.105.0", "1.104.5") is True
    assert is_newer_version(None, "v1.19.33") is None


def test_select_mihomo_amd64_asset_picks_canonical_gzip():
    release = {
        "tag_name": "v1.19.35",
        "assets": [
            {"name": "mihomo-linux-arm64-v1.19.35.gz", "browser_download_url": "https://example/arm64.gz", "size": 10},
            {"name": "mihomo-linux-amd64-v1-v1.19.35.gz", "browser_download_url": "https://example/v1.gz", "size": 20},
            {"name": "mihomo-linux-amd64-v1.19.35.gz", "browser_download_url": "https://example/amd64.gz", "size": 30, "digest": "sha256:abc"},
        ],
    }
    asset = select_mihomo_amd64_asset(release)
    assert asset is not None
    assert asset["name"] == "mihomo-linux-amd64-v1.19.35.gz"
    assert asset["digest"] == "sha256:abc"


def test_update_mutations_are_read_only_by_default():
    res_apply = apply_mihomo_update("v1.19.35")
    assert res_apply["ok"] is False
    assert res_apply["status"] == "read-only"
    res_rb = rollback_mihomo_update()
    assert res_rb["ok"] is False
    assert res_rb["status"] == "read-only"


def test_check_updates_returns_structured_items_without_external_probes():
    res = check_updates(force=True)
    ids = [item["id"] for item in res["items"]]
    assert ids == ["mihomo", "tailscale", "seafile", "homenas"]
    assert res["helper"]["enabled"] is False
