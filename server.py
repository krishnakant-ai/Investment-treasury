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


def _hidden():
    """The user's private past-payments file in their hidden Google Drive app folder."""
    if not session.get("email"): raise PermissionError("Please sign in with Google first.")
    tok = _token()
    if tok is not None and gio.APPDATA not in (tok.get("scopes") or []):
        raise PermissionError("SmartTreasury needs one new Google permission to keep your past payments privately. Please sign in again.")
    return gio.HiddenStore(gio._creds(session["email"], tok), session.get("hfid"))


def _google(reload=False):
    """-> cache entry: raw Data rows + saved past payments for this user (read from Google when needed)."""
    email, now = session.get("email"), time.time()
    c = _CACHE.get(email)
    if c and not reload and now - c["t"] < _TTL: return c
    hs = _hidden()                                   # checks the permission first, before touching anything
    gc = _gc()
    ws, old_tab, created, url, note = gio.user_sheet(gc, session.get("sid"))
    store, exists = hs.load()
    migrated, moved_from = 0, ""
    if not exists:                                   # first time: bring over what older versions kept in visible sheets
        legacy, vis_id = gio.old_visible_history(gc)
        if legacy is not None: moved_from = "sheet"
        elif old_tab is not None:
            legacy, _ = gio.norm_history(gio.load_sheet(old_tab)); moved_from = "tab"
        store = legacy if legacy is not None else pd.DataFrame(columns=gio.HISTORY_COLS)
        hs.save(store); migrated = len(store)
        if vis_id: gio.trash_file(gio._creds(email, _token()), vis_id)
    store, removed = _clean_samples(store)
    if removed: hs.save(store)
    session["sid"], session["hfid"] = ws.spreadsheet.id, hs.fid
    c = dict(t=now, raw=gio.load_sheet(ws), store=store, url=url, created=created, samples_removed=removed,
             note=note, migrated=migrated, moved_from=moved_from, old_tab=old_tab is not None)
    _CACHE[email] = c
    return c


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


def _clean_samples(hist):
    """Drop the example rows older versions put in new sheets, so only the user's real payments count."""
    if hist is None or hist.empty: return hist, 0
    keys = {(str(r[0]), str(r[1]).lower()) for r in gio.SAMPLE_HISTORY} | {(str(r[0]), str(r[1]).lower()) for r in gio.SAMPLE_ROWS}
    keep = ~hist.apply(lambda r: (str(r["Ref"]), str(r["Party"]).strip().lower()) in keys, axis=1)
    return hist[keep].reset_index(drop=True), int((~keep).sum())


def _analyze():
    reload = request.form.get("reload") == "1"
    cfg = _config(json.loads(request.form.get("settings") or "{}"))
    c = _google(reload)
    raw = c["raw"]
    recs, pays, warns = gio.split_book(raw)
    # receivables marked as received in the Data sheet are added to the saved history
    paid = recs[recs["actual_date"].notna()] if len(recs) else recs
    if len(paid):
        new, _ = gio.norm_history(pd.DataFrame({"Ref": paid["ref"], "Party": paid["party"], "Amount": paid["amount"],
                                                "Expected Date": paid["expected_date"], "Actual Date": paid["actual_date"]}))
        new, _r = _clean_samples(new)                # old example rows in the sheet never count as real payments
        if len(new) and not _sig(new) <= _sig(c["store"]):
            c["store"] = gio.merge_history(c["store"], new)
            _hidden().save(c["store"])
    store = c["store"]
    sheet = {"url": c["url"], "created": c["created"], "note": c["note"], "rows": int(len(recs) + len(pays))}
    hinfo = {"mode": "saved", "migrated": c["migrated"], "moved_from": c["moved_from"], "old_tab": c["old_tab"],
             "samples_removed": c.get("samples_removed", 0)}
    c["migrated"], c["created"], c["samples_removed"] = 0, False, 0
    rel = E.client_reliability(gio.combine_history(gio.parse_history(store), recs), cfg)
    vals = _auto_values(raw, rel)                    # fill the 'Auto Probability' column in the Data sheet
    if len(raw) and gio.write_auto_prob(_gc().open_by_key(session["sid"]).worksheet(gio.TAB), raw, vals):
        c["raw"] = raw.assign(**{"Auto Probability": vals})
    recs, info, pw = E.apply_probabilities(recs, rel, cfg)
    res = E.run_matcher(recs, pays, cfg)
    hinfo.update(count=len(store), clients=int(store["Party"].str.strip().str.lower().nunique()) if len(store) else 0,
                 first=min(store["Expected Date"]) if len(store) else None,
                 last=max(store["Actual Date"]) if len(store) else None)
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


# ---- Upload file = put the file's rows INTO the user's Google sheet (so the sheet and the dashboard always match)
@app.post("/api/import")
def import_file():
    def go():
        f = request.files.get("file")
        if not f: raise ValueError("Choose a CSV or Excel file.")
        raw, file_hist = _read_file(f)
        raw = raw.rename(columns={col: str(col).strip() for col in raw.columns})
        missing = [col for col in gio.INPUT_COLS if col not in raw.columns]
        if missing: raise ValueError("The file needs these columns: " + ", ".join(gio.INPUT_COLS) + ". Missing: " + ", ".join(missing) + ".")
        recs, pays, warns = gio.split_book(raw)
        if recs.empty and pays.empty: raise ValueError("No usable rows found in the file. " + " ".join(warns[:3]))
        iso = lambda d: d.isoformat() if d is not None and not pd.isna(d) else ""
        num = lambda v: "" if v is None or pd.isna(v) else float(v)
        rows = [[r["ref"], r["party"], float(r["amount"]), iso(r["expected_date"]), iso(r["actual_date"]), num(r["probability"]), ""]
                for r in recs.to_dict("records")]
        rows += [[p["ref"], p["party"], -float(p["amount"]), iso(p["due_date"]), "", "", int(p["priority"])] for p in pays.to_dict("records")]
        rows.sort(key=lambda r: r[3])
        if len(rows) > gio.LAST_ROW - 1: raise ValueError(f"The sheet holds up to {gio.LAST_ROW - 1} rows; this file has {len(rows)}.")
        c = _google(True)
        ws = _gc().open_by_key(session["sid"]).worksheet(gio.TAB)
        ws.batch_clear([f"A2:G{gio.LAST_ROW}", f"I2:I{gio.LAST_ROW}"])
        ws.update(values=rows, range_name="A2", value_input_option="USER_ENTERED")
        added = 0
        if file_hist is not None:                    # a History tab in the file goes to the saved past payments
            fh, _ = gio.norm_history(file_hist)
            if len(fh):
                merged = gio.merge_history(c["store"], fh); added = len(merged) - len(c["store"])
                _hidden().save(merged)
        _CACHE.pop(session["email"], None)           # next run reads the sheet fresh
        return _json({"rows": len(rows), "receivables": len(recs), "payables": len(pays), "skipped": len(warns),
                      "warnings": warns[:5], "history_added": added})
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
        c = _CACHE.get(session["email"])
        if c: c["store"] = merged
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
