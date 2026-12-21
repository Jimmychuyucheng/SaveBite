import json, collections, datetime as dt
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, FancyArrowPatch

R = "load-tests/results/"  # 在 repo 根目錄執行；原始資料不進 git
OUT = "docs/report/figures/"
BLUE, ORANGE, RED = "#257de0", "#f47230", "#dc3c3d"
TXT, TXT2, GRID = "#191919", "#666666", "#e6e6e6"
plt.rcParams.update({"font.family": "Arial", "font.size": 9, "axes.edgecolor": "#bbbbbb",
                     "axes.labelcolor": TXT2, "xtick.color": TXT2, "ytick.color": TXT2,
                     "axes.spines.top": False, "axes.spines.right": False})

def per_second(raw, fault_iso, before=20, after=60):
    fault = dt.datetime.fromisoformat(fault_iso)
    ok = collections.Counter(); bad = collections.Counter()
    for line in open(raw):
        if '"metric":"http_req_failed","type":"Point"' not in line: continue
        d = json.loads(line)["data"]
        t = dt.datetime.fromisoformat(d["time"]).astimezone(dt.timezone.utc)
        s = int((t - fault).total_seconds() // 1)
        if -before <= s < after:
            (bad if d["value"] == 1 else ok)[s] += 1
    xs = list(range(-before, after))
    return xs, [ok[x] for x in xs], [bad[x] for x in xs]

cases = [
 ("exp1a-raw.json", "2026-12-21T06:06:02+00:00", "(a) Terminate EC2 in AZ-a"),
 ("exp1b-raw.json", "2026-12-21T06:16:37+00:00", "(b) Simulated loss of AZ-a"),
 ("exp2-rds-raw.json", "2026-12-21T06:36:11+00:00", "(c) RDS Multi-AZ forced failover"),
]
fig, axes = plt.subplots(3, 1, figsize=(6.3, 5.4), sharex=True, sharey=True)
for ax, (f, t0, title) in zip(axes, cases):
    xs, ok, bad = per_second(R + f, t0)
    ax.bar(xs, ok, width=0.8, color=BLUE, label="Successful", linewidth=0)
    ax.bar(xs, bad, width=0.8, bottom=ok, color=RED, label="Failed (5xx / timeout)", linewidth=0)
    ax.axvline(0, color=TXT2, lw=1, ls="--")
    ax.set_title(title, loc="left", fontsize=9.5, color=TXT, pad=3)
    ax.yaxis.grid(True, color=GRID, lw=0.6); ax.set_axisbelow(True)
    ax.set_ylabel("Requests / s")
    nb = sum(bad); ax.text(0.99, 1.04, f"{nb} failed requests in window", transform=ax.transAxes, ha="right", va="bottom", color=TXT2, fontsize=8.5)
axes[0].text(0.5, 24, "fault injected", color=TXT2, fontsize=8, va="bottom")
axes[0].legend(loc="upper left", frameon=False, ncol=2, fontsize=8.5, bbox_to_anchor=(0, 1.42))
axes[-1].set_xlabel("Seconds relative to fault injection (k6, constant 20 requests/s)")
axes[0].set_ylim(0, 26)
fig.tight_layout(); fig.savefig(OUT + "fig3-failure-timeline.png", dpi=220); plt.close(fig)

# Oversell
runs = ["Run 1", "Run 2", "Run 3"]; naive = [12, 39, 39]; atomic = [0, 0, 0]
fig, ax = plt.subplots(figsize=(5.2, 2.9))
x = range(3); w = 0.36
b1 = ax.bar([i - w/2 - 0.01 for i in x], naive, w, color=ORANGE, label="Naive (SELECT then UPDATE)")
b2 = ax.bar([i + w/2 + 0.01 for i in x], atomic, w, color=BLUE, label="Conditional UPDATE (ours)")
for r, v in zip(b1, naive): ax.text(r.get_x() + r.get_width()/2, v + 0.8, str(v), ha="center", fontsize=8.5, color=TXT)
for r, v in zip(b2, atomic): ax.text(r.get_x() + r.get_width()/2, v + 0.8, str(v), ha="center", fontsize=8.5, color=TXT)
ax.set_xticks(list(x), runs); ax.set_ylabel("Oversold units"); ax.set_ylim(0, 46)
ax.yaxis.grid(True, color=GRID, lw=0.6); ax.set_axisbelow(True)
ax.legend(frameon=False, fontsize=8.5, loc="upper center", bbox_to_anchor=(0.5, -0.12), ncol=2)
ax.set_title("1,000 concurrent buyers, 10 units in stock", loc="left", fontsize=9.5, color=TXT)
fig.tight_layout(); fig.savefig(OUT + "fig4-oversell.png", dpi=220); plt.close(fig)

# Architecture diagram
fig, ax = plt.subplots(figsize=(7.2, 5.2)); ax.set_xlim(0, 100); ax.set_ylim(0, 76); ax.axis("off")
def box(x, y, w, h, label, fc="#ffffff", ec="#888888", fs=8, bold=False, ls="-", lw=1.0, color=TXT, va="center"):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.25,rounding_size=1.2", fc=fc, ec=ec, lw=lw, ls=ls))
    ty = y + h/2 if va == "center" else y + h - 1.4
    ax.text(x + w/2, ty, label, ha="center", va="center" if va=="center" else "top", fontsize=fs, color=color, fontweight="bold" if bold else "normal")
def arrow(a, b, style="-|>", color="#555555"):
    ax.add_patch(FancyArrowPatch(a, b, arrowstyle=style, mutation_scale=9, color=color, lw=1))
box(1, 64, 14, 8, "Users\n(browser)", fc="#f4f4f4")
box(20, 2, 79, 73, "VPC 10.0.0.0/16 (us-east-1)", fc="#fafafa", ec="#aaaaaa", fs=8.5, bold=True, va="top")
box(30, 62, 60, 6, "Application Load Balancer (HTTP :80, health check /health)", fc="#fff3ec", ec=ORANGE)
arrow((15, 68), (30, 66))
for i, az in enumerate(["AZ-a (us-east-1a)", "AZ-b (us-east-1b)"]):
    x0 = 23 + i * 38
    box(x0, 4, 35, 54, "", fc="#ffffff", ec="#bbbbbb", ls="--")
    ax.text(x0 + 1.5, 56.2, az, ha="left", va="top", fontsize=8, color=TXT2)
    box(x0 + 2, 41, 31, 9, "Public subnet\nALB node · NAT Gateway", fc="#eef5fd", ec=BLUE)
    box(x0 + 2, 24, 31, 11, "Private app subnet\nEC2 (FastAPI + React)\nin Auto Scaling group", fc="#eef5fd", ec=BLUE)
    lab = "Private data subnet\nRDS primary · Redis · Lambda" if i == 0 else "Private data subnet\nRDS standby (Multi-AZ) · Lambda"
    box(x0 + 2, 7, 31, 12, lab + "\nSecrets Manager endpoint", fc="#eef5fd", ec=BLUE)
    cx = x0 + 17.5
    arrow((cx, 62), (cx, 50.4)); arrow((cx, 41), (cx, 35.4)); arrow((cx, 24), (cx, 19.4), style="<|-|>")
ax.annotate("", xy=(61.6, 13), xytext=(55.4, 13), arrowprops=dict(arrowstyle="<|-|>", color=TXT2, lw=1, ls="--"))
fig.text(0.02, 0.015, "Managed services outside the VPC: Cognito (login), S3 (photos via presigned URLs), SNS (e-mail), "
         "EventBridge Scheduler + 5-min rule → Lambda,\nSQS (dead-letter queue), CloudWatch (logs, 5 alarms, dashboard), "
         "Systems Manager (no SSH). Everything is defined in 3 CloudFormation stacks.", fontsize=7.3, color=TXT2)
fig.subplots_adjust(left=0.01, right=0.99, top=0.99, bottom=0.09)
fig.savefig(OUT + "fig1-architecture.png", dpi=220); plt.close(fig)
print("ok")
