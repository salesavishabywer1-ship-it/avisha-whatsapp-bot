with open("main_5.py", "r", encoding="utf-8") as f:
    src = f.read()

# 1. Add /api/demands/delete route right after /api/demands/mark-paid
marker_mark = '''@app.post("/api/demands/mark-paid")
async def api_mark_demand_paid(request: Request):
    body = await request.json()
    if body.get("pwd") != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    return await sync_lead_to_sheet({
        "action": "mark_demand_paid",
        "row": body.get("row"),
        "paid_amount": body.get("paid_amount"),
        "notes": body.get("notes", "Received"),
    })'''

route_del = marker_mark + '''


@app.post("/api/demands/delete")
async def api_delete_demand(request: Request):
    body = await request.json()
    if body.get("pwd") != CRM_PASSWORD:
        return JSONResponse(content={"error": "Unauthorized"}, status_code=401)
    res = await sync_lead_to_sheet({
        "action": "delete_demand",
        "row": body.get("row"),
        "flat_no": body.get("flat_no", ""),
        "stage": body.get("stage", ""),
    })
    return {"status": "ok", "webhook": res}'''

assert marker_mark in src, "marker_mark not found"
src = src.replace(marker_mark, route_del, 1)

# 2. Replace loadDemands() so only Delete column/button is shown + add deleteDemand()
old_load_demands_start = '  async function loadDemands() {'
old_load_demands_end = '  async function triggerStageDemand() {'
ld_s = src.find(old_load_demands_start)
ld_e = src.find(old_load_demands_end)
assert ld_s != -1 and ld_e != -1, "loadDemands block not found"

new_demands_js = '''  async function loadDemands() {
    if (!crmPwd) return;
    const res = await fetch(`/api/demands?pwd=${encodeURIComponent(crmPwd)}`);
    if (res.status !== 200) return;
    allDemands = (await res.json()).demands || [];
    const today = new Date(); today.setHours(0, 0, 0, 0);
    let overdue = 0, pending = 0, paid = 0;
    const rowsHtml = allDemands.map((d, idx) => {
      const rIdx = Number(d.row_index) || (idx + 2);
      const fNo = String(d.flat_no || "").replace(/[^a-zA-Z0-9-]/g, "");
      const stg = String(d.stage || "").replace(/'/g, "");
      const isPaid = String(d.status || "").toLowerCase() === "paid";
      let badge = `<span class="px-2 py-0.5 rounded bg-amber-100 text-amber-800 font-bold">🟡 Pending</span>`;
      if (isPaid) { paid++; badge = `<span class="px-2 py-0.5 rounded bg-emerald-100 text-emerald-700 font-bold">🟢 Paid</span>`; }
      else {
        const dt = d.due_date ? new Date(d.due_date) : null;
        if (dt && !isNaN(dt) && dt < today) { overdue++; badge = `<span class="px-2 py-0.5 rounded bg-rose-100 text-rose-700 font-bold">🔴 Overdue</span>`; }
        else pending++;
      }
      return `<tr class="border-b">
        <td class="p-2 font-bold">${d.flat_no}</td>
        <td class="p-2">${d.buyer_name}<br/><span class="text-[10px] text-slate-500">${d.buyer_phone}</span></td>
        <td class="p-2">${d.stage} (${d.pct}%)</td>
        <td class="p-2 text-right font-bold">${fmtINR(d.due_amount)}</td>
        <td class="p-2 text-right text-emerald-700">${fmtINR(d.paid_amount)}</td>
        <td class="p-2">${d.due_date || "-"}</td>
        <td class="p-2">${badge}</td>
        <td class="p-2"><button type="button" onclick="deleteDemand(${rIdx}, '${fNo}', '${stg}')" class="bg-rose-100 hover:bg-rose-200 text-rose-700 font-bold px-2.5 py-1 rounded-lg cursor-pointer">🗑️ Delete</button></td>
      </tr>`;
    }).join("");
    document.getElementById("dmTotal").innerText = allDemands.length;
    document.getElementById("dmOverdue").innerText = overdue;
    document.getElementById("dmPending").innerText = pending;
    document.getElementById("dmPaid").innerText = paid;
    document.getElementById("demandsTableBox").innerHTML = allDemands.length
      ? `<table class="w-full border-collapse text-left"><tr class="bg-[#2B080C] text-[#F4E9D8]"><th class="p-2">Flat</th><th class="p-2">Buyer</th><th class="p-2">Stage</th><th class="p-2 text-right">Due</th><th class="p-2 text-right">Paid</th><th class="p-2">Due Date</th><th class="p-2">Status</th><th class="p-2">Delete</th></tr>${rowsHtml}</table>`
      : `<p class="text-center text-slate-400 py-6">No demands triggered yet.</p>`;
  }

  async function deleteDemand(row, flatNo, stage) {
    if (!confirm(`Delete demand for Flat ${flatNo} (${stage})?`)) return;
    const res = await fetch("/api/demands/delete", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pwd: crmPwd, row, flat_no: flatNo, stage })
    });
    if (!res.ok) return alert("Delete failed");
    allDemands = allDemands.filter((d, i) => (Number(d.row_index) || i + 2) !== Number(row));
    loadDemands();
  }

  '''

src = src[:ld_s] + new_demands_js + src[ld_e:]

with open("main.py", "w", encoding="utf-8") as f:
    f.write(src)

compile(src, "main.py", "exec")
print("OK: main.py finalized with /api/demands/delete and Delete-only column, bytes:", len(src))
