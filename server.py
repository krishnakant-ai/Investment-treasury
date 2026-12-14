"""SmartTreasury web app (Flask API + custom UI in static/index.html).
Run locally:  python server.py   then open http://localhost:8000"""
import io, json, os, time
os.environ.setdefault("OAUTH_REDIRECT", "http://localhost:8000/oauth2callback")
import pandas as pd
from flask import Flask, Response, redirect, request, send_file, session
import engine as E
import google_io as gio

app = Flask(__name__, static_folder="static", static_url_path="")
app.secret_key = os.getenv("SECRET_KEY", "dev-only-change-me")
if os.getenv("GOOGLE_CLIENT_ID") and os.getenv("GOOGLE_CLIENT_SECRET"):
    gio.configure_hosted(os.environ["GOOGLE_CLIENT_ID"], os.environ["GOOGLE_CLIENT_SECRET"], os.environ["OAUTH_REDIRECT"])


def _json(obj, code=200):
    return Response(json.dumps(obj, default=str), code, mimetype="application/json")


def _rows(df):
    def clean(v):
        if v is None or v is pd.NaT or (isinstance(v, float) and v != v): return None
        if hasattr(v, "isoformat"): return v.isoformat()[:10]
        return v.item() if hasattr(v, "item") else v
    return [{k: clean(v) for k, v in r.items()} for r in df.to_dict("records")] if len(df) else []


# ---- Google sign-in. Only the user's tokens go in the (signed) session cookie, never the client secret.
def _token():
    t = session.get("tok")
    if not t: return None
    body = next(iter(gio._client_config().values()))
    return {**t, "client_id": body["client_id"], "client_secret": body["client_secret"]}


@app.get("/")
def home(): return app.send_static_file("index.html")


@app.get("/login")
def login(): return redirect(gio.login_url())


@app.get("/oauth2callback")
def callback():
    if "code" in request.args:
        email, tok = gio.finish_login(request.args["code"])
        session["email"] = email
        session["tok"] = {k: tok.get(k) for k in ("token", "refresh_token", "token_uri", "scopes", "expiry")}
    return redirect("/?source=google")


@app.post("/logout")
def logout(): _CACHE.pop(session.get("email"), None); session.clear(); return _json({"ok": True})


@app.get("/api/me")
def me():
    st = gio.oauth_status()
    return _json({"email": session.get("email"), "google_ready": st["ok"], "setup": st["lines"]})


# ---- run the matcher
def _config(raw):
    cfg = {}
    for k, v in (raw or {}).items():
        if k not in E.DEFAULT_CONFIG or v in (None, ""): continue
        d = E.DEFAULT_CONFIG[k]
        cfg[k] = (pd.Timestamp(v).date() if k == "YEAR_END" else bool(v) if isinstance(d, bool)
                  else type(d)(float(v)) if isinstance(d, (int, float)) else str(v))
    return cfg


# ---- the signed-in user's data, cached for a few minutes so moving a slider doesn't re-read Google each time
_CACHE, _TTL = {}, 600


def _gc():
    if not session.get("email"): raise PermissionError("Please sign in with Google first.")
    return gio.gclient(session["email"], _token())


def _google(reload=False):
    """-> cache entry: raw Data rows + saved past payments for this user (read from Google when needed)."""
    email, now = session.get("email"), time.time()
    c = _CACHE.get(email)
    if c and not reload and now - c["t"] < _TTL: return c
    gc = _gc()
    ws, old_tab, created, url, note = gio.user_sheet(gc, session.get("sid"))
    hws, h_created = gio.history_store(gc, session.get("hid"))
    session["sid"], session["hid"] = ws.spreadsheet.id, hws.spreadsheet.id
    store, migrated = gio.read_store(hws), 0
    if h_created and old_tab is not None:            # one-time move of the old History tab into the history file
        legacy, _ = gio.norm_history(gio.load_sheet(old_tab))
        if len(legacy): store = legacy; gio.write_store(hws, store); migrated = len(legacy)
    c = dict(t=now, raw=gio.load_sheet(ws), store=store, url=url, hurl=hws.spreadsheet.url, created=created,
             note=note, migrated=migrated, old_tab=old_tab is not None)
    _CACHE[email] = c
    return c


def _store_only():
    """Saved past payments without the Data sheet (for 'Upload file' while signed in)."""
    if not session.get("email"): return None
    c = _CACHE.get(session["email"])
    if c: return c["store"]
    hws, _ = gio.history_store(_gc(), session.get("hid"), create=False)
    return gio.read_store(hws) if hws is not None else None


