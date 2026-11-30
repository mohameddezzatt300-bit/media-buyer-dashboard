#!/usr/bin/env python3
"""Build the PIXI Meta Ads dashboard (pixi_media_dashboard.html) from pixi_data.json.

    python3 pull_meta.py --client pixi        # writes pixi_data.json
    python3 build_pixi_dashboard.py           # writes pixi_media_dashboard.html

Targets below drive every verdict on the page. Override them without a code
change by setting the matching env vars (e.g. in the GitHub workflow).
"""
import argparse
import html
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).parent


def _env_float(name, default):
    try:
        return float(os.environ.get(name, "") or default)
    except ValueError:
        return default


TARGET_ROAS = _env_float("PIXI_TARGET_ROAS", 3.0)      # at or above → Scale
MIN_ROAS = _env_float("PIXI_MIN_ROAS", 1.5)            # below → Cut
MIN_SPEND = _env_float("PIXI_MIN_SPEND", 1000)         # spend before any verdict
MAX_FREQUENCY = _env_float("PIXI_MAX_FREQUENCY", 3.0)  # creative-fatigue line
MAX_CPO_SHARE = _env_float("PIXI_MAX_CPO_SHARE", 0.35)  # CPO as a share of AOV

# Objective groups. Order is fixed so each group always keeps its colour slot.
GROUPS = [
    ("sales", "Sales", "purchases", "purchases"),
    ("messages", "Messages", "messages_started", "conversations"),
    ("traffic", "Traffic", "link_clicks", "link clicks"),
    ("engagement", "Engagement", "post_engagement", "engagements"),
    ("awareness", "Awareness", "reach", "people reached"),
    ("leads", "Leads", "leads", "leads"),
]
GROUP_LABEL = {g[0]: g[1] for g in GROUPS}
MSG_HINTS = ("msg", "message", "messenger", "whatsapp", "رسائل", "واتس")

# Funnel step benchmarks: (stage key, label, good ≥ %, bad < %, what to fix).
FUNNEL = [
    ("impressions", "Impressions", None, None, ""),
    ("link_clicks", "Link clicks", 1.2, 0.7,
     "الإعلان مش بيشد. جرّب hooks أقوى في أول ٣ ثواني وعرض واضح في أول سطر."),
    ("landing_page_view", "Landing page views", 75, 55,
     "ناس بتدوس ومش بتستنى الصفحة تفتح. راجع سرعة الموقع على الموبايل."),
    ("view_content", "Product views", 60, 35,
     "اللاندنج مش بيودّي لصفحة المنتج، أو الـ ViewContent event مش شغال صح."),
    ("add_to_cart", "Add to cart", 8, 4,
     "صفحة المنتج مش مقنعة: السعر، الصور، المقاسات، أو الريفيوز."),
    ("initiate_checkout", "Checkout started", 45, 25,
     "ناس بتضيف للسلة وبتمشي. شغّل remarketing على ATC آخر ٧ أيام وفكّرهم بالشحن والدفع عند الاستلام."),
    ("purchases", "Purchases", 45, 25,
     "الـ checkout فيه مشكلة: مصاريف شحن مفاجئة، خطوات كتير، أو طرق دفع ناقصة."),
]

STATUS = {  # icon + label always travel with the colour
    "good": ("✓", "Scale"),
    "warning": ("!", "Watch"),
    "critical": ("✕", "Cut"),
    "neutral": ("·", "Learning"),
    "info": ("i", "Note"),
}


# ─── Formatting ────────────────────────────────────────────────────────────

h = html.escape


def safe_div(a, b):
    return a / b if b else 0.0


def num(n, d=0):
    return f"{n:,.{d}f}"


def compact(n):
    n = float(n or 0)
    for div, suf in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(n) >= div * (1 if div > 1e3 else 10):
            return f"{n / div:.1f}{suf}"
    return f"{n:,.0f}"


def roas_txt(r):
    return f"{r:.2f}x"


def td_num(value, text, cls=""):
    return f'<td class="n {cls}" data-v="{value:.6f}">{text}</td>'


def pill(status, label=None):
    icon, default = STATUS[status]
    return (f'<span class="pill {status}"><span class="pi" aria-hidden="true">{icon}</span>'
            f'{h(label or default)}</span>')


# ─── Analysis ──────────────────────────────────────────────────────────────

def objective_group(c):
    obj = (c.get("objective") or "").upper()
    name = (c.get("name") or "").lower()
    ins = c.get("insights") or {}
    if obj in ("OUTCOME_SALES", "CONVERSIONS", "PRODUCT_CATALOG_SALES"):
        return "sales"
    if obj == "MESSAGES" or any(k in name for k in MSG_HINTS):
        return "messages"
    msgs = ins.get("messages_started", 0)
    if obj == "OUTCOME_ENGAGEMENT" and msgs >= 20 and msgs >= ins.get("link_clicks", 0) * 0.5:
        return "messages"
    if obj in ("OUTCOME_TRAFFIC", "LINK_CLICKS"):
        return "traffic"
    if obj in ("OUTCOME_AWARENESS", "REACH", "BRAND_AWARENESS", "VIDEO_VIEWS"):
        return "awareness"
    if obj in ("OUTCOME_LEADS", "LEAD_GENERATION"):
        return "leads"
    return "engagement"


def verdict(spend, purchases, revenue):
    """Sales verdict for a campaign or ad. Returns a STATUS key."""
    if spend < MIN_SPEND:
        return "neutral"
    roas = safe_div(revenue, spend)
    if purchases and roas >= TARGET_ROAS:
        return "good"
    if not purchases or roas < MIN_ROAS:
        return "critical"
    return "warning"


def totals(rows):
    keys = ("spend", "impressions", "link_clicks", "purchases", "revenue", "messages_started",
            "post_engagement", "reach", "leads", "add_to_cart")
    return {k: sum((r.get(k) or 0) for r in rows) for k in keys}


