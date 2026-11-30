#!/usr/bin/env python3
"""Pull Meta Ads data for one ad account and write JSON for a client dashboard.

Generic version of pull_5roosters.py. Pick a client preset or pass everything
explicitly:

    python3 pull_meta.py --client pixi
    python3 pull_meta.py --account act_123 --out some_client_data.json

Access token, first match wins:
    1. META_ACCESS_TOKEN environment variable (what CI uses)
    2. META_ACCESS_TOKEN line in the client's .env file (local runs)

Date range (CLI flags override env vars):
    DATE_PRESET       Meta date_preset, default last_30d
    TIME_RANGE_SINCE  YYYY-MM-DD, with TIME_RANGE_UNTIL overrides the preset
    TIME_RANGE_UNTIL  YYYY-MM-DD
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).parent
API_VERSION = "v21.0"
BASE = f"https://graph.facebook.com/{API_VERSION}"

# Client presets. `account_env` lets CI override the account without a code change.
CLIENTS = {
    "pixi": {
        "account": "act_537839628807557",  # PIXI EGP New
        "account_env": "PIXI_AD_ACCOUNT_ID",
        "env_file": "pixi_meta.env",
        "out": "pixi_data.json",
    },
}

# Meta error codes worth retrying: transient / throttling.
RETRY_CODES = {1, 2, 4, 17, 32, 341, 613, 80000, 80004}
TOKEN_CODES = {102, 190}

INSIGHT_FIELDS = (
    "spend,impressions,clicks,ctr,cpm,cpc,reach,frequency,"
    "inline_link_clicks,inline_link_click_ctr,actions,action_values"
)


class MetaError(RuntimeError):
    def __init__(self, msg, code=None):
        super().__init__(msg)
        self.code = code


# ─── HTTP ──────────────────────────────────────────────────────────────────

def _request(url, data=None):
    """One HTTP call → parsed JSON, raising MetaError with the API's own message."""
    try:
        with urllib.request.urlopen(url, data=data, timeout=120) as r:
            body = json.loads(r.read())
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            err = json.loads(raw).get("error", {})
        except ValueError:
            err = {}
        code = err.get("code")
        msg = err.get("message") or raw[:500]
        raise MetaError(f"HTTP {e.code}: {msg}", code=code if code is not None else e.code) from None
    if isinstance(body, dict) and "error" in body:
        err = body["error"]
        raise MetaError(err.get("message", str(err)), code=err.get("code"))
    return body


def _with_retry(fn, label):
    delay = 5
    for attempt in range(5):
        try:
            return fn()
        except MetaError as e:
            retryable = e.code in RETRY_CODES or (isinstance(e.code, int) and e.code >= 500)
            if not retryable or attempt == 4:
                raise
            print(f"   [{label}] transient error ({e}); retrying in {delay}s…")
            time.sleep(delay)
            delay *= 2
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt == 4:
                raise MetaError(f"network error on {label}: {e}") from None
            print(f"   [{label}] network error ({e}); retrying in {delay}s…")
            time.sleep(delay)
            delay *= 2


def get(path, params):
    url = f"{BASE}/{path}?{urllib.parse.urlencode(params)}"
    return _with_retry(lambda: _request(url), path)


def post(path, params):
    data = urllib.parse.urlencode(params).encode()
    return _with_retry(lambda: _request(f"{BASE}/{path}", data=data), f"POST {path}")


def _next_page(next_url):
    """Split a paging.next URL into (path, params) for get()."""
    u = urllib.parse.urlparse(next_url)
    path = u.path.lstrip("/").split("/", 1)[1]  # drop the vXX.X prefix
    return path, dict(urllib.parse.parse_qsl(u.query))


def paged(path, params):
    out = []
    while True:
        d = get(path, params)
        out.extend(d.get("data", []))
        nxt = d.get("paging", {}).get("next")
        if not nxt:
            return out
        path, params = _next_page(nxt)


# ─── Async insights jobs ───────────────────────────────────────────────────

def async_submit(acct, params, token, label):
    print(f"   submitting {label} async job…")
    r = post(f"{acct}/insights", {**params, "access_token": token})
    run_id = r.get("report_run_id")
    if not run_id:
        raise MetaError(f"no report_run_id for {label}: {r}")
    return run_id


def async_fetch(run_id, token, label):
    for _ in range(180):  # ~9 min at 3s
        time.sleep(3)
        status = get(run_id, {"access_token": token})
        st = status.get("async_status")
        print(f"   [{label}] {st} {status.get('async_percent_completion', 0)}%")
        if st == "Job Completed":
            break
        if st in ("Job Failed", "Job Skipped"):
            raise MetaError(f"{label} async job: {st}")
    else:
        raise MetaError(f"{label} async job timed out")
    return paged(f"{run_id}/insights", {"access_token": token, "limit": 500})


