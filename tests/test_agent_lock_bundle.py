from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, (REPO_ROOT / ".agents/skills/bootstrap-agent-repo/scripts").as_posix())
import agent_lock_bundle as bundle  # noqa: E402
TEMPLATES = REPO_ROOT / ".agents/skills/bootstrap-agent-repo/assets/templates"


class AgentLockBundleTests(unittest.TestCase):
    def make_target(self) -> Path:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        target = Path(temporary.name).resolve()
        (target / ".git").mkdir()
        return target

    def copy_assets(self, target: Path, agent: str) -> None:
        for rel in bundle.AGENT_ASSETS[agent]:
            destination = target / rel
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes((TEMPLATES / rel).read_bytes())

    def test_fresh_create_and_idempotent_rerun(self) -> None:
        target = self.make_target()
        first = bundle.reconcile_agent_lock_bundle(target, TEMPLATES, ["codex", "claude-code"])
        self.assertEqual("full_success", first["overall"])
        self.assertEqual("created", first["agents"]["codex"]["reconcile"])
        self.assertTrue(first["agents"]["codex"]["configured"])
        self.assertEqual("not_checked", first["agents"]["codex"]["hook_definition_trusted"])
        self.assertEqual("unknown_external_policy", first["agents"]["claude-code"]["policy_status"])
        self.assertTrue((target / ".codex/hooks.json").is_file())
        self.assertIn("hooks = true", (target / ".codex/config.toml").read_text(encoding="utf-8"))
        self.assertTrue((target / "scripts/hooks/agent_claim_session.py").is_file())

        second = bundle.reconcile_agent_lock_bundle(target, TEMPLATES, ["codex", "claude-code"])
        self.assertEqual("no_change", second["overall"])
        self.assertEqual("already_configured", second["agents"]["claude-code"]["reconcile"])

    def test_additive_merge_preserves_unrelated_hook(self) -> None:
        target = self.make_target()
        unrelated = {"matcher": "Read", "hooks": [{"type": "command", "command": "echo keep"}]}
        config = {"hooks": {"PreToolUse": [unrelated]}, "custom": {"keep": True}}
        path = target / ".claude/settings.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(config), encoding="utf-8")

        report = bundle.reconcile_agent_lock_bundle(target, TEMPLATES, ["claude-code"])
        self.assertEqual("merged", report["agents"]["claude-code"]["reconcile"])
        merged = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual({"keep": True}, merged["custom"])
        self.assertIn(unrelated, merged["hooks"]["PreToolUse"])

    def install_v4_fixture(self, target: Path, agents: list[str]) -> bytes:
        old_bridge = b"# managed v4 bridge fixture\n"
        for agent in agents:
            self.copy_assets(target, agent)
            config = target / bundle.CONFIG_PATHS[agent]
            config.parent.mkdir(parents=True, exist_ok=True)
            config.write_text(json.dumps({"hooks": bundle.PREDECESSOR_GROUPS[agent][4]}))
        if "codex" in agents:
            (target / ".codex/config.toml").write_bytes((TEMPLATES / ".codex/config.toml").read_bytes())
            (target / "scripts/hooks/agent_claim_session.py").write_bytes(old_bridge)
        else:
            # The actual Claude-only v4 bundle did not install a claim bridge.
            (target / "scripts/hooks/agent_claim_session.py").unlink()
        return old_bridge

    def test_v4_dual_upgrade_dry_run_idempotence_and_rollback(self) -> None:
        target = self.make_target()
        agents = ["codex", "claude-code"]
        old_bridge = self.install_v4_fixture(target, agents)
        paths = {bundle.CONFIG_PATHS[a] for a in agents} | set(bundle.AGENT_ASSETS["codex"])
        before = {p: (target / p).read_bytes() for p in paths}
        with mock.patch.dict(bundle.PREDECESSOR_ASSET_HASHES[4], {
            "scripts/hooks/agent_claim_session.py": bundle.sha256(old_bridge),
        }):
            preview = bundle.reconcile_agent_lock_bundle(target, TEMPLATES, agents, dry_run=True)
            self.assertTrue(preview["would_change"])
            self.assertEqual(before, {p: (target / p).read_bytes() for p in paths})
            report = bundle.reconcile_agent_lock_bundle(target, TEMPLATES, agents)
        self.assertEqual("full_success", report["overall"])
        for agent in agents:
            self.assertEqual(4, report["agents"][agent]["bundle_version_before"])
            self.assertEqual(5, report["agents"][agent]["bundle_version_after"])
        self.assertEqual("no_change", bundle.reconcile_agent_lock_bundle(target, TEMPLATES, agents)["overall"])
        rollback = bundle.rollback_transaction(target, report["transaction_id"])
        self.assertEqual("complete", rollback["rollback_state"])
        self.assertEqual(before, {p: (target / p).read_bytes() for p in paths})
        self.assertEqual("complete", bundle.rollback_transaction(target, report["transaction_id"])["rollback_state"])

    def test_claude_only_v4_installs_and_rolls_back_new_bridge(self) -> None:
        target = self.make_target()
        self.install_v4_fixture(target, ["claude-code"])
        path = target / ".claude/settings.json"
        before = path.read_bytes()
        report = bundle.reconcile_agent_lock_bundle(target, TEMPLATES, ["claude-code"])
        self.assertEqual("full_success", report["overall"])
        self.assertEqual(4, report["agents"]["claude-code"]["bundle_version_before"])
        bridge = target / "scripts/hooks/agent_claim_session.py"
        self.assertEqual((TEMPLATES / "scripts/hooks/agent_claim_session.py").read_bytes(), bridge.read_bytes())
        self.assertIn("claim_session_bridge", report["agents"]["claude-code"]["configured_components"])
        self.assertEqual("complete", bundle.rollback_transaction(target, report["transaction_id"])["rollback_state"])
        self.assertFalse(bridge.exists())
        self.assertEqual(before, path.read_bytes())

    def test_claude_only_preserves_unrelated_codex_config_through_upgrade_and_rollback(self) -> None:
        configs = (None, 'model = "example"\n',
                   (TEMPLATES / ".codex/config.toml").read_text(),
                   '[features]\nhooks = false\n',
                   '[features]\n"ho\\u006fks" = false\n')
        for old_version in (False, True):
            for config in configs:
                with self.subTest(v4=old_version, config=config):
                    target = self.make_target()
                    if old_version:
                        self.install_v4_fixture(target, ["claude-code"])
                    codex = target / ".codex/config.toml"
                    if config is not None:
                        codex.parent.mkdir(exist_ok=True)
                        codex.write_text(config)
                    before = {p.relative_to(target): p.read_bytes() for p in target.rglob("*") if p.is_file()}
                    preview = bundle.reconcile_agent_lock_bundle(target, TEMPLATES, ["claude-code"], dry_run=True)
                    self.assertEqual("upgraded" if old_version else "created", preview["agents"]["claude-code"]["reconcile"])
                    self.assertEqual(before, {p.relative_to(target): p.read_bytes() for p in target.rglob("*") if p.is_file()})
                    report = bundle.reconcile_agent_lock_bundle(target, TEMPLATES, ["claude-code"])
                    self.assertEqual("full_success", report["overall"])
                    self.assertFalse((target / ".codex/hooks.json").exists())
                    self.assertEqual(config, codex.read_text() if codex.exists() else None)
                    self.assertEqual("no_change", bundle.reconcile_agent_lock_bundle(target, TEMPLATES, ["claude-code"])["overall"])
                    self.assertEqual("complete", bundle.rollback_transaction(target, report["transaction_id"])["rollback_state"])
                    # Transaction audit files persist; managed files must restore exactly.
                    after = {p.relative_to(target): p.read_bytes() for p in target.rglob("*")
                             if p.is_file() and ".agents" not in p.relative_to(target).parts}
                    self.assertEqual(before, after)

    def test_claude_only_keeps_possible_unselected_consumers_untouched(self) -> None:
        cases = ("inline", "quoted_inline", "escaped_inline", "nested", "invalid", "invalid_utf8",
                 "symlink", "broken_symlink", "hooks_symlink", "parent_symlink", "directory",
                 "no_parser", "unreadable", "unstatable")
        for case in cases:
            with self.subTest(case=case):
                target = self.make_target()
                config = target / ".codex/config.toml"
                config.parent.mkdir()
                contents = {
                    "inline": '[hooks]\n', "quoted_inline": '["hooks"]\n',
                    "escaped_inline": '["ho\\u006fks"]\n',
                    "nested": '[profiles.example.hooks]\n', "invalid": '[invalid',
                    "invalid_utf8": b'\xff',
                }.get(case, 'model = "example"\n')
                config.write_bytes(contents if isinstance(contents, bytes) else contents.encode())
                if case in ("symlink", "broken_symlink"):
                    config.unlink()
                    config.symlink_to(TEMPLATES / ".codex/config.toml" if case == "symlink" else target / "absent")
                elif case == "hooks_symlink":
                    (target / ".codex/hooks.json").symlink_to(target / "absent")
                elif case == "parent_symlink":
                    config.parent.rename(target / "codex-settings")
                    (target / ".codex").symlink_to(target / "codex-settings", target_is_directory=True)
                elif case == "directory":
                    config.unlink()
                    config.mkdir()
                before = {p.relative_to(target): p.read_bytes() for p in target.rglob("*") if p.is_file()}
                original_read, original_stat = Path.read_text, Path.stat
                def read(path, *args, **kwargs):
                    if path == config and case == "unreadable":
                        raise PermissionError("fixture")
                    return original_read(path, *args, **kwargs)
                def stat(path, *args, **kwargs):
                    if path == config and case == "unstatable":
                        raise PermissionError("fixture")
                    return original_stat(path, *args, **kwargs)
                with mock.patch.object(bundle, "tomllib", None if case == "no_parser" else bundle.tomllib), \
                     mock.patch.object(Path, "read_text", read), mock.patch.object(Path, "stat", stat):
                    report = bundle.reconcile_agent_lock_bundle(target, TEMPLATES, ["claude-code"])
                self.assertEqual("manual_required", report["agents"]["claude-code"]["reconcile"])
                self.assertFalse(report["would_change"])
                self.assertEqual(before, {p.relative_to(target): p.read_bytes() for p in target.rglob("*") if p.is_file()})

    def test_unselected_old_consumer_prevents_shared_bridge_update(self) -> None:
        for selected, protected in (("codex", "claude-code"), ("claude-code", "codex")):
            for dry_run in (True, False):
                with self.subTest(selected=selected, dry_run=dry_run):
                    target = self.make_target()
                    old_bridge = self.install_v4_fixture(target, ["codex", "claude-code"])
                    # Codex's v4 settings also match v5: config equality must not
                    # permit rewriting code used by the unselected consumer.
                    codex_config = json.loads((target / ".codex/hooks.json").read_text())
                    self.assertEqual(json.loads((TEMPLATES / ".codex/hooks.json").read_text()), codex_config)
                    before = {p.relative_to(target): p.read_bytes() for p in target.rglob("*") if p.is_file()}
                    with mock.patch.dict(bundle.PREDECESSOR_ASSET_HASHES[4], {
                        "scripts/hooks/agent_claim_session.py": bundle.sha256(old_bridge),
                    }):
                        report = bundle.reconcile_agent_lock_bundle(target, TEMPLATES, [selected], dry_run=dry_run)
                    self.assertEqual("manual_required", report["agents"][selected]["reconcile"])
                    self.assertIn(protected, report["agents"][selected]["reason"])
                    self.assertFalse(report["would_change"])
                    self.assertIsNone(report["transaction_id"])
                    self.assertEqual(before, {p.relative_to(target): p.read_bytes() for p in target.rglob("*") if p.is_file()})

    def test_unselected_current_consumer_allows_config_only_update_and_no_change(self) -> None:
        target = self.make_target()
        self.install_v4_fixture(target, ["codex", "claude-code"])
        self.copy_assets(target, "codex")  # All shared code is already current.
        paths = {bundle.CONFIG_PATHS[a] for a in bundle.AGENTS} | set(bundle.AGENT_ASSETS["codex"])
        before = {p: (target / p).read_bytes() for p in paths}
        preview = bundle.reconcile_agent_lock_bundle(target, TEMPLATES, ["claude-code"], dry_run=True)
        self.assertTrue(preview["would_change"])
        self.assertEqual(before, {p: (target / p).read_bytes() for p in paths})
        report = bundle.reconcile_agent_lock_bundle(target, TEMPLATES, ["claude-code"])
        self.assertEqual("full_success", report["overall"])
        changed = {p for p in paths if before[p] != (target / p).read_bytes()}
        self.assertEqual({bundle.CONFIG_PATHS["claude-code"]}, changed)
        for selected in (["codex"], ["claude-code"], ["codex", "claude-code"]):
            repeated = bundle.reconcile_agent_lock_bundle(target, TEMPLATES, selected)
            self.assertEqual("no_change", repeated["overall"])
            self.assertIsNone(repeated["transaction_id"])
        self.assertEqual("complete", bundle.rollback_transaction(target, report["transaction_id"])["rollback_state"])
        self.assertEqual(before, {p: (target / p).read_bytes() for p in paths})

    def test_disabled_or_custom_consumer_protects_shared_assets(self) -> None:
        for protected, selected in (("codex", ["claude-code"]),
                                    ("codex", ["codex", "claude-code"]),
                                    ("claude-code", ["codex"]),
                                    ("claude-code", ["codex", "claude-code"])):
            for mode in ("disabled", "custom"):
                with self.subTest(protected=protected, selected=selected, mode=mode):
                    target = self.make_target()
                    old_bridge = self.install_v4_fixture(target, ["codex", "claude-code"])
                    config = target / bundle.CONFIG_PATHS[protected]
                    value = json.loads(config.read_text())
                    if mode == "custom":
                        value["hooks"]["PreToolUse"][0]["hooks"][0]["command"] += " --custom"
                        config.write_text(json.dumps(value))
                    elif protected == "codex":
                        (target / ".codex/config.toml").write_text("[features]\nhooks = false\n")
                    else:
                        value["disableAllHooks"] = True
                        config.write_text(json.dumps(value))
                    before = {p.relative_to(target): p.read_bytes() for p in target.rglob("*") if p.is_file()}
                    with mock.patch.dict(bundle.PREDECESSOR_ASSET_HASHES[4], {
                        "scripts/hooks/agent_claim_session.py": bundle.sha256(old_bridge),
                    }):
                        report = bundle.reconcile_agent_lock_bundle(target, TEMPLATES, selected)
                    self.assertFalse(report["would_change"])
                    self.assertEqual(before, {p.relative_to(target): p.read_bytes() for p in target.rglob("*") if p.is_file()})

    def test_unknown_bash_matchers_block_both_agents(self) -> None:
        for agent in bundle.AGENTS:
            for matcher in ("", ".*", "Bash", "^Bash$", "Bash|Read", "B.*", "B", "ash", "shell", "exec_command", None):
                with self.subTest(agent=agent, matcher=matcher):
                    target = self.make_target()
                    config = target / bundle.CONFIG_PATHS[agent]
                    config.parent.mkdir(parents=True)
                    before = json.dumps({"hooks": {"PreToolUse": [{"matcher": matcher,
                        "hooks": [{"type": "command", "command": "other-hook"}]}]}})
                    config.write_text(before)
                    report = bundle.reconcile_agent_lock_bundle(target, TEMPLATES, [agent])
                    self.assertEqual("manual_required", report["agents"][agent]["reconcile"])
                    self.assertFalse(report["would_change"])
                    self.assertEqual(before, config.read_text())

    def test_explicit_codex_disable_is_not_overridden(self) -> None:
        target = self.make_target()
        config = target / ".codex/config.toml"
        config.parent.mkdir(parents=True)
        config.write_text("[features]\nhooks = false\n", encoding="utf-8")
        report = bundle.reconcile_agent_lock_bundle(target, TEMPLATES, ["codex"])
        self.assertEqual("blocked", report["overall"])
        self.assertEqual("disabled_by_owner", report["agents"]["codex"]["reconcile"])
        self.assertFalse((target / ".codex/hooks.json").exists())

    def test_codex_inline_hooks_are_manual_required(self) -> None:
        target = self.make_target()
        config = target / ".codex/config.toml"
        config.parent.mkdir(parents=True)
        config.write_text("[hooks]\n", encoding="utf-8")
        report = bundle.reconcile_agent_lock_bundle(target, TEMPLATES, ["codex"])
        self.assertEqual("manual_required", report["agents"]["codex"]["reconcile"])

    def test_competing_codex_bash_rewrite_is_manual_required(self) -> None:
        target = self.make_target()
        path = target / ".codex/hooks.json"
        path.parent.mkdir(parents=True)
        path.write_text(
            json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "other-rewriter"}]}]}}),
            encoding="utf-8",
        )
        report = bundle.reconcile_agent_lock_bundle(target, TEMPLATES, ["codex"])
        self.assertEqual("manual_required", report["agents"]["codex"]["reconcile"])

    def test_malformed_claude_config_is_manual_required(self) -> None:
        target = self.make_target()
        path = target / ".claude/settings.json"
        path.parent.mkdir(parents=True)
        path.write_text("{not-json", encoding="utf-8")
        report = bundle.reconcile_agent_lock_bundle(target, TEMPLATES, ["claude-code"])
        self.assertEqual("manual_required", report["agents"]["claude-code"]["reconcile"])

    def test_unsupported_platform_is_manual_required(self) -> None:
        target = self.make_target()
        report = bundle.reconcile_agent_lock_bundle(target, TEMPLATES, ["codex"], platform_name="nt")
        self.assertEqual("blocked", report["overall"])
        self.assertEqual("manual_required", report["agents"]["codex"]["reconcile"])

    def test_known_v0_config_upgrades_to_v1(self) -> None:
        target = self.make_target()
        self.copy_assets(target, "claude-code")
        path = target / ".claude/settings.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"hooks": bundle.V0_GROUPS["claude-code"], "custom": 1}), encoding="utf-8")
        report = bundle.reconcile_agent_lock_bundle(target, TEMPLATES, ["claude-code"])
        self.assertEqual("upgraded", report["agents"]["claude-code"]["reconcile"])
        upgraded = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(1, upgraded["custom"])
        self.assertTrue(bundle.same_groups(bundle.managed_groups(upgraded), json.loads((TEMPLATES / ".claude/settings.json").read_text())["hooks"]))

    def test_known_v1_codex_config_upgrades_to_v2(self) -> None:
        target = self.make_target()
        self.copy_assets(target, "codex")
        config = target / ".codex/config.toml"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_bytes((TEMPLATES / ".codex/config.toml").read_bytes())
        path = target / ".codex/hooks.json"
        path.write_text(json.dumps({"hooks": bundle.V1_CODEX_GROUPS, "custom": 1}), encoding="utf-8")
        report = bundle.reconcile_agent_lock_bundle(target, TEMPLATES, ["codex"])
        self.assertEqual("upgraded", report["agents"]["codex"]["reconcile"])
        self.assertEqual(1, report["agents"]["codex"]["bundle_version_before"])
        self.assertEqual(bundle.BUNDLE_VERSION, report["agents"]["codex"]["bundle_version_after"])
        upgraded = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(1, upgraded["custom"])
        self.assertTrue(bundle.same_groups(bundle.managed_groups(upgraded), json.loads((TEMPLATES / ".codex/hooks.json").read_text())["hooks"]))

    def test_predecessor_contract_and_group_shapes_are_exact(self) -> None:
        self.assertEqual(5, bundle.BUNDLE_VERSION)
        self.assertEqual(
            "0412701ff00d1980eb7023563e4e663c9081c7c98b624e52f343484dca8d46b4",
            bundle.PREDECESSOR_ASSET_HASHES[2]["scripts/agent_lock.py"],
        )
        self.assertEqual(
            "00f4e4e378ff7becc4624682a7c50e385d5a5dc3a142d6c1415217c7604702ee",
            bundle.PREDECESSOR_ASSET_HASHES[2]["scripts/hooks/agent_lock_guard.py"],
        )
        self.assertEqual(
            "44f0cd3a02419c59216305373da8b7f96607487c03d00e4582ddd9677154d29f",
            bundle.PREDECESSOR_ASSET_HASHES[3]["scripts/agent_lock.py"],
        )
        desired_codex = json.loads((TEMPLATES / ".codex/hooks.json").read_text(encoding="utf-8"))["hooks"]
        self.assertTrue(bundle.same_groups(bundle.V2_CODEX_GROUPS, desired_codex))
        self.assertEqual("Edit|Write", bundle.V2_CLAUDE_GROUPS["PreToolUse"][0]["matcher"])
        desired_claude = json.loads((TEMPLATES / ".claude/settings.json").read_text(encoding="utf-8"))["hooks"]
        self.assertEqual("Edit|Write|MultiEdit", desired_claude["PreToolUse"][0]["matcher"])
        bash = next(group for group in desired_claude["PreToolUse"] if group["matcher"] == "Bash")
        self.assertEqual([{"type": "command", "command": "python3", "args": [
            "${CLAUDE_PROJECT_DIR}/scripts/hooks/agent_claim_session.py", "--agent", "claude-code"
        ]}], bash["hooks"])

    def test_known_v2_claude_bundle_upgrades_assets_and_matcher_to_v4(self) -> None:
        target = self.make_target()
        self.copy_assets(target, "claude-code")
        config_path = target / ".claude/settings.json"
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(json.dumps({"hooks": bundle.V2_CLAUDE_GROUPS, "custom": 1}), encoding="utf-8")
        old_core = b"# managed v2 core fixture\n"
        old_guard = b"# managed v2 guard fixture\n"
        (target / "scripts/agent_lock.py").write_bytes(old_core)
        (target / "scripts/hooks/agent_lock_guard.py").write_bytes(old_guard)
        predecessor_hashes = {
            "scripts/agent_lock.py": bundle.sha256(old_core),
            "scripts/hooks/agent_lock_guard.py": bundle.sha256(old_guard),
        }

        with mock.patch.dict(bundle.PREDECESSOR_ASSET_HASHES[2], predecessor_hashes, clear=True):
            report = bundle.reconcile_agent_lock_bundle(target, TEMPLATES, ["claude-code"])

        self.assertEqual("full_success", report["overall"])
        self.assertEqual("upgraded", report["agents"]["claude-code"]["reconcile"])
        self.assertEqual(2, report["agents"]["claude-code"]["bundle_version_before"])
        self.assertEqual(bundle.BUNDLE_VERSION, report["agents"]["claude-code"]["bundle_version_after"])
        upgraded = json.loads(config_path.read_text(encoding="utf-8"))
        self.assertEqual(1, upgraded["custom"])
        self.assertEqual("Edit|Write|MultiEdit", upgraded["hooks"]["PreToolUse"][0]["matcher"])
        self.assertEqual((TEMPLATES / "scripts/agent_lock.py").read_bytes(), (target / "scripts/agent_lock.py").read_bytes())
        self.assertEqual(
            (TEMPLATES / "scripts/hooks/agent_lock_guard.py").read_bytes(),
            (target / "scripts/hooks/agent_lock_guard.py").read_bytes(),
        )

    def test_known_v3_core_asset_upgrades_to_v4(self) -> None:
        target = self.make_target()
        self.copy_assets(target, "claude-code")
        config_path = target / ".claude/settings.json"
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_bytes((TEMPLATES / ".claude/settings.json").read_bytes())
        old_core = b"# managed v3 core fixture\n"
        (target / "scripts/agent_lock.py").write_bytes(old_core)

        with mock.patch.dict(
            bundle.PREDECESSOR_ASSET_HASHES[3],
            {"scripts/agent_lock.py": bundle.sha256(old_core)},
            clear=True,
        ):
            report = bundle.reconcile_agent_lock_bundle(target, TEMPLATES, ["claude-code"])

        self.assertEqual("full_success", report["overall"])
        self.assertEqual("upgraded", report["agents"]["claude-code"]["reconcile"])
        self.assertEqual(3, report["agents"]["claude-code"]["bundle_version_before"])
        self.assertEqual(5, report["agents"]["claude-code"]["bundle_version_after"])
        self.assertEqual(
            (TEMPLATES / "scripts/agent_lock.py").read_bytes(),
            (target / "scripts/agent_lock.py").read_bytes(),
        )

    def test_unknown_managed_group_is_manual_required_without_writes(self) -> None:
        target = self.make_target()
        self.copy_assets(target, "claude-code")
        path = target / ".claude/settings.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        unknown = json.loads(json.dumps(bundle.V2_CLAUDE_GROUPS))
        unknown["PreToolUse"][0]["matcher"] = "Edit|Write|Unknown"
        before = json.dumps({"hooks": unknown, "custom": "keep"}).encode()
        path.write_bytes(before)
        asset_before = (target / "scripts/agent_lock.py").read_bytes()

        report = bundle.reconcile_agent_lock_bundle(target, TEMPLATES, ["claude-code"])

        self.assertEqual("blocked", report["overall"])
        self.assertEqual("manual_required", report["agents"]["claude-code"]["reconcile"])
        self.assertEqual(before, path.read_bytes())
        self.assertEqual(asset_before, (target / "scripts/agent_lock.py").read_bytes())

    def test_unknown_managed_asset_is_manual_required(self) -> None:
        target = self.make_target()
        path = target / "scripts/hooks/agent_lock_guard.py"
        path.parent.mkdir(parents=True)
        path.write_text("# adopter change\n", encoding="utf-8")
        report = bundle.reconcile_agent_lock_bundle(target, TEMPLATES, ["claude-code"])
        self.assertEqual("blocked", report["overall"])
        self.assertEqual("manual_required", report["agents"]["claude-code"]["reconcile"])

    def test_managed_symlink_is_manual_required(self) -> None:
        target = self.make_target()
        outside = target / "outside"
        outside.mkdir()
        (target / "scripts").symlink_to(outside, target_is_directory=True)
        report = bundle.reconcile_agent_lock_bundle(target, TEMPLATES, ["codex"])
        self.assertEqual("manual_required", report["agents"]["codex"]["reconcile"])
        self.assertFalse((outside / "agent-lock").exists())

    def test_missing_codex_feature_config_is_created_for_v1_hooks(self) -> None:
        target = self.make_target()
        bundle.reconcile_agent_lock_bundle(target, TEMPLATES, ["codex"])
        (target / ".codex/config.toml").unlink()
        report = bundle.reconcile_agent_lock_bundle(target, TEMPLATES, ["codex"])
        self.assertEqual("merged", report["agents"]["codex"]["reconcile"])
        self.assertTrue((target / ".codex/config.toml").is_file())

    def test_active_transaction_blocks_mutation(self) -> None:
        target = self.make_target()
        _, active = bundle.transaction_paths(target)
        active.parent.mkdir(parents=True)
        active.write_text("{}\n", encoding="utf-8")
        report = bundle.reconcile_agent_lock_bundle(target, TEMPLATES, ["codex"])
        self.assertEqual("error", report["overall"])
        self.assertFalse((target / ".codex/hooks.json").exists())

    def test_bootstrap_force_does_not_override_explicit_disable(self) -> None:
        target = self.make_target()
        config = target / ".codex/config.toml"
        config.parent.mkdir(parents=True)
        config.write_text("[features]\nhooks = false\n", encoding="utf-8")
        result = subprocess.run(
            [
                "python3",
                (REPO_ROOT / ".agents/skills/bootstrap-agent-repo/scripts/bootstrap.py").as_posix(),
                "--target",
                target.as_posix(),
                "--force",
                "--yes",
                "--no-self-skill",
                "--agent-lock-hooks",
                "codex",
            ],
            text=True,
            capture_output=True,
            cwd=REPO_ROOT,
        )
        self.assertEqual(2, result.returncode)
        self.assertEqual("[features]\nhooks = false\n", config.read_text(encoding="utf-8"))
        self.assertFalse((target / ".codex/hooks.json").exists())

    def test_bootstrap_rejects_active_transaction_before_copy(self) -> None:
        target = self.make_target()
        _, active = bundle.transaction_paths(target)
        active.parent.mkdir(parents=True)
        active.write_text("{}\n", encoding="utf-8")
        result = subprocess.run(
            [
                "python3",
                (REPO_ROOT / ".agents/skills/bootstrap-agent-repo/scripts/bootstrap.py").as_posix(),
                "--target",
                target.as_posix(),
                "--yes",
                "--no-self-skill",
            ],
            text=True,
            capture_output=True,
            cwd=REPO_ROOT,
        )
        self.assertNotEqual(0, result.returncode)
        self.assertFalse((target / "AGENT_RULES.md").exists())

    def test_selective_rollback_preserves_unrelated_json_edit(self) -> None:
        target = self.make_target()
        report = bundle.reconcile_agent_lock_bundle(target, TEMPLATES, ["claude-code"])
        transaction_id = report["transaction_id"]
        path = target / ".claude/settings.json"
        current = json.loads(path.read_text(encoding="utf-8"))
        current["added_after_bootstrap"] = True
        path.write_text(json.dumps(current), encoding="utf-8")

        rolled_back = bundle.rollback_transaction(target, transaction_id)
        self.assertEqual("complete", rolled_back["rollback_state"])
        final = json.loads(path.read_text(encoding="utf-8"))
        self.assertTrue(final["added_after_bootstrap"])
        self.assertFalse(bundle.managed_groups(final))
        self.assertFalse((target / "scripts/hooks/agent_capture_session.py").exists())
        repeated = bundle.rollback_transaction(target, transaction_id)
        self.assertEqual("complete", repeated["rollback_state"])

    def test_recover_interrupted_exact_known_state(self) -> None:
        target = self.make_target()
        report = bundle.reconcile_agent_lock_bundle(target, TEMPLATES, ["claude-code"])
        transaction_root, active = bundle.transaction_paths(target)
        completed = transaction_root / f"{report['transaction_id']}.json"
        manifest = json.loads(completed.read_text(encoding="utf-8"))
        manifest["transaction_state"] = "write_failed"
        manifest["rollback_state"] = "not_started"
        active.write_text(json.dumps(manifest), encoding="utf-8")
        recovered = bundle.recover_interrupted(target)
        self.assertEqual("complete", recovered["rollback_state"])
        self.assertFalse(active.exists())
        self.assertFalse((target / ".claude/settings.json").exists())

    def test_recover_interrupted_finalizes_completed_active_manifest(self) -> None:
        target = self.make_target()
        transaction_root, active = bundle.transaction_paths(target)
        active.parent.mkdir(parents=True)
        active.write_text(
            json.dumps({"transaction_id": "completed-active", "rollback_state": "complete"}),
            encoding="utf-8",
        )

        recovered = bundle.recover_interrupted(target)

        self.assertEqual("complete", recovered["rollback_state"])
        self.assertEqual("finalized-complete-transaction", recovered["recovery_action"])
        self.assertFalse(active.exists())
        self.assertTrue((transaction_root / "completed-active.json").is_file())
        bundle.ensure_no_active_transaction(target)

    def test_recovery_uses_observed_post_image_when_replaced_flag_is_false(self) -> None:
        target = self.make_target()
        transaction_root, active = bundle.transaction_paths(target)
        transaction_id = "crash-window"
        (transaction_root / transaction_id).mkdir(parents=True)
        managed = target / "scripts/hooks/crash_window.py"
        managed.parent.mkdir(parents=True)
        after = b"after\n"
        managed.write_bytes(after)
        manifest = {
            "schema_version": 1,
            "transaction_id": transaction_id,
            "bundle_id": bundle.BUNDLE_ID,
            "bundle_version": bundle.BUNDLE_VERSION,
            "requested_agents": ["codex"],
            "target_root": target.as_posix(),
            "changes": [
                {
                    "path": "scripts/hooks/crash_window.py",
                    "kind": "asset",
                    "before_hash": None,
                    "after_hash": bundle.sha256(after),
                    "before_mode": None,
                    "after_mode": 0o644,
                    "backup": None,
                    "json_operations": [],
                    "replaced": False,
                }
            ],
            "transaction_state": "prepared",
            "rollback_state": "not_started",
        }
        active.parent.mkdir(parents=True, exist_ok=True)
        active.write_text(json.dumps(manifest), encoding="utf-8")

        recovered = bundle.recover_interrupted(target)
        self.assertEqual("complete", recovered["rollback_state"])
        self.assertFalse(managed.exists())
        self.assertFalse(active.exists())

    def test_manual_required_agent_blocks_shared_asset_repair(self) -> None:
        target = self.make_target()
        first = bundle.reconcile_agent_lock_bundle(target, TEMPLATES, ["codex"])
        self.assertEqual("full_success", first["overall"])
        shared_guard = target / "scripts/hooks/agent_lock_guard.py"
        shared_guard.unlink()

        report = bundle.reconcile_agent_lock_bundle(target, TEMPLATES, ["codex", "claude-code"])
        self.assertEqual("blocked", report["overall"])
        self.assertEqual("manual_required", report["agents"]["codex"]["reconcile"])
        self.assertEqual("manual_required", report["agents"]["claude-code"]["reconcile"])
        self.assertFalse(shared_guard.exists())
        self.assertFalse((target / ".claude/settings.json").exists())


if __name__ == "__main__":
    unittest.main()
