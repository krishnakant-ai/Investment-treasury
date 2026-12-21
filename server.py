"""SmartTreasury web app (Flask API + custom UI in static/index.html).
Run locally:  python server.py   then open http://localhost:8000"""
import datetime as dt, io, json, os, time
os.environ.setdefault("OAUTH_REDIRECT", "http://localhost:8000/oauth2callback")
import pandas as pd
from flask import Flask, Response, redirect, request, send_file, session
import accounts as A
import engine as E
import google_io as gio
import planner as P

SITE = os.getenv("SITE", "treasury").strip().lower()      # "treasury" = full dashboard; "client" or "planner" = client dashboard
CLIENT_SITE = SITE in ("client", "planner")

app = Flask(__name__, static_folder="static", static_url_path="")
app.secret_key = os.getenv("SECRET_KEY", "dev-only-change-me")
app.config.update(SESSION_COOKIE_SAMESITE="Lax", SESSION_COOKIE_HTTPONLY=True,
                  SESSION_COOKIE_SECURE=os.environ["OAUTH_REDIRECT"].startswith("https"),
                  PERMANENT_SESSION_LIFETIME=dt.timedelta(days=7))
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


# ---- Logins. Clients: their own User ID + password on SmartTreasury. Advisor: admin password on Investment Treasury.
# Google is used only behind the scenes, through the ONE Google account the advisor connects.
def _ip(): return (request.headers.get("X-Forwarded-For") or request.remote_addr or "").split(",")[0].strip()
def _f(k): return str(request.form.get(k) or "").strip()


def _cid():
    """-> (client id, client record) whose data this request is about."""
    role = session.get("role")
    if role == "client": uid = session.get("uid")
    elif role == "admin":
        uid = session.get("view")
        if not uid: raise LookupError("Choose a client first.")
    else: raise PermissionError("Please log in.")
    c = A.load()["clients"].get(uid)
    if not c or (role == "client" and c.get("disabled")):
        if role == "client": session.clear()
        else: session.pop("view", None)
        raise PermissionError("Please log in again.") if role == "client" else LookupError("Choose a client first.")
    return uid, c


def _admin():
    if session.get("role") != "admin": raise PermissionError("Only the NK Kothari admin can do this.")


@app.get("/")
def home(): return app.send_static_file("client.html" if CLIENT_SITE else "index.html")


@app.get("/login")
def login():
    """Admin only: connect the advisor's Google account (once). Clients never sign in with Google."""
    if session.get("role") != "admin": return redirect("/")
    return redirect(gio.login_url())


@app.get("/oauth2callback")
def callback():
    if session.get("role") != "admin": return redirect("/")
    if "code" in request.args:
        email, tok = gio.finish_login(request.args["code"])
        if not tok.get("refresh_token"): return redirect("/?google=again")
        A.remember_google(tok)
        session["google_email"], session["show_token"] = email, True
    return redirect("/?google=connected")


@app.post("/logout")
def logout(): session.clear(); return _json({"ok": True})


@app.get("/api/me")
def me():
    role, out = session.get("role"), {"site": "client" if CLIENT_SITE else "treasury", "google_ready": gio.oauth_status()["ok"],
                                      "signup_code": bool(os.getenv("SIGNUP_CODE")), "connected": A.connected()}
    if role == "client":
        try: uid, c = _cid()
        except PermissionError: return _json(out)
        out.update(role="client", user=uid, name=c.get("name"), email=c.get("email"), must_change=bool(c.get("must_change")),
                   sheet_url=c.get("sheet_url"))
    elif role == "admin":
        out.update(role="admin", user=session.get("user"), view=session.get("view"))
        if session.get("view"):
            try: out["view_name"] = A.load()["clients"].get(session["view"], {}).get("name")
            except Exception: pass
    return _json(out)


@app.post("/api/login")
def api_login():
    def go():
        session.clear()
        if CLIENT_SITE:
            uid, c = A.check_client(_f("user"), request.form.get("password"), _ip())
            session.update(role="client", uid=uid); session.permanent = True
            try:
                data = A.load(fresh=True); data["clients"][uid]["last_login"] = dt.datetime.now().isoformat(timespec="minutes"); A.save(data)
            except Exception: pass
            return _json({"ok": True, "must_change": bool(c.get("must_change"))})
        user = A.check_admin(_f("user"), request.form.get("password"), _ip())
        session.update(role="admin", user=user); session.permanent = True
        return _json({"ok": True})
    return _errors(go)


