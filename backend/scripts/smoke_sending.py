"""Sending behaviour test: delivery status and failure isolation (offline).

Runs the REAL app.sender.run_send_job and app.whatsapp.WaSingleton against a
fake `wars` module whose behaviour is scripted per phone number. No network,
no WhatsApp, temp databases only.

Takes about 40 seconds (it uses real 1-second delays). From backend/:
    uv run python scripts/smoke_sending.py [results.json]
Exits non-zero if any check fails.
"""
import json
import os
import sys
import tempfile
import threading
import time
import types
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))
TMP = tempfile.mkdtemp(prefix="watify_deliv_")
os.environ.update(
    WATIFY_APP_DB=os.path.join(TMP, "app.db"),
    WATIFY_WHATSAPP_DB=os.path.join(TMP, "wa.db"),
    WATIFY_SESSION_ENCRYPTION_KEY="",
    WATIFY_LOG_FILE=os.path.join(TMP, "log.txt"),
)

# ---- fake wars -------------------------------------------------------------
BEHAVIOUR: dict[str, str] = {}   # phone -> "ok" | "raise:<text>" | "hang:<seconds>"
SENT_LOG: list[tuple[str, str]] = []
SELF_LOG: list[str] = []


class FakeWA:
    def __init__(self, *a, **k):
        pass

    @classmethod
    def from_bytes(cls, b):
        return cls()

    def _deco(self, fn):
        return fn

    on_qr = on_connected = on_disconnect = on_message = on_pair_code = _deco

    def connect(self, *a):
        pass

    def disconnect(self):
        pass

    def is_connected(self):
        return True

    def export_session(self):
        return b""

    def send(self, *args):
        if len(args) == 1:
            SELF_LOG.append(args[0])
            return "SELF-ID"
        phone, text = args
        b = BEHAVIOUR.get(phone, "ok")
        if b.startswith("raise:"):
            raise RuntimeError(b[6:])
        if b.startswith("hang:"):
            time.sleep(float(b[5:]))
        SENT_LOG.append((phone, text))
        return f"MSGID-{phone}"


fake = types.ModuleType("wars")
fake.WhatsApp = FakeWA
fake.__version__ = "fake"
fake.qr_to_data_url = lambda c: "data:,"
sys.modules["wars"] = fake

# ---- app under test --------------------------------------------------------
from sqlmodel import Session, select  # noqa: E402

from app import db, sender  # noqa: E402
from app.models import AttemptStatus, Contact, FriendGroup, JobStatus, SendAttempt, SendJob  # noqa: E402
from app.whatsapp import WaSingleton  # noqa: E402

db.init_db()
WaSingleton._ensure_worker()
WaSingleton._ready_event.wait(10)
WaSingleton._set(state="ready", clear_error=True)

# New-code tunables; harmless attribute sets on old code.
import app.whatsapp as wmod  # noqa: E402

wmod.SEND_TIMEOUT_S = 2.0
sender.READY_WAIT_S = 5.0

_n = [0]


def run_job(people, *, delay=1, patch=None, during=None):
    """people: list of (name, behaviour). Returns dict with attempts, job, state, elapsed."""
    _n[0] += 1
    BEHAVIOUR.clear()
    SENT_LOG.clear()
    with Session(db.engine) as s:
        g = FriendGroup(name=f"g{_n[0]}")
        s.add(g)
        s.commit()
        s.refresh(g)
        for i, (name, beh) in enumerate(people):
            phone = f"9190000{_n[0]:02d}{i:03d}"
            s.add(Contact(group_id=g.id, name=name, phone_e164=phone))
            BEHAVIOUR[phone] = beh
        j = SendJob(group_id=g.id, message="hello", min_delay_s=delay, max_delay_s=delay)
        s.add(j)
        s.commit()
        s.refresh(j)
        jid = j.id
    t0 = time.time()
    err = None
    helper = threading.Thread(target=during, args=(jid,), daemon=True) if during else None
    if helper:
        helper.start()
    try:
        if patch:
            patch()
        sender.run_send_job(jid)
    except BaseException as e:  # noqa: BLE001 - scheduler would log this
        err = repr(e)
    elapsed = time.time() - t0
    with Session(db.engine) as s:
        job = s.get(SendJob, jid)
        rows = s.exec(
            select(SendAttempt, Contact).join(Contact, Contact.id == SendAttempt.contact_id)
            .where(SendAttempt.job_id == jid).order_by(SendAttempt.id)
        ).all()
        att = [dict(name=c.name, status=a.status.value, error=a.error,
                    message_id=getattr(a, "message_id", None), sent_at=a.sent_at) for a, c in rows]
        out = dict(job_status=job.status.value, finished=job.finished_at is not None,
                   attempts=att, state=WaSingleton.snapshot().state, elapsed=elapsed, exc=err)
    WaSingleton._set(state="ready", clear_error=True)  # reset between scenarios
    return out


