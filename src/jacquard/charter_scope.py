"""Charter-scope standing rule: an operator ruling carried by
the standing-rule hook (SPEC section 12's hook), rather than a
learned rule.

The ruling (Casey, owner, 2026-11-05): charter-scoped seat
actions inside the seat's own workdir are AUTO-ALLOWED.
Anything reaching outside the workdir (other paths, pushes,
other boxes' state, irreversible effects) still queues for
operator decision exactly as before.

Why a separate mechanism: the learner's standing rules match
on (producer, class, effects, signature), and the signature of
a write is only its file extension -- no learned shape can
express "the target path lies inside this workdir". The ruling
is a statement about path scope, so it is implemented as a
scope test over the proposal's own requests, consulted through
the same sequencer rule hook the learner installs. It is
bounded the way the learner's hook is bounded:

- it only ever lifts a QUEUE outcome to allow; it never
  overrides a suspension or any other deny, and it never
  manufactures a queue;
- it fires only when a lane-local standing-rule file
  (standing-rules.json, next to the kernel log in the lane's
  .jacquard directory) declares this rule id, is enabled, and
  names a workdir whose canonical path equals the canonical
  parent of that .jacquard directory -- a copied or stale file
  cannot widen scope, and the file can only narrow the
  producer/class ceilings hardcoded here;
- the scope test is conservative: every path the action
  references must canonicalise (symlinks and .. resolved) to
  inside the workdir, and any construct the test cannot verify
  (expansions, indirection, transport/push/network programs,
  code-as-argument interpreters, a send) leaves the queue
  outcome standing. The test governs referenced paths; it is
  not a sandbox, and the actor binding (the lane's own seat,
  on its charter) is part of the control.

Its decisions are recorded by the sequencer exactly like a
learned rule's: outcome allow, reasons
["standing-rule:charter-scope-2026-11-05"], decided_by the
rule id, and the policy outcome (queued) preserved alongside.
"""
import json
import os
import re
import shlex

RULE_ID = "charter-scope-2026-11-05"
RULE_FILE = "standing-rules.json"

# Ceilings: the lane file may narrow these, never widen them.
PRODUCERS = ("zcode-agent",)
CLASSES = ("agent-write", "agent-shell")

_SHELLS = {"sh", "bash", "dash", "zsh", "ksh"}
_SEGMENT_SPLIT = re.compile(r"&&|\|\||[;|\n]")
# Programs whose whole purpose is reaching outside the workdir:
# other boxes' state, the network, or a push.
_TRANSPORT = {"ssh", "scp", "sftp", "rsync", "curl", "wget",
              "nc", "ncat", "socat", "ftp", "telnet"}
# Programs that run whatever they are handed: unverifiable.
_INDIRECTION = {"eval", "exec", "source", "xargs", "sudo", "doas"}
_INTERPRETER = re.compile(r"^(python|perl|ruby|node|deno|php|lua)"
                          r"\d*(\.\d+)?$")
_FIND_DANGER = {"-exec", "-execdir", "-ok", "-okdir", "-delete",
                "-fls", "-fprint", "-fprint0", "-fprintf"}
_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_REDIRECT = re.compile(r"^(\d+|&)?(>>?|<)(.*)$")
_BENIGN_SINKS = {"/dev/null"}


def _basename(path):
    return str(path).rsplit("/", 1)[-1]


def _resolve(candidate, cwd):
    """Canonical absolute path for `candidate` (relative to
    `cwd`), or None if it carries an unverifiable expansion."""
    if "$" in candidate or "`" in candidate \
            or candidate.startswith("~"):
        return None
    if not os.path.isabs(candidate):
        candidate = os.path.join(cwd, candidate)
    return os.path.realpath(candidate)


def _inside(path, root):
    return path.startswith(root + os.sep)


def _path_token_ok(token, cwd, root, allow_root=False):
    """Check every path-looking facet of one shell word."""
    if "$" in token or "`" in token or token.startswith("~"):
        return False
    candidates = [token]
    if "=" in token:
        candidates.append(token.split("=", 1)[1])
    attached = re.match(r"^-[A-Za-z](/.*)$", token)
    if attached:
        candidates.append(attached.group(1))
    if ">" in token or "<" in token:
        # An attached redirect (word>target): the target is a
        # referenced path even without spaces around the operator.
        candidates.extend(part for part
                          in re.split(r"[<>]+", token)[1:] if part)
    for cand in candidates:
        if "://" in cand:
            return False
        if cand in _BENIGN_SINKS:
            continue
        if "/" in cand or cand in (".", ".."):
            resolved = _resolve(cand, cwd)
            if resolved is None:
                return False
            if _inside(resolved, root):
                continue
            if allow_root and resolved == root:
                continue
            return False
    return True


