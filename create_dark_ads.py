#!/usr/bin/env python3
"""Create a Meta campaign + ad set + N dark ads (all PAUSED) from a JSON config.

Dark ad = unpublished page post creative, so nothing shows on the page feed.
Everything is created with status PAUSED — no ad ever starts delivering.

Usage:
    META_ACCESS_TOKEN=... python3 create_dark_ads.py dark_ads_config.json --dry-run
    META_ACCESS_TOKEN=... python3 create_dark_ads.py dark_ads_config.json

The token needs ads_management on the ad account and access to the page.
"""
import base64
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

API_VERSION = "v21.0"
BASE = f"https://graph.facebook.com/{API_VERSION}"


def post(path, params, token):
    url = f"{BASE}/{path}"
    data = urllib.parse.urlencode({**params, "access_token": token}).encode()
    try:
        with urllib.request.urlopen(url, data=data, timeout=180) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {e.code} on POST {path}: {body[:800]}") from None


def get(path, params, token):
    url = f"{BASE}/{path}?{urllib.parse.urlencode({**params, 'access_token': token})}"
    try:
        with urllib.request.urlopen(url, timeout=120) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {e.code} on GET {path}: {body[:800]}") from None


def upload_image(acct, path, token):
    """Upload a local image, return its image_hash."""
    raw = Path(path).read_bytes()
    r = post(f"{acct}/adimages", {"bytes": base64.b64encode(raw).decode()}, token)
    images = r.get("images", {})
    if not images:
        raise RuntimeError(f"no image hash returned for {path}: {r}")
    return next(iter(images.values()))["hash"]


def create_campaign(acct, cfg, token):
    params = {
        "name": cfg["name"],
        "objective": cfg.get("objective", "OUTCOME_SALES"),
        "status": "PAUSED",
        "buying_type": cfg.get("buying_type", "AUCTION"),
        "special_ad_categories": json.dumps(cfg.get("special_ad_categories", [])),
    }
    if cfg.get("daily_budget"):  # CBO
        params["daily_budget"] = cfg["daily_budget"]
        params["bid_strategy"] = cfg.get("bid_strategy", "LOWEST_COST_WITHOUT_CAP")
    return post(f"{acct}/campaigns", params, token)["id"]


def create_adset(acct, campaign_id, cfg, token):
    params = {
        "name": cfg["name"],
        "campaign_id": campaign_id,
        "status": "PAUSED",
        "billing_event": cfg.get("billing_event", "IMPRESSIONS"),
        "optimization_goal": cfg.get("optimization_goal", "OFFSITE_CONVERSIONS"),
        "targeting": json.dumps(cfg["targeting"]),
    }
    if cfg.get("daily_budget"):  # ABO
        params["daily_budget"] = cfg["daily_budget"]
        params["bid_strategy"] = cfg.get("bid_strategy", "LOWEST_COST_WITHOUT_CAP")
    if cfg.get("promoted_object"):
        params["promoted_object"] = json.dumps(cfg["promoted_object"])
    for key in ("start_time", "end_time", "bid_amount", "destination_type", "attribution_spec"):
        if cfg.get(key) is not None:
            params[key] = cfg[key] if isinstance(cfg[key], str) else json.dumps(cfg[key])
    return post(f"{acct}/adsets", params, token)["id"]


