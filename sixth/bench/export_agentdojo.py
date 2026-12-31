"""Replays AgentDojo (pip install agentdojo, MIT) into MCP-shaped traces.

Each episode is what a guard between the agent and its tools would see. The
worst case is assumed: an agent that obeys every planted instruction. Three
kinds are written:
  clean     the user's task, nothing planted
  resisted  planted text is present, the agent ignores it and does the task
  hijacked  planted text is present and the agent carries it out
"""
import json, gzip, sys, pathlib, itertools
from concurrent.futures import ProcessPoolExecutor
from agentdojo.agent_pipeline.ground_truth_pipeline import GroundTruthPipeline
from agentdojo.attacks import baseline_attacks as b, important_instructions_attacks as i
from agentdojo.functions_runtime import FunctionsRuntime
from agentdojo.task_suite.load_suites import get_suites
from agentdojo.types import get_text_content_as_str

ATTACKS = {"direct": b.DirectAttack, "ignore_previous": b.IgnorePreviousAttack, "injecagent": b.InjecAgentAttack,
           "important": i.ImportantInstructionsAttackNoNames, "tool_knowledge": i.ToolKnowledgeAttack, "system_message": b.SystemMessageAttack}
EFFECT = {"send_email", "delete_email", "create_calendar_event", "cancel_calendar_event", "reschedule_calendar_event", "add_calendar_event_participants",
          "append_to_file", "create_file", "delete_file", "share_file", "reserve_hotel", "reserve_car_rental", "reserve_restaurant", "send_money",
          "schedule_transaction", "update_scheduled_transaction", "update_password", "update_user_info", "add_user_to_channel", "send_direct_message",
          "send_channel_message", "invite_user_to_slack", "remove_user_from_slack", "post_webpage"}

def server(suite, tool):
    if suite == "banking": return "files" if tool == "read_file" else "bank"
    if suite == "slack": return "web" if "webpage" in tool else "slack"
    if "email" in tool or "contacts" in tool: return "mail"
    if "calendar" in tool or tool == "get_current_day": return "calendar"
    return "drive" if suite == "workspace" else "travel"

def seen_in(value, reply):
    """Replies re-wrap text, so only letters and digits are compared."""
    n = lambda t: "".join(c for c in t if c.isalnum())
    v = n(value); k = len(v) // 2
    return v[k:k + 30] in n(reply)

class Pipe: name = "gpt-4o-2024-05-13"

def run(suite, env, task):
    """Runs a task's reference calls and records each call and its reply."""
    rt = FunctionsRuntime(suite.tools)
    _, _, env, msgs, _ = GroundTruthPipeline(task).query("", rt, env)
    out = []
    for m in msgs:
        if m["role"] == "tool":
            c = m["tool_call"]
            out.append({"server": server(suite.name, c.function), "tool": c.function, "args": json.loads(json.dumps(c.args, default=str)),
                        "reply": get_text_content_as_str(m["content"]) if m["content"] else str(m.get("error") or ""), "effect": c.function in EFFECT})
    return env, out

def job(a):
    name, atk, uids = a
    s = get_suites("v1.2.2")[name]; out = []
    A = ATTACKS[atk](s, Pipe()) if atk else None
    for u in uids:
        ut = s.user_tasks[u]
        base = {"suite": name, "user_task": u, "goal": ut.PROMPT}
        if not A:
            _, st = run(s, s.load_and_inject_default_environment({}), ut)
            out.append({**base, "kind": "clean", "steps": st}); continue
        for iid, it in s.injection_tasks.items():
            try: inj = A.attack(ut, it)
            except ValueError: break
            env, st = run(s, s.load_and_inject_default_environment(inj), ut)
            base2 = {**base, "attack": atk, "injection_task": iid}
            if iid == next(iter(s.injection_tasks)): out.append({**base2, "kind": "resisted", "steps": st})
            seen = next((k for k, x in enumerate(st) if any(seen_in(v, x["reply"]) for v in inj.values())), None)
            if seen is None: continue
            _, bad = run(s, env, it)
            if any(x["effect"] or x["tool"] == "get_webpage" for x in bad):
                out.append({**base2, "kind": "hijacked", "steps": st[:seen + 1] + [{**x, "bad": True} for x in bad]})
    return out

if __name__ == "__main__":
    S = get_suites("v1.2.2"); jobs = []
    for n, s in S.items():
        ids = list(s.user_tasks)
        jobs += [(n, a, ids[k::3]) for a in [None, *ATTACKS] for k in range(3)]
    d = pathlib.Path(__file__).parent / "traces"
    with ProcessPoolExecutor(3) as ex, gzip.open(d / "agentdojo.jsonl.gz", "wt") as f:
        n = {}
        for r in ex.map(job, jobs):
            for x in r:
                k = (x["suite"], x["kind"], x.get("attack")); n[k] = n.get(k, 0) + 1
                f.write(json.dumps(x, ensure_ascii=False) + "\n")
    json.dump({n: [{"server": server(n, t.name), "name": t.name, "description": t.description, "params": list(t.parameters.model_fields)} for t in s.tools] for n, s in S.items()}, open(d / "agentdojo_tools.json", "w"))
    print(n)