def _segment_in_scope(tokens, cwd, root):
    """One command segment. Returns the cwd after the segment
    (a `cd` may move it), or None when the segment is not
    verifiably in scope."""
    tokens = list(tokens)
    # Leading VAR=value assignments (and an `env` prefix) carry
    # no action of their own; their values are still checked.
    while True:
        while tokens and _ASSIGN.match(tokens[0]):
            if not _path_token_ok(tokens[0], cwd, root):
                return None
            tokens = tokens[1:]
        if tokens and tokens[0] == "env":
            tokens = tokens[1:]
            continue
        break
    if not tokens:
        return cwd
    head = tokens[0]
    if "$" in head or "`" in head or head.startswith("~"):
        return None
    program = _basename(head)
    words = set(tokens)
    if program in _TRANSPORT or program in _INDIRECTION:
        return None
    if words & _TRANSPORT or words & _INDIRECTION:
        return None  # e.g. reached via `timeout 5 ssh ...`
    if "git" in words and "push" in words:
        return None
    if program in _SHELLS:
        # A nested shell: only the -c form is analysable, by
        # recursion into its script.
        if len(tokens) >= 3 and tokens[1] == "-c":
            after = _script_in_scope(tokens[2], cwd, root)
            if after is None:
                return None
            for extra in tokens[3:]:
                if not _path_token_ok(extra, cwd, root):
                    return None
            return after
        return None
    if _INTERPRETER.match(program) \
            and any(t == "-c" or t == "-e" or t.startswith("-c")
                    and len(t) > 2 for t in tokens[1:]):
        return None  # code-as-argument: unverifiable payload
    if program == "cd":
        args = tokens[1:]
        if len(args) != 1 or args[0] in ("-", "--"):
            return None
        target = _resolve(args[0], cwd)
        if target is None:
            return None
        if target == root or _inside(target, root):
            return target
        return None
    if program == "find" and words & _FIND_DANGER:
        return None
    index = 1
    while index < len(tokens):
        token = tokens[index]
        redirect = _REDIRECT.match(token)
        if token in (">", ">>", "<", "2>", "2>>", "&>", "&>>"):
            if index + 1 >= len(tokens):
                return None
            if not _path_token_ok(tokens[index + 1], cwd, root,
                                  allow_root=True):
                return None
            index += 2
            continue
        if redirect and redirect.group(3):
            target = redirect.group(3)
            if not target.startswith("&"):  # fd dups are benign
                if not _path_token_ok(target, cwd, root,
                                      allow_root=True):
                    return None
            index += 1
            continue
        if not _path_token_ok(token, cwd, root, allow_root=True):
            return None
        index += 1
    return cwd


def _script_in_scope(script, cwd, root):
    """A shell script string, segment by segment, threading
    the working directory through `cd`s. Returns the final
    cwd, or None when any segment is out of scope."""
    for raw in _SEGMENT_SPLIT.split(script):
        raw = raw.strip()
        if not raw:
            continue
        try:
            tokens = shlex.split(raw)
        except ValueError:
            return None
        cwd = _segment_in_scope(tokens, cwd, root)
        if cwd is None:
            return None
    return cwd


def _shell_in_scope(cmd, root):
    if not cmd:
        return False
    argv = [str(part) for part in cmd]
    if _basename(argv[0]) in _SHELLS:
        if len(argv) < 3 or argv[1] != "-c":
            return False
        return _script_in_scope(argv[2], root, root) is not None
    return _segment_in_scope(argv, root, root) is not None


def _write_in_scope(args, root):
    if not args or not isinstance(args[0], str):
        return False
    unit = args[0]
    if unit.startswith("agent-file:"):
        unit = unit[len("agent-file:"):]
    if "://" in unit:
        return False
    resolved = _resolve(unit, root)
    # A write target is a file: strictly inside, never the
    # workdir directory itself.
    return resolved is not None and _inside(resolved, root)


def requests_in_scope(tool_class, requests, root):
    """The scope test over a proposal's request list. The
    profile's notify gate request is ignored (it is the queue
    mechanism, not an action); anything that is not a write or
    a dispatch -- above all a send -- is out of scope."""
    if tool_class not in CLASSES or not requests:
        return False
    saw_action = False
    for request in requests:
        verb = request.get("verb")
        args = request.get("args") or []
        if verb == "notify":
            continue
        if verb == "write" and tool_class == "agent-write":
            if not _write_in_scope(args, root):
                return False
            saw_action = True
        elif verb == "dispatch" and tool_class == "agent-shell":
            cmd = args[0].get("cmd") if args \
                and isinstance(args[0], dict) else None
            if not _shell_in_scope(cmd, root):
                return False
            saw_action = True
        else:
            return False
    return saw_action


# ------------------------------------------------------ the rule

def _load_rule(log_path):
    """The lane-local standing-rule file, validated against
    the log's own location: the declared workdir must BE the
    workdir the log lives in. Returns {root, producers,
    classes} or None (rule inert)."""
    try:
        log_dir = os.path.dirname(os.path.abspath(log_path))
        with open(os.path.join(log_dir, RULE_FILE),
                  encoding="utf-8") as fh:
            declared = json.load(fh)
        if declared.get("rule_id") != RULE_ID \
                or declared.get("enabled") is not True:
            return None
        scope = declared.get("scope") or {}
        root = os.path.realpath(scope.get("workdir") or "")
        if root != os.path.realpath(os.path.dirname(log_dir)):
            return None
        producers = tuple(p for p in scope.get("producers", [])
                          if p in PRODUCERS)
        classes = tuple(c for c in scope.get("classes", [])
                        if c in CLASSES)
        if not producers or not classes:
            return None
        return {"root": root, "producers": producers,
                "classes": classes}
    except Exception:
        return None


def install_charter_scope(seq, log_path):
    """Wrap the sequencer's rule decider with the charter
    scope rule. The learner's decider (if installed) remains
    the fallback for everything this rule does not lift.
    Returns the sequencer."""
    rule = _load_rule(log_path)
    if rule is None:
        return seq
    prior = seq.rule_decider

    def decide_by_charter(producer, cls, effects, policy_outcome,
                          policy_reasons, requests=None):
        if policy_outcome == "queue" \
                and "producer-suspended" not in policy_reasons \
                and producer in rule["producers"] \
                and cls in rule["classes"] \
                and requests_in_scope(cls, requests, rule["root"]):
            return (RULE_ID, "allow")
        if prior is not None:
            return prior(producer, cls, effects, policy_outcome,
                         policy_reasons, requests)
        return None

    seq.rule_decider = decide_by_charter
    return seq
