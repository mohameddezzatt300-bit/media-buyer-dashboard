# media-buyer-dashboard
Unified Meta Ads Dashboard – All Accounts

## PIXI dashboard

`pixi_media_dashboard.html` is a static PIXI (EGP) Meta Ads report that rebuilds
itself every day at 06:20 UTC through `.github/workflows/refresh-pixi.yml`:

```
pull_meta.py --client pixi   →  pixi_data.json (not committed)
build_pixi_dashboard.py      →  pixi_media_dashboard.html (committed)
```

The page shows ROAS against target, the last 7 days against the 7 before,
Arabic action flags (scale / watch / cut, creative fatigue, funnel leaks), daily
trends, the funnel against benchmarks, the spend split by objective, and sortable
campaign and ad tables. Its Refresh button triggers the workflow from the browser
with a GitHub token that has `workflow` scope (the token is stored only in that browser).

### Setup

| Kind | Name | Needed | What |
|---|---|---|---|
| Secret | `PIXI_META_ACCESS_TOKEN` or `META_ACCESS_TOKEN` | yes | Meta token with `ads_read` on act_537839628807557. Use a **System User** token set to never expire. |
| Secret | `PIXI_AD_ACCOUNT_ID` | no | Overrides the account id |
| Secret | `PIXI_NETLIFY_SITE_ID` + `NETLIFY_AUTH_TOKEN` | no | Also deploys the page to that Netlify site |
| Variable | `PIXI_TARGET_ROAS` (3.0), `PIXI_MIN_ROAS` (1.5), `PIXI_MIN_SPEND` (1000), `PIXI_MAX_FREQUENCY` (3.0), `PIXI_MAX_CPO_SHARE` (0.35) | no | Thresholds behind every verdict |

### Run locally

```bash
echo "META_ACCESS_TOKEN=..." > pixi_meta.env   # git-ignored
python3 pull_meta.py --client pixi --preset last_30d
python3 build_pixi_dashboard.py
```

`pull_meta.py` works for any ad account (`--account act_… --out file.json`), so
other clients can reuse it.
