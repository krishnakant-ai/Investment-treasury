"""SmartTreasury web app (Flask API + custom UI in static/index.html).
Run locally:  python server.py   then open http://localhost:8000"""
import io, json, os, time
os.environ.setdefault("OAUTH_REDIRECT", "http://localhost:8000/oauth2callback")
import pandas as pd
from flask import Flask, Response, redirect, request, send_file, session
import engine as E
import google_io as gio
import planner as P

SITE = os.getenv("SITE", "treasury").strip().lower()      # "treasury" = full dashboard; "client" or "planner" = client dashboard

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
def home(): return app.send_static_file("client.html" if SITE in ("client", "planner") else "index.html")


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
def logout(): _PCACHE.pop(session.get("email"), None); session.clear(); return _json({"ok": True})


@app.get("/api/me")
def me():
    st = gio.oauth_status()
    return _json({"email": session.get("email"), "google_ready": st["ok"], "setup": st["lines"]})


# ---- run the matcher
def _investments(raw):
    """Clean the user's investment options: at most 10, each with a name and a rate."""
    out = []
    for o in (raw or [])[:E.MAX_INVESTMENTS]:
        name = str(o.get("name") or "").strip()
        try: rate = float(o.get("rate"))
        except (TypeError, ValueError): continue
        if not name: continue
        num = lambda v, f=float: None if v in (None, "") else f(float(v))
        out.append(dict(name=name[:40], rate=rate, min_wd=max(num(o.get("min_wd"), int) or 1, 1),
                        max_wd=num(o.get("max_wd"), int), min_amt=max(num(o.get("min_amt")) or 0, 0)))
    return out


def _config(raw):
    cfg = {}
    for k, v in (raw or {}).items():
        if k == "INVESTMENTS":
            if isinstance(v, list): cfg[k] = _investments(v)
            continue
        if k not in E.DEFAULT_CONFIG or v in (None, ""): continue
        d = E.DEFAULT_CONFIG[k]
        cfg[k] = (pd.Timestamp(v).date() if k == "YEAR_END" else bool(v) if isinstance(d, bool)
                  else type(d)(float(v)) if isinstance(d, (int, float)) else str(v))
    return cfg


# ---- the signed-in user's data, cached for a few minutes so moving a slider doesn't re-read Google each time
_TTL = 600


def _gc():
    if not session.get("email"): raise PermissionError("Please sign in with Google first.")
    return gio.gclient(session["email"], _token())


def _hidden():
    """The user's private past-payments file in their hidden Google Drive app folder."""
    if not session.get("email"): raise PermissionError("Please sign in with Google first.")
    tok = _token()
    if tok is not None and gio.APPDATA not in (tok.get("scopes") or []):
        raise PermissionError("SmartTreasury needs one new Google permission to keep your past payments privately. Please sign in again.")
    return gio.HiddenStore(gio._creds(session["email"], tok), session.get("hfid"))


def _settings_store():
    tok = _token()
    if tok is not None and gio.APPDATA not in (tok.get("scopes") or []): raise PermissionError("Please sign in again.")
    return gio.HiddenStore(gio._creds(session["email"], tok), session.get("setfid"), name=gio.SETTINGS_NAME)   # shared by both dashboards


@app.get("/api/settings")
def get_settings():
    def go():
        if not session.get("email"): raise PermissionError("Please sign in with Google first.")
        st = _settings_store(); data, _e = st.get_json(); session["setfid"] = st.fid
        return _json({"settings": data or {}, "defaults": {"INVESTMENTS": E.DEFAULT_CONFIG["INVESTMENTS"],
                                                            "RECENT_WEIGHT": E.DEFAULT_CONFIG["RECENT_WEIGHT"]}})
    return _errors(go)


@app.post("/api/settings")
def save_settings():
    """Keep the user's settings (investment options, rates, ...) in their hidden app folder."""
    def go():
        if not session.get("email"): raise PermissionError("Please sign in with Google first.")
        raw = json.loads(request.form.get("settings") or "{}")
        keep = {k: v for k, v in raw.items() if k in E.DEFAULT_CONFIG and k != "INVESTMENTS"}
        if isinstance(raw.get("INVESTMENTS"), list): keep["INVESTMENTS"] = _investments(raw["INVESTMENTS"])
        st = _settings_store(); st.put_json(keep); session["setfid"] = st.fid
        return _json({"ok": True, "investments": len(keep.get("INVESTMENTS", []))})
    return _errors(go)


