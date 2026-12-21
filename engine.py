"""SmartTreasury Matcher Engine (SOP v11). Pure logic, no UI / Google code."""
import numpy as np
import datetime as dt
import pandas as pd

HOLIDAYS_2026 = ["2026-01-14", "2026-01-26", "2026-02-26", "2026-03-02", "2026-03-20", "2026-03-30",
                 "2026-04-03", "2026-04-14", "2026-04-21", "2026-05-01", "2026-06-04", "2026-07-24",
                 "2026-08-15", "2026-08-24", "2026-10-02", "2026-10-20", "2026-10-21", "2026-11-04",
                 "2026-11-19", "2026-12-25"]

# TENTATIVE: official RBI / NSE lists for 2027 were not out yet. Check and correct once published.
# Dates marked (?) depend on the moon sighting or the panchang and may shift by a day.
HOLIDAYS_2027 = ["2027-01-14",  # Makar Sankranti
                 "2027-01-26",  # Republic Day
                 "2027-03-10",  # Id-ul-Fitr (?)
                 "2027-03-22",  # Holi (?)
                 "2027-03-26",  # Good Friday
                 "2027-04-14",  # Dr. Ambedkar Jayanti
                 "2027-04-15",  # Ram Navami (?)
                 "2027-05-01",  # Maharashtra Day (Saturday)
                 "2027-05-17",  # Bakri Id (?)
                 "2027-06-16",  # Muharram (?)
                 "2027-08-15",  # Independence Day (Sunday)
                 "2027-10-02",  # Gandhi Jayanti (Saturday)
                 "2027-10-09",  # Dussehra (Saturday) (?)
                 "2027-10-29",  # Diwali - Laxmi Pujan (?)
                 "2027-12-25"]  # Christmas (Saturday)

# All years the engine knows about: history from 2026 and plans for 2027 both need their holidays
HOLIDAYS = HOLIDAYS_2026 + HOLIDAYS_2027

# Rates are in % p.a.; money in INR; dates are datetime.date
DEFAULT_CONFIG = dict(
    YEAR_END=pd.Timestamp("2027-12-31").date(),
    SURPLUS_YEARS=0,        # money no payable needs: invest for this many years (0 = the best-rate product)
    SURPLUS_BY_REF={},      # per receivable ref: its own number of years (overrides SURPLUS_YEARS; 0 = best rate)
    OD_LIMIT=50_000_000, OD_WINDOW=10, OD_RATE=12.0, OD_BASIS=365, OD_INC_INT=True, OD_REP_BUF=2,
    STRATEGY="Aggressive",  # Aggressive | Conservative
    # ---- probability from client payment history
    AUTO_PROB=True,        # blank Probability -> calculated from the client's past payments
    GRACE_WD=3,            # paid within this many working days after expected date = "on time"
    SHIFT_BY_DELAY=True,   # plan pending invoices on expected date + client's typical (median) delay
    NEW_CLIENT_PROB=0.5,   # used when Probability is blank and the client has no history
    RECENT_WEIGHT=0.85,    # each older payment counts this much of the next newer one (1 = all payments count the same)
    # ---- where idle cash is parked: up to 10 options. For each idle amount the highest-rate option that fits is used.
    #      min_wd / max_wd = horizon in working days the money is idle (max None = no limit); min_amt in INR
    INVESTMENTS=[dict(name="Savings Account", rate=3.5, min_wd=1, max_wd=None, min_amt=0),
                 dict(name="Liquid Fund", rate=6.0, min_wd=7, max_wd=10, min_amt=0),
                 dict(name="Liquid Bonds", rate=8.0, min_wd=11, max_wd=None, min_amt=0),
                 dict(name="Neo Yield Enhancer", rate=10.0, min_wd=91, max_wd=None, min_amt=5_000_000)],
)
MAX_INVESTMENTS = 10
STRATEGIES = {"Aggressive": (0.50, 2), "Conservative": (0.75, 5)}  # (PROB_THRESHOLD, WD_BUFFER)
NO_MATCH, BIG = "No Match", 999_999


