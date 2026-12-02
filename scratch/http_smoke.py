"""HTTP 层冒烟：验证路由回执契约与场景在 API 下的表现。"""
import os, sys
os.environ["WORKBENCH_DB"] = "/workspace/scratch/http.sqlite3"
try: os.remove("/workspace/scratch/http.sqlite3")
except FileNotFoundError: pass
sys.path.insert(0, "/workspace/backend")

from fastapi.testclient import TestClient
from app.main import app
from app.services import source_ref

client = TestClient(app)

def post_action(module, rid, action):
    r = client.post(f"/api/{module}/{rid}/actions", json={"action": action})
    return r.status_code, r.json()

# 健康
r = client.get("/api/health"); assert r.status_code == 200 and r.json()["ok"]
print("health ok", r.json()["modules"])

# 种子旧链：批准 APPR-0001
code, body = post_action("approval", 1, "审批通过")
print("approve APPR-1:", code, body["ok"], body["message"])
assert code == 200 and body["ok"] and body["message"] == "审批节点已审批通过"
assert body["entry"]["流转状态"] == "已审批"
assert body["entry"]["_source_ref"]["suggestion_code"] == "REPL-0001"

# 打开签章列表里的原申请 STAM-0001，点登记用章（模拟旧建议查询中断）
orig = source_ref.resolve_replacement
def boom(**kw):
    if kw.get("code") == "REPL-0001":
        raise RuntimeError("查询中断")
    return orig(**kw)
source_ref.resolve_replacement = boom
try:
    code, body = post_action("stamp", 1, "登记用章")
finally:
    source_ref.resolve_replacement = orig
print("register STAM-1 under interruption:", code, body["ok"], body["message"])
assert code == 200 and body["ok"] and body["message"] == "签章记录已登记用章"
assert body["entry"]["status"] == "已确认"

# 幽灵审批单号的签章 -> ok=False, HTTP 200（前端按 message 报错）
r = client.post("/api/stamp", json={"values": {
    "签章类型": "合同专用章", "用章时间": "2026-12-02", "用章人员": "x",
    "审批单号": "APPR-NOPE-9"}})
created = r.json()["entry"]
code, body = post_action("stamp", created["id"], "登记用章")
print("ghost ref stamp:", code, body["ok"], body["message"])
assert code == 200 and body["ok"] is False and "无法解出" in body["message"]
detail = client.get(f"/api/stamp/{created['id']}").json()
assert detail["status"] == "草稿"

# 手工签章（无审批单号）正常
r = client.post("/api/stamp", json={"values": {
    "签章类型": "公章", "用章时间": "2026-12-02 11:00", "用章人员": "手工员"}})
manual_id = r.json()["entry"]["id"]
code, body = post_action("stamp", manual_id, "登记用章")
print("manual stamp:", code, body["ok"], body["message"])
assert body["ok"] and body["entry"]["status"] == "已确认"

# 旧建议详情接口仍可按 id 读取
r = client.get("/api/replacement/1")
assert r.status_code == 200 and r.json()["登记编号"] == "REPL-0001"
print("GET replacement/1 ok:", r.json()["登记编号"])

# 列表过滤按原始登记编号
r = client.get("/api/stamp?登记编号=STAM-0001")
items = r.json()["items"]
assert any(i["id"] == 1 for i in items)
print("filter stamp by 登记编号 ok, total=", r.json()["total"])

print("HTTP SMOKE PASSED")
