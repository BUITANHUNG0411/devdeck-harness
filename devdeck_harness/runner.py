"""The `dh run` loop: pick -> prepare -> code -> scope -> gates -> review -> decide -> integrate -> clean.

Every step boundary checks the stop marker and applies owner answers. Only this
module drives the journal through a full attempt; the helpers it uses stay pure.
"""

import datetime
import json
import os
import shutil
import subprocess
from pathlib import Path

from . import adapters as adapters_module
from . import chain
from . import decide as decide_module
from . import disk as disk_module
from . import gates
from . import integrate
from .journal import seed
from . import review as review_module
from . import runner_state
from . import scope
from . import secretscan
from . import worktree as worktree_module
from .safegit import safe_git

IDENTITY = ("-c", "user.name=devdeck-harness", "-c", "user.email=dh@localhost")
ACCEPT_ACTIONS = ("ACCEPT", "ACCEPT_OWNER_DECISION")


def _utc_now():
    return datetime.datetime.now(datetime.timezone.utc)


class Runner:
    def __init__(
        self,
        repo,
        state_dir,
        harness,
        plan,
        conn,
        adapters,
        reviewer,
        now=None,
        sandbox_gates=True,
        cap_s=1200,
        disk_free_gb=None,
    ):
        self.repo = Path(repo)
        self.state_dir = Path(state_dir)
        self.harness = harness
        self.branch = harness["project"].get("integration_branch", "main")
        self.plan = plan
        self.conn = conn
        self.adapters = adapters
        self.reviewer = reviewer
        self.now = now or _utc_now
        self.sandbox_gates = sandbox_gates
        self.cap_s = cap_s
        self.disk_free_gb = disk_free_gb

    # helpers

    def _iso(self):
        return self.now().isoformat()

    def _event(self, task, kind, detail):
        self.conn.execute(
            "INSERT INTO events (actor, task, kind, detail) VALUES ('runner', ?, ?, ?)",
            (task, kind, detail),
        )

    def _set_status(self, task, status, detail=""):
        self.conn.execute(
            "UPDATE tasks SET status = ?, updated_at = ? WHERE id = ?",
            (status, self._iso(), task),
        )
        self._event(task, "status", f"{status} {detail}".rstrip())

    def _git(self, *args):
        return subprocess.run(
            ["git", "-C", str(self.repo), *args],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def _worktree_diff(self, worktree, base="HEAD"):
        safe_git(self.repo, worktree, "add", "-N", ".", check=True, cwd=str(worktree))
        return safe_git(
            self.repo,
            worktree,
            "diff",
            "--no-ext-diff",
            "--ignore-submodules=all",
            base,
            check=True,
        ).stdout

    def _tree_unchanged(self, worktree, base, write_scope, attempt_dir):
        # the gates run the coder's code, so re-check the tree they may have changed
        try:
            if scope.check_attempt_scope(self.repo, worktree, write_scope, self.repo, base=base):
                return False
            saved = (attempt_dir / "diff.patch").read_text(encoding="utf-8")
            return self._worktree_diff(worktree, base) == saved
        except (subprocess.CalledProcessError, OSError):
            # a broken worktree (e.g. the coder overwrote its .git file) is not unchanged
            return False

    def _remove_worktree(self, att):
        # the outcome is saved before this runs; a broken worktree must not stop the loop
        if not os.path.isdir(att["worktree"]):
            return
        try:
            worktree_module.remove_attempt_worktree(self.repo, att["dir"])
        except (subprocess.CalledProcessError, OSError):
            shutil.rmtree(Path(att["dir"]) / "work", ignore_errors=True)
            subprocess.run(
                ["git", "-C", str(self.repo), "worktree", "prune"],
                capture_output=True,
                text=True,
            )

    def _partial_diff(self, worktree):
        # used when recovering an interrupted attempt; a broken worktree keeps no diff
        try:
            return self._worktree_diff(worktree)
        except (subprocess.CalledProcessError, ValueError):
            return ""

    def _last_review(self, task):
        row = self.conn.execute(
            "SELECT r.verdict, r.findings_json FROM reviews r"
            " JOIN attempts a ON a.id = r.attempt"
            " WHERE a.task = ? ORDER BY r.id DESC LIMIT 1",
            (task,),
        ).fetchone()
        if row is None:
            return None, []
        return row[0], json.loads(row[1]).get("blocking", [])

    def _acceptance_items(self, task):
        text = (self.repo / self.plan[task]["acceptance"]).read_text(encoding="utf-8")
        items = []
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("- ") and stripped[2:].strip():
                items.append(stripped[2:].strip())
        return items

    def _brief(self, task):
        spec = self.plan[task]
        acceptance = (self.repo / spec["acceptance"]).read_text(encoding="utf-8")
        lines = [
            spec["title"],
            "",
            acceptance.rstrip(),
            "",
            "Write scope (only these paths may change):",
        ]
        lines += [f"- {path}" for path in spec["scope"]]
        _verdict, blocking = self._last_review(task)
        if blocking:
            lines += ["", "Blocking findings from the last review, fix them:"]
            lines += [
                f"- {f.get('file') or '-'}: {f.get('text', '')}" for f in blocking
            ]
        return "\n".join(lines) + "\n"

    # stop marker and owner answers

    def _interrupt(self, att):
        runner_state.recover_interrupted(
            self.conn, self.state_dir, self._iso(), git_diff=self._partial_diff
        )
        self._remove_worktree(att)

    def _checkpoint(self, att):
        """Return True when a stop was requested (the attempt is interrupted, marker cleared)."""
        if runner_state.stop_requested(self.state_dir):
            if att is not None:
                self._interrupt(att)
            runner_state.clear_stop(self.state_dir)
            self.conn.commit()
            return True
        self._apply_answers()
        return False

    def _apply_answers(self):
        answered = runner_state.read_answers(self.conn, self.state_dir, self._iso())
        for decision_id, task, kind, choice in answered:
            if (kind, choice) == ("grant", "grant"):
                self.conn.execute(
                    "UPDATE tasks SET attempt_budget = attempt_budget + 1 WHERE id = ?",
                    (task,),
                )
                self._event(task, "grant", decision_id)
                self._set_status(task, "TODO", decision_id)
            elif (kind, choice) in (("gate_blocked", "retry"), ("pause", "accept")):
                self._set_status(task, "TODO", decision_id)
            elif (kind, choice) == ("gate_blocked", "defer"):
                self._set_status(task, "DEFERRED", decision_id)
            elif (kind, choice) == ("provider_disabled", "allow"):
                self._enable_providers(task, decision_id)
            self.conn.execute(
                "UPDATE decisions SET status = 'APPLIED' WHERE id = ?", (decision_id,)
            )
        self.conn.commit()

    def _enable_providers(self, task, decision_id):
        # The provider is named in the decision id (chain._open_decision). Only that
        # provider is re-enabled, and only while it is still disabled by AUTH/STARTUP.
        provider = chain.provider_of_decision(decision_id)
        if provider is None:
            return
        cursor = self.conn.execute(
            "UPDATE provider_state SET last_outcome = NULL, cooldown_until = NULL"
            " WHERE provider = ? AND last_outcome IN ('AUTH', 'STARTUP')",
            (provider,),
        )
        if cursor.rowcount:
            self._event(task, "provider_enabled", provider)

    # loop

    def _set_run_status(self, status):
        self.conn.execute(
            "INSERT OR REPLACE INTO meta (key, value) VALUES ('run_status', ?)", (status,)
        )
        self.conn.commit()

    def run(self, max_cycles=None):
        self._set_run_status("RUNNING")
        try:
            # seed tasks added to the plan after the journal was first populated
            seed(self.conn, self.plan)
            return self._loop(max_cycles)
        finally:
            self._set_run_status("STOPPED")

    def _loop(self, max_cycles):
        runner_state.recover_interrupted(
            self.conn, self.state_dir, self._iso(), git_diff=self._partial_diff
        )
        self.conn.commit()
        cycles = 0
        while True:
            if max_cycles is not None and cycles >= max_cycles:
                return "IDLE"
            if self._checkpoint(None):
                return "STOPPED"
            if self._settled():
                return "IDLE"
            guard = disk_module.disk_guard(
                self.conn,
                self.state_dir,
                self.harness.get("disk", {"clean_gb": 10, "stop_gb": 3}),
                free_gb_fn=self.disk_free_gb,
                now=self.now(),
            )
            self.conn.commit()
            if guard == "STOP":
                return "PAUSE"
            task, adapter = self._pick()
            if task == chain.WAIT:
                return "WAIT"
            if task == chain.PAUSE:
                return "PAUSE"
            cycles += 1
            outcome = self._cycle(task, adapter)
            if outcome is not None:
                return outcome

    def _settled(self):
        open_count = self.conn.execute(
            "SELECT COUNT(*) FROM tasks"
            " WHERE status NOT IN ('DONE', 'BLOCKED', 'DEFERRED')"
        ).fetchone()[0]
        return open_count == 0

    def _coder_chain_cfg(self):
        # [coder_chain].coder_order (written by `dh setup`) names models from
        # models.toml; map them to the adapter/provider names chain.py picks by.
        # Absent key (hand-built harness dicts, canary) -> the [chain] tables.
        order = self.harness.get("coder_order")
        if not order:
            return self.harness["chain"]
        aliases = {
            "haiku": "claude-haiku",
            # models.toml names the Claude coder "claude"; run it via the
            # only Claude coder adapter that exists (claude-haiku).
            "claude": "claude-haiku",
            # legacy alias: harness.toml files written before models.toml
            # used the real name "agy".
            "agy-default": "agy",
            "opencode/deepseek-v4.1-flash-free": "opencode-free",
        }
        providers = [aliases.get(model, model) for model in order]
        return {size: list(providers) for size in ("small", "medium", "large")}

    def _pick(self):
        statuses = dict(self.conn.execute("SELECT id, status FROM tasks").fetchall())
        entries = [
            {
                "id": tid,
                "size": spec["size"],
                "status": statuses.get(tid),
                "deps": spec["deps"],
            }
            for tid, spec in self.plan.items()
        ]
        picked = chain.pick_next(
            self.conn,
            entries,
            self._coder_chain_cfg(),
            self.adapters,
            self._iso(),
            self.state_dir,
        )
        self.conn.commit()
        return picked

    def _prepare(self, task, adapter):
        n = (
            self.conn.execute(
                "SELECT COALESCE(MAX(n), 0) FROM attempts WHERE task = ?", (task,)
            ).fetchone()[0]
            + 1
        )
        base = self._git("rev-parse", "--verify", f"refs/heads/{self.branch}")
        worktree = worktree_module.create_attempt_worktree(
            self.repo, self.state_dir, task, n, head=base
        )
        last_verdict, _blocking = self._last_review(task)
        repair_rounds = self.conn.execute(
            "SELECT repair_rounds FROM tasks WHERE id = ?", (task,)
        ).fetchone()[0]
        role = "repair" if repair_rounds > 0 and last_verdict == "REPAIR" else "code"
        cursor = self.conn.execute(
            "INSERT INTO attempts (task, n, role, provider, started_at, pid)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (task, n, role, adapter.name, self._iso(), os.getpid()),
        )
        self.conn.execute(
            "UPDATE tasks SET base = ? WHERE id = ?", (base, task)
        )
        self._set_status(task, "IN_PROGRESS", f"attempt {n}")
        self.conn.commit()
        return {
            "id": cursor.lastrowid,
            "task": task,
            "n": n,
            "provider": adapter.name,
            "base": base,
            "dir": worktree.parent,
            "worktree": worktree,
        }

    def _cycle(self, task, adapter):
        att = self._prepare(task, adapter)
        spec = self.plan[task]
        if self._checkpoint(att):
            return "STOPPED"

        brief = self._brief(task)
        (att["dir"] / "brief.md").write_text(brief, encoding="utf-8")
        result = adapter.run(brief, att["worktree"], self.cap_s)
        if self._checkpoint(att):
            return "STOPPED"

        diff = ""
        try:
            violations = scope.check_attempt_scope(
                self.repo, att["worktree"], spec["scope"], self.repo, base=att["base"]
            )
            if violations:
                outcome = "SCOPE"
            else:
                diff = self._worktree_diff(att["worktree"], att["base"])
                (att["dir"] / "diff.patch").write_text(diff, encoding="utf-8")
                outcome = result.outcome
                if outcome == "OK" and not diff.strip():
                    outcome = "IMPL_FAIL"
        except (subprocess.CalledProcessError, OSError):
            # the coder broke the worktree (e.g. overwrote its .git file): a scope failure
            diff = ""
            outcome = "SCOPE"
        if self._checkpoint(att):
            return "STOPPED"

        if outcome != "OK":
            chain.record_outcome(self.conn, task, adapter.name, outcome, self._now())
            return self._close(
                att, outcome, outcome in chain.COUNTED_OUTCOMES, "FAIL"
            )

        gate = self._gates(att, spec)
        if gate == "STOPPED":
            return "STOPPED"
        if gate == "BLOCKED":
            self._set_status(task, "BLOCKED", "gate blocked")
            runner_state.open_decision(
                self.conn,
                self.state_dir,
                task,
                "gate_blocked",
                ["retry", "defer"],
                self._iso(),
            )
            self._finish(att, "OK", False)
            return None
        if gate == "FAIL":
            chain.record_outcome(self.conn, task, adapter.name, "IMPL_FAIL", self._now())
            return self._close(att, "IMPL_FAIL", True, "FAIL")
        if not self._tree_unchanged(att["worktree"], att["base"], spec["scope"], att["dir"]):
            return self._scope_close(att)

        if self._checkpoint(att):
            return "STOPPED"
        verdict, blocking = self._review(att, diff, brief)
        return self._close(att, "OK", False, "PASS", verdict, blocking)

    def _now(self):
        return self.now()

    def _gates(self, att, spec):
        results = []
        for name in spec["gates"]:
            if self._checkpoint(att):
                return "STOPPED"
            cap = self.harness["gates"][name]["cap_minutes"] * 60
            wrapper = (
                [str(adapters_module.SANDBOX_SCRIPT), str(att["worktree"]), str(cap)]
                if self.sandbox_gates
                else None
            )
            results.append(
                gates.run_gate_set(
                    self.conn,
                    att["id"],
                    name,
                    self.harness["gates"],
                    att["worktree"],
                    att["dir"] / "gates",
                    cap,
                    wrapper=wrapper,
                )
            )
        if "BLOCKED" in results:
            return "BLOCKED"
        if all(result == "PASS" for result in results):
            return "PASS"
        return "FAIL"

    def _review(self, att, diff, brief):
        task = att["task"]
        changed = scope.changed_paths_from_diff(diff)
        result = self.reviewer(att["worktree"], brief, changed)
        if result.get("status") == "OK":
            acc = review_module.apply_acceptance(
                result["review"], self._acceptance_items(task)
            )
            review_module.follow_ups_to_backlog(self.conn, task, acc["follow_up"])
            verdict = acc["verdict"]
            blocking = acc["blocking"]
            findings = {"blocking": blocking, "follow_up": acc["follow_up"]}
        else:
            verdict = "UNAVAILABLE"
            blocking = []
            findings = {
                "blocking": [],
                "follow_up": [],
                "reason": result.get("reason", result.get("status")),
            }
        self.conn.execute(
            "INSERT INTO reviews (attempt, verdict, blocking, findings_json)"
            " VALUES (?, ?, ?, ?)",
            (
                att["id"],
                verdict,
                len(blocking),
                json.dumps(findings, ensure_ascii=False),
            ),
        )
        self.conn.commit()
        return verdict, blocking

    def _decide(self, att, gates_result, verdict, blocking):
        task = att["task"]
        budget, counted, repairs = self.conn.execute(
            "SELECT attempt_budget, attempts_counted, repair_rounds FROM tasks WHERE id = ?",
            (task,),
        ).fetchone()
        granted = (
            self.conn.execute(
                "SELECT 1 FROM events WHERE task = ? AND kind = 'grant' LIMIT 1",
                (task,),
            ).fetchone()
            is not None
        )
        history = self.conn.execute(
            "SELECT r.blocking, r.findings_json FROM reviews r"
            " JOIN attempts a ON a.id = r.attempt"
            " WHERE a.task = ? AND r.attempt != ? AND r.verdict != 'UNAVAILABLE'"
            " ORDER BY r.id",
            (task, att["id"]),
        ).fetchall()
        state = {
            "gates": gates_result,
            "review_verdict": verdict,
            "blocking": [dict(f, area=f.get("file")) for f in blocking],
            "granted": granted,
            "budget": budget - (1 if granted else 0),
            "counted_failures": counted,
            "repair_rounds": repairs,
            "prev_blocking_counts": [row[0] for row in history],
            "prev_areas": [
                {f.get("file") for f in json.loads(row[1]).get("blocking", [])}
                for row in history
            ],
        }
        return decide_module.decide(state)["action"]

    def _close(self, att, outcome, counted, gates_result, verdict=None, blocking=()):
        action = self._decide(att, gates_result, verdict, blocking)
        if self._checkpoint(att):
            return "STOPPED"
        if action in ACCEPT_ACTIONS:
            spec = self.plan[att["task"]]
            if not self._tree_unchanged(att["worktree"], att["base"], spec["scope"], att["dir"]):
                return self._scope_close(att)
            names = self._secret_names(att)
            if names:
                return self._secret_block(att, names)
            alarm = self._integrate(att)
            self._finish(att, "OK", False)
            return alarm
        self._apply(att, action)
        if action == "WAIT":
            # review unavailable: stop the loop instead of re-running the coder at once
            self._finish(att, outcome, counted)
            return "WAIT"
        self._finish(att, outcome, counted)
        return None

    def _secret_names(self, att):
        # integration refuses token-like strings and any binary patch (owner decision);
        # the patch is taken with --binary so a binary change cannot hide from the scan
        worktree = att["worktree"]
        safe_git(self.repo, worktree, "add", "-N", ".", check=True, cwd=str(worktree))
        patch = safe_git(
            self.repo,
            worktree,
            "diff",
            "--no-ext-diff",
            "--ignore-submodules=all",
            "--binary",
            att["base"],
            check=True,
        ).stdout
        return secretscan.find_token_like(patch)

    def _secret_block(self, att, names):
        # only pattern names go to the alarm, never the matched text
        detail = "secret_in_diff: " + ", ".join(names)
        self.conn.execute(
            "INSERT INTO alarms (at, kind, task, detail) VALUES (?, 'secret_in_diff', ?, ?)",
            (self._iso(), att["task"], detail),
        )
        self._event(att["task"], "alarm", detail)
        self._set_status(att["task"], "BLOCKED", "secret in diff")
        self._finish(att, "OK", False)
        return None

    def _scope_close(self, att):
        # the tree changed out of scope after the coder: same path as a coder SCOPE
        chain.record_outcome(self.conn, att["task"], att["provider"], "SCOPE", self._now())
        return self._close(att, "SCOPE", True, "FAIL")

    def _apply(self, att, action):
        task = att["task"]
        if action == "REPAIR":
            self.conn.execute(
                "UPDATE tasks SET repair_rounds = repair_rounds + 1 WHERE id = ?",
                (task,),
            )
            self._set_status(task, "TODO", "repair")
        elif action in ("RETRY", "WAIT"):
            self._set_status(task, "TODO", action.lower())
        elif action == "ASK_GRANT":
            self._set_status(task, "BLOCKED", "grant needed")
            runner_state.open_decision(
                self.conn, self.state_dir, task, "grant", ["grant", "deny"], self._iso()
            )
        elif action == "PAUSE":
            self._set_status(task, "BLOCKED", "security or regression open")
            runner_state.open_decision(
                self.conn, self.state_dir, task, "pause", ["accept", "block"], self._iso()
            )
        else:
            self._set_status(task, "BLOCKED", action.lower())

    def _integrate(self, att):
        task = att["task"]
        title = self.plan[task]["title"]
        worktree = att["worktree"]
        safe_git(self.repo, worktree, *IDENTITY, "add", "-A", check=True, cwd=str(worktree))
        safe_git(
            self.repo,
            worktree,
            *IDENTITY,
            "commit",
            "-q",
            "-m",
            f"{task}: {title}",
            check=True,
            cwd=str(worktree),
        )
        candidate = safe_git(
            self.repo, worktree, "rev-parse", "HEAD", check=True
        ).stdout.strip()
        try:
            integrate.fast_forward(self.repo, self.branch, att["base"], candidate)
        except integrate.BranchMoved as exc:
            integrate.record_alarm(self.conn, task, str(exc), self._iso())
            self._set_status(task, "TODO", "branch moved")
            return "ALARM"
        self.conn.execute(
            "UPDATE tasks SET candidate = ? WHERE id = ?", (candidate, task)
        )
        self._set_status(task, "DONE", candidate)
        return None

    def _finish(self, att, outcome, counted):
        self.conn.execute(
            "UPDATE attempts SET outcome = ?, counted = ?, ended_at = ? WHERE id = ?",
            (outcome, 1 if counted else 0, self._iso(), att["id"]),
        )
        self.conn.commit()
        self._remove_worktree(att)