results = []


def rec(cid, tier, desc, ok, actual):
    results.append(dict(id=cid, tier=tier, desc=desc, result="PASS" if ok else "FAIL", actual=actual))
    print(f"{cid:6s} {tier} {'PASS' if ok else 'FAIL'}  {desc}  | {actual}", flush=True)


def counts(r):
    c = {"sent": 0, "failed": 0, "pending": 0}
    for a in r["attempts"]:
        c[a["status"]] += 1
    return c


# 1. one bad recipient in the middle of five
r = run_job([("A", "ok"), ("B", "raise:not on whatsapp"), ("C", "ok"), ("D", "ok"), ("E", "ok")])
c = counts(r)
rec("FI-01", "M", "one failing recipient does not stop the other four", c["sent"] == 4 and c["failed"] == 1, f"{c} job={r['job_status']}")
rec("FI-02", "M", "client stays 'ready' after a per-recipient failure", r["state"] == "ready", f"state={r['state']}")
b = r["attempts"][1]
rec("FI-03", "M", "the failed recipient is recorded failed with wars' own error", b["status"] == "failed" and "not on whatsapp" in (b["error"] or ""), f"{b['status']} / {b['error']}")
rec("FI-04", "S", "job ends (not left running) with finished_at set and status failed", r["job_status"] == "failed" and r["finished"], f"{r['job_status']} finished={r['finished']}")
others = [a for a in r["attempts"] if a["name"] != "B"]
rec("FI-05", "S", "no recipient is blamed for another's failure (no wa_not_ready)", all("wa_not_ready" not in (a["error"] or "") for a in others), str([a["error"] for a in others]))

# 2. everything fails -> nothing may be reported sent
r = run_job([("A", "raise:boom"), ("B", "raise:boom")])
c = counts(r)
rec("DS-01", "M", "no attempt is 'sent' when wars refused every message", c["sent"] == 0 and c["failed"] == 2, f"{c}")

# 3. message id recorded
r = run_job([("A", "ok"), ("B", "ok")])
ids = [a["message_id"] for a in r["attempts"]]
rec("DS-02", "M", "an accepted message records the id WhatsApp returned", all(i and i.startswith("MSGID-") for i in ids), str(ids))
rec("DS-03", "S", "sent attempt has a timestamp taken after the send", all(a["sent_at"] for a in r["attempts"]), "sent_at set" if all(a["sent_at"] for a in r["attempts"]) else "missing")
from app.routers.jobs import SendAttemptRead  # noqa: E402

rec("DS-04", "S", "the API's attempt model exposes message_id", "message_id" in SendAttemptRead.model_fields, str(list(SendAttemptRead.model_fields)))

# 4. long hang in wars -> timeout, next recipient still served
r = run_job([("A", "hang:3.5"), ("B", "ok"), ("C", "ok")])
a = r["attempts"][0]
rec("DS-05", "M", "a send that hangs is failed with a timeout, not marked sent", a["status"] == "failed" and "timeout" in (a["error"] or "").lower(), f"{a['status']} / {a['error']}")
c = counts(r)
rec("DS-06", "S", "recipients after a hung send are still attempted", c["sent"] + c["failed"] == 3 and r["attempts"][2]["status"] == "sent", f"{[x['status'] for x in r['attempts']]}")