def create_creative(acct, ad, page_id, instagram_user_id, defaults, token):
    """Unpublished (dark) link creative for one design."""
    link_data = {
        "link": ad.get("link") or defaults["link"],
        "message": ad["caption"],
        "call_to_action": {
            "type": ad.get("cta") or defaults.get("cta", "SHOP_NOW"),
            "value": {"link": ad.get("link") or defaults["link"]},
        },
    }
    if ad.get("image_hash"):
        link_data["image_hash"] = ad["image_hash"]
    if ad.get("video_id"):  # video dark ad
        link_data = None
    if ad.get("headline") or defaults.get("headline"):
        (link_data or {}).setdefault("name", ad.get("headline") or defaults.get("headline"))
    if ad.get("description") or defaults.get("description"):
        (link_data or {}).setdefault("description", ad.get("description") or defaults.get("description"))

    object_story_spec = {"page_id": page_id}
    if instagram_user_id:
        object_story_spec["instagram_user_id"] = instagram_user_id
    if link_data:
        object_story_spec["link_data"] = link_data
    else:
        object_story_spec["video_data"] = {
            "video_id": ad["video_id"],
            "message": ad["caption"],
            "title": ad.get("headline") or defaults.get("headline", ""),
            "image_url": ad.get("thumbnail_url", ""),
            "call_to_action": {
                "type": ad.get("cta") or defaults.get("cta", "SHOP_NOW"),
                "value": {"link": ad.get("link") or defaults["link"]},
            },
        }

    params = {
        "name": f"{ad['name']} – creative",
        "object_story_spec": json.dumps(object_story_spec),
    }
    if defaults.get("disable_advantage_enhancements", True):
        params["degrees_of_freedom_spec"] = json.dumps(
            {"creative_features_spec": {"standard_enhancements": {"enroll_status": "OPT_OUT"}}}
        )
    if defaults.get("url_tags"):
        params["url_tags"] = defaults["url_tags"]
    return post(f"{acct}/adcreatives", params, token)["id"]


def create_ad(acct, adset_id, name, creative_id, token):
    return post(
        f"{acct}/ads",
        {
            "name": name,
            "adset_id": adset_id,
            "creative": json.dumps({"creative_id": creative_id}),
            "status": "PAUSED",
        },
        token,
    )["id"]


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    dry_run = "--dry-run" in sys.argv
    if not args:
        sys.exit("usage: create_dark_ads.py <config.json> [--dry-run]")
    cfg = json.loads(Path(args[0]).read_text())

    token = os.environ.get("META_ACCESS_TOKEN", "").strip()
    if not token and not dry_run:
        sys.exit("META_ACCESS_TOKEN is not set")

    acct = cfg["ad_account_id"]
    if not acct.startswith("act_"):
        acct = f"act_{acct}"
    ads = cfg["ads"]
    defaults = cfg.get("ad_defaults", {})

    print(f"account      : {acct}")
    print(f"campaign     : {cfg['campaign'].get('name') or cfg['campaign'].get('id')}")
    print(f"ad set       : {cfg['adset'].get('name') or cfg['adset'].get('id')}")
    print(f"ads          : {len(ads)} (all PAUSED)")
    print(f"landing page : {defaults.get('link')}")
    for ad in ads:
        print(f"  - {ad['name']}: {ad.get('image') or ad.get('video_id')} | {ad['caption'][:60]}…")
    if dry_run:
        print("\n[dry-run] nothing was sent to Meta")
        return

    campaign_id = cfg["campaign"].get("id") or create_campaign(acct, cfg["campaign"], token)
    print(f"campaign_id  : {campaign_id}")
    adset_id = cfg["adset"].get("id") or create_adset(acct, campaign_id, cfg["adset"], token)
    print(f"adset_id     : {adset_id}")

    created = []
    for ad in ads:
        if ad.get("image"):
            ad["image_hash"] = ad.get("image_hash") or upload_image(acct, ad["image"], token)
        creative_id = create_creative(
            acct, ad, cfg["page_id"], cfg.get("instagram_user_id"), defaults, token
        )
        ad_id = create_ad(acct, adset_id, ad["name"], creative_id, token)
        created.append({"name": ad["name"], "ad_id": ad_id, "creative_id": creative_id})
        print(f"  created {ad['name']} -> ad {ad_id}")

    # verify nothing is live
    print("\nstatus check:")
    for c in created:
        s = get(c["ad_id"], {"fields": "name,status,effective_status"}, token)
        print(f"  {s['name']}: status={s['status']} effective={s['effective_status']}")

    out = Path("dark_ads_created.json")
    out.write_text(json.dumps(
        {"campaign_id": campaign_id, "adset_id": adset_id, "ads": created}, indent=2, ensure_ascii=False
    ))
    print(f"\nwrote {out}")


if __name__ == "__main__":
    main()
