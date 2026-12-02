import os, json, sys
os.environ["WORKBENCH_DB"] = "/workspace/scratch/probe.sqlite3"
try: os.remove("/workspace/scratch/probe.sqlite3")
except FileNotFoundError: pass
sys.path.insert(0, "/workspace/backend")

from app.services.replacement import ReplacementService
from app.services.approval import ApprovalService
from app.services.stamp import StampService
from app.store import store

def show(title):
    print("="*20, title)
    for mod in ("replacement","approval","stamp"):
        for r in store.rows(mod):
            print(mod, json.dumps({k:v for k,v in r.items() if not k.startswith("_findings")}, ensure_ascii=False))

show("SEED")
rs = ReplacementService(); ap = ApprovalService(); st = StampService()
e, msg = ap.run_action(1, "审批通过")
print("APPROVE seed id=1 ->", e is not None, msg)
show("AFTER APPROVE APPR-1")
e2, msg2 = st.run_action(1, "登记用章")
print("REGISTER STAM id=1 ->", e2 is not None, msg2, "| status:", e2 and e2.get("status"))
show("AFTER REGISTER STAM-1")
# manual approval created via service create
ma, missing = ap.create_entry({"审批人":"手工审批员","审批意见":"同意","审批时间":"2026-12-01 10:00"})
print("MANUAL APPR create ->", ma and ma["id"], missing)
e3, msg3 = ap.run_action(ma["id"], "审批通过")
print("MANUAL APPROVE ->", e3 is not None, msg3)
man_stamps = [s for s in store.rows("stamp") if s.get("_approval_id")==ma["id"]]
print("manual stamps:", json.dumps(man_stamps, ensure_ascii=False))
sid = man_stamps[0]["id"]
e4, msg4 = st.run_action(sid, "登记用章")
print("REGISTER MANUAL STAMP ->", e4 is not None, msg4, e4 and e4.get("status"))