# ─── Normalisation ─────────────────────────────────────────────────────────

def action_value(actions, *keys):
    """First matching action_type wins, so pass omni_* before the pixel-only key."""
    if not actions:
        return 0.0
    by_type = {a.get("action_type"): a.get("value") for a in actions}
    for k in keys:
        if k in by_type:
            try:
                return float(by_type[k] or 0)
            except (TypeError, ValueError):
                return 0.0
    return 0.0


def _f(row, key):
    try:
        return float(row.get(key) or 0)
    except (TypeError, ValueError):
        return 0.0


def normalize_insight(row):
    a = row.get("actions") or []
    v = row.get("action_values") or []
    return {
        "spend": _f(row, "spend"),
        "impressions": int(_f(row, "impressions")),
        "clicks": int(_f(row, "clicks")),
        "link_clicks": int(_f(row, "inline_link_clicks") or action_value(a, "link_click")),
        "ctr": _f(row, "ctr"),
        "link_ctr": _f(row, "inline_link_click_ctr"),
        "cpm": _f(row, "cpm"),
        "cpc": _f(row, "cpc"),
        "reach": int(_f(row, "reach")),
        "frequency": _f(row, "frequency"),
        "landing_page_view": int(action_value(a, "omni_landing_page_view", "landing_page_view")),
        "view_content": int(action_value(a, "omni_view_content", "view_content")),
        "add_to_cart": int(action_value(a, "omni_add_to_cart", "add_to_cart")),
        "initiate_checkout": int(action_value(a, "omni_initiated_checkout", "initiate_checkout")),
        "purchases": int(action_value(a, "omni_purchase", "purchase")),
        "revenue": action_value(v, "omni_purchase", "purchase"),
        "leads": int(action_value(a, "lead")),
        "messages_started": int(action_value(a, "onsite_conversion.messaging_conversation_started_7d")),
        "post_engagement": int(action_value(a, "post_engagement")),
        "video_views": int(action_value(a, "video_view")),
        "date_start": row.get("date_start"),
        "date_stop": row.get("date_stop"),
    }


# ─── Config ────────────────────────────────────────────────────────────────

def read_env_file(path):
    env = {}
    if path and path.exists():
        for line in path.read_text().splitlines():
            line = line.strip()
            if "=" in line and not line.startswith("#"):
                k, val = line.split("=", 1)
                env[k.strip()] = val.strip()
    return env


def resolve_config(args):
    preset = CLIENTS.get(args.client, {}) if args.client else {}
    env_file = HERE / (args.env_file or preset.get("env_file", "meta.env"))
    file_env = read_env_file(env_file)

    token = os.environ.get("META_ACCESS_TOKEN", "").strip() or file_env.get("META_ACCESS_TOKEN", "")
    account = (
        args.account
        or (os.environ.get(preset["account_env"], "").strip() if preset.get("account_env") else "")
        or file_env.get("META_AD_ACCOUNT_ID", "")
        or preset.get("account", "")
    )
    out = HERE / (args.out or preset.get("out", "meta_data.json"))

    if not token:
        raise MetaError(f"No access token: set META_ACCESS_TOKEN or add it to {env_file.name}")
    if not account:
        raise MetaError("No ad account: pass --account or use a --client preset")
    if not account.startswith("act_"):
        account = f"act_{account}"

    since = (args.since or os.environ.get("TIME_RANGE_SINCE", "")).strip()
    until = (args.until or os.environ.get("TIME_RANGE_UNTIL", "")).strip()
    date_preset = (args.preset or os.environ.get("DATE_PRESET", "") or "last_30d").strip()
    if bool(since) != bool(until):
        raise MetaError("Custom range needs both TIME_RANGE_SINCE and TIME_RANGE_UNTIL")
    if since and until:
        dates = {"time_range": json.dumps({"since": since, "until": until})}
    else:
        dates = {"date_preset": date_preset}
    return token, account, out, dates, date_preset, since, until


# ─── Main ──────────────────────────────────────────────────────────────────