def _sig(df): return {tuple(map(str, r)) for r in df[gio.HISTORY_COLS].values.tolist()} if len(df) else set()


def _read_file(f, prefer=None):
    """Uploaded CSV / Excel -> (main table, History tab or None)"""
    if f.filename.lower().endswith(".csv"): return pd.read_csv(f), None
    book = pd.read_excel(f, sheet_name=None)
    hist = book.pop(gio.HISTORY_TAB, None)
    if prefer == "history" and hist is not None: return hist, None
    return next(iter(book.values())), hist


def _auto_values(raw, rel):
    """One value per Data row for the 'Auto Probability' column."""
    stats = {r["key"]: r["calc_probability"] for r in rel.to_dict("records")} if len(rel) else {}
    out = []
    for r in raw.to_dict("records"):
        amt = gio._num(r.get("Amount"))
        if not amt or amt < 0: out.append(""); continue
        if gio._to_date(r.get("Actual Date")): out.append("Received"); continue
        out.append(stats.get(E._key(r.get("Party", "")), "New client"))
    return out


def _analyze():
    src, reload = request.form.get("source", "demo"), request.form.get("reload") == "1"
    cfg = _config(json.loads(request.form.get("settings") or "{}"))
    sheet, hinfo = {}, {}
    if src == "google":
        c = _google(reload)
        raw = c["raw"]
        recs, pays, warns = gio.split_book(raw)
        # receivables marked as received in the Data sheet are added to the saved history
        paid = recs[recs["actual_date"].notna()]
        if len(paid):
            new, _ = gio.norm_history(pd.DataFrame({"Ref": paid["ref"], "Party": paid["party"], "Amount": paid["amount"],
                                                    "Expected Date": paid["expected_date"], "Actual Date": paid["actual_date"]}))
            if not _sig(new) <= _sig(c["store"]):
                c["store"] = gio.merge_history(c["store"], new)
                gio.write_store(_gc().open_by_key(session["hid"]).sheet1, c["store"])
        store = c["store"]
        sheet = {"url": c["url"], "created": c["created"], "note": c["note"]}
        hinfo = {"mode": "saved", "url": c["hurl"], "migrated": c["migrated"], "old_tab": c["old_tab"]}
        c["migrated"], c["created"] = 0, False
    elif src == "upload":
        f = request.files.get("file")
        if not f: raise ValueError("Choose a CSV or Excel file.")
        raw, file_hist = _read_file(f)
        recs, pays, warns = gio.split_book(raw)
        saved = _store_only()
        fh, _ = gio.norm_history(file_hist) if file_hist is not None else (pd.DataFrame(columns=gio.HISTORY_COLS), 0)
        store = gio.merge_history(saved if saved is not None else pd.DataFrame(columns=gio.HISTORY_COLS), fh)
        shown = saved if saved is not None else fh            # the panel counts what is SAVED, not this file's extra tab
        hinfo = {"mode": "saved" if saved is not None else "file", "from_file": len(fh),
                 "url": _CACHE.get(session.get("email"), {}).get("hurl")}
    else:
        raw = pd.DataFrame(gio.SAMPLE_ROWS, columns=gio.INPUT_COLS)
        recs, pays, warns = gio.split_book(raw)
        store, _ = gio.norm_history(pd.DataFrame(gio.SAMPLE_HISTORY, columns=gio.HISTORY_COLS))
        hinfo = {"mode": "demo"}
    if recs.empty and pays.empty: raise ValueError("No usable rows found. " + " ".join(warns[:3]))
    rel = E.client_reliability(gio.combine_history(gio.parse_history(store), recs), cfg)
    if src == "google":                              # fill the 'Auto Probability' column in the Data sheet
        vals = _auto_values(raw, rel)
        if gio.write_auto_prob(_gc().open_by_key(session["sid"]).worksheet(gio.TAB), raw, vals):
            c["raw"] = raw.assign(**{"Auto Probability": vals})
    recs, info, pw = E.apply_probabilities(recs, rel, cfg)
    res = E.run_matcher(recs, pays, cfg)
    saved_h = shown if src == "upload" else store
    if not len(saved_h): saved_h = pd.DataFrame(columns=gio.HISTORY_COLS)
    hinfo.update(count=len(saved_h), clients=int(saved_h["Party"].str.strip().str.lower().nunique()) if len(saved_h) else 0,
                 first=min(saved_h["Expected Date"]) if len(saved_h) else None,
                 last=max(saved_h["Actual Date"]) if len(saved_h) else None)
    return recs, pays, rel, info, res, warns + pw, sheet, hinfo