def _hol(h): return np.array(h, dtype="datetime64[D]")
def workday(d, n, hol):
    """Excel WORKDAY: negative n rolls a weekend start forward first, positive rolls back."""
    r = np.busday_offset(np.datetime64(d), n, roll="backward" if n > 0 else "forward", holidays=hol)
    return pd.Timestamp(r).date()
def networkdays(a, b, hol):
    """Excel NETWORKDAYS (inclusive of both ends); 0 if b < a."""
    return int(np.busday_count(np.datetime64(a), np.datetime64(b) + 1, holidays=hol)) if b >= a else 0


def strategy_params(cfg, pays):
    mode = cfg["STRATEGY"]
    if mode == "Auto":
        months = max(1, len({(p["due_date"].year, p["due_date"].month) for p in pays}))
        avg_month = sum(p["amount"] for p in pays) / months
        mode = "Aggressive" if cfg["OD_LIMIT"] >= avg_month else "Conservative"
    return mode, *STRATEGIES[mode]


def route_for(wd_idle, amt, c):
    """Highest-rate investment whose horizon (working days idle) and minimum amount fit this money."""
    if wd_idle <= 0: return "—", 0.0
    fits = [o for o in (c.get("INVESTMENTS") or [])[:MAX_INVESTMENTS]
            if (o.get("min_wd") or 0) <= wd_idle and (o.get("max_wd") in (None, "") or wd_idle <= o["max_wd"])
            and amt >= (o.get("min_amt") or 0)]
    if not fits: return "Not invested", 0.0
    best = max(fits, key=lambda o: float(o["rate"]))
    return str(best["name"]), float(best["rate"])


def inr(x):
    """Indian digit grouping: 25032877 -> ₹2,50,32,877"""
    import re
    s = f"{abs(round(x)):d}"
    s = s[:-3] and re.sub(r"(\d)(?=(\d\d)+$)", r"\1,", s[:-3]) + "," + s[-3:] or s
    return ("-₹" if x < 0 else "₹") + s


# ======================================================================= client payment history
def delay_wd(expected, actual, hol):
    """Working days between expected and actual payment (negative = paid early)."""
    if actual >= expected:
        return int(np.busday_count(np.datetime64(expected), np.datetime64(actual), holidays=hol))
    return -int(np.busday_count(np.datetime64(actual), np.datetime64(expected), holidays=hol))


def _key(party): return str(party).strip().lower()


def client_reliability(history: pd.DataFrame, cfg: dict, holidays=HOLIDAYS) -> pd.DataFrame:
    """history: party, expected_date, actual_date (one row per PAID invoice) -> one row per client.
    on_time_rate     = on-time payments / all past payments  (8 of 10 on time = 80%)
    calc_probability = the same, but recent payments count more: the newest counts 1, the one before
                       RECENT_WEIGHT, then RECENT_WEIGHT^2 ... (RECENT_WEIGHT = 1 gives the plain on_time_rate)."""
    c, hol = {**DEFAULT_CONFIG, **cfg}, _hol(holidays)
    cols = ["client", "invoices", "on_time", "on_time_rate", "last_5", "avg_delay_wd", "median_delay_wd",
            "worst_delay_wd", "calc_probability"]
    h = history.dropna(subset=["expected_date", "actual_date"]) if len(history) else history
    if h is None or h.empty: return pd.DataFrame(columns=["key"] + cols)
    rows = []
    rw = min(max(float(c.get("RECENT_WEIGHT", 1) or 1), 0.05), 1.0)
    for key, g in h.groupby(h["party"].map(_key)):
        g = g.sort_values(["actual_date", "expected_date"])                 # oldest first, newest last
        d = [delay_wd(e, a, hol) for e, a in zip(g["expected_date"], g["actual_date"])]
        n, ok = len(d), sum(x <= c["GRACE_WD"] for x in d)
        w = [rw ** (n - 1 - i) for i in range(n)]
        wp = sum(wi for wi, x in zip(w, d) if x <= c["GRACE_WD"]) / sum(w)
        last = "".join("✓" if x <= c["GRACE_WD"] else "✗" for x in d[-5:])
        rows.append(dict(key=key, client=str(g["party"].iloc[0]).strip(), invoices=n, on_time=ok,
                         on_time_rate=round(ok / n, 2), last_5=last, avg_delay_wd=round(float(np.mean(d)), 1),
                         median_delay_wd=int(round(float(np.median(d)))), worst_delay_wd=max(d),
                         calc_probability=round(wp, 2)))
    return pd.DataFrame(rows).sort_values("calc_probability").reset_index(drop=True)


