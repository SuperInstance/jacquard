"""The charter-scope standing rule (operator ruling, Casey,
2026-11-05): a lane seat's agent-write / agent-shell actions
whose referenced paths all canonicalise strictly inside the
lane's own workdir are auto-allowed through the sequencer's
rule hook; anything reaching outside -- other paths, pushes,
other boxes' state, sends -- keeps the policy outcome. The
rule is inert without an enabling standing-rules.json whose
declared workdir is the workdir the kernel log lives in.
"""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from jacquard import Log, Sequencer  # noqa: E402
from jacquard.charter_scope import RULE_ID, install_charter_scope  # noqa: E402
from jacquard.coding_agent import (  # noqa: E402
    install_coding_agent, submit_tool_action)
from jacquard.learner import Learner  # noqa: E402

RULING = ("Charter-scoped seat actions inside the seat's own "
          "workdir are AUTO-ALLOWED; anything reaching outside "
          "the workdir still queues for operator decision.")


def lane(tmp_path, declare=None, enabled=True):
    """A lane: <tmp>/lane/.jacquard/kernel.jsonl plus, unless
    declare is False, a standing-rules.json for the workdir."""
    workdir = tmp_path / "lane"
    jacq = workdir / ".jacquard"
    jacq.mkdir(parents=True)
    log_path = str(jacq / "kernel.jsonl")
    if declare is not False:
        rule = {"kind": "jacquard-standing-rule", "version": 1,
                "rule_id": RULE_ID, "enabled": enabled,
                "issued_by": "operator (Casey, owner ruling)",
                "issued_at": "2026-11-05", "ruling": RULING,
                "scope": {"workdir": declare or str(workdir),
                          "producers": ["zcode-agent"],
                          "classes": ["agent-write", "agent-shell"]}}
        (jacq / "standing-rules.json").write_text(
            json.dumps(rule), encoding="utf-8")
    seq = Sequencer(Log(log_path))
    install_coding_agent(seq)
    Learner().install(seq)
    install_charter_scope(seq, log_path)
    return seq, str(workdir)


def write(seq, path, idem):
    return submit_tool_action(
        seq, "zcode-agent", "agent-write",
        {"unit": "agent-file:" + path,
         "value": {"path": path, "content": "x"}}, idem)


def shell(seq, command, idem):
    return submit_tool_action(
        seq, "zcode-agent", "agent-shell",
        {"cmd": ["sh", "-c", command]}, idem)


def last_decision(seq):
    for entry in reversed(seq.log.entries):
        if entry["kind"] == "decision" and "proposal_id" in entry["body"]:
            return entry["body"]
    raise AssertionError("no decision recorded")


def test_write_inside_workdir_is_auto_allowed(tmp_path):
    seq, workdir = lane(tmp_path)
    verdict = write(seq, workdir + "/notes/take.md", "w-in")
    assert verdict["outcome"] == "allow"
    decision = last_decision(seq)
    assert decision["outcome"] == "allow"
    assert decision["decided_by"] == RULE_ID
    assert decision["policy_outcome"] == "queued"
    assert decision["reasons"] == ["standing-rule:" + RULE_ID]
    assert seq.state.decision_queue == {}


def test_write_outside_and_escapes_still_queue(tmp_path):
    seq, workdir = lane(tmp_path)
    assert write(seq, "/tmp/elsewhere.md", "w-out")["outcome"] == "queue"
    assert write(seq, workdir + "/../escape.md", "w-esc")["outcome"] \
        == "queue"
    assert write(seq, workdir, "w-root")["outcome"] == "queue"


def test_shell_scope(tmp_path):
    seq, workdir = lane(tmp_path)
    assert shell(seq, "ls -la %s/" % workdir, "s1")["outcome"] == "allow"
    assert shell(seq, "head -3 BRIEF.md", "s2")["outcome"] == "allow"
    assert shell(seq, "cat notes.txt > summary.txt", "s3")["outcome"] \
        == "allow"
    assert shell(seq, "cat /etc/hostname", "s4")["outcome"] == "queue"
    assert shell(seq, "ssh thor-lan 'cat ~/dory-lab/RESULTS.md'",
                 "s5")["outcome"] == "queue"
    assert shell(seq, "git push origin main", "s6")["outcome"] == "queue"
    assert shell(seq, "cat notes.txt > /tmp/out.txt", "s7")["outcome"] \
        == "queue"
    assert shell(seq, "echo $HOME", "s8")["outcome"] == "queue"


def test_network_still_queues(tmp_path):
    seq, _workdir = lane(tmp_path)
    verdict = submit_tool_action(
        seq, "zcode-agent", "agent-network",
        {"channel": "https://example.com", "payload": {}}, "n1")
    assert verdict["outcome"] == "queue"


def test_inert_without_a_valid_rule_file(tmp_path):
    seq, workdir = lane(tmp_path, declare=False)
    assert write(seq, workdir + "/take.md", "w1")["outcome"] == "queue"
    seq2, workdir2 = lane(tmp_path / "other",
                          declare="/somewhere/else")
    assert write(seq2, workdir2 + "/take.md", "w2")["outcome"] == "queue"
    seq3, workdir3 = lane(tmp_path / "third", enabled=False)
    assert write(seq3, workdir3 + "/take.md", "w3")["outcome"] == "queue"