def pull(token, acct, dates):
    print("1/5 account info + summary…")
    acct_info = get(acct, {
        "fields": "name,currency,timezone_name,account_status,amount_spent",
        "access_token": token,
    })
    acct_ins = get(f"{acct}/insights", {"fields": INSIGHT_FIELDS, **dates, "access_token": token})
    summary = normalize_insight(acct_ins["data"][0]) if acct_ins.get("data") else {}

    print("2-3/5 campaign + ad insights (async, in parallel)…")
    spent = json.dumps([{"field": "spend", "operator": "GREATER_THAN", "value": 0}])
    camp_run = async_submit(acct, {
        "fields": INSIGHT_FIELDS + ",campaign_id,campaign_name,objective",
        "level": "campaign", "filtering": spent, **dates,
    }, token, "campaigns")
    ad_run = async_submit(acct, {
        "fields": INSIGHT_FIELDS + ",campaign_id,campaign_name,adset_id,adset_name,ad_id,ad_name",
        "level": "ad", "filtering": spent, **dates,
    }, token, "ads")
    with ThreadPoolExecutor(max_workers=2) as ex:
        f_camp = ex.submit(async_fetch, camp_run, token, "campaigns")
        f_ad = ex.submit(async_fetch, ad_run, token, "ads")
        camp_rows, ad_rows = f_camp.result(), f_ad.result()

    # Campaign settings (status + budget) — nice to have, never fatal.
    meta_by_id = {}
    try:
        for c in paged(f"{acct}/campaigns", {
            "fields": "id,effective_status,daily_budget,lifetime_budget",
            "limit": 500, "access_token": token,
        }):
            meta_by_id[c["id"]] = c
    except MetaError as e:
        print(f"   (campaign settings skipped: {e})")

    campaigns = []
    for r in camp_rows:
        cid = r.get("campaign_id")
        m = meta_by_id.get(cid, {})
        budget = m.get("daily_budget") or m.get("lifetime_budget")
        campaigns.append({
            "id": cid,
            "name": r.get("campaign_name"),
            "objective": r.get("objective"),
            "status": m.get("effective_status"),
            # Meta returns budgets in the account currency's minor unit (piastres for EGP).
            "budget": round(float(budget) / 100, 2) if budget else None,
            "budget_type": "daily" if m.get("daily_budget") else ("lifetime" if m.get("lifetime_budget") else None),
            "insights": normalize_insight(r),
        })
    ads = [{
        "id": r.get("ad_id"),
        "name": r.get("ad_name"),
        "campaign_id": r.get("campaign_id"),
        "campaign_name": r.get("campaign_name"),
        "adset_id": r.get("adset_id"),
        "adset_name": r.get("adset_name"),
        **normalize_insight(r),
    } for r in ad_rows]
    print(f"   {len(campaigns)} campaigns, {len(ads)} ads with spend")

    print("4/5 daily breakdown…")
    daily = [normalize_insight(r) for r in paged(f"{acct}/insights", {
        "fields": INSIGHT_FIELDS, "time_increment": 1, **dates, "limit": 200, "access_token": token,
    })]
    print(f"   {len(daily)} days")
    return acct_info, summary, campaigns, ads, daily


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--client", choices=sorted(CLIENTS), help="client preset")
    p.add_argument("--account", help="ad account id (act_…)")
    p.add_argument("--out", help="output JSON path, relative to this script")
    p.add_argument("--env-file", help="env file with META_ACCESS_TOKEN, relative to this script")
    p.add_argument("--preset", help="Meta date_preset (default last_30d)")
    p.add_argument("--since", help="custom range start YYYY-MM-DD")
    p.add_argument("--until", help="custom range end YYYY-MM-DD")
    args = p.parse_args(argv)

    try:
        token, acct, out, dates, date_preset, since, until = resolve_config(args)
        print(f"→ Pulling {acct} ({'since=' + since + ' until=' + until if since else 'preset=' + date_preset})")
        acct_info, summary, campaigns, ads, daily = pull(token, acct, dates)
    except MetaError as e:
        if e.code in TOKEN_CODES:
            print(
                "ERROR: Meta rejected the access token (expired or revoked).\n"
                f"       {e}\n"
                "       Fix: create a System User token in Business Settings → Users → System users\n"
                "       (ads_read on this ad account, expiry: Never) and save it as the\n"
                "       META_ACCESS_TOKEN repository secret (or PIXI_META_ACCESS_TOKEN).",
                file=sys.stderr,
            )
            return 2
        print(f"ERROR: {e}", file=sys.stderr)
        return 1

    payload = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "account": acct_info,
        "date_range": {
            "start": summary.get("date_start"),
            "stop": summary.get("date_stop"),
            "preset": "custom" if since else date_preset,
            "since": since,
            "until": until,
        },
        "summary": summary,
        "campaigns": campaigns,
        "ads": ads,
        "daily": daily,
    }
    out.write_text(json.dumps(payload, indent=2, ensure_ascii=False))
    cur = acct_info.get("currency", "")
    print(f"✓ wrote {out.name}: spend={summary.get('spend', 0):,.0f} {cur} · "
          f"purchases={summary.get('purchases', 0)} · revenue={summary.get('revenue', 0):,.0f} {cur}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