def apply_probabilities(recs: pd.DataFrame, rel: pd.DataFrame, cfg: dict, holidays=HOLIDAYS):
    """Fill each receivable's probability (and planned date) from client history.
    Typed Probability always wins (your override). Returns (recs, per-invoice explanation, warnings)."""
    c, hol = {**DEFAULT_CONFIG, **cfg}, _hol(holidays)
    stats = {r["key"]: r for r in rel.to_dict("records")} if len(rel) else {}
    out, info, warns = [], [], []
    for r in recs.to_dict("records"):
        typed, st = r["probability"], stats.get(_key(r["party"]))
        if typed is not None and pd.isna(typed): typed = None          # blank cell
        calc = st["calc_probability"] if st else None
        sheet_date = r["expected_date"]
        if r["actual_date"]:
            p, src = (typed if typed is not None else 1.0), "Received"
        elif typed is not None:
            p, src = typed, "Your value (override)" if st else "Your value (new client)"
        elif c["AUTO_PROB"] and st:
            p, src = calc, f"Calculated from {st['invoices']} past invoice(s)"
        else:
            p, src = c["NEW_CLIENT_PROB"], "Default (no history)"
            warns.append(f"{r['ref']} ({r['party']}): no Probability and no payment history, using {p:.0%}")
        if c["SHIFT_BY_DELAY"] and st and not r["actual_date"] and st["median_delay_wd"] > 0:
            r["expected_date"] = workday(sheet_date, st["median_delay_wd"], hol)
        r["probability"] = p
        out.append(r)
        info.append(dict(ref=r["ref"], party=r["party"], sheet_date=sheet_date, planned_date=r["expected_date"],
                         typed_probability=typed, calculated_probability=calc, used_probability=p, source=src))
    cols = list(recs.columns)
    return pd.DataFrame(out, columns=cols), pd.DataFrame(info), warns