def _sig(df): return {tuple(map(str, r)) for r in df[gio.HISTORY_COLS].values.tolist()} if len(df) else set()


def _read_file(f, prefer=None):
    """Uploaded CSV / Excel -> (main table, History tab or None)"""
    if f.filename.lower().endswith(".csv"): return pd.read_csv(f), None
    book = pd.read_excel(f, sheet_name=None)
    hist = book.pop(gio.HISTORY_TAB, None)
    if prefer == "history" and hist is not None: return hist, None
    return next(iter(book.values())), hist


_SAMPLE_KEYS = {(str(r[0]), str(r[1]).lower(), float(r[2])) for r in gio.SAMPLE_ROWS}


def _clean_samples(hist):
    """Drop the example rows older versions put in new sheets, so only the user's real payments count."""
    if hist is None or hist.empty: return hist, 0
    keys = {(str(r[0]), str(r[1]).lower()) for r in gio.SAMPLE_HISTORY} | {(str(r[0]), str(r[1]).lower()) for r in gio.SAMPLE_ROWS}
    keep = ~hist.apply(lambda r: (str(r["Ref"]), str(r["Party"]).strip().lower()) in keys, axis=1)
    return hist[keep].reset_index(drop=True), int((~keep).sum())


def _errors(fn):
    try: return fn()
    except PermissionError as e: return _json({"error": str(e), "signin": True}, 401)
    except Exception as e:
        if type(e).__name__ == "RefreshError":
            session.clear(); return _json({"error": "Google access expired. Please sign in again.", "signin": True}, 401)
        return _json({"error": f"{type(e).__name__}: {e}"}, 400)


def _monthly(recs, pays, res):
    """Per month: receivables (planned date), payables (due date), treasury income and OD interest."""
    rows = []
    for r in res["receivables"].to_dict("records") if len(res["receivables"]) else []:
        d = r.get("use_date") or r.get("actual_date") or r["expected_date"]
        rows.append((d, "receivables", r["amount"])); rows.append((d, "income", r.get("surplus_income") or 0))
    for p in res["payables"].to_dict("records") if len(res["payables"]) else []:
        d = p.get("effective_due") or p["due_date"]; rows.append((d, "payables", p["amount"])); rows.append((d, "income", p.get("income") or 0))
    for o in res["od_schedule"].to_dict("records") if len(res["od_schedule"]) else []:
        rows.append((o["Repay date"] or o["OD draw date"], "od_interest", o["OD interest"] or 0))
    out = {}
    for d, k, v in rows:
        if d is None or pd.isna(d): continue
        m = pd.Timestamp(d).strftime("%Y-%m")
        out.setdefault(m, {"receivables": 0, "payables": 0, "income": 0, "od_interest": 0})[k] += float(v or 0)
    return [{"month": m, **out[m]} for m in sorted(out)]


def _timeline(recs, pays, res):
    ev = [(r["actual_date"] or r["expected_date"], r["ref"], r["amount"]) for r in recs.to_dict("records")] if "amount" in recs else []
    ev += [(p["due_date"] if p.get("paid_date") is None or pd.isna(p["paid_date"]) else p["paid_date"], p["ref"], -p["amount"]) for p in pays.to_dict("records")]
    # overdraft: money comes IN on the draw date and goes OUT (with interest) when it is repaid
    ev += [(o["OD draw date"], f"OD for {o['Triggered by']}", o["OD principal"]) for o in res["od_schedule"].to_dict("records")]
    ev += [(o["due_date"], o["ref"], -o["amount"]) for o in res["od_repayments"].to_dict("records")]
    bal, timeline = 0, []
    for d, ref, flow in sorted(ev, key=lambda x: x[0]):
        bal += flow; timeline.append({"date": d.isoformat(), "ref": ref, "flow": flow, "balance": bal})
    return timeline


# ================================================================ SmartTreasury Planner (second dashboard)
_PCACHE = {}


