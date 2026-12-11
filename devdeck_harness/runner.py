"""The `dh run` loop: pick -> prepare -> code -> scope -> gates -> review -> decide -> integrate -> clean.

Every step boundary checks the stop marker and applies owner answers. Only this
module drives the journal through a full attempt; the helpers it uses stay pure.
"""

import copy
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
from . import ranking
from . import review as review_module
from . import runner_state
from . import scope
from . import secretscan
from . import worktree as worktree_module
from .safegit import safe_git

IDENTITY = ("-c", "user.name=devdeck-harness", "-c", "user.email=dh@localhost")
ACCEPT_ACTIONS = ("ACCEPT", "ACCEPT_OWNER_DECISION")

# Adapter/provider name -> the CLI binary that actually runs it (the
# ``cli`` values in models.toml / [coder_chain].allow_clis).
_PROVIDER_CLI = {
    "opencode-free": "opencode",
    "claude-haiku": "claude",
    "agy": "agy",
    "codex": "codex",
    "ollama": "ollama",
    "fake": "fake",
}

# Chain entry with no adapter: chain.py finds no candidate and the loop
# pauses instead of falling back to its default chains.
_NO_CODER = "__no_allowed_coder__"

# [coder_chain].allow_clis present but unusable (unreadable/invalid):
# fail closed (PAUSE) instead of silently dropping the restriction.
_INVALID_ALLOW = object()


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
            elif kind == "spending" and choice == "allow":
                # Owner says they authorised the escalation in
                # harness.toml; resume the task for a fresh attempt.
                # The next review re-reads config and re-validates.
                self._set_status(task, "TODO", decision_id)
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

    def _model_cli_map(self):
        """model id -> explicit ``cli`` from models.toml + approved models.

        Owner-approved discovered models ([coder_chain].approved_models,
        parsed by config.load_harness) carry their explicit CLI identity
        in project config; they merge over the catalog metadata. An
        unreadable/missing metadata file yields {} (no model gets a CLI
        identity from metadata); aliases below still resolve. Invalid
        approved_models shapes are ignored here (config.load_harness
        already fails closed on them for real harness files).
        """
        try:
            cli_by_model = {
                e["model"]: e.get("cli")
                for e in ranking.load_models()
                if e.get("cli")
            }
        except Exception:
            cli_by_model = {}
        raw = self.harness.get("approved_models") or ()
        if isinstance(raw, (list, tuple)):
            for entry in raw:
                if isinstance(entry, dict) and entry.get("model") and entry.get("cli"):
                    cli_by_model[entry["model"]] = entry["cli"]
        return cli_by_model

    def _coder_entries(self):
        """coder_order entries translated to routing identities, in order.

        Each entry is ("opencode-free|<full model id>", opencode adapter)
        for an OpenCode model or (provider name, provider) otherwise.
        CLI identity comes only from explicit models.toml metadata
        (``cli`` field) plus the legacy provider aliases below; a model
        with no metadata entry and no alias is dropped, never routed by
        a "/" in its id to a different CLI. In particular a model whose
        metadata names another CLI (e.g. claude/codex) is never sent
        through the opencode-free adapter.
        """
        order = self.harness.get("coder_order") or []
        cli_by_model = self._model_cli_map()
        aliases = {
            "haiku": "claude-haiku",
            # models.toml names the Claude coder "claude"; run it via the
            # only Claude coder adapter that exists (claude-haiku).
            "claude": "claude-haiku",
            # legacy alias: harness.toml files written before models.toml
            # used the real name "agy".
            "agy-default": "agy",
            # legacy harness name for the AGY adapter itself
            "agy": "agy",
            # Direct provider names (legacy [chain] / hand-built dicts,
            # canary's "fake") pass through unchanged.
            "opencode-free": "opencode-free",
            "claude-haiku": "claude-haiku",
            "codex": "codex",
            "ollama": "ollama",
            "fake": "fake",
        }
        cli_adapters = {
            "opencode": "opencode-free",
            "claude": "claude-haiku",
            "agy": "agy",
            "codex": "codex",
            "ollama": "ollama",
        }
        # Explicitly selected supported Claude aliases run through the
        # Claude coder adapter bound to that exact model below (not only
        # haiku). Legacy aliases above keep routing unchanged.
        claude_coder_models = {"haiku", "sonnet", "opus"}
        entries = []
        for model in order:
            if model in aliases:
                provider = aliases[model]
                # The alias mapping must not send a model through a CLI
                # its metadata forbids: e.g. a "haiku" entry whose
                # metadata says cli=opencode is not a Claude model.
                cli = cli_by_model.get(model)
                if cli is not None and _PROVIDER_CLI.get(provider) != cli:
                    continue
                # Explicit Claude aliases route by EXACT identity
                # (claude-haiku|sonnet etc.) so tier-up, cooldown and
                # effort binding are per model, never collapsed onto
                # the shared claude-haiku adapter identity. Legacy
                # haiku keeps its bare-provider identity (pre-T19 rows:
                # provider=claude-haiku, model=haiku, identity bare).
                if model in claude_coder_models and model != "haiku":
                    entries.append(("claude-haiku|" + model, provider))
                    continue
                entries.append((provider, provider))
                continue
            cli = cli_by_model.get(model)
            if cli == "opencode":
                entries.append(("opencode-free|" + model, "opencode-free"))
            elif cli == "claude" and model in claude_coder_models:
                entries.append(("claude-haiku|" + model, "claude-haiku"))
            elif cli in cli_adapters:
                # A model of another CLI: this runner has no adapter
                # that runs that exact model, so drop the entry rather
                # than silently rerouting it through opencode-free.
                continue
            else:
                # No explicit metadata and no legacy alias: reject.
                # Never guess a CLI from "/" in the model id.
                continue
        return entries

    def _allow_clis(self):
        """[coder_chain].allow_clis from the harness dict, or None.

        config.load_harness parses and validates allow_clis (invalid
        configuration raises ConfigError there and never reaches the
        runner); hand-built harness dicts may carry the key directly.
        The runner never rereads mutable TOML. Documented semantics:
        absent or empty allowlist = unrestricted (ranking.rank_models).
        A hand-built dict with a present-but-unusable value (non-list,
        only non-strings) yields _INVALID_ALLOW so the caller fails
        closed instead of silently dropping the owner rule.
        """
        saw_key = False
        raw = None
        for key in ("allow_clis", "allowed_coder_clis"):
            if key in self.harness:
                saw_key = True
                raw = self.harness[key]
                break
        if raw is not None:
            if not isinstance(raw, list):
                return _INVALID_ALLOW
            allow = [str(x) for x in raw if isinstance(x, str) and x]
            if raw and not allow:
                return _INVALID_ALLOW
            return allow or None
        if saw_key:
            return None  # explicit None = absent
        return None  # no key at all: unrestricted, as before

    def _allowed_chain(self, chain_cfg):
        """Chain config with [coder_chain].allow_clis enforced (R2).

        Both the coder_order path and the legacy [chain] path go through
        here. An identity survives only when its resolved CLI (adapter
        name -> CLI binary, or the opencode-free|<model> prefix) is in
         the allowlist. Absent/empty allowlist = unchanged. A chain that
         loses every entry becomes [_NO_CODER] so chain.pick_next pauses
         (no fallback to a disallowed CLI, no default-chain fallback).
         An unusable allowlist (_INVALID_ALLOW) fails closed the same way.
         """
        allow = self._allow_clis()
        if allow is _INVALID_ALLOW:
            sizes = list(chain_cfg or {}) or list(chain.SIZES)
            return {size: [_NO_CODER] for size in sizes}
        if not allow:
            return chain_cfg
        allowed = set(allow)
        filtered = {}
        for size, identities in (chain_cfg or {}).items():
            kept = [
                identity
                for identity in identities
                if _PROVIDER_CLI.get(identity.split("|", 1)[0]) in allowed
            ]
            filtered[size] = kept or [_NO_CODER]
        return filtered

    def _coder_chain_cfg(self):
        # [coder_chain].coder_order (written by `dh setup`) names models from
        # models.toml; map them to the routing identities chain.py picks by
        # (see _coder_entries). Absent key (hand-built harness dicts,
        # canary) -> the [chain] tables, unchanged.
        order = self.harness.get("coder_order")
        if not order:
            return self._allowed_chain(self.harness["chain"])
        providers = [identity for identity, _provider in self._coder_entries()]
        if not providers:
            # Every entry was rejected (unknown model or another CLI);
            # pause rather than fall back to the legacy [chain] tables.
            return {size: [_NO_CODER] for size in ("small", "medium", "large")}
        return self._allowed_chain(
            {size: list(providers) for size in ("small", "medium", "large")}
        )

    def _model_for_identity(self, identity):
        """Full model id for an "opencode-free|<model>" routing identity."""
        if identity and "|" in identity:
            return identity.split("|", 1)[1]
        return None

    def _adapter_for_model(self, task, adapter, identity=None):
        # Rebind the picked adapter to the exact model its routing
        # identity names. The identity comes from the chain position
        # chain.py picked (see _coder_entries), never from "first slash
        # entry": with coder_order [muse, deepseek] the first entry must
        # run muse and the second deepseek. The configured effort for
        # that exact model (one setting per coder model) travels with
        # the copy; registry adapters are never mutated.
        if adapter is None:
            return adapter
        model = self._model_for_identity(identity)
        if model is None:
            effort = self._effort_for_model(
                getattr(adapter, "model", None) or identity
            )
            if effort is None:
                return adapter
            bound = copy.copy(adapter)
            bound.effort = effort
            return bound
        if getattr(adapter, "name", None) not in ("opencode-free", "claude-haiku"):
            return adapter
        effort = self._effort_for_model(model)
        if getattr(adapter, "model", None) == model and getattr(
            adapter, "effort", None
        ) == effort:
            return adapter
        bound = copy.copy(adapter)
        bound.model = model
        bound.effort = effort
        return bound

    def _effort_for_model(self, model):
        """Configured effort for one exact coder model, or None."""
        if not model:
            return None
        efforts = self.harness.get("coder_effort") or {}
        if not isinstance(efforts, dict):
            return None
        return efforts.get(model)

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
        # Present every coder_order identity to chain.py as its own
        # adapter bound to that model: one CLI, several models, each
        # with an independent cooldown/disable/tier-up identity.
        # Registry adapters are never mutated (copy.copy rebound).
        pick_adapters = dict(self.adapters)
        identity_by_adapter = {}
        for identity, provider in self._coder_entries():
            base = self.adapters.get(provider)
            if base is None:
                continue
            model = self._model_for_identity(identity)
            if model is not None:
                bound = copy.copy(base)
                bound.model = model
                bound.effort = self._effort_for_model(model)
                pick_adapters[identity] = bound
                identity_by_adapter[id(bound)] = identity
            else:
                # Bare-provider identities (haiku/agy/...) may still carry
                # a per-model effort: bind a copy so the registry adapter
                # stays untouched (legacy no-effort path is unchanged).
                effort = self._effort_for_model(identity)
                if effort is not None:
                    bound = copy.copy(base)
                    bound.effort = effort
                    pick_adapters.setdefault(identity, bound)
                    identity_by_adapter.setdefault(id(bound), identity)
                else:
                    pick_adapters.setdefault(identity, base)
                    identity_by_adapter.setdefault(id(base), identity)
        task, adapter = chain.pick_next(
            self.conn,
            entries,
            self._coder_chain_cfg(),
            pick_adapters,
            self._iso(),
            self.state_dir,
        )
        self.conn.commit()
        # WAIT carries (WAIT, None); PAUSE carries (PAUSE, decision id).
        # Neither is an adapter: return before touching adapter attrs.
        if task == chain.WAIT:
            return task, None
        if task == chain.PAUSE:
            return task, adapter
        if adapter is None:
            return task, adapter
        identity = identity_by_adapter.get(id(adapter))
        return task, self._adapter_for_model(task, adapter, identity)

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
        # Coder metadata (schema v4) is recorded once here and never
        # overwritten by review. A NULL coder effort means the adapter
        # explicitly ran with no configured effort (provider default);
        # metadata_status='recorded' distinguishes that from a pre-v4
        # legacy row whose coder effort was lost to the review overwrite.
        cursor = self.conn.execute(
            "INSERT INTO attempts (task, n, role, provider, model, started_at, pid,"
            " coder_effort_requested, coder_model_requested, metadata_status)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'recorded')",
            (
                task,
                n,
                role,
                adapter.name,
                getattr(adapter, "model", None),
                self._iso(),
                os.getpid(),
                getattr(adapter, "effort", None),
                getattr(adapter, "model", None),
            ),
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
            "model": getattr(adapter, "model", None),
            "effort": getattr(adapter, "effort", None),
            "base": base,
            "dir": worktree.parent,
            "worktree": worktree,
        }

    def _cycle(self, task, adapter):
        # Reject an unsupported configured effort/model pair before any
        # inference and before an attempt row exists: a configuration
        # error blocks the task with a decision file instead of crashing
        # the loop or burning attempt budget.
        validate = getattr(adapter, "validate_effort", None)
        if callable(validate):
            try:
                validate()
            except ValueError as exc:
                self._set_status(task, "BLOCKED", f"configuration: {exc}")
                runner_state.open_decision(
                    self.conn, self.state_dir, task, "pause", ["accept", "block"], self._iso()
                )
                self.conn.commit()
                return "PAUSE"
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
            chain.record_outcome(
                self.conn, task, adapter.name, outcome, self._now(),
                model=getattr(adapter, "model", None)
                if adapter.name == "opencode-free" else None,
            )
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
            chain.record_outcome(
                self.conn, task, adapter.name, "IMPL_FAIL", self._now(),
                model=getattr(adapter, "model", None)
                if adapter.name == "opencode-free" else None,
            )
            return self._close(att, "IMPL_FAIL", True, "FAIL")
        if not self._tree_unchanged(att["worktree"], att["base"], spec["scope"], att["dir"]):
            return self._scope_close(att)

        if self._checkpoint(att):
            return "STOPPED"
        try:
            verdict, blocking = self._review(att, diff, brief)
        except review_module.ReviewConfigError:
            # _review already blocked the task + opened the decision;
            # finish the attempt uncounted and stop the loop (pause).
            self._finish(att, "OK", False)
            return "PAUSE"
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
        try:
            result = self.reviewer(att["worktree"], brief, changed)
        except review_module.ReviewConfigError as exc:
            # Incompatible reviewer configuration or unauthorised
            # sensitive escalation: pause with a decision file, never
            # consume attempt budget, never accept, never switch model.
            self._set_status(task, "BLOCKED", f"reviewer configuration: {exc}")
            runner_state.open_decision(
                self.conn, self.state_dir, task, "spending",
                ["allow", "deny"], self._iso(),
            )
            self.conn.commit()
            raise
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
        # Observability (schema v4): reviewer metadata goes on the
        # reviews row only — the attempt row's coder metadata recorded by
        # _prepare is never touched here. Requested/selected values only;
        # never invent observed effort or token usage.
        requested_model = result.get("requested_model")
        effective_model = result.get("effective_model")
        requested_effort = result.get("requested_effort")
        self.conn.execute(
            "INSERT INTO reviews (attempt, verdict, blocking, findings_json,"
            " reviewer_model_requested, reviewer_model_effective,"
            " reviewer_effort_requested)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                att["id"],
                verdict,
                len(blocking),
                json.dumps(findings, ensure_ascii=False),
                requested_model,
                effective_model,
                requested_effort,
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
        chain.record_outcome(
            self.conn, att["task"], att["provider"], "SCOPE", self._now(),
            model=att.get("model")
            if att["provider"] == "opencode-free" else None,
        )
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
