"""Durian Phytophthora rain alert (forecast based).

Checks MET Malaysia's 7-day forecast and active weather warnings (via the
data.gov.my open API) for each sampling site, and sends an alert when heavy
rain / thunderstorms are expected. Run once a day with a scheduler.

Standard library only. Python 3.8+.
Usage:  python durian_rain_alert.py [--days 3] [--debug] [--no-send]
Optional env vars for notifications:
  TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
  SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASS, MAIL_FROM, MAIL_TO
Output: alerts.json (latest result) and alert_state.json (stops repeat alerts).
"""
import argparse, json, os, smtplib, ssl, sys, urllib.parse, urllib.request
from datetime import date, timedelta
from email.message import EmailMessage

API = "https://api.data.gov.my/weather"

# --- EDIT ME: site label, state, forecast location (district/town name) -------
# Location names must match MET's forecast location names. Unmatched names are
# reported when you run with --debug, so you can correct them.
SITES = [
    ("Kg. Pasir Tumbuh",      "Kelantan", "Kota Bharu"),
    ("Sg. Kembong, Shah Alam", "Selangor", "Shah Alam"),
    ("Bukit Singkir, Yan",     "Kedah",    "Yan"),
    ("Bukit Siput, Segamat",   "Johor",    "Segamat"),
    ("Jln KL Lama, Bentong",   "Pahang",   "Bentong"),
    ("PLP Kalumpang",          "Selangor", "Hulu Selangor"),
    ("Kg. Perik, Kuala Nerang", "Kedah",   "Padang Terap"),
    ("Pengkalan Hulu",         "Perak",    "Hulu Perak"),
    ("Jln Pulau Manis",        "Pahang",   "Kuantan"),
    ("Kg. Badlishah",          "Kedah",    "Kulim"),
]

# --- Rain rules (forecast text is in Bahasa Melayu) ---------------------------
HIGH_WORDS = ["ribut petir", "hujan lebat"]   # -> HIGH
MODERATE_WORDS = ["hujan"]                    # -> MODERATE (any other rain)
WARNING_WORDS = ["hujan", "ribut petir", "rain", "thunderstorm"]
ALERT_LEVELS = {"HIGH"}                       # add "MODERATE" to be more sensitive


def get(path, **params):
    url = f"{API}/{path}?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "durian-rain-alert/1.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def classify(row):
    text = " ".join(str(row.get(k) or "") for k in
                    ("morning_forecast", "afternoon_forecast", "night_forecast", "summary_forecast")).lower()
    text = text.replace("tiada hujan", "")       # "no rain" must not count as rain
    if any(w in text for w in HIGH_WORDS):
        return "HIGH"
    if any(w in text for w in MODERATE_WORDS):
        return "MODERATE"
    return "LOW"


def site_forecast(site, days, debug):
    label, state, loc = site
    start, end = date.today(), date.today() + timedelta(days=days - 1)
    rows = get("forecast", icontains=f"{loc}@location__location_name",
               date_start=start.isoformat(), date_end=end.isoformat(), limit=50)
    if debug:
        print(f"[debug] {label}: {len(rows)} forecast rows for '{loc}'")
    if not rows:
        return {"site": label, "state": state, "location": loc, "matched": False, "days": []}
    out = []
    for r in sorted(rows, key=lambda x: x.get("date", "")):
        out.append({"date": r.get("date"), "level": classify(r),
                    "summary": r.get("summary_forecast"), "location": (r.get("location") or {}).get("location_name")})
        if debug:
            print("   ", out[-1])
    return {"site": label, "state": state, "location": loc, "matched": True, "days": out}


def warnings_for(sites, debug):
    try:
        data = get("warning", limit=50)
    except Exception as e:                       # warnings are a bonus, not essential
        print("warning endpoint failed:", e, file=sys.stderr)
        return {}
    hits = {}
    for w in data if isinstance(data, list) else []:
        blob = json.dumps(w, ensure_ascii=False).lower()
        if not any(k in blob for k in WARNING_WORDS):
            continue
        title = ((w.get("warning_issue") or {}).get("title_en")
                 or (w.get("warning_issue") or {}).get("title_bm") or "Weather warning")
        for label, state, loc in sites:
            if state.lower() in blob or loc.lower() in blob:
                hits.setdefault(label, []).append(title)
    if debug:
        print("[debug] warning matches:", hits)
    return hits


def build_alerts(days, debug):
    warn = warnings_for(SITES, debug)
    results, alerts = [], []
    for s in SITES:
        r = site_forecast(s, days, debug)
        r["warnings"] = sorted(set(warn.get(s[0], [])))
        results.append(r)
        bad = [d for d in r["days"] if d["level"] in ALERT_LEVELS]
        if bad or r["warnings"]:
            alerts.append(r)
    return results, alerts


def message(alerts):
    lines = ["Durian Phytophthora rain alert", ""]
    for r in alerts:
        lines.append(f"{r['site']} ({r['state']})")
        for d in r["days"]:
            if d["level"] in ALERT_LEVELS:
                lines.append(f"  {d['date']}: {d['level']} - {d['summary']}")
        for t in r["warnings"]:
            lines.append(f"  Warning: {t}")
    lines += ["", "Source: MET Malaysia via data.gov.my (forecast, not measured rainfall)."]
    return "\n".join(lines)


def send_telegram(text):
    tok, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not (tok and chat):
        return False
    body = urllib.parse.urlencode({"chat_id": chat, "text": text}).encode()
    urllib.request.urlopen(f"https://api.telegram.org/bot{tok}/sendMessage", body, timeout=30)
    return True


def send_email(text):
    host, to = os.getenv("SMTP_HOST"), os.getenv("MAIL_TO")
    if not (host and to):
        return False
    m = EmailMessage()
    m["Subject"], m["From"], m["To"] = "Durian rain alert", os.getenv("MAIL_FROM", os.getenv("SMTP_USER", "")), to
    m.set_content(text)
    with smtplib.SMTP(host, int(os.getenv("SMTP_PORT", "587"))) as s:
        s.starttls(context=ssl.create_default_context())
        if os.getenv("SMTP_USER"):
            s.login(os.getenv("SMTP_USER"), os.getenv("SMTP_PASS", ""))
        s.send_message(m)
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=3, help="forecast days to check (1-7)")
    ap.add_argument("--debug", action="store_true")
    ap.add_argument("--no-send", action="store_true")
    a = ap.parse_args()

    results, alerts = build_alerts(max(1, min(a.days, 7)), a.debug)
    json.dump({"generated": date.today().isoformat(), "alerts": alerts, "all": results},
              open("alerts.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    unmatched = [r["site"] for r in results if not r["matched"]]
    if unmatched:
        print("No forecast location matched for:", ", ".join(unmatched), "- fix names in SITES.")
    if not alerts:
        print("No alerts today.")
        return

    text = message(alerts)
    print(text)
    state_file = "alert_state.json"
    last = json.load(open(state_file)) if os.path.exists(state_file) else {}
    if last.get("text") == text and last.get("date") == date.today().isoformat():
        print("Same alert already sent today; skipping.")
        return
    if not a.no_send:
        sent = [n for n, f in (("telegram", send_telegram), ("email", send_email)) if f(text)]
        print("Sent via:", ", ".join(sent) or "nothing (no channel configured)")
        json.dump({"date": date.today().isoformat(), "text": text}, open(state_file, "w"))


if __name__ == "__main__":
    main()