def _planner(reload=False):
    """-> cache entry for this user: Entries rows, products and saved past payments (read from Google when needed).
    Both dashboards use this: ONE sheet, ONE entry tab."""
    email, now = session.get("email"), time.time()
    c = _PCACHE.get(email)
    if c and not reload and now - c["t"] < _TTL: return c
    hs = _hidden()                                   # checks the hidden-folder permission first
    gc = _gc()
    book, _new = P.open_book(gc, session.get("sid"))
    store, exists = hs.load()
    moved_hist, dirty = 0, False
    if not exists:                                   # very first time: past payments an old version kept in a visible sheet
        legacy, vis_id = gio.old_visible_history(gc)
        store = legacy if legacy is not None else pd.DataFrame(columns=gio.HISTORY_COLS)
        if legacy is not None: moved_hist = len(legacy)
        if vis_id: gio.trash_file(gio._creds(email, _token()), vis_id)
        dirty = True
    old_hist = P._tab(book, gio.HISTORY_TAB)          # an old History tab: past payments go into the app, the tab goes
    if old_hist is not None:
        try: th, _ = gio.norm_history(gio.load_sheet(old_hist))
        except ValueError: th = pd.DataFrame(columns=gio.HISTORY_COLS)
        store, moved_hist, dirty = gio.merge_history(store, th), moved_hist + len(th), True
        try: book.del_worksheet(old_hist)
        except Exception: pass
    store, removed = _clean_samples(store)
    if dirty or removed: hs.save(store)
    ews, products, created, moved = P.ensure_tabs(book, _SAMPLE_KEYS)
    session["sid"], session["hfid"] = book.id, hs.fid
    c = dict(t=now, raw=P.read_entries(ews), products=products, store=store, created=created, moved=moved,
             repaired=getattr(ews, "_repaired", 0),
             moved_hist=moved_hist, url=f"{book.url}#gid={ews.id}", ptab=None)
    _PCACHE[email] = c
    return c


def _planner_analyze():
    reload = request.form.get("reload") == "1"
    cfg = _config(json.loads(request.form.get("settings") or "{}"))
    if cfg.get("STRATEGY", E.DEFAULT_CONFIG["STRATEGY"]) not in ("Aggressive", "Conservative"): cfg["STRATEGY"] = "Aggressive"
    c = _planner(reload)
    cfg["INVESTMENTS"] = P.investments(c["products"])
    recs, pays, assets, warns = P.split_entries(c["raw"], c["products"])
    paid = recs[recs["actual_date"].notna()] if len(recs) else recs
    if len(paid):                                    # received receivables join the saved past payments
        new, _ = gio.norm_history(pd.DataFrame({"Ref": paid["ref"], "Party": paid["party"], "Amount": paid["amount"],
                                                "Expected Date": paid["expected_date"], "Actual Date": paid["actual_date"]}))
        new, _r = _clean_samples(new)
        if len(new) and not _sig(new) <= _sig(c["store"]):
            c["store"] = gio.merge_history(c["store"], new); _hidden().save(c["store"])
    rel = E.client_reliability(gio.combine_history(gio.parse_history(c["store"]), recs), cfg)
    ptab = sorted((r["client"], round(float(r["calc_probability"]), 4)) for r in rel.to_dict("records")) if len(rel) else []
    if ptab != c["ptab"]:                            # same hidden 'Client Probability' tab as the first dashboard
        gio.write_prob_table(_gc().open_by_key(session["sid"]), ptab); c["ptab"] = ptab
    recs2, info, pw = E.apply_probabilities(recs, rel, cfg)
    res, assets, setoffs, inflows = P.setoff(recs2, assets, pays, lambda inf: E.run_ledger(inf, pays, cfg))
    return c, recs, pays, assets, rel, info, res, warns + pw, setoffs, inflows


