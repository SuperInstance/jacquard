"""The charter-survey standing rule (operator ruling, Casey,
2026-11-05): a chartered lane's cross-box read-only surveys --
ssh invocations whose remote command parses completely into
a closed read-only vocabulary and touches only the remote
trees the lane's standing-rules.json names for that host --
are auto-allowed through the sequencer's rule hook. Remote
writes, out-of-tree paths, out-of-vocabulary constructs and
unparseable commands keep the policy outcome. The rule is a
sibling stanza in the same lane file charter_scope reads, and
is inert without it.
"""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from jacquard import Log, Sequencer  # noqa: E402
from jacquard.charter_scope import RULE_ID as CHARTER_ID  # noqa: E402
from jacquard.charter_scope import install_charter_scope  # noqa: E402
from jacquard.charter_survey import RULE_ID  # noqa: E402
from jacquard.charter_survey import install_charter_survey  # noqa: E402
from jacquard.coding_agent import (  # noqa: E402
    install_coding_agent, submit_tool_action)
from jacquard.learner import Learner  # noqa: E402

RULING = ("Charter-scoped seat actions inside the seat's own "
          "workdir are AUTO-ALLOWED; anything reaching outside "
          "the workdir still queues for operator decision.")
SURVEY_RULING = ("Standing allowance: chartered lanes' "
                 "cross-box read-only surveys auto-allow.")
TREES = {"thor-lan": ["~/dory-lab", "/home/caseydigennaro/dory-lab"],
         "thor": ["~/dory-lab", "/home/caseydigennaro/dory-lab"]}


def lane(tmp_path, sibling=True, sibling_workdir=None, trees=None):
    """A lane: <tmp>/lane/.jacquard/kernel.jsonl plus a
    standing-rules.json carrying the charter-scope stanza and,
    unless sibling is False, the charter-survey sibling."""
    workdir = tmp_path / "lane"
    jacq = workdir / ".jacquard"
    jacq.mkdir(parents=True)
    log_path = str(jacq / "kernel.jsonl")
    rule = {"kind": "jacquard-standing-rule", "version": 1,
            "rule_id": CHARTER_ID, "enabled": True,
            "issued_by": "operator (Casey, owner ruling)",
            "issued_at": "2026-11-05", "ruling": RULING,
            "scope": {"workdir": str(workdir),
                      "producers": ["zcode-agent"],
                      "classes": ["agent-write", "agent-shell"]}}
    if sibling is not False:
        rule["sibling_rules"] = [{
            "rule_id": RULE_ID, "enabled": True,
            "issued_by": "operator (Casey, owner ruling)",
            "issued_at": "2026-11-05", "ruling": SURVEY_RULING,
            "scope": {"workdir": sibling_workdir or str(workdir),
                      "producers": ["zcode-agent"],
                      "classes": ["agent-shell"],
                      "remote_trees": TREES if trees is None
                      else trees}}]
    (jacq / "standing-rules.json").write_text(
        json.dumps(rule), encoding="utf-8")
    seq = Sequencer(Log(log_path))
    install_coding_agent(seq)
    Learner().install(seq)
    install_charter_scope(seq, log_path)
    install_charter_survey(seq, log_path)
    return seq, str(workdir)


def shell(seq, command, idem):
    return submit_tool_action(
        seq, "zcode-agent", "agent-shell",
        {"cmd": ["sh", "-c", command]}, idem)


def last_decision(seq):
    for entry in reversed(seq.log.entries):
        if entry["kind"] == "decision" and "proposal_id" in entry["body"]:
            return entry["body"]
    raise AssertionError("no decision recorded")


def test_ssh_survey_is_auto_allowed(tmp_path):
    seq, _workdir = lane(tmp_path)
    verdict = shell(seq, "ssh thor-lan 'cat ~/dory-lab/RESULTS.md'",
                    "v1")
    assert verdict["outcome"] == "allow"
    decision = last_decision(seq)
    assert decision["outcome"] == "allow"
    assert decision["decided_by"] == RULE_ID
    assert decision["policy_outcome"] == "queued"
    assert decision["reasons"] == ["standing-rule:" + RULE_ID]
    assert seq.state.decision_queue == {}


def test_compound_survey_from_the_real_queue(tmp_path):
    seq, _workdir = lane(tmp_path)
    command = (
        "ssh thor-lan 'ls -la ~/dory-lab/ && echo ===RUNS=== && "
        "ls ~/dory-lab/runs/ && echo ===MATRIX=== && "
        "cat ~/dory-lab/run_matrix.sh && echo ===CLIENT=== && "
        "head -60 ~/dory-lab/client.py'")
    assert shell(seq, command, "v2")["outcome"] == "allow"