def run_matcher(recs: pd.DataFrame, pays: pd.DataFrame, cfg: dict, holidays=HOLIDAYS):
    """recs: ref, party, amount(+), expected_date, actual_date, probability
       pays: ref, party, amount(+ abs value), due_date, priority"""
    c, hol = {**DEFAULT_CONFIG, **cfg}, _hol(holidays)
    P = sorted(pays.to_dict("records"), key=lambda p: (p["due_date"], p.get("priority") or 2))  # same due date -> High priority first
    mode, thr, buf = strategy_params(c, P)

    # ---- receivables: reliability, adjusted date, use_date, status (SOP 2.2)
    R = []
    for r in recs.to_dict("records"):
        p, exp, act = r["probability"], r["expected_date"], r["actual_date"]
        adj = exp if p >= .75 else workday(exp, buf, hol) if p >= .5 else None
        r.update(category="High" if p >= .75 else "Medium" if p >= .5 else "Low", adjusted_date=adj,
                 use_date=act or adj,
                 early_late_days=(act - exp).days if act else None,
                 status="Awaiting" if not act else "Early" if act < exp else "On Time" if act == exp else "Late")
        R.append(r)

    alloc, out, od_rows, repay_pays = {}, [], [], []
    for p in P:
        due, amt = p["due_date"], p["amount"]
        eff = workday(due, -buf, hol)
        # ---- score eligible receivables (SOP 4.2-4.4)
        best, best_score, best_avail = None, BIG, 0
        for r in R:
            if r["use_date"] is None or r["probability"] < thr or r["use_date"] > eff: continue
            avail = r["amount"] - alloc.get(r["ref"], 0)
            if avail <= 0: continue
            s = networkdays(r["use_date"], eff, hol) - 1
            if s < best_score: best, best_score, best_avail = r, s, avail
        # ---- OD window (SOP 5)
        od_end = workday(due, c["OD_WINDOW"], hol)
        win = [r for r in R if r["use_date"] and r["probability"] >= thr and due <= r["use_date"] <= od_end]
        repay = min(win, key=lambda r: r["use_date"]) if win else None
        best_win = max((r["amount"] for r in win), default=0)
        lim, od, status, covered = c["OD_LIMIT"], 0, "", 0

        if best:
            covered = min(best_avail, amt)
            short = amt - covered
            alloc[best["ref"]] = alloc.get(best["ref"], 0) + covered
            if short <= 0: status = "✅ Fully Funded"
            elif short > lim: status = "⚠️ Partial (gap > OD)"
            elif repay: status, od = "⚡ Partial + OD", short
            else: status = "❌ No rec in window"
        else:
            if not win: status = "🚨 Exceeds OD Limit" if amt > lim else "❌ No rec in window"
            elif best_win >= amt:  # full payment from OD, repaid by window receivable
                status, od = ("🏦 OD Bridge", amt) if amt <= lim else ("🚨 Exceeds OD Limit", 0)
            else:
                need = amt - best_win
                status, od = ("🏦 Split OD", need) if need <= lim else ("🚨 Exceeds OD Limit", 0)
            covered = min(amt, best_win) if od and status == "🏦 Split OD" else 0

        # ---- investment route & income (SOP 6.1-6.2)
        wd_idle = best_score if best else 0
        cal_days = (eff - best["use_date"]).days if best else 0
        rt, rate = route_for(wd_idle, amt, c) if best else ("—", 0.0)
        income = round(amt * rate / 100 / 365 * cal_days) if best else 0

        # ---- OD cost, detail text & auto repayment payable (SOP 5.2-5.6)
        interest = wdr = 0; detail = ""
        if od and repay:
            days = (repay["use_date"] - due).days
            interest = round(od * c["OD_RATE"] / 100 / c["OD_BASIS"] * days)
            wdr = networkdays(due, repay["use_date"], hol)
            total = od + (interest if c["OD_INC_INT"] else 0)
            detail = (f"{'Rec' if best else 'Own funds'} {inr(covered)} + OD {inr(od)} │ OD repaid by "
                      f"{repay['ref']} in {wdr} WD │ Int {inr(interest)} │ Total to bank {inr(od + interest)}")
            rep_ref = "OD-REPAY-" + "".join(ch for ch in p["ref"] if ch.isdigit()).lstrip("0").zfill(2)
            repay_pays.append(dict(ref=rep_ref, party=f"Bank — OD Repayment ({p['ref']})", amount=total,
                                   due_date=workday(repay["use_date"], -c["OD_REP_BUF"], hol), priority=1,
                                   matched_receivable=repay["ref"], fund_status="OD Repayment"))
            od_rows.append({"Triggered by": p["ref"], "OD draw date": due, "OD principal": od,
                            "Repay date": repay["use_date"], "Repaying receivable": repay["ref"],
                            "Days outstanding": days, "OD interest": interest, "Total bank repayment": total,
                            "Net cash impact": -interest})
        out.append(dict(ref=p["ref"], party=p["party"], amount=amt, due_date=due, priority=p.get("priority"),
                        effective_due=eff, matched_receivable=best["ref"] if best else NO_MATCH,
                        rec_party=best["party"] if best else "", rec_use_date=best["use_date"] if best else None,
                        rec_amount=best["amount"] if best else 0, wd_idle=wd_idle, calendar_days=cal_days,
                        route=rt, rate=rate, income=income, fund_status=status, od_drawn=od,
                        od_repay_rec=repay["ref"] if od and repay else "", od_repay_date=repay["use_date"] if od and repay else None,
                        od_wd_to_repay=wdr, od_interest=interest, od_bridge_detail=detail))

    # ---- Section B: receivable surplus (SOP 6.3)
    B = []
    for r in R:
        funded = alloc.get(r["ref"], 0)
        surplus = max(0, r["amount"] - funded) if r["use_date"] else 0
        start = r["actual_date"] or r["use_date"]
        wd_ye = networkdays(start, c["YEAR_END"], hol) if start else 0
        cal_ye = max(0, (c["YEAR_END"] - start).days) if start else 0
        rt, rate = route_for(wd_ye, surplus, c) if surplus else ("—", 0.0)
        B.append({**{k: r[k] for k in ("ref", "party", "amount", "expected_date", "actual_date", "probability",
                  "category", "adjusted_date", "use_date", "early_late_days", "status")},
                  "total_funded": funded, "surplus": surplus, "wd_to_year_end": wd_ye, "cal_to_year_end": cal_ye,
                  "surplus_route": rt, "surplus_rate": rate, "surplus_income": round(surplus * rate / 100 / 365 * cal_ye)})

    A, Bdf, C = pd.DataFrame(out), pd.DataFrame(B), pd.DataFrame(od_rows)
    ia = int(A["income"].sum()) if len(A) else 0
    ib = int(Bdf["surplus_income"].sum()) if len(Bdf) else 0
    oi = int(C["OD interest"].sum()) if len(C) else 0
    return dict(payables=A, receivables=Bdf, od_schedule=C, od_repayments=pd.DataFrame(repay_pays),
                summary=dict(mode=mode, prob_threshold=thr, wd_buffer=buf, income_a=ia, income_b=ib,
                             od_interest=oi, net_income=ia + ib - oi))