def _new_sheet(uid, name, email, existing=None):
    """Create the client's sheet in the advisor's Drive (or use an existing one) and share it with their Gmail."""
    gc = A.gclient()
    book = gc.open_by_key(existing) if existing else gc.create(A.sheet_title(name, uid))
    try:
        P.setup_client_book(book, _SAMPLE_KEYS)
        A.share(book.id, email, name)
    except Exception:
        if not existing: gio.trash_file(A.creds(), book.id)
        raise
    return book


def _sheet_id(link):
    import re
    m = re.search(r"/d/([a-zA-Z0-9_-]{20,})", link or "") or re.fullmatch(r"\s*([a-zA-Z0-9_-]{20,})\s*", link or "")
    return m.group(1) if m else None


@app.post("/api/signup")
def api_signup():
    """A client makes their own account on SmartTreasury: their sheet is created and shared with their Gmail."""
    def go():
        if not CLIENT_SITE: raise PermissionError("Clients sign up on the SmartTreasury website.")
        code = os.getenv("SIGNUP_CODE")
        if code and _f("code") != code.strip(): raise ValueError("Wrong access code. Ask NK Kothari for the code.")
        if request.form.get("password") != request.form.get("password2"): raise ValueError("The two passwords are not the same.")
        uid, name, email = A.clean_id(_f("user")), _f("name"), _f("email").lower()
        data = A.load(fresh=True)
        A.check_new(data, uid, email, request.form.get("password"), name)
        book = _new_sheet(uid, name, email)
        now = dt.datetime.now().isoformat(timespec="minutes")
        data = A.load(fresh=True)
        data["clients"][uid] = dict(name=name, email=email, pw=A.hash_pw(request.form.get("password")), sheet=book.id,
                                    sheet_url=book.url, created=now, last_login=now)
        A.save(data)
        session.clear(); session.update(role="client", uid=uid); session.permanent = True
        return _json({"ok": True, "sheet_url": book.url})
    return _errors(go)


@app.post("/api/password")
def api_password():
    """Change your own password (clients must do this after the admin resets it)."""
    def go():
        new = request.form.get("new") or ""
        if new != request.form.get("new2"): raise ValueError("The two new passwords are not the same.")
        A.check_password(new)
        if session.get("role") == "client":
            uid, _c = _cid()
            A.check_client(uid, request.form.get("old"), _ip())
            data = A.load(fresh=True); data["clients"][uid].update(pw=A.hash_pw(new), must_change=False); A.save(data)
        elif session.get("role") == "admin":
            A.check_admin(session.get("user"), request.form.get("old"), _ip())
            data = A.load(fresh=True); data["admin_pw"] = A.hash_pw(new); A.save(data)
        else: raise PermissionError("Please log in.")
        return _json({"ok": True})
    return _errors(go)


# ---- admin: clients, Google connection
@app.get("/api/admin/clients")
def admin_clients():
    def go():
        _admin()
        cl = A.load(fresh=True)["clients"]
        return _json({"clients": sorted((A.public(u, c) for u, c in cl.items()), key=lambda c: str(c["name"]).lower())})
    return _errors(go)


@app.post("/api/admin/clients")
def admin_add_client():
    """The admin adds a client: a temporary password is made; the client sets their own at first login."""
    def go():
        _admin()
        uid, name, email = A.clean_id(_f("user")), _f("name"), _f("email").lower()
        pw = A.temp_password()
        data = A.load(fresh=True)
        A.check_new(data, uid, email, pw + "a1", name)
        existing = _sheet_id(_f("sheet")) if _f("sheet") else None
        if _f("sheet") and not existing: raise ValueError("Paste the full link of the Google sheet, or leave it blank.")
        book = _new_sheet(uid, name, email, existing)
        data = A.load(fresh=True)
        data["clients"][uid] = dict(name=name, email=email, pw=A.hash_pw(pw), must_change=True, sheet=book.id,
                                    sheet_url=book.url, created=dt.datetime.now().isoformat(timespec="minutes"))
        A.save(data)
        return _json({"ok": True, "user": uid, "password": pw, "sheet_url": book.url})
    return _errors(go)


@app.post("/api/admin/reset")
def admin_reset():
    def go():
        _admin()
        uid, pw = A.clean_id(_f("user")), A.temp_password()
        data = A.load(fresh=True)
        if uid not in data["clients"]: raise ValueError("No such client.")
        data["clients"][uid].update(pw=A.hash_pw(pw), must_change=True); A.save(data)
        return _json({"ok": True, "user": uid, "password": pw})
    return _errors(go)