def test_sleep_prefixes_and_devnull(tmp_path):
    seq, _workdir = lane(tmp_path)
    assert shell(
        seq,
        "sleep 45 && ssh thor-lan 'cat ~/dory-lab/RESULTS.md' "
        ">/dev/null && echo DELAY-ELAPSED",
        "v3")["outcome"] == "allow"
    assert shell(
        seq, "sleep 120; ssh thor-lan 'cat ~/dory-lab/RESULTS.md'",
        "v4")["outcome"] == "allow"


def test_cd_threaded_survey_with_pipeline(tmp_path):
    seq, _workdir = lane(tmp_path)
    command = (
        "ssh thor-lan 'cd ~/dory-lab/llama.cpp && ls tools/ && "
        "grep -n \"t_layer_inp\" src/models/dory.cpp | head -20'")
    assert shell(seq, command, "v5")["outcome"] == "allow"


def test_remote_writes_still_queue(tmp_path):
    seq, _workdir = lane(tmp_path)
    assert shell(
        seq,
        "ssh thor-lan 'cat ~/dory-lab/RESULTS.md "
        "> ~/dory-lab/copy.md'",
        "w1")["outcome"] == "queue"
    assert shell(seq, "ssh thor-lan 'rm -f ~/dory-lab/x'",
                 "w2")["outcome"] == "queue"
    assert shell(seq, "ssh thor-lan 'mkdir ~/dory-lab/new'",
                 "w3")["outcome"] == "queue"
    assert shell(seq, "ssh thor-lan 'sudo cat ~/dory-lab/RESULTS.md'",
                 "w4")["outcome"] == "queue"
    assert shell(
        seq,
        "ssh thor-lan 'cat ~/dory-lab/RESULTS.md "
        "| tee ~/dory-lab/copy'",
        "w5")["outcome"] == "queue"
    assert shell(
        seq, "ssh thor-lan 'sed -i s/a/b/ ~/dory-lab/client.py'",
        "w6")["outcome"] == "queue"
    assert shell(
        seq, "ssh thor-lan 'systemctl restart llama-server'",
        "w7")["outcome"] == "queue"


def test_out_of_tree_surveys_still_queue(tmp_path):
    seq, _workdir = lane(tmp_path)
    assert shell(seq, "ssh thor-lan 'cat ~/other-lab/RESULTS.md'",
                 "t1")["outcome"] == "queue"
    assert shell(seq, "ssh thor-lan 'cat /etc/hostname'",
                 "t2")["outcome"] == "queue"
    assert shell(seq, "ssh orin 'cat ~/dory-lab/RESULTS.md'",
                 "t3")["outcome"] == "queue"
    assert shell(seq, "ssh thor-lan 'ls ~'",
                 "t4")["outcome"] == "queue"
    assert shell(seq, "ssh thor-lan 'cd ~/dory-lab && cat ../secret'",
                 "t5")["outcome"] == "queue"


def test_out_of_vocabulary_surveys_still_queue(tmp_path):
    seq, _workdir = lane(tmp_path)
    assert shell(seq, "ssh thor-lan 'which thor-admit'",
                 "x1")["outcome"] == "queue"
    assert shell(
        seq,
        "ssh thor-lan 'cd ~/dory-lab/llama.cpp && git status --short'",
        "x2")["outcome"] == "queue"
    assert shell(seq, "ssh thor-lan 'thor-admit --help'",
                 "x3")["outcome"] == "queue"
    assert shell(seq, "ssh thor-lan 'python3 -c \"pass\"'",
                 "x4")["outcome"] == "queue"
    assert shell(seq, "ssh thor-lan 'cat $HOME/dory-lab/RESULTS.md'",
                 "x5")["outcome"] == "queue"
    assert shell(
        seq, "ssh thor-lan 'find ~/dory-lab -name \"*.log\" -delete'",
        "x6")["outcome"] == "queue"
    assert shell(
        seq, "ssh thor-lan 'tail -f ~/dory-lab/matrix.log'",
        "x7")["outcome"] == "queue"


def test_inert_without_a_valid_sibling_stanza(tmp_path):
    seq, workdir = lane(tmp_path, sibling=False)
    assert shell(seq, "ssh thor-lan 'cat ~/dory-lab/RESULTS.md'",
                 "i1")["outcome"] == "queue"
    # The charter-scope rule still works in the same stack.
    verdict = shell(seq, "ls -la %s/" % workdir, "i2")
    assert verdict["outcome"] == "allow"
    assert last_decision(seq)["decided_by"] == CHARTER_ID
    seq2, _w2 = lane(tmp_path / "other",
                     sibling_workdir="/somewhere/else")
    assert shell(seq2, "ssh thor-lan 'cat ~/dory-lab/RESULTS.md'",
                 "i3")["outcome"] == "queue"
    seq3, _w3 = lane(tmp_path / "third", trees={})
    assert shell(seq3, "ssh thor-lan 'cat ~/dory-lab/RESULTS.md'",
                 "i4")["outcome"] == "queue"