# ======================================================================= cash ledger (one pool of money)
def run_ledger(recs: pd.DataFrame, pays: pd.DataFrame, cfg: dict, holidays=HOLIDAYS):
    """All receipts go into ONE pool and every payable is paid from it in date order (oldest money first).
    Money kept for a payable is invested from the day it arrives until the payable's date, in the product that fits
    that time; money no payable needs is surplus, invested until the plan end. When the pool is short, an overdraft
    is drawn on the payable's date (up to the OD limit) and the next receipts repay it first, with interest.
    recs: ref, party, amount, expected_date, actual_date, probability
    pays: ref, party, amount, due_date, priority, paid_date (optional: the day it was actually paid)
    -> same keys as run_matcher, plus 'legs' (one line per amount invested)."""
    c, hol = {**DEFAULT_CONFIG, **cfg}, _hol(holidays)
    P = pays.to_dict("records")
    for p in P:
        if p.get("paid_date") is not None and pd.isna(p["paid_date"]): p["paid_date"] = None
    mode, thr, buf = strategy_params(c, P)
    end = c["YEAR_END"]

    R = []
    for r in recs.to_dict("records"):
        p, exp, act = r["probability"], r["expected_date"], r["actual_date"]
        adj = exp if p >= .75 else workday(exp, buf, hol) if p >= .5 else None
        if adj is not None and p < thr: adj = None                       # below the strategy's threshold: not counted on
        r.update(category="High" if p >= .75 else "Medium" if p >= .5 else "Low", adjusted_date=adj, use_date=act or adj,
                 early_late_days=(act - exp).days if act else None,
                 status="Awaiting" if not act else "Early" if act < exp else "On Time" if act == exp else "Late")
        R.append(r)

    def leg(amount, start, stop, source, purpose):
        wd = networkdays(start, stop, hol) - 1 if stop > start else 0
        rt, rate = route_for(wd, amount, c) if wd > 0 else ("—", 0.0)
        days = max((stop - start).days, 0)
        return dict(product=rt, amount=amount, start=start, end=stop, wd=wd, days=days, rate=rate,
                    interest=round(amount * rate / 100 / 365 * days) if rate else 0, source=source, purpose=purpose)

    # events: receipts first on the same day, then payables by priority
    ev = [(r["use_date"], 0, 0, i) for i, r in enumerate(R) if r["use_date"]]
    ev += [(p.get("paid_date") or p["due_date"], 1, p.get("priority") or 2, i) for i, p in enumerate(P)]
    pool, ods, used, legs, out, od_rows, repay_pays = [], [], {}, [], {}, [], []
    lim, od_out = c["OD_LIMIT"], 0.0

    def od_interest(principal, a, b): return round(principal * c["OD_RATE"] / 100 / c["OD_BASIS"] * max((b - a).days, 0))

    for day, kind, _, i in sorted(ev, key=lambda e: (e[0], e[1], e[2])):
        if kind == 0:                                                   # receipt: repay open overdrafts first
            r = R[i]; cash = float(r["amount"])
            for o in ods:
                if cash <= 0: break
                if o["left"] <= 0: continue
                take = min(cash, o["left"] + od_interest(o["left"], o["date"], day))
                part = take / (1 + c["OD_RATE"] / 100 / c["OD_BASIS"] * max((day - o["date"]).days, 0))
                o["left"] -= part; od_out -= part; cash -= take
                used[r["ref"]] = used.get(r["ref"], 0) + take
                o["repaid"].append((r["ref"], day, part, take - part))
            if cash > 0.5: pool.append(dict(ref=r["ref"], party=r["party"], date=day, left=cash))
            continue
        p = P[i]; need, start_need = float(p["amount"]), float(p["amount"])
        got = []
        for m in pool:
            if need <= 0: break
            if m["left"] <= 0: continue
            take = min(m["left"], need); m["left"] -= take; need -= take
            used[m["ref"]] = used.get(m["ref"], 0) + take
            got.append(m | {"take": take})
            legs.append(leg(take, m["date"], day, m["ref"], f"Kept for {p['ref']} ({p['party']})") | {"payable": p["ref"]})
        od = min(need, max(lim - od_out, 0)) if need > 0 else 0
        if od > 0:
            od_out += od; ods.append(dict(payable=p["ref"], date=day, principal=od, left=od, repaid=[]))
        gap = need - od
        rec = start_need - need
        status = ("🚨 Exceeds OD Limit" if gap > 0.5 else "✅ Fully Funded" if od <= 0 else
                  "⚡ Partial + OD" if rec > 0 else "🏦 OD Bridge")
        my = [l for l in legs if l.get("payable") == p["ref"]]
        prods = list(dict.fromkeys(l["product"] for l in my if l["product"] not in ("—", "Not invested")))
        out[p["ref"]] = dict(ref=p["ref"], party=p["party"], amount=p["amount"], due_date=p["due_date"], paid_date=p.get("paid_date"),
                             priority=p.get("priority"), effective_due=day,
                             matched_receivable=", ".join(dict.fromkeys(g["ref"] for g in got)) or NO_MATCH,
                             rec_party=", ".join(dict.fromkeys(g["party"] for g in got)), rec_use_date=min((g["date"] for g in got), default=None),
                             rec_amount=rec, wd_idle=max((l["wd"] for l in my), default=0), calendar_days=max((l["days"] for l in my), default=0),
                             route=", ".join(prods) or "—", rate=max((l["rate"] for l in my), default=0.0),
                             income=sum(l["interest"] for l in my), fund_status=status, od_drawn=od, od_repay_rec="", od_repay_date=None,
                             od_wd_to_repay=0, od_interest=0, od_bridge_detail="", uncovered=max(gap, 0))

    for o in ods:                                                        # overdraft cost and how it was repaid
        p = out[o["payable"]]
        last = o["repaid"][-1][1] if o["repaid"] and o["left"] <= 0.5 else end
        interest = sum(round(x[3]) for x in o["repaid"]) + (od_interest(o["left"], o["date"], end) if o["left"] > 0.5 else 0)
        refs = ", ".join(dict.fromkeys(x[0] for x in o["repaid"])) or "not repaid by the plan end"
        total = o["principal"] + interest
        p.update(od_repay_rec=refs if o["repaid"] else "", od_repay_date=last if o["repaid"] else None,
                 od_wd_to_repay=networkdays(o["date"], last, hol), od_interest=interest,
                 od_bridge_detail=(f"Receipts {inr(p['rec_amount'])} + OD {inr(o['principal'])} │ OD repaid by {refs} │ "
                                   f"Int {inr(interest)} │ Total to bank {inr(total)}"))
        od_rows.append({"Triggered by": o["payable"], "OD draw date": o["date"], "OD principal": o["principal"],
                        "Repay date": last, "Repaying receivable": refs, "Days outstanding": (last - o["date"]).days,
                        "OD interest": interest, "Total bank repayment": total, "Net cash impact": -interest})
        for ref, d, part, intr in o["repaid"]:
            repay_pays.append(dict(ref=f"OD-REPAY-{o['payable']}", party=f"Bank — OD Repayment ({o['payable']})", amount=part + intr,
                                   due_date=d, priority=1, matched_receivable=ref, fund_status="OD Repayment"))

    warn = []

    def surplus_leg(amount, start, ref):
        """Money no payable needs: for the chosen number of years (the best product for that horizon), or, with no
        year chosen, in the best-rate product for that product's own horizon."""
        by = c.get("SURPLUS_BY_REF") or {}
        yrs = int(by[str(ref)]) if str(ref) in by else int(c.get("SURPLUS_YEARS") or 0)
        if yrs:
            try: stop = start.replace(year=start.year + yrs)
            except ValueError: stop = start.replace(year=start.year + yrs, day=28)
            prod, rate = route_for(yrs * 252, amount, c)     # same scale as the products: 1 month = 21 working days
            if prod not in ("—", "Not invested"):
                days = (stop - start).days
                return dict(product=prod, amount=amount, start=start, end=stop, wd=yrs * 252, days=days, rate=rate, years=yrs,
                            interest=round(amount * rate / 100 / 365 * days), source=ref,
                            purpose=f"Surplus: invested for {yrs} year{'s' if yrs > 1 else ''}")
            msg = f"No product's horizon covers {yrs} years (see Horizon from/to in Products), so surplus goes into the best-rate product."
            if msg not in warn: warn.append(msg)
        fits = [o for o in (c.get("INVESTMENTS") or [])[:MAX_INVESTMENTS] if amount >= (o.get("min_amt") or 0)]
        if not fits: return leg(amount, start, end, ref, "Surplus")
        best = max(fits, key=lambda o: float(o["rate"]))
        wd = (o_min if (o_min := int(best.get("min_wd") or 0)) > 1 else int(best.get("max_wd") or 0) or 252)
        months = max(round(wd / 21), 1)                     # products are set in months: add calendar months
        y, m = divmod(start.month - 1 + months, 12)
        y, m = start.year + y, m + 1
        stop = start.replace(year=y, month=m, day=min(start.day, (dt.date(y + (m == 12), m % 12 + 1, 1) - dt.timedelta(days=1)).day))
        days = max((stop - start).days, 0)
        rate = float(best["rate"])
        return dict(product=best["name"], amount=amount, start=start, end=stop, wd=wd, days=days, rate=rate, years=0,
                    interest=round(amount * rate / 100 / 365 * days), source=ref,
                    purpose=f"Surplus: best rate ({best['name']}, {months} months)")

    B, left = [], {m["ref"]: m for m in pool}
    for r in R:                                   # status: was it counted for this strategy, and did it pay payables?
        act, exp = r["actual_date"], r["expected_date"]
        r["status"] = ("Received " + ("early" if act < exp else "on time" if act == exp else "late") if act else
                       f"Not counted (below {round(thr * 100)}%)" if not r["use_date"] else
                       "Set off" if used.get(r["ref"], 0) > 0.5 else "Counted · surplus")
        m = left.get(r["ref"])
        surplus = m["left"] if m and m["left"] > 0.5 else 0
        start = r["use_date"]
        L = surplus_leg(surplus, start, r["ref"]) if surplus and start else None
        if L: legs.append(L)
        B.append({**{k: r[k] for k in ("ref", "party", "amount", "expected_date", "actual_date", "probability",
                  "category", "adjusted_date", "use_date", "early_late_days", "status")},
                  "total_funded": used.get(r["ref"], 0), "surplus": surplus,
                  "wd_to_year_end": L["wd"] if L else 0, "cal_to_year_end": L["days"] if L else 0,
                  "surplus_route": L["product"] if L else "—", "surplus_rate": L["rate"] if L else 0.0,
                  "surplus_income": L["interest"] if L else 0})

    A = pd.DataFrame([out[p["ref"]] for p in sorted(P, key=lambda p: (p.get("paid_date") or p["due_date"], p.get("priority") or 2))])
    Bdf, C = pd.DataFrame(B), pd.DataFrame(od_rows)
    ia = int(A["income"].sum()) if len(A) else 0
    ib = int(Bdf["surplus_income"].sum()) if len(Bdf) else 0
    oi = int(C["OD interest"].sum()) if len(C) else 0
    return dict(payables=A, receivables=Bdf, od_schedule=C, od_repayments=pd.DataFrame(repay_pays), legs=legs, warnings=warn,
                summary=dict(mode=mode, prob_threshold=thr, wd_buffer=buf, income_a=ia, income_b=ib,
                             od_interest=oi, net_income=ia + ib - oi))