@app.post("/api/admin/disable")
def admin_disable():
    def go():
        _admin()
        uid = A.clean_id(_f("user"))
        data = A.load(fresh=True)
        if uid not in data["clients"]: raise ValueError("No such client.")
        data["clients"][uid]["disabled"] = request.form.get("off") == "1"; A.save(data)
        return _json({"ok": True})
    return _errors(go)


@app.post("/api/admin/view")
def admin_view():
    def go():
        _admin()
        uid = A.clean_id(_f("user"))
        if uid not in A.load()["clients"]: raise ValueError("No such client.")
        session["view"] = uid
        return _json({"ok": True})
    return _errors(go)


@app.get("/api/admin/google")
def admin_google():
    """Is Google connected? Right after connecting, show the token once so it can be saved in Render."""
    def go():
        _admin()
        show = session.pop("show_token", False)
        return _json({"connected": A.connected(), "saved_in_render": bool(os.getenv("GOOGLE_REFRESH_TOKEN")),
                      "email": session.get("google_email"), "token": A.refresh_token() if show else None})
    return _errors(go)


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
        if k == "SURPLUS_BY_REF":
            if isinstance(v, dict): cfg[k] = {str(a): int(float(b)) for a, b in v.items() if str(b).strip() != ""}
            continue
        if k not in E.DEFAULT_CONFIG or v in (None, ""): continue
        d = E.DEFAULT_CONFIG[k]
        cfg[k] = (pd.Timestamp(v).date() if k == "YEAR_END" else bool(v) if isinstance(d, bool)
                  else type(d)(float(v)) if isinstance(d, (int, float)) else str(v))
    return cfg


# ---- the signed-in user's data, cached for a few minutes so moving a slider doesn't re-read Google each time
_TTL = 600


def _gc():
    return A.gclient()


def _hidden():
    """This client's saved past payments: a hidden file in the advisor's Drive app folder."""
    uid, _c = _cid()
    return A.store(f"smarttreasury_past_payments_{uid}.json")


def _products_store():
    uid, _c = _cid()
    return A.store(f"smarttreasury_products_{uid}.json")             # the client's products (not in their sheet)


def _settings_store():
    uid, _c = _cid()
    return A.store(f"smarttreasury_settings_{uid}.json")             # shared by both dashboards


@app.get("/api/settings")
def get_settings():
    def go():
        st = _settings_store(); data, _e = st.get_json(); A.keep_fid(st)
        return _json({"settings": data or {}, "defaults": {"INVESTMENTS": E.DEFAULT_CONFIG["INVESTMENTS"],
                                                            "RECENT_WEIGHT": E.DEFAULT_CONFIG["RECENT_WEIGHT"]}})
    return _errors(go)


@app.post("/api/settings")
def save_settings():
    """Keep the user's settings (investment options, rates, ...) in their hidden app folder."""
    def go():
        _admin()
        raw = json.loads(request.form.get("settings") or "{}")
        keep = {k: v for k, v in raw.items() if k in E.DEFAULT_CONFIG and k != "INVESTMENTS"}
        if isinstance(raw.get("INVESTMENTS"), list): keep["INVESTMENTS"] = _investments(raw["INVESTMENTS"])
        st = _settings_store(); st.put_json(keep); A.keep_fid(st)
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
    except A.NotConnected as e: return _json({"error": str(e), "google": True}, 409)
    except PermissionError as e: return _json({"error": str(e), "signin": session.get("role") is None}, 401 if session.get("role") is None else 403)
    except LookupError as e: return _json({"error": str(e), "pick": True}, 409)
    except ValueError as e: return _json({"error": str(e)}, 400)
    except Exception as e:
        if _busy(e):
            return _json({"error": "Google is busy: too many sheet reads in the last minute. Wait a minute and press Refresh."}, 429)
        if type(e).__name__ == "RefreshError":
            return _json({"error": "The Google connection has expired or was removed. The admin must connect Google again.", "google": True}, 409)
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


def _busy(e):
    return "429" in str(e) or "Quota exceeded" in str(e) or "RATE_LIMIT" in str(e)


def _sheet_read(fn):
    """A Google Sheets read; if Google says 'too many reads this minute', wait once and try again."""
    try: return fn()
    except Exception as e:
        if not _busy(e): raise
        time.sleep(8)
        return fn()


_CHECK_EVERY = 1800              # re-check the sheet's tabs/layout at most every 30 minutes (each check costs reads)