def _errors(fn):
    try: return fn()
    except PermissionError as e: return _json({"error": str(e), "signin": True}, 401)
    except Exception as e:
        if type(e).__name__ == "RefreshError":
            session.clear(); return _json({"error": "Google access expired. Please sign in again.", "signin": True}, 401)
        return _json({"error": f"{type(e).__name__}: {e}"}, 400)


@app.post("/api/run")
def run():
    def go():
        recs, pays, rel, info, res, warns, sheet, hinfo = _analyze()
        ev = [(r["actual_date"] or r["expected_date"], r["ref"], r["amount"]) for r in recs.to_dict("records")]
        ev += [(p["due_date"], p["ref"], -p["amount"]) for p in pays.to_dict("records")]
        # overdraft: money comes IN on the draw date and goes OUT (with interest) when it is repaid
        ev += [(o["OD draw date"], f"OD for {o['Triggered by']}", o["OD principal"]) for o in res["od_schedule"].to_dict("records")]
        ev += [(o["due_date"], o["ref"], -o["amount"]) for o in res["od_repayments"].to_dict("records")]
        bal, timeline = 0, []
        for d, ref, flow in sorted(ev, key=lambda x: x[0]):
            bal += flow; timeline.append({"date": d.isoformat(), "ref": ref, "flow": flow, "balance": bal})
        return _json({"summary": res["summary"], "totals": {"receivables": recs["amount"].sum(), "payables": pays["amount"].sum()},
                      "payables": _rows(res["payables"]), "receivables": _rows(res["receivables"]),
                      "od": _rows(res["od_schedule"]), "clients": _rows(rel.drop(columns="key")),
                      "invoice_prob": _rows(info), "timeline": timeline, "warnings": warns, "sheet": sheet, "history": hinfo})
    return _errors(go)


# ---- saved past payments (the 'SmartTreasury - Client History' file in the user's Drive)
@app.post("/api/history")
def history_upload():
    def go():
        f = request.files.get("file")
        if not f: raise ValueError("Choose the CSV or Excel file with past payments.")
        raw, _ = _read_file(f, prefer="history")
        new, skipped = gio.norm_history(raw)
        if new.empty: raise ValueError(f"No usable past payments found ({skipped} rows had no client, expected date or actual date).")
        gc = _gc()
        hws, _c = gio.history_store(gc, session.get("hid"))
        session["hid"] = hws.spreadsheet.id
        old = gio.read_store(hws)
        merged = new.pipe(lambda d: gio.merge_history(None, d)) if request.form.get("mode") == "replace" else gio.merge_history(old, new)
        gio.write_store(hws, merged)
        c = _CACHE.get(session["email"])
        if c: c["store"] = merged
        return _json({"read": len(new), "skipped": skipped, "before": len(old), "total": len(merged),
                      "clients": int(merged["Party"].str.strip().str.lower().nunique())})
    return _errors(go)


@app.get("/api/history/download")
def history_download():
    def go():
        hws, _c = gio.history_store(_gc(), session.get("hid"), create=False)
        h = gio.read_store(hws)
        buf = io.BytesIO()
        with pd.ExcelWriter(buf) as xw: h.to_excel(xw, sheet_name=gio.HISTORY_TAB, index=False)
        buf.seek(0)
        return send_file(buf, download_name="smarttreasury_past_payments.xlsx", as_attachment=True)
    return _errors(go)


@app.post("/api/history/clear")
def history_clear():
    def go():
        hws, _c = gio.history_store(_gc(), session.get("hid"), create=False)
        if hws is not None: gio.write_store(hws, pd.DataFrame(columns=gio.HISTORY_COLS))
        c = _CACHE.get(session["email"])
        if c: c["store"] = pd.DataFrame(columns=gio.HISTORY_COLS)
        return _json({"ok": True})
    return _errors(go)


@app.post("/api/export")
def export():
    def go():
        recs, pays, rel, info, res, warns, sheet, _h = _analyze()
        buf = io.BytesIO()
        with pd.ExcelWriter(buf) as xw:
            res["payables"].to_excel(xw, sheet_name="Payable coverage", index=False)
            res["receivables"].to_excel(xw, sheet_name="Receivable surplus", index=False)
            res["od_schedule"].to_excel(xw, sheet_name="OD schedule", index=False)
            rel.drop(columns="key").to_excel(xw, sheet_name="Client reliability", index=False)
            info.to_excel(xw, sheet_name="Invoice probability", index=False)
        buf.seek(0)
        return send_file(buf, download_name="smarttreasury_results.xlsx", as_attachment=True)
    return _errors(go)


if __name__ == "__main__":
    app.run(port=int(os.getenv("PORT", 8000)), debug=True)