@app.post("/api/planner/run")
def planner_run():
    def go():
        c, recs, pays, assets, rel, info, res, warns, setoffs, inflows = _planner_analyze()
        plan = P.investment_plan(res, c["products"])
        plan_end = pd.Timestamp(_config(json.loads(request.form.get("settings") or "{}")).get("YEAR_END") or E.DEFAULT_CONFIG["YEAR_END"]).date()
        for x in plan: x["end"] = x["end"] or plan_end                 # surplus stays parked until the plan end
        rtab = P.reminder_rows(plan)
        if rtab != c.get("rtab"):                    # hidden 'Reminders' tab: read by the daily e-mail script
            try: P.write_reminders(_gc().open_by_key(session["sid"]), rtab); c["rtab"] = rtab
            except Exception: pass
        by_product = {}
        for a in assets.to_dict("records") if len(assets) else []:
            if a["amount"] > 0: by_product.setdefault(a["product"], {"current": 0, "planned": 0})["current"] += float(a["amount"])
        today = pd.Timestamp(request.form.get("today") or dt_today()).date()
        for x in plan:                               # invested now (today inside its dates) or planned for later
            if x["end"] <= today: continue
            by_product.setdefault(x["product"], {"current": 0, "planned": 0})["current" if x["start"] <= today else "planned"] += x["amount"]
        store = c["store"]
        created, moved, moved_hist, repaired = c["created"], c["moved"], c["moved_hist"], c.get("repaired", 0)
        c["created"], c["moved"], c["moved_hist"], c["repaired"] = False, 0, 0, 0
        return _json({
            "summary": res["summary"],
            "totals": {"receivables": float(recs["amount"].sum()) if len(recs) else 0, "payables": float(pays["amount"].sum()) if len(pays) else 0,
                       "assets": float(assets["amount"].sum()) if len(assets) else 0, "asset_interest": float(assets["interest"].sum()) if len(assets) else 0},
            "payables": _rows(res["payables"]), "receivables": _rows(res["receivables"]), "assets": _rows(assets),
            "plan": [{**x, "start": x["start"].isoformat() if x["start"] else None, "end": x["end"].isoformat() if x["end"] else None} for x in plan],
            "setoffs": [{**d, "date": d["date"].isoformat()} for d in setoffs],
            "by_product": [{"product": k, **v} for k, v in sorted(by_product.items(), key=lambda kv: -(kv[1]["current"] + kv[1]["planned"]))],
            "od": _rows(res["od_schedule"]), "clients": _rows(rel.drop(columns="key")) if len(rel) else [],
            "invoice_prob": _rows(info), "timeline": _timeline(inflows, pays, res), "monthly": _monthly(inflows, pays, res),
            "reminders": [{**r, "date": r["date"].isoformat()} for r in P.reminders(assets, recs, pays, today, plan=plan)],
            "products": c["products"], "warnings": warns,
            "sheet": {"url": c["url"], "created": created, "moved": moved, "moved_hist": moved_hist, "repaired": repaired, "rows": int(len(recs) + len(pays) + len(assets))},
            "history": {"count": len(store), "clients": int(store["Party"].str.strip().str.lower().nunique()) if len(store) else 0,
                        "first": min(store["Expected Date"]).isoformat() if len(store) else None,
                        "last": max(store["Actual Date"]).isoformat() if len(store) else None}})
    return _errors(go)


def dt_today():
    import datetime as _dt
    return (_dt.datetime.utcnow() + _dt.timedelta(hours=5, minutes=30)).date().isoformat()    # India time


@app.post("/api/planner/products")
def planner_products():
    """Save the product list (up to 10) into the sheet's Products tab."""
    def go():
        products = P.clean_products(json.loads(request.form.get("products") or "[]"))
        c = _planner(False)
        P.write_products(_gc().open_by_key(session["sid"]), products)
        c["products"] = products
        return _json({"ok": True, "products": products})
    return _errors(go)


@app.get("/api/planner/email_script")
def planner_email_script():
    return Response(P.EMAIL_SCRIPT, mimetype="text/plain")


@app.post("/api/planner/export")
def planner_export():
    def go():
        c, recs, pays, assets, rel, info, res, warns, setoffs, inflows = _planner_analyze()
        buf = io.BytesIO()
        with pd.ExcelWriter(buf) as xw:
            for name, df in [("Payable coverage", res["payables"]), ("Receivables", res["receivables"]), ("Assets", assets),
                             ("Investment plan", pd.DataFrame(P.investment_plan(res))), ("Assets used early", pd.DataFrame(setoffs)),
                             ("Overdraft", res["od_schedule"]), ("Client reliability", rel.drop(columns="key") if len(rel) else rel)]:
                df.to_excel(xw, sheet_name=name, index=False)
        buf.seek(0)
        return send_file(buf, download_name="smarttreasury_planner.xlsx", as_attachment=True)
    return _errors(go)