def _planner(reload=False):
    """-> cache entry for this client: Entries rows, products and saved past payments (read from Google when needed).
    Both dashboards use this: ONE sheet per client, ONE entry tab. A refresh costs ONE Google Sheets read."""
    uid, rec = _cid()
    now = time.time()
    c = _PCACHE.get(uid)
    if c and not reload and now - c["t"] < _TTL: return c
    if c and now - c.get("checked", 0) < _CHECK_EVERY and c.get("ews") is not None and c.get("sid") == rec.get("sheet"):
        try:                                         # quick refresh: just the Entries values
            c["raw"] = _sheet_read(lambda: P.read_entries(c["ews"])); c["t"] = now; c["stale"] = None
            return c
        except Exception as e:
            if not _busy(e): raise
            c["stale"] = now - c["t"]; return c      # Google is limiting reads: show the last data read
    try: return _planner_full(uid, rec, now)
    except Exception as e:
        if c and _busy(e): c["stale"] = now - c["t"]; return c
        raise


def _planner_full(uid, rec, now):
    gc, hs = _gc(), _hidden()
    book, made = None, False
    if rec.get("sheet"):
        try: book = _sheet_read(lambda: gc.open_by_key(rec["sheet"]))
        except Exception as e:
            if _busy(e): raise
            book = None
    if book is None:                                 # no sheet yet (or it was deleted): make one now
        book, made = _new_sheet(uid, rec.get("name") or uid, rec.get("email")), True
        data = A.load(fresh=True); data["clients"][uid].update(sheet=book.id, sheet_url=book.url); A.save(data)
    store, _exists = hs.load(); A.keep_fid(hs)
    store, removed = _clean_samples(store)
    ews, old_products, old_hist, created, moved = _sheet_read(lambda: P.ensure_tabs(book, _SAMPLE_KEYS))
    if old_hist is not None and len(old_hist):           # an old History tab: its rows join the saved past payments
        store, removed = gio.merge_history(store, old_hist), True
    if removed: hs.save(store)
    ps = _products_store()
    products, _e = ps.get_json(); A.keep_fid(ps)
    if not products:                                      # first time: an old Products tab, else the defaults
        products = old_products or [dict(p) for p in P.DEFAULT_PRODUCTS]
        ps.put_json(products); A.keep_fid(ps)
    products = P.clean_products(products)
    raw = _sheet_read(lambda: P.read_entries(ews, getattr(ews, "_vals", None)))
    c = dict(t=now, checked=now, raw=raw, products=products, store=store, created=created or made, moved=moved,
             repaired=getattr(ews, "_repaired", 0), moved_hist=0, url=f"{book.url}#gid={ews.id}", sid=book.id, ptab=None,
             ews=ews, stale=None)
    _PCACHE[uid] = c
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
    prob = {str(r["client"]).strip().lower(): float(r["calc_probability"]) for r in rel.to_dict("records")} if len(rel) else {}
    vals = P.auto_prob_values(c["raw"], prob)
    if vals != c["ptab"]:                            # Auto Probability column of Entries: values, no helper tab
        try: P.write_auto_prob(c["ews"], vals); c["ptab"] = vals
        except Exception: pass
    recs2, info, pw = E.apply_probabilities(recs, rel, cfg)
    res = E.run_ledger(recs2, pays, cfg)                # assets are tracked only: never used to pay anything
    return c, recs, pays, assets, rel, info, res, warns + pw + res.get("warnings", []), [], recs2