# 5. unexpected crash inside the runner
calls = [0]
orig_uniform = sender.random.uniform


def boom(lo, hi):
    calls[0] += 1
    if calls[0] == 2:
        raise ValueError("unexpected")
    return orig_uniform(lo, hi)


r = run_job([("A", "ok"), ("B", "ok"), ("C", "ok")], patch=lambda: setattr(sender.random, "uniform", boom))
sender.random.uniform = orig_uniform
rec("DS-07", "M", "an unexpected error never leaves the job stuck 'running'", r["job_status"] != "running" and r["finished"], f"job={r['job_status']} finished={r['finished']} exc={r['exc']}")
rec("DS-08", "S", "recipients not reached after a crash are not left 'pending' forever", all(a["status"] != "pending" for a in r["attempts"]), str([a["status"] for a in r["attempts"]]))

# 6. brief disconnect: WhatsApp comes back during the grace period
def flip(_jid):
    time.sleep(0.4)
    WaSingleton._set(state="disconnected")
    time.sleep(1.6)
    WaSingleton._set(state="ready")


r = run_job([("A", "ok"), ("B", "ok"), ("C", "ok")], delay=1, during=flip)
c = counts(r)
rec("DS-09", "S", "a short reconnect gap does not fail recipients", c["failed"] == 0 and c["sent"] == 3, f"{c}")

# 7. WhatsApp never comes back
sender.READY_WAIT_S = 1.0
WaSingleton._set(state="disconnected")
t0 = time.time()
r = run_job([("A", "ok"), ("B", "ok")], delay=1)
WaSingleton._set(state="ready")
sender.READY_WAIT_S = 5.0
c = counts(r)
rec("DS-10", "M", "with WhatsApp down, every recipient is failed with wa_not_ready and the job ends", c["failed"] == 2 and r["job_status"] == "failed" and r["elapsed"] < 30 and all("wa_not_ready" in (a["error"] or "") for a in r["attempts"]), f"{c} job={r['job_status']} {r['elapsed']:.1f}s")

# 8. cancellation still honoured
def cancel(jid):
    time.sleep(2.5)
    with Session(db.engine) as s:
        j = s.get(SendJob, jid)
        j.status = JobStatus.cancelled
        s.add(j)
        s.commit()


r = run_job([("A", "ok"), ("B", "ok"), ("C", "ok"), ("D", "ok")], delay=1, during=cancel)
c = counts(r)
rec("DS-11", "M", "cancelling mid-job still stops it (regression)", r["job_status"] == "cancelled" and c["sent"] < 4, f"{c} job={r['job_status']}")

# 9. very long error text
r = run_job([("A", "raise:" + "x" * 3000), ("B", "ok")])
a = r["attempts"][0]
rec("DS-12", "S", "an enormous error message is stored truncated and the job continues", a["status"] == "failed" and len(a["error"] or "") <= 512 and r["attempts"][1]["status"] == "sent", f"len={len(a['error'] or '')} next={r['attempts'][1]['status']}")

# 10. test-to-self path still works
try:
    WaSingleton.send_self("ping")
    time.sleep(0.5)
    rec("DS-13", "M", "the 'send test to my own number' path still works (regression)", SELF_LOG == ["ping"], str(SELF_LOG))
except Exception as e:  # noqa: BLE001
    rec("DS-13", "M", "the 'send test to my own number' path still works (regression)", False, repr(e))

W = {"M": 3, "S": 2, "C": 1}
got = sum(W[x["tier"]] for x in results if x["result"] == "PASS")
tot = sum(W[x["tier"]] for x in results)
mf = [x["id"] for x in results if x["tier"] == "M" and x["result"] != "PASS"]
print(f"\n{sum(x['result']=='PASS' for x in results)}/{len(results)} pass, weighted {round(100*got/tot)}%, must-fails {mf}")
if len(sys.argv) > 1:
    json.dump(results, open(sys.argv[1], "w"), indent=1)
sys.stdout.flush()
os._exit(1 if any(x["result"] != "PASS" for x in results) else 0)