def local_today(tz_name, generated_at):
    try:
        from zoneinfo import ZoneInfo
        ts = datetime.strptime(generated_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        return ts.astimezone(ZoneInfo(tz_name)), True
    except Exception:
        return datetime.now(timezone.utc), False


def short_date(iso):
    try:
        return datetime.strptime(iso, "%Y-%m-%d").strftime("%-d %b")
    except (TypeError, ValueError):
        return iso or "—"


def long_date(iso):
    try:
        return datetime.strptime(iso, "%Y-%m-%d").strftime("%-d %b %Y")
    except (TypeError, ValueError):
        return iso or "—"


def week_compare(daily, today_iso):
    """Last 7 complete days vs the 7 before. Drops today's partial day."""
    days = [d for d in daily if d.get("date_start") and d["date_start"] < today_iso]
    if len(days) < 14:
        return None
    last, prev = days[-7:], days[-14:-7]

    def agg(rows):
        t = totals(rows)
        clicks = t["link_clicks"]
        return {
            "spend": t["spend"],
            "purchases": t["purchases"],
            "roas": safe_div(t["revenue"], t["spend"]),
            "cpo": safe_div(t["spend"], t["purchases"]),
            "link_ctr": safe_div(clicks * 100, t["impressions"]),
        }
    return {
        "last": agg(last), "prev": agg(prev),
        "last_range": (last[0]["date_start"], last[-1]["date_start"]),
        "prev_range": (prev[0]["date_start"], prev[-1]["date_start"]),
    }


# ─── Insights (Arabic, Egyptian) ───────────────────────────────────────────

def build_insights(s, cur, groups, camps, fatigued, funnel_rows, wow):
    out = []
    spend, pur, rev = s.get("spend", 0), s.get("purchases", 0), s.get("revenue", 0)
    roas = safe_div(rev, spend)

    if spend and not pur:
        out.append(("critical", "مفيش Purchases متسجلة",
                    "يا إما مفيش مبيعات من الإعلانات، يا إما الـ Pixel / CAPI مش بيبعت Purchase. "
                    "اتأكد من Events Manager قبل أي قرار على البودجت."))
    elif pur:
        if roas >= TARGET_ROAS:
            out.append(("good", f"ROAS {roas_txt(roas)} فوق التارجت",
                        f"كل ١ {cur} صرف رجّع {roas:.1f} {cur}. فيه مساحة نزوّد البودجت على الكامبينز "
                        f"اللي فوق {TARGET_ROAS:g}x بـ ٢٠–٣٠٪ كل ٣ أيام طول ما الـ ROAS ثابتة."))
        elif roas >= MIN_ROAS:
            out.append(("warning", f"ROAS {roas_txt(roas)} تحت التارجت",
                        f"التارجت {TARGET_ROAS:g}x. ركّز البودجت على الكامبينز اللي فوق التارجت "
                        f"ووقّف اللي تحت {MIN_ROAS:g}x."))
        else:
            out.append(("critical", f"ROAS {roas_txt(roas)} — الحساب بيخسر",
                        f"أقل من الحد الأدنى {MIN_ROAS:g}x. وقّف الكامبينز اللي تحت الحد قبل ما نزوّد أي بودجت."))

        cpo, aov = safe_div(spend, pur), safe_div(rev, pur)
        share = safe_div(cpo, aov)
        if share > MAX_CPO_SHARE:
            out.append(("warning", f"تكلفة الأوردر {share * 100:.0f}% من متوسط الأوردر",
                        f"متوسط الأوردر {num(aov)} {cur} وتكلفة الإعلان {num(cpo)} {cur} للأوردر. "
                        f"لو هامش الربح أقل من {share * 100:.0f}% يبقى كل أوردر بيخسر — "
                        "ارفع الـ AOV (bundles، شحن مجاني فوق مبلغ معيّن) أو قلّل الـ CPO."))
        else:
            out.append(("good", f"تكلفة الأوردر {num(cpo)} {cur} صحية",
                        f"بتمثّل {share * 100:.0f}% بس من متوسط الأوردر ({num(aov)} {cur})."))

    drains = [c for c in camps if c["group"] == "sales" and c["verdict"] == "critical"]
    if drains:
        lost = sum(c["insights"]["spend"] for c in drains)
        out.append(("critical", f"{len(drains)} كامبين بتسحب {num(lost)} {cur}",
                    f"ROAS أقل من {MIN_ROAS:g}x بعد صرف أكتر من {num(MIN_SPEND)} {cur}. "
                    "وقّفهم أو خفّض البودجت وحوّله للكامبينز اللي في Scale."))
    winners = [c for c in camps if c["group"] == "sales" and c["verdict"] == "good"]
    if winners:
        top = sorted(winners, key=lambda c: -c["roas"])[0]
        out.append(("good", f"{len(winners)} كامبين جاهزين للـ Scale",
                    f"أقواهم «{h(top['name'][:48])}» بـ ROAS {roas_txt(top['roas'])}. "
                    "زوّد ٢٠–٣٠٪ كل ٣ أيام وراقب الـ CPO."))

    freq = s.get("frequency", 0)
    if freq > MAX_FREQUENCY or fatigued:
        out.append(("warning", f"{len(fatigued)} إعلان تعبان (Frequency {freq:.2f}x)",
                    f"إعلانات اتشافت أكتر من {MAX_FREQUENCY:g} مرات والـ CTR بتاعها وقع. "
                    "جهّز كرييتيف جديد (UGC، فيديو للمنتج في الاستخدام، عرض واضح) أو وسّع الأوديانس."))

    leaks = [r for r in funnel_rows if r["status"] in ("critical", "warning") and r["good"]]
    if leaks:
        worst = min(leaks, key=lambda r: safe_div(r["rate"], r["good"]))
        out.append((worst["status"], f"أكبر تسريب في الفانل: {worst['label']}",
                    f"من {worst['prev_label']} لـ {worst['label']} النسبة {worst['rate']:.1f}% "
                    f"والمفروض {worst['good']:g}% أو أكتر. {worst['hint']}"))

    if wow and wow["prev"]["roas"] and wow["last"]["roas"]:
        ch = safe_div(wow["last"]["roas"] - wow["prev"]["roas"], wow["prev"]["roas"])
        if ch <= -0.15:
            out.append(("warning", f"ROAS نزلت {abs(ch) * 100:.0f}% آخر ٧ أيام",
                        f"من {roas_txt(wow['prev']['roas'])} لـ {roas_txt(wow['last']['roas'])}. "
                        "شوف إيه اللي اتغيّر: كرييتيف جديد، بودجت اتزوّد فجأة، أو عرض خلص."))
        elif ch >= 0.15:
            out.append(("good", f"ROAS طلعت {ch * 100:.0f}% آخر ٧ أيام",
                        f"من {roas_txt(wow['prev']['roas'])} لـ {roas_txt(wow['last']['roas'])}. "
                        "اعرف إيه اللي اشتغل وكرّره."))

    if spend and camps:
        top = camps[0]
        sh = safe_div(top["insights"]["spend"], spend)
        if sh > 0.6 and len(camps) > 1:
            out.append(("info", f"{sh * 100:.0f}% من الصرف في كامبين واحدة",
                        "أي مشكلة فيها هتأثّر على الحساب كله. خلّي ١٠–٢٠٪ من البودجت لكامبين testing."))

    msg = groups.get("messages")
    if msg and msg["spend"] and msg["messages_started"]:
        out.append(("info", f"{num(msg['messages_started'])} محادثة بـ {num(safe_div(msg['spend'], msg['messages_started']), 1)} {cur}",
                    "تكلفة المحادثة الواحدة. اسأل فريق السيلز كام محادثة اتقفلت أوردر عشان نحسب الـ CPO الحقيقي."))

    order = {"critical": 0, "warning": 1, "good": 2, "info": 3}
    return sorted(out, key=lambda x: order[x[0]])


# ─── HTML pieces ───────────────────────────────────────────────────────────

def tile(label, value, sub="", extra_cls=""):
    return (f'<div class="tile {extra_cls}"><div class="t-label">{h(label)}</div>'
            f'<div class="t-value">{value}</div><div class="t-sub">{h(sub)}</div></div>')


def wow_strip(wow, cur):
    if not wow:
        return ""
    specs = [
        ("Spend", "spend", lambda v: num(v), 0),
        ("Purchases", "purchases", lambda v: num(v), 1),
        ("ROAS", "roas", roas_txt, 1),
        ("CPO", "cpo", lambda v: num(v), -1),
        ("Link CTR", "link_ctr", lambda v: f"{v:.2f}%", 1),
    ]
    cells = []
    for label, k, fmt, good_dir in specs:
        a, b = wow["prev"][k], wow["last"][k]
        if a:
            ch = (b - a) / a
            arrow = "▲" if ch > 0 else ("▼" if ch < 0 else "→")
            tone = "flat" if good_dir == 0 or abs(ch) < 0.02 else ("up" if ch * good_dir > 0 else "down")
            delta = f'<span class="delta {tone}">{arrow} {abs(ch) * 100:.0f}%</span>'
        else:
            delta = '<span class="delta flat">new</span>'
        cells.append(f'<div class="wow-cell"><div class="t-label">{label}</div>'
                     f'<div class="wow-val">{fmt(b)}</div>{delta}'
                     f'<div class="t-sub">was {fmt(a)}</div></div>')
    lr, pr = wow["last_range"], wow["prev_range"]
    return (f'<div class="wow"><div class="wow-head">Last 7 days ({short_date(lr[0])}–{short_date(lr[1])}) '
            f'vs previous 7 ({short_date(pr[0])}–{short_date(pr[1])})</div>'
            f'<div class="wow-grid">{"".join(cells)}</div></div>')


def funnel_rows_for(s):
    """One row per stage. An untracked stage (0 after a non-zero one) is marked and
    skipped, so the next stage compares against the last stage that has data."""
    rows = []
    last_label, last_count, skipped = "", 0, False
    for i, (key, label, good, bad, hint) in enumerate(FUNNEL):
        count = s.get(key, 0) or 0
        row = {"key": key, "label": label, "count": count, "good": good, "bad": bad, "hint": hint,
               "rate": None, "status": None, "prev_label": last_label}
        if i and last_count:
            if count == 0:
                row["status"] = "neutral"  # most likely an event that isn't firing
                skipped = True
                rows.append(row)
                continue
            row["rate"] = count * 100 / last_count
            if skipped:
                # Benchmarks are per adjacent step; a step that spans a gap has none.
                row["good"] = row["bad"] = None
                row["status"] = "info"
            else:
                row["status"] = "good" if row["rate"] >= good else ("critical" if row["rate"] < bad else "warning")
        rows.append(row)
        last_label, last_count, skipped = label, count, False
    return rows


def funnel_html(rows):
    out = []
    for r in rows:
        if r["rate"] is None and r["status"] is None:
            step = '<div class="f-step"></div>'
        elif r["status"] == "neutral":
            step = ('<div class="f-step"><span class="f-rate">—</span>'
                    f'{pill("neutral", "Not tracked?")}'
                    '<span class="f-bench">event isn’t firing, or no one reached it</span></div>')
        elif r["status"] == "info":
            step = (f'<div class="f-step"><span class="f-rate">{r["rate"]:.1f}%</span>'
                    f'<span class="f-bench">of {h(r["prev_label"])} (skips an untracked step, no benchmark)</span></div>')
        else:
            fill = min(safe_div(r["rate"], r["good"]), 1) * 100
            label = {"good": "Healthy", "warning": "Below benchmark", "critical": "Leak"}[r["status"]]
            step = (f'<div class="f-step"><span class="f-rate">{r["rate"]:.1f}%</span>'
                    f'<div class="meter {r["status"]}" role="img" aria-label="{r["rate"]:.1f}% of '
                    f'{h(r["prev_label"])} vs benchmark {r["good"]:g}%"><span style="width:{fill:.1f}%"></span></div>'
                    f'<span class="f-bench">benchmark ≥ {r["good"]:g}%</span>{pill(r["status"], label)}</div>')
        out.append(f'<div class="f-row"><div class="f-name">{h(r["label"])}</div>'
                   f'<div class="f-count">{num(r["count"])}</div>{step}</div>')
    return "".join(out)


def mix_html(groups, total_spend, cur):
    present = [(i, g) for i, g in enumerate(GROUPS) if groups.get(g[0], {}).get("spend")]
    if not present or not total_spend:
        return '<p class="muted">No spend in this period.</p>'
    blocks, legend, rows = [], [], []
    for i, (key, label, kpi, kpi_label) in present:
        g = groups[key]
        share = g["spend"] / total_spend
        tip = f"{label}: {num(g['spend'])} {cur} ({share * 100:.0f}%)"
        txt = f"{share * 100:.0f}%" if share >= 0.07 else ""
        blocks.append(f'<div class="seg s{i + 1}" style="flex:{g["spend"]:.2f}" tabindex="0" '
                      f'data-tip="{h(tip)}" aria-label="{h(tip)}"><span>{txt}</span></div>')
        legend.append(f'<span class="lg"><span class="sw s{i + 1}"></span>{label}</span>')
        res = g.get(kpi, 0)
        rows.append(f'<tr><td><span class="sw s{i + 1}"></span>{label}</td>'
                    f'<td class="n">{num(g["spend"])}</td><td class="n">{share * 100:.1f}%</td>'
                    f'<td class="n">{g["count"]}</td><td class="n">{num(res)} <span class="muted">{kpi_label}</span></td>'
                    f'<td class="n">{num(safe_div(g["spend"], res), 2) if res else "—"}</td></tr>')
    return (f'<div class="segbar" role="group" aria-label="Spend by objective">{"".join(blocks)}</div>'
            f'<div class="legend">{"".join(legend)}</div>'
            f'<div class="tbl-wrap"><table class="tbl"><thead><tr><th>Objective</th><th class="n">Spend ({cur})</th>'
            f'<th class="n">Share</th><th class="n">Campaigns</th><th class="n">Results</th>'
            f'<th class="n">Cost / result</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div>')


def campaign_rows(camps, total_spend):
    out = []
    for c in camps:
        i = c["insights"]
        status = (c.get("status") or "").replace("_", " ").lower() or "—"
        budget = f'{num(c["budget"])} <span class="muted">{c["budget_type"]}</span>' if c.get("budget") else "—"
        sales = c["group"] == "sales"
        cpo = safe_div(i["spend"], i["purchases"])
        out.append(
            f'<tr data-name="{h((c.get("name") or "").lower())}">'
            f'<td class="name"><div class="nm">{h(c.get("name") or "—")}</div>'
            f'<div class="sub">{GROUP_LABEL[c["group"]]} · {h(status)}</div></td>'
            f'<td class="n" data-v="{c.get("budget") or 0}">{budget}</td>'
            + td_num(i["spend"], num(i["spend"]))
            + td_num(safe_div(i["spend"], total_spend), f'{safe_div(i["spend"], total_spend) * 100:.1f}%')
            + td_num(i["purchases"], num(i["purchases"]) if i["purchases"] else "—")
            + td_num(cpo, num(cpo) if i["purchases"] else "—")
            + td_num(c["roas"], roas_txt(c["roas"]) if i["revenue"] else "—")
            + td_num(i["link_ctr"], f'{i["link_ctr"]:.2f}%')
            + td_num(i["cpm"], num(i["cpm"], 1))
            + td_num(i["frequency"], f'{i["frequency"]:.2f}')
            + f'<td data-v="{["critical", "warning", "neutral", "good"].index(c["verdict"]) if sales else -1}">'
            + (pill(c["verdict"]) if sales else '<span class="muted">non-sales</span>') + "</td></tr>")
    return "".join(out)


def ad_rows(ads, fatigued_ids):
    out = []
    for a in ads:
        cpo = safe_div(a["spend"], a["purchases"])
        sales = a["group"] == "sales"
        flags = pill("warning", "Fatigue") if a["id"] in fatigued_ids else ""
        out.append(
            f'<tr data-name="{h(((a.get("name") or "") + " " + (a.get("campaign_name") or "")).lower())}">'
            f'<td class="name"><div class="nm">{h(a.get("name") or "—")}</div>'
            f'<div class="sub">{h(a.get("campaign_name") or "")} › {h(a.get("adset_name") or "")}</div></td>'
            + td_num(a["spend"], num(a["spend"]))
            + td_num(a["purchases"], num(a["purchases"]) if a["purchases"] else "—")
            + td_num(cpo, num(cpo) if a["purchases"] else "—")
            + td_num(a["roas"], roas_txt(a["roas"]) if a["revenue"] else "—")
            + td_num(a["link_ctr"], f'{a["link_ctr"]:.2f}%')
            + td_num(a["frequency"], f'{a["frequency"]:.2f}')
            + f'<td data-v="{["critical", "warning", "neutral", "good"].index(a["verdict"]) if sales else -1}">'
            + (pill(a["verdict"]) if sales else '<span class="muted">non-sales</span>') + f" {flags}</td></tr>")
    return "".join(out)


def action_list(items, empty, fmt):
    if not items:
        return f'<p class="muted small">{empty}</p>'
    return "<ul class='alist'>" + "".join(f"<li>{fmt(x)}</li>" for x in items) + "</ul>"


def daily_table(daily, cur):
    rows = "".join(
        f'<tr><td>{h(d.get("date_start") or "")}</td><td class="n">{num(d["spend"])}</td>'
        f'<td class="n">{num(d["purchases"])}</td><td class="n">{num(d["revenue"])}</td>'
        f'<td class="n">{roas_txt(safe_div(d["revenue"], d["spend"])) if d["spend"] else "—"}</td>'
        f'<td class="n">{num(safe_div(d["spend"], d["purchases"])) if d["purchases"] else "—"}</td>'
        f'<td class="n">{d["link_ctr"]:.2f}%</td></tr>' for d in daily)
    return (f'<details class="tableview"><summary>Show daily numbers as a table</summary>'
            f'<div class="tbl-wrap"><table class="tbl"><thead><tr><th>Date</th><th class="n">Spend ({cur})</th>'
            f'<th class="n">Purchases</th><th class="n">Revenue ({cur})</th><th class="n">ROAS</th>'
            f'<th class="n">CPO</th><th class="n">Link CTR</th></tr></thead><tbody>{rows}</tbody></table></div></details>')


# ─── Page ──────────────────────────────────────────────────────────────────

CSS = r"""
:root{
  color-scheme:light;
  --page:#f5f6f8;--surface:#ffffff;--surface-2:#eef1f5;--ink:#191919;--ink-2:#5c6470;
  --hair:#e3e6eb;--axis:#c2c7cf;--ring:rgba(11,11,11,.10);
  --accent:#0369a1;--accent-ink:#ffffff;--brand:#0ea5e9;
  --s1:#257de0;--s2:#f47230;--s3:#00b894;--s4:#f2a600;--s5:#ee7fac;--s6:#008a17;
  --s4-ink:#0b0b0b;
  --good:#0aac23;--warning:#fbb315;--serious:#f18a59;--critical:#dc3c3d;
  --up:#006c10;--down:#b42318;
  --font:system-ui,-apple-system,"Segoe UI",Tahoma,Arial,sans-serif;
}
@media (prefers-color-scheme:dark){
  :root:not([data-theme="light"]){
    color-scheme:dark;
    --page:#0b0d12;--surface:#161a22;--surface-2:#1e2430;--ink:#e8eaed;--ink-2:#9aa3ae;
    --hair:#272d39;--axis:#3a4150;--ring:rgba(255,255,255,.10);
    --accent:#38bdf8;--accent-ink:#06121c;
    --s1:#338ced;--s2:#e76624;--s3:#00a888;--s4:#d28e05;--s5:#e24d8b;--s6:#0aac23;
    --s4-ink:#ffffff;--up:#53c556;--down:#f07b7b;
  }
}
:root[data-theme="dark"]{
  color-scheme:dark;
  --page:#0b0d12;--surface:#161a22;--surface-2:#1e2430;--ink:#e8eaed;--ink-2:#9aa3ae;
  --hair:#272d39;--axis:#3a4150;--ring:rgba(255,255,255,.10);
  --accent:#38bdf8;--accent-ink:#06121c;
  --s1:#338ced;--s2:#e76624;--s3:#00a888;--s4:#d28e05;--s5:#e24d8b;--s6:#0aac23;
  --s4-ink:#ffffff;--up:#53c556;--down:#f07b7b;
}
*{box-sizing:border-box;margin:0;padding:0}
html{scroll-behavior:smooth;scroll-padding-top:110px}
body{background:var(--page);color:var(--ink);font-family:var(--font);font-size:14px;line-height:1.45}
a{color:var(--accent)}
.muted{color:var(--ink-2)} .small{font-size:12px}
[dir="rtl"]{text-align:right}

/* header */
.top{position:sticky;top:0;z-index:50;background:var(--surface);border-bottom:1px solid var(--hair)}
.top-row{max-width:1320px;margin:0 auto;padding:10px 16px;display:flex;align-items:center;gap:12px;flex-wrap:wrap}
.brand{display:flex;align-items:center;gap:10px;font-weight:700;font-size:16px;white-space:nowrap}
.mark{width:28px;height:28px;border-radius:8px;background:var(--brand);color:#fff;display:grid;place-items:center;font-weight:800;font-size:15px}
.period{font-size:12px;color:var(--ink-2)}
.controls{margin-left:auto;display:flex;gap:8px;align-items:center;flex-wrap:wrap}
select,input[type=date],input[type=search],input[type=password]{font:inherit;font-size:13px;color:var(--ink);background:var(--surface);
  border:1px solid var(--hair);border-radius:8px;padding:6px 9px}
button{font:inherit;cursor:pointer}
.btn{background:var(--accent);color:var(--accent-ink);border:0;border-radius:8px;padding:7px 14px;font-size:13px;font-weight:600}
.btn.ghost{background:transparent;color:var(--ink);border:1px solid var(--hair)}
.btn:disabled{opacity:.6;cursor:wait}
.tabs{max-width:1320px;margin:0 auto;padding:0 16px;display:flex;gap:4px;overflow-x:auto;scrollbar-width:none}
.tabs a{color:var(--ink-2);text-decoration:none;font-size:13px;padding:8px 10px;border-bottom:2px solid transparent;white-space:nowrap}
.tabs a:hover{color:var(--ink);border-bottom-color:var(--hair)}

main{max-width:1320px;margin:0 auto;padding:20px 16px 48px}
section{margin-top:36px}
section:first-child{margin-top:0}
h2{font-size:18px;font-weight:650;margin-bottom:4px}
.lede{color:var(--ink-2);font-size:13px;margin-bottom:14px}
.card{background:var(--surface);border:1px solid var(--hair);border-radius:12px;padding:16px}

/* overview */
.hero{display:grid;grid-template-columns:minmax(240px,320px) 1fr;gap:14px}
@media(max-width:820px){.hero{grid-template-columns:1fr}}
.hero-main{display:flex;flex-direction:column;justify-content:center;gap:6px}
.hero-label{font-size:13px;color:var(--ink-2)}
.hero-num{font-size:56px;font-weight:650;line-height:1;letter-spacing:-.02em}
.hero-sub{font-size:13px;color:var(--ink-2)}
.tiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:10px}
.tile{background:var(--surface);border:1px solid var(--hair);border-radius:12px;padding:12px 14px}
.t-label{font-size:12px;color:var(--ink-2)}
.t-value{font-size:22px;font-weight:600;margin-top:2px}
.t-sub{font-size:11px;color:var(--ink-2);min-height:1em}
.wow{margin-top:14px}
.wow-head{font-size:12px;color:var(--ink-2);margin-bottom:8px}
.wow-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:10px}
.wow-cell{background:var(--surface);border:1px solid var(--hair);border-radius:12px;padding:12px 14px}
.wow-val{font-size:18px;font-weight:600}
.delta{font-size:12px;font-weight:600}
.delta.up{color:var(--up)} .delta.down{color:var(--down)} .delta.flat{color:var(--ink-2)}

/* status pills: colour + icon + label, never colour alone */
.pill{display:inline-flex;align-items:center;gap:5px;font-size:11px;font-weight:600;color:var(--ink);
  padding:2px 8px 2px 4px;border-radius:999px;background:var(--surface-2);white-space:nowrap}
.pill .pi{width:16px;height:16px;border-radius:50%;display:grid;place-items:center;font-size:10px;font-weight:800;color:#fff}
.pill.good .pi{background:var(--good)} .pill.warning .pi{background:var(--warning);color:#0b0b0b}
.pill.critical .pi{background:var(--critical)} .pill.neutral .pi{background:var(--axis);color:var(--ink)}
.pill.info .pi{background:var(--s1)}

/* insights */
.insights{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:10px}
.insight{background:var(--surface);border:1px solid var(--hair);border-radius:12px;padding:14px 16px;position:relative;overflow:hidden}
.insight::before{content:"";position:absolute;top:0;bottom:0;inset-inline-start:0;width:3px;background:var(--axis)}
.insight.good::before{background:var(--good)} .insight.warning::before{background:var(--warning)}
.insight.critical::before{background:var(--critical)} .insight.info::before{background:var(--s1)}
.insight h3{font-size:14px;font-weight:650;margin:8px 0 4px}
.insight p{font-size:13px;color:var(--ink-2);line-height:1.7}
.actions3{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin-top:12px}
@media(max-width:900px){.actions3{grid-template-columns:1fr}}
.actions3 h3{font-size:14px;margin-bottom:8px;display:flex;gap:8px;align-items:center}
.alist{list-style:none;display:flex;flex-direction:column;gap:8px}
.alist li{font-size:13px;border-top:1px solid var(--hair);padding-top:8px}
.alist li:first-child{border-top:0;padding-top:0}
.alist .nm{font-weight:600;overflow-wrap:anywhere}
.alist .meta{font-size:12px;color:var(--ink-2)}

/* charts */
.charts{display:grid;grid-template-columns:1fr 1fr;gap:12px}
@media(max-width:820px){.charts{grid-template-columns:1fr}}
.chart h3{font-size:13px;font-weight:600;margin-bottom:2px}
.chart .cap{font-size:12px;color:var(--ink-2);margin-bottom:8px}
.chart .cv{position:relative;height:220px}
.tableview{margin-top:12px}
.tableview summary{cursor:pointer;color:var(--accent);font-size:13px}

/* funnel */
.f-row{display:grid;grid-template-columns:minmax(120px,180px) 110px 1fr;gap:12px;align-items:center;padding:10px 0;border-top:1px solid var(--hair)}
.f-row:first-child{border-top:0}
.f-name{font-weight:600;font-size:13px}
.f-count{font-variant-numeric:tabular-nums;text-align:right;font-size:15px;font-weight:600}
.f-step{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.f-rate{font-variant-numeric:tabular-nums;font-weight:600;min-width:52px}
.f-bench{font-size:12px;color:var(--ink-2)}
.meter{flex:1;min-width:100px;max-width:280px;height:8px;border-radius:999px;background:var(--surface-2);overflow:hidden}
.meter span{display:block;height:100%;border-radius:999px}
.meter.good span{background:var(--good)} .meter.warning span{background:var(--warning)} .meter.critical span{background:var(--critical)}
@media(max-width:640px){.f-row{grid-template-columns:1fr auto}.f-step{grid-column:1/-1}}

/* objective mix */
.segbar{display:flex;gap:2px;height:28px;margin:4px 0 10px}
.seg{border-radius:4px;display:flex;align-items:center;padding-left:8px;min-width:3px;color:#fff;font-size:12px;font-weight:600;outline-offset:2px}
.seg.s4{color:var(--s4-ink)}
.s1{background:var(--s1)} .s2{background:var(--s2)} .s3{background:var(--s3)}
.s4{background:var(--s4)} .s5{background:var(--s5)} .s6{background:var(--s6)}
.legend{display:flex;gap:14px;flex-wrap:wrap;font-size:12px;color:var(--ink-2);margin-bottom:12px}
.lg{display:inline-flex;align-items:center;gap:6px}
.sw{display:inline-block;width:10px;height:10px;border-radius:3px;margin-right:6px;vertical-align:-1px}
.lg .sw{margin-right:0}

/* tables */
.tbl-wrap{overflow-x:auto;border:1px solid var(--hair);border-radius:12px;background:var(--surface)}
.tbl{width:100%;border-collapse:collapse;font-size:13px}
.tbl th{position:sticky;top:0;background:var(--surface-2);color:var(--ink-2);font-weight:600;font-size:12px;text-align:left;padding:9px 10px;white-space:nowrap}
.tbl th.n,.tbl td.n{text-align:right}
.tbl td{padding:9px 10px;border-top:1px solid var(--hair);vertical-align:middle}
.tbl td.n{font-variant-numeric:tabular-nums;white-space:nowrap}
.tbl tbody tr:hover td{background:var(--surface-2)}
.tbl td.name{min-width:240px;max-width:380px}
.tbl .nm{font-weight:600;overflow-wrap:anywhere}
.tbl .sub{font-size:11px;color:var(--ink-2);overflow-wrap:anywhere}
.tbl th button{all:unset;cursor:pointer}
.tbl th button:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.tbl th[aria-sort="descending"] button::after{content:" ↓"} .tbl th[aria-sort="ascending"] button::after{content:" ↑"}
.tbl-tools{display:flex;justify-content:space-between;align-items:center;gap:10px;margin-bottom:8px;flex-wrap:wrap}
.tbl-tools input{min-width:220px}

/* tooltip + dialog */
#tip{position:fixed;z-index:80;pointer-events:none;background:var(--ink);color:var(--surface);font-size:12px;
  padding:6px 9px;border-radius:6px;opacity:0;transition:opacity .1s;white-space:nowrap}
dialog{margin:auto;border:1px solid var(--hair);border-radius:14px;background:var(--surface);color:var(--ink);padding:20px;width:min(460px,calc(100vw - 32px))}
dialog::backdrop{background:rgba(0,0,0,.5)}
dialog h3{font-size:16px;margin-bottom:8px}
dialog p{font-size:13px;color:var(--ink-2);line-height:1.8;margin-bottom:10px}
dialog input{width:100%;margin-bottom:10px;font-family:ui-monospace,monospace}
.log{font-family:ui-monospace,monospace;font-size:11px;color:var(--ink-2);background:var(--surface-2);border-radius:8px;
  padding:8px 10px;max-height:160px;overflow-y:auto;margin-bottom:10px;display:none}
.dlg-actions{display:flex;gap:8px;justify-content:flex-end}
footer{max-width:1320px;margin:0 auto;padding:0 16px 32px;font-size:12px;color:var(--ink-2)}
.empty{padding:40px;text-align:center}

@media print{
  .top .controls,.tabs,.tbl-tools input,.tableview summary{display:none}
  .top{position:static}
  body{background:#fff}
  section{break-inside:avoid}
}
"""

JS = r"""
(function(){
'use strict';
const D = JSON.parse(document.getElementById('pixi-data').textContent);
const root = document.documentElement;
const css = n => getComputedStyle(root).getPropertyValue(n).trim();
const nf = (d=0) => new Intl.NumberFormat('en-US',{minimumFractionDigits:d,maximumFractionDigits:d});
const axisFmt = v => Math.abs(v) >= 10000 ? new Intl.NumberFormat('en-US',{notation:'compact',maximumFractionDigits:1}).format(v) : nf(0).format(v);

/* ── theme ── */
const THEME_KEY = 'pixi_theme';
function store(k, v){ try { v === undefined ? localStorage.removeItem(k) : localStorage.setItem(k, v); } catch(e){} }
function read(k){ try { return localStorage.getItem(k); } catch(e){ return null; } }
const saved = read(THEME_KEY);
if (saved === 'light' || saved === 'dark') root.dataset.theme = saved;
const isDark = () => root.dataset.theme ? root.dataset.theme === 'dark' : matchMedia('(prefers-color-scheme: dark)').matches;
const themeBtn = document.getElementById('themeBtn');
function syncThemeBtn(){ themeBtn.textContent = isDark() ? '☀︎' : '☾'; themeBtn.setAttribute('aria-label', isDark() ? 'Switch to light theme' : 'Switch to dark theme'); }
themeBtn.addEventListener('click', () => { root.dataset.theme = isDark() ? 'light' : 'dark'; store(THEME_KEY, root.dataset.theme); syncThemeBtn(); drawCharts(); });
matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => { syncThemeBtn(); drawCharts(); });
syncThemeBtn();

/* ── charts (one measure per chart, one axis each) ── */
const targetLine = {
  id: 'targetLine',
  afterDatasetsDraw(chart, _a, o){
    if (o == null || o.value == null) return;
    const {ctx, chartArea:a, scales:{y}} = chart;
    const yy = y.getPixelForValue(o.value);
    if (yy < a.top || yy > a.bottom) return;
    ctx.save(); ctx.strokeStyle = o.color; ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(a.left, yy); ctx.lineTo(a.right, yy); ctx.stroke();
    ctx.fillStyle = o.text; ctx.font = '11px ' + css('--font'); ctx.textAlign = 'right';
    ctx.fillText(o.label, a.right - 4, yy - 5); ctx.restore();
  }
};
let charts = [];
function alpha(c, a){ const n = parseInt(c.slice(1), 16); return `rgba(${n>>16&255},${n>>8&255},${n&255},${a})`; }
function drawCharts(){
  charts.forEach(c => c.destroy()); charts = [];
  if (!D.daily.labels.length || typeof Chart === 'undefined') return;
  const ink2 = css('--ink-2'), hair = css('--hair'), axis = css('--axis'), s1 = css('--s1'), surf = css('--surface');
  Chart.defaults.font.family = css('--font'); Chart.defaults.color = ink2;
  const opts = (fmt, yfmt, target) => ({
    responsive: true, maintainAspectRatio: false, animation: false,
    interaction: {mode: 'index', intersect: false},
    plugins: {
      legend: {display: false},
      tooltip: {displayColors: false, callbacks: {label: c => c.parsed.y == null ? 'no purchases' : fmt(c.parsed.y)}},
      targetLine: target || null,
    },
    scales: {
      x: {grid: {display: false}, border: {color: axis}, ticks: {maxRotation: 0, autoSkipPadding: 12}},
      y: {beginAtZero: true, grid: {color: hair}, border: {display: false}, ticks: {callback: yfmt, maxTicksLimit: 5}},
    },
  });
  const cur = ' ' + D.currency;
  const bar = (id, data, fmt) => charts.push(new Chart(document.getElementById(id), {
    type: 'bar',
    data: {labels: D.daily.labels, datasets: [{data, backgroundColor: s1, hoverBackgroundColor: s1, maxBarThickness: 24,
      borderRadius: {topLeft: 4, topRight: 4}, borderSkipped: 'start'}]},
    options: opts(fmt, axisFmt), plugins: [targetLine],
  }));
  const line = (id, data, fmt, yfmt, target) => charts.push(new Chart(document.getElementById(id), {
    type: 'line',
    data: {labels: D.daily.labels, datasets: [{data, borderColor: s1, backgroundColor: alpha(s1, .10), fill: true, borderWidth: 2,
      tension: .3, pointRadius: 0, pointHoverRadius: 5, pointHoverBorderWidth: 2, pointHoverBorderColor: surf,
      pointHoverBackgroundColor: s1, spanGaps: false, borderCapStyle: 'round', borderJoinStyle: 'round'}]},
    options: opts(fmt, yfmt, target), plugins: [targetLine],
  }));
  bar('spendChart', D.daily.spend, v => nf(0).format(v) + cur);
  bar('purChart', D.daily.purchases, v => nf(0).format(v) + ' purchases');
  line('roasChart', D.daily.roas, v => v.toFixed(2) + 'x', v => v.toFixed(1) + 'x',
       {value: D.targets.roas, color: axis, text: ink2, label: 'target ' + D.targets.roas + 'x'});
  line('cpoChart', D.daily.cpo, v => nf(0).format(v) + cur, axisFmt);
}
if (document.readyState === 'complete') drawCharts(); else addEventListener('load', drawCharts);

/* ── hover tip for the objective bar ── */
const tip = document.getElementById('tip');
function showTip(el, x, y){ tip.textContent = el.dataset.tip; tip.style.opacity = 1;
  const r = tip.getBoundingClientRect(); tip.style.left = Math.min(x + 12, innerWidth - r.width - 8) + 'px'; tip.style.top = (y - r.height - 10) + 'px'; }
document.querySelectorAll('[data-tip]').forEach(el => {
  el.addEventListener('mousemove', e => showTip(el, e.clientX, e.clientY));
  el.addEventListener('focus', () => { const r = el.getBoundingClientRect(); showTip(el, r.left, r.top); });
  ['mouseleave', 'blur'].forEach(ev => el.addEventListener(ev, () => tip.style.opacity = 0));
});

/* ── sortable + filterable tables ── */
document.querySelectorAll('table.sortable').forEach(tbl => {
  const ths = [...tbl.tHead.rows[0].cells];
  ths.forEach((th, idx) => {
    const btn = th.querySelector('button'); if (!btn) return;
    btn.addEventListener('click', () => {
      const asc = th.getAttribute('aria-sort') === 'descending';
      ths.forEach(t => t.removeAttribute('aria-sort'));
      th.setAttribute('aria-sort', asc ? 'ascending' : 'descending');
      const body = tbl.tBodies[0];
      const val = tr => { const c = tr.cells[idx]; return c.dataset.v !== undefined ? parseFloat(c.dataset.v) : c.textContent.toLowerCase(); };
      [...body.rows].sort((a, b) => { const x = val(a), y = val(b); const r = x < y ? -1 : x > y ? 1 : 0; return asc ? r : -r; })
        .forEach(tr => body.appendChild(tr));
    });
  });
});
document.querySelectorAll('input[data-filter]').forEach(inp => {
  const tbl = document.getElementById(inp.dataset.filter);
  inp.addEventListener('input', () => { const q = inp.value.trim().toLowerCase();
    [...tbl.tBodies[0].rows].forEach(tr => tr.hidden = q && !tr.dataset.name.includes(q)); });
});

/* ── refresh: browser → GitHub Actions workflow_dispatch ── */
const GH = {owner: 'mohameddezzatt300-bit', repo: 'media-buyer-dashboard', wf: 'refresh-pixi.yml', ref: 'main'};
const PAT_KEY = 'gh_pat_pixi';
const dlg = document.getElementById('refreshDlg'), logEl = document.getElementById('dlgLog');
const preset = document.getElementById('preset'), since = document.getElementById('since'), until = document.getElementById('until');
if ([...preset.options].some(o => o.value === D.preset)) preset.value = D.preset;
if (D.preset === 'custom') { preset.value = 'custom'; since.value = D.since; until.value = D.until; }
function syncCustom(){ const c = preset.value === 'custom'; since.hidden = until.hidden = !c;
  if (c && !since.value) { const t = new Date(), m = new Date(); m.setDate(t.getDate() - 30);
    since.value = m.toISOString().slice(0, 10); until.value = t.toISOString().slice(0, 10); } }
preset.addEventListener('change', syncCustom); syncCustom();

function log(msg){ logEl.style.display = 'block'; logEl.insertAdjacentHTML('beforeend', `<div>[${new Date().toLocaleTimeString()}] ${msg}</div>`); logEl.scrollTop = logEl.scrollHeight; }
function setMode(setup){
  document.getElementById('patRow').hidden = !setup;
  document.getElementById('dlgTitle').textContent = setup ? 'GitHub token needed' : 'Refreshing dashboard';
  document.getElementById('dlgBody').hidden = !setup;
}
const gh = (path, opts = {}) => fetch('https://api.github.com' + path, {...opts, headers: {
  'Authorization': 'Bearer ' + read(PAT_KEY), 'Accept': 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28', ...(opts.headers || {})}});
const sleep = ms => new Promise(r => setTimeout(r, ms));

async function waitForNewBuild(){
  log('⏳ بستنى النسخة الجديدة من الصفحة تتنشر…');
  for (let i = 0; i < 36; i++) {
    await sleep(5000);
    try {
      const txt = await (await fetch(location.pathname + '?t=' + Date.now(), {cache: 'no-store'})).text();
      const m = txt.match(/name="generated-at" content="([^"]+)"/);
      if (m && m[1] !== D.generatedAt) { log('✅ جاهز — بعمل reload'); location.reload(); return; }
    } catch (e) {}
  }
  log('⚠️ الداتا اتسحبت بس الصفحة لسه ما اتحدّثتش. اعمل reload بعد دقيقة.');
}

async function refresh(){
  let inputs = {date_preset: preset.value, time_range_since: '', time_range_until: ''};
  if (preset.value === 'custom') {
    if (!since.value || !until.value || since.value > until.value) { alert('اختار تاريخ بداية قبل تاريخ النهاية'); return; }
    inputs = {date_preset: 'last_30d', time_range_since: since.value, time_range_until: until.value};
  }
  if (!read(PAT_KEY)) { setMode(true); dlg.showModal(); return; }
  setMode(false); logEl.innerHTML = ''; dlg.showModal();
  const btn = document.getElementById('refreshBtn'); btn.disabled = true;
  try {
    const started = Date.now();
    const res = await gh(`/repos/${GH.owner}/${GH.repo}/actions/workflows/${GH.wf}/dispatches`, {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({ref: GH.ref, inputs})});
    if (res.status === 401 || res.status === 403) { store(PAT_KEY); log('❌ التوكين مرفوض — اتمسح. دوس Refresh تاني وحط توكين جديد.'); return; }
    if (res.status !== 204) { log('❌ GitHub ' + res.status + ': ' + (await res.text()).slice(0, 200)); return; }
    log('✓ الـ workflow اشتغل (' + (inputs.time_range_since ? inputs.time_range_since + ' → ' + inputs.time_range_until : inputs.date_preset) + ')');
    let runId = null;
    for (let i = 0; i < 15 && !runId; i++) {
      await sleep(4000);
      try { const d = await (await gh(`/repos/${GH.owner}/${GH.repo}/actions/workflows/${GH.wf}/runs?per_page=1&event=workflow_dispatch`)).json();
        const r = d.workflow_runs && d.workflow_runs[0];
        if (r && new Date(r.created_at).getTime() >= started - 30000) { runId = r.id; log('✓ run #' + runId + ' — بسحب الداتا من Meta…'); } } catch (e) {}
    }
    if (!runId) { log('⚠️ مش لاقي الـ run. اعمل reload بعد دقيقتين.'); return; }
    for (let i = 0; i < 60; i++) {
      await sleep(5000);
      try { const r = await (await gh(`/repos/${GH.owner}/${GH.repo}/actions/runs/${runId}`)).json();
        if (r.status === 'completed') {
          if (r.conclusion === 'success') { log('✓ الداتا اتسحبت والداشبورد اتبنى'); await waitForNewBuild(); }
          else log('❌ الـ workflow فشل (' + r.conclusion + '). افتح <a href="' + r.html_url + '" target="_blank" rel="noopener">اللوج</a> — غالباً الـ Meta token محتاج يتجدّد.');
          return;
        }
        if (i % 3 === 0) log('… ' + r.status);
      } catch (e) {}
    }
    log('⚠️ أخد وقت أكتر من المتوقع. اعمل reload بعد شوية.');
  } finally { btn.disabled = false; }
}
document.getElementById('refreshBtn').addEventListener('click', refresh);
document.getElementById('savePat').addEventListener('click', () => {
  const v = document.getElementById('patInput').value.trim();
  if (!/^(ghp_|github_pat_)/.test(v)) { alert('التوكين لازم يبدأ بـ ghp_ أو github_pat_'); return; }
  store(PAT_KEY, v); document.getElementById('patInput').value = ''; dlg.close(); refresh();
});
document.getElementById('closeDlg').addEventListener('click', () => dlg.close());
})();
"""


def render(d):
    acct = d.get("account") or {}
    cur = acct.get("currency") or "EGP"
    dr = d.get("date_range") or {}
    s = d.get("summary") or {}
    generated_at = d.get("generated_at") or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    local_now, tz_ok = local_today(acct.get("timezone_name") or "Africa/Cairo", generated_at)
    tz_label = (acct.get("timezone_name") or "UTC").split("/")[-1].replace("_", " ") if tz_ok else "UTC"
    updated = local_now.strftime("%-d %b %Y, %H:%M") + f" ({tz_label})"

    spend = s.get("spend", 0) or 0
    pur = s.get("purchases", 0) or 0
    rev = s.get("revenue", 0) or 0
    roas = safe_div(rev, spend)
    cpo = safe_div(spend, pur)
    aov = safe_div(rev, pur)
    link_clicks = s.get("link_clicks", 0) or 0
    link_ctr = s.get("link_ctr") or safe_div(link_clicks * 100, s.get("impressions", 0))

    # Campaigns
    camps = []
    for c in d.get("campaigns") or []:
        c = dict(c)
        c["group"] = objective_group(c)
        i = c["insights"]
        c["roas"] = safe_div(i["revenue"], i["spend"])
        c["verdict"] = verdict(i["spend"], i["purchases"], i["revenue"])
        camps.append(c)
    camps.sort(key=lambda c: -c["insights"]["spend"])
    camp_group = {c["id"]: c["group"] for c in camps}

    groups = {}
    for key, *_ in GROUPS:
        members = [c for c in camps if c["group"] == key]
        if members:
            groups[key] = {**totals([c["insights"] for c in members]), "count": len(members)}

    # Ads
    ads = []
    for a in d.get("ads") or []:
        a = dict(a)
        a["group"] = camp_group.get(a.get("campaign_id"), "engagement")
        a["roas"] = safe_div(a["revenue"], a["spend"])
        a["verdict"] = verdict(a["spend"], a["purchases"], a["revenue"])
        ads.append(a)
    ads.sort(key=lambda a: -a["spend"])
    fatigued = [a for a in ads if a["frequency"] > MAX_FREQUENCY and a["spend"] >= MIN_SPEND / 2
                and link_ctr and a["link_ctr"] < link_ctr * 0.8]
    fatigued_ids = {a["id"] for a in fatigued}

    daily = sorted(d.get("daily") or [], key=lambda r: r.get("date_start") or "")
    wow = week_compare(daily, local_now.strftime("%Y-%m-%d"))
    funnel = funnel_rows_for(s)
    insights = build_insights(s, cur, groups, camps, fatigued, funnel, wow)

    # Action lists
    sales_c = [c for c in camps if c["group"] == "sales"]
    scale = sorted([c for c in sales_c if c["verdict"] == "good"], key=lambda c: -c["roas"])[:6]
    watch = sorted([c for c in sales_c if c["verdict"] == "warning"], key=lambda c: -c["insights"]["spend"])[:6]
    cut = sorted([c for c in sales_c if c["verdict"] == "critical"], key=lambda c: -c["insights"]["spend"])[:6]

    def camp_li(c):
        i = c["insights"]
        b = f" · budget {num(c['budget'])}/{'day' if c['budget_type'] == 'daily' else 'life'}" if c.get("budget") else ""
        return (f'<div class="nm">{h(c["name"])}</div><div class="meta">ROAS {roas_txt(c["roas"])} · '
                f'{num(i["purchases"])} purchases · {num(i["spend"])} {cur} spent{b}</div>')

    def ad_li(a):
        return (f'<div class="nm">{h(a["name"])}</div><div class="meta">freq {a["frequency"]:.2f} · '
                f'link CTR {a["link_ctr"]:.2f}% (account {link_ctr:.2f}%) · {num(a["spend"])} {cur}</div>')

    # Daily chart data
    chart_data = {
        "currency": cur,
        "generatedAt": generated_at,
        "preset": dr.get("preset") or "",
        "since": dr.get("since") or "",
        "until": dr.get("until") or "",
        "targets": {"roas": TARGET_ROAS},
        "daily": {
            "labels": [short_date(r.get("date_start")) for r in daily],
            "spend": [round(r.get("spend", 0), 2) for r in daily],
            "purchases": [r.get("purchases", 0) for r in daily],
            "roas": [round(safe_div(r["revenue"], r["spend"]), 3) if r.get("spend") else None for r in daily],
            "cpo": [round(safe_div(r["spend"], r["purchases"]), 2) if r.get("purchases") else None for r in daily],
        },
    }
    data_json = json.dumps(chart_data, ensure_ascii=False).replace("</", "<\\/")

    period = f"{long_date(dr.get('start'))} – {long_date(dr.get('stop'))}" if dr.get("start") else "No data"
    roas_status = "good" if roas >= TARGET_ROAS else ("warning" if roas >= MIN_ROAS else "critical")
    has_data = spend > 0

    tiles = [
        tile("Spend", num(spend), cur),
        tile("Revenue", num(rev), cur),
        tile("Purchases", num(pur), "orders tracked by Meta"),
        tile("Cost per order", num(cpo) if pur else "—", f"{cur} · CPO"),
        tile("Avg order value", num(aov) if pur else "—", f"{cur} · AOV"),
        tile("Link CTR", f"{link_ctr:.2f}%", f"{num(link_clicks)} link clicks"),
        tile("CPM", num(s.get("cpm", 0), 1), f"{cur} per 1,000"),
        tile("Cost per link click", num(safe_div(spend, link_clicks), 2) if link_clicks else "—", cur),
        tile("Reach", compact(s.get("reach", 0)), "unique people"),
        tile("Frequency", f"{s.get('frequency', 0):.2f}x", "avg views per person"),
        tile("Add to cart", num(s.get("add_to_cart", 0)), ""),
        tile("Checkouts", num(s.get("initiate_checkout", 0)), "started"),
    ]
    if s.get("messages_started"):
        tiles.append(tile("Conversations", num(s["messages_started"]), "messaging started"))

    insight_html = "".join(
        f'<article class="insight {lvl}" dir="rtl">{pill(lvl, {"good": "Good", "warning": "Watch", "critical": "Act now", "info": "Note"}[lvl])}'
        f'<h3>{title}</h3><p>{body}</p></article>' for lvl, title, body in insights
    ) or '<p class="muted">Nothing flagged for this period.</p>'

    def th(label, numeric=True, sort="", plain=False):
        cls = ' class="n"' if numeric else ""
        aria = f' aria-sort="{sort}"' if sort else ""
        inner = h(label) if plain else f"<button type='button'>{h(label)}</button>"
        return f"<th{cls}{aria}>{inner}</th>"

    body_main = f"""
<section id="overview">
  <h2>Overview</h2>
  <p class="lede">{h(acct.get('name') or 'PIXI')} · {period}</p>
  <div class="hero">
    <div class="card hero-main">
      <div class="hero-label">Return on ad spend</div>
      <div class="hero-num">{roas_txt(roas) if pur else '—'}</div>
      <div>{pill(roas_status, 'Above target' if roas_status == 'good' else ('Below target' if roas_status == 'warning' else 'Losing money')) if pur else ''}</div>
      <div class="hero-sub">{num(rev)} {cur} revenue on {num(spend)} {cur} spend · target {TARGET_ROAS:g}x</div>
    </div>
    <div class="tiles">{''.join(tiles)}</div>
  </div>
  {wow_strip(wow, cur)}
</section>

<section id="actions">
  <h2>What to do now</h2>
  <p class="lede">Flags computed from the targets in the footer. Sales campaigns only for Scale / Watch / Cut.</p>
  <div class="insights">{insight_html}</div>
  <div class="actions3">
    <div class="card"><h3>{pill('good')} {len(scale)} campaigns</h3>
      {action_list(scale, f'Nothing at ROAS ≥ {TARGET_ROAS:g}x with {num(MIN_SPEND)} {cur}+ spend yet.', camp_li)}</div>
    <div class="card"><h3>{pill('warning')} {len(watch)} campaigns</h3>
      {action_list(watch, 'Nothing in the middle band.', camp_li)}</div>
    <div class="card"><h3>{pill('critical')} {len(cut)} campaigns</h3>
      {action_list(cut, 'No budget drains. 👌', camp_li)}</div>
  </div>
  <div class="card" style="margin-top:10px"><h3 style="font-size:14px;margin-bottom:8px">{pill('warning', 'Fatigue')} {len(fatigued)} ads need new creative</h3>
    {action_list(fatigued[:8], f'No ad is above {MAX_FREQUENCY:g}x frequency with a falling CTR.', ad_li)}</div>
</section>

<section id="trends">
  <h2>Daily trends</h2>
  <p class="lede">{len(daily)} days. Hover a day for its value.</p>
  <div class="charts">
    <div class="card chart"><h3>Spend</h3><div class="cap">{cur} per day</div><div class="cv"><canvas id="spendChart" aria-label="Daily spend"></canvas></div></div>
    <div class="card chart"><h3>Purchases</h3><div class="cap">orders per day</div><div class="cv"><canvas id="purChart" aria-label="Daily purchases"></canvas></div></div>
    <div class="card chart"><h3>ROAS</h3><div class="cap">revenue ÷ spend, line at target {TARGET_ROAS:g}x</div><div class="cv"><canvas id="roasChart" aria-label="Daily ROAS"></canvas></div></div>
    <div class="card chart"><h3>Cost per order</h3><div class="cap">{cur}; gaps are days with no purchases</div><div class="cv"><canvas id="cpoChart" aria-label="Daily cost per order"></canvas></div></div>
  </div>
  {daily_table(daily, cur)}
</section>

<section id="funnel">
  <h2>Funnel</h2>
  <p class="lede">Each step's rate is against the step above it. Benchmarks are rough e-commerce ranges, not PIXI history.</p>
  <div class="card">{funnel_html(funnel)}</div>
</section>

<section id="mix">
  <h2>Spend by objective</h2>
  <p class="lede">Campaigns grouped by Meta objective (message campaigns detected by name or results).</p>
  <div class="card">{mix_html(groups, spend, cur)}</div>
</section>

<section id="campaigns">
  <h2>Campaigns</h2>
  <div class="tbl-tools"><p class="lede" style="margin:0">{len(camps)} campaigns with spend. Click a column to sort.</p>
    <input type="search" placeholder="Filter campaigns…" data-filter="campTable" aria-label="Filter campaigns"></div>
  <div class="tbl-wrap"><table class="tbl sortable" id="campTable"><thead><tr>
    {th('Campaign', False)}{th('Budget')}{th('Spend', sort='descending')}{th('Share')}{th('Purchases')}{th('CPO')}{th('ROAS')}
    {th('Link CTR')}{th('CPM')}{th('Freq')}{th('Verdict', False)}
  </tr></thead><tbody>{campaign_rows(camps, spend)}</tbody></table></div>
</section>

<section id="ads">
  <h2>Ads</h2>
  <div class="tbl-tools"><p class="lede" style="margin:0">Top {min(len(ads), 60)} of {len(ads)} ads by spend.</p>
    <input type="search" placeholder="Filter ads or campaigns…" data-filter="adTable" aria-label="Filter ads"></div>
  <div class="tbl-wrap"><table class="tbl sortable" id="adTable"><thead><tr>
    {th('Ad', False)}{th('Spend', sort='descending')}{th('Purchases')}{th('CPO')}{th('ROAS')}{th('Link CTR')}{th('Freq')}{th('Verdict', False)}
  </tr></thead><tbody>{ad_rows(ads[:60], fatigued_ids)}</tbody></table></div>
</section>
"""
    if not has_data:
        body_main = (f'<section><div class="card empty"><h2>No spend in this period</h2>'
                     f'<p class="lede">{period}. Pick another range and press Refresh.</p></div></section>')

    acct_id = (acct.get("id") or "").replace("act_", "")
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="generated-at" content="{h(generated_at)}">
<title>PIXI Ads Dashboard</title>
<script>try{{var t=localStorage.getItem('pixi_theme');if(t==='light'||t==='dark')document.documentElement.dataset.theme=t}}catch(e){{}}</script>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.0/dist/chart.umd.min.js"></script>
<style>{CSS}</style>
</head>
<body>
<header class="top">
  <div class="top-row">
    <div class="brand"><span class="mark" aria-hidden="true">P</span>PIXI <span class="muted" style="font-weight:500">Meta Ads</span></div>
    <div class="period">{period} · updated {h(updated)}</div>
    <div class="controls">
      <select id="preset" aria-label="Date range">
        <option value="last_7d">Last 7 days</option><option value="last_14d">Last 14 days</option>
        <option value="last_30d">Last 30 days</option><option value="last_90d">Last 90 days</option>
        <option value="this_month">This month</option><option value="last_month">Last month</option>
        <option value="custom">Custom range…</option>
      </select>
      <input type="date" id="since" aria-label="Start date" hidden><input type="date" id="until" aria-label="End date" hidden>
      <button class="btn" id="refreshBtn" type="button">Refresh</button>
      <button class="btn ghost" id="themeBtn" type="button">☾</button>
    </div>
  </div>
  <nav class="tabs" aria-label="Sections">
    <a href="#overview">Overview</a><a href="#actions">What to do</a><a href="#trends">Trends</a>
    <a href="#funnel">Funnel</a><a href="#mix">Objectives</a><a href="#campaigns">Campaigns</a><a href="#ads">Ads</a>
  </nav>
</header>
<main>{body_main}</main>
<footer>
  Ad account {h(acct_id)} · {cur} · data from the Meta Marketing API, generated {h(generated_at)}.<br>
  Targets: Scale at ROAS ≥ {TARGET_ROAS:g}x · Cut below {MIN_ROAS:g}x · verdicts after {num(MIN_SPEND)} {cur} spend ·
  fatigue above {MAX_FREQUENCY:g}x frequency · CPO alert above {MAX_CPO_SHARE * 100:.0f}% of AOV.
  Purchases and revenue are what Meta attributes, not what the store recorded.
</footer>
<div id="tip" role="tooltip"></div>
<dialog id="refreshDlg">
  <h3 id="dlgTitle">GitHub token needed</h3>
  <p id="dlgBody" dir="rtl">زرار التحديث بيشغّل GitHub Action تسحب الداتا من Meta. محتاج GitHub token بصلاحية <strong>workflow</strong>
    — بيتحفظ في المتصفح ده بس. <a href="https://github.com/settings/tokens/new?scopes=repo,workflow&amp;description=PIXI+Dashboard" target="_blank" rel="noopener">اعمل token جديد</a></p>
  <div id="patRow"><input type="password" id="patInput" placeholder="ghp_… or github_pat_…" autocomplete="off" aria-label="GitHub token"></div>
  <div class="log" id="dlgLog" dir="rtl"></div>
  <div class="dlg-actions"><button class="btn ghost" id="closeDlg" type="button">Close</button>
    <button class="btn" id="savePat" type="button">Save &amp; refresh</button></div>
</dialog>
<script type="application/json" id="pixi-data">{data_json}</script>
<script>{JS}</script>
</body>
</html>
"""


def main(argv=None):
    p = argparse.ArgumentParser(description="Build the PIXI dashboard HTML.")
    p.add_argument("--data", default=str(HERE / "pixi_data.json"))
    p.add_argument("--out", default=str(HERE / "pixi_media_dashboard.html"))
    args = p.parse_args(argv)
    data_path = Path(args.data)
    if not data_path.exists():
        print(f"ERROR: {data_path} not found — run `python3 pull_meta.py --client pixi` first.", file=sys.stderr)
        return 1
    page = render(json.loads(data_path.read_text()))
    Path(args.out).write_text(page)
    print(f"✓ wrote {args.out} ({len(page) / 1024:.0f} KB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