@app.post("/api/planner/run")
def planner_run():
    def go():
        c, recs, pays, assets, rel, info, res, warns, setoffs, inflows = _planner_analyze()
        plan = P.investment_plan(res, c["products"])
        plan_end = pd.Timestamp(_config(json.loads(request.form.get("settings") or "{}")).get("YEAR_END") or E.DEFAULT_CONFIG["YEAR_END"]).date()
        for x in plan: x["end"] = x["end"] or plan_end                 # surplus stays parked until the plan end
        today = pd.Timestamp(request.form.get("today") or dt_today()).date()
        by_product, earn, earn_m = {}, {}, {}
        for x in plan:                               # invested now (today inside its dates) or planned for later
            e = earn.setdefault(x["product"], {"product": x["product"], "rate": x["rate"], "total": 0.0, "to_date": 0.0, "count": 0})
            span = max((x["end"] - x["start"]).days, 1)
            done = min(max((today - x["start"]).days, 0), span)
            e["total"] += x["interest"]; e["to_date"] += x["interest"] * done / span; e["count"] += 1
            d = x["start"]                           # interest spread over the months the money is parked
            while d < x["end"]:
                nxt = min((d.replace(day=1) + dt.timedelta(days=32)).replace(day=1), x["end"])
                m = earn_m.setdefault(d.strftime("%Y-%m"), {})
                m[x["product"]] = m.get(x["product"], 0) + x["interest"] * (nxt - d).days / span
                d = nxt
            if x["end"] <= today: continue
            by_product.setdefault(x["product"], {"current": 0, "planned": 0, "kind": "product"})["current" if x["start"] <= today else "planned"] += x["amount"]
        arows = []
        for a in assets.to_dict("records") if len(assets) else []:
            left = (a["redeem_date"] - today).days if a["redeem_date"] else None
            arows.append({**a, "redeem_date": a["redeem_date"].isoformat() if a["redeem_date"] else None,
                          "redeemed_date": a["redeemed_date"].isoformat() if a["redeemed_date"] else None, "days_left": left,
                          "status": "Redeemed" if a["redeemed_date"] else "No redeem date" if left is None else
                                    "Overdue" if left < 0 else f"Redeem in {left} day{'s' if left != 1 else ''}" if left <= P.ASSET_REMIND_DAYS else "Held"})
            if not a["redeemed_date"]:
                by_product.setdefault(a["party"], {"current": 0, "planned": 0, "kind": "asset"})["current"] += float(a["amount"])
        store = c["store"]
        created, moved, moved_hist, repaired = c["created"], c["moved"], c["moved_hist"], c.get("repaired", 0)
        c["created"], c["moved"], c["moved_hist"], c["repaired"] = False, 0, 0, 0
        return _json({
            "summary": res["summary"],
            "totals": {"receivables": float(recs["amount"].sum()) if len(recs) else 0, "payables": float(pays["amount"].sum()) if len(pays) else 0,
                       "assets": float(sum(a["amount"] for a in arows if not a["redeemed_date"])), "asset_interest": 0},
            "payables": _rows(res["payables"]), "receivables": _rows(res["receivables"]), "assets": arows,
            "earnings": sorted(({**e, "total": round(e["total"]), "to_date": round(e["to_date"])} for e in earn.values()), key=lambda e: -e["total"]),
            "earn_monthly": [{"month": m, "by": {k: round(v) for k, v in earn_m[m].items()}} for m in sorted(earn_m)],
            "plan": [{**x, "start": x["start"].isoformat() if x["start"] else None, "end": x["end"].isoformat() if x["end"] else None} for x in plan],
            "by_product": [{"product": k, **v} for k, v in sorted(by_product.items(), key=lambda kv: -(kv[1]["current"] + kv[1]["planned"]))],
            "od": _rows(res["od_schedule"]), "clients": _rows(rel.drop(columns="key")) if len(rel) else [],
            "invoice_prob": _rows(info), "timeline": _timeline(inflows, pays, res), "monthly": _monthly(inflows, pays, res),
            "reminders": [{**r, "date": r["date"].isoformat()} for r in P.reminders(assets, recs, pays, today, plan=plan)],
            "products": c["products"],
            "warnings": warns + ([f"Google is limiting sheet reads right now, so this shows your data from {max(1, round(c['stale'] / 60))} min ago. Press Refresh again in a minute."] if c.get("stale") else []),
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
    """Save the client's product list (up to 10). Kept by SmartTreasury, not in the client's sheet."""
    def go():
        _admin()
        products = P.clean_products(json.loads(request.form.get("products") or "[]"))
        c = _planner(False)
        ps = _products_store(); ps.put_json(products); A.keep_fid(ps)
        c["products"] = products
        return _json({"ok": True, "products": products})
    return _errors(go)


@app.get("/api/planner/email_script")
def planner_email_script():
    return Response(P.EMAIL_SCRIPT, mimetype="text/plain")


@app.post("/api/planner/export")
def planner_export():
    def go():
        _admin()
        c, recs, pays, assets, rel, info, res, warns, setoffs, inflows = _planner_analyze()
        buf = io.BytesIO()
        with pd.ExcelWriter(buf) as xw:
            for name, df in [("Payable coverage", res["payables"]), ("Receivables", res["receivables"]), ("Assets", assets),
                             ("Investment plan", pd.DataFrame(P.investment_plan(res, c["products"]))),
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
            _PCACHE.pop(_cid()[0], None)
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
        hs.save(merged); A.keep_fid(hs)
        _PCACHE.pop(_cid()[0], None)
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
        _PCACHE.pop(_cid()[0], None)
        return _json({"ok": True})
    return _errors(go)


if __name__ == "__main__":
    app.run(port=int(os.getenv("PORT", 8000)), debug=True)