# ---- Upload file: PAST payments only. They are saved in the app; the Google sheet is never changed by an upload.
def _parse_upload(f):
    """-> (past payments DataFrame, rows ignored because they are not paid yet / are payables, notes)"""
    tables = {"file": pd.read_csv(f)} if f.filename.lower().endswith(".csv") else pd.read_excel(f, sheet_name=None)
    past, ignored, notes = [], 0, []
    for name, t in tables.items():
        if t is None or t.empty: continue
        t = t.rename(columns={col: str(col).strip() for col in t.columns})
        if {"Amount", "Date"} <= set(t.columns) and str(name).strip().lower() != gio.HISTORY_TAB.lower():
            for col in gio.INPUT_COLS:                # a Data-style table: only receivables with an Actual Date are past payments
                if col not in t.columns: t[col] = None
            recs, pays, warns = gio.split_book(t)
            paid = recs[recs["actual_date"].notna()] if len(recs) else recs
            ignored += (len(recs) - len(paid)) + len(pays)
            if len(paid):
                past.append(pd.DataFrame({"Ref": paid["ref"], "Party": paid["party"], "Amount": paid["amount"],
                                          "Expected Date": paid["expected_date"], "Actual Date": paid["actual_date"]}))
            continue
        try:
            h, skipped = gio.norm_history(t); past.append(h); ignored += skipped
        except ValueError as e:
            notes.append(f"{name}: {e}")
    clean = []
    for t in past:
        h, _s = gio.norm_history(t); clean.append(h)
    hist = gio.merge_history(None, pd.concat(clean, ignore_index=True)) if clean else pd.DataFrame(columns=gio.HISTORY_COLS)
    hist, _r = _clean_samples(hist)
    return hist, ignored, notes


@app.post("/api/import")
def import_file():
    def go():
        f = request.files.get("file")
        if not f: raise ValueError("Choose a CSV or Excel file.")
        hist, ignored, notes = _parse_upload(f)
        if hist.empty:
            raise ValueError("No past payments found in this file. Each row needs Party, Expected Date and the Actual Date "
                             "the money came in. " + " ".join(notes[:2]))
        c = _planner(True)
        merged = gio.merge_history(c["store"], hist)
        info = {"past": len(hist), "new_past": len(merged) - len(c["store"]), "ignored": ignored, "notes": notes[:5],
                "clients": int(hist["Party"].str.strip().str.lower().nunique())}
        if request.form.get("commit") == "1":
            _hidden().save(merged)
            _PCACHE.pop(session["email"], None)
        return _json(info)
    return _errors(go)


# ---- saved past payments (private file in the user's hidden Google Drive app folder)
@app.post("/api/history")
def history_upload():
    def go():
        f = request.files.get("file")
        if not f: raise ValueError("Choose the CSV or Excel file with past payments.")
        raw, _ = _read_file(f, prefer="history")
        new, skipped = gio.norm_history(raw)
        if new.empty: raise ValueError(f"No usable past payments found ({skipped} rows had no client, expected date or actual date).")
        hs = _hidden()
        old, _e = hs.load()
        merged = gio.merge_history(None, new) if request.form.get("mode") == "replace" else gio.merge_history(old, new)
        hs.save(merged); session["hfid"] = hs.fid
        _PCACHE.pop(session["email"], None)
        return _json({"read": len(new), "skipped": skipped, "before": len(old), "total": len(merged),
                      "clients": int(merged["Party"].str.strip().str.lower().nunique())})
    return _errors(go)


@app.get("/api/history/download")
def history_download():
    def go():
        h, _e = _hidden().load()
        buf = io.BytesIO()
        with pd.ExcelWriter(buf) as xw: h.to_excel(xw, sheet_name=gio.HISTORY_TAB, index=False)
        buf.seek(0)
        return send_file(buf, download_name="smarttreasury_past_payments.xlsx", as_attachment=True)
    return _errors(go)


@app.post("/api/history/clear")
def history_clear():
    def go():
        _hidden().save(pd.DataFrame(columns=gio.HISTORY_COLS))
        _PCACHE.pop(session["email"], None)
        return _json({"ok": True})
    return _errors(go)


if __name__ == "__main__":
    app.run(port=int(os.getenv("PORT", 8000)), debug=True)
