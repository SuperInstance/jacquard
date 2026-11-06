"""Charter-survey standing rule: a second operator ruling
carried by the standing-rule hook, sibling to charter_scope.

The ruling (Casey, owner, 2026-11-05): "Standing allowance:
chartered lanes' cross-box read-only surveys auto-allow."

The first ruling (charter-scope-2026-11-05) auto-allows a lane
seat's actions whose referenced paths all canonicalise inside
its own workdir, and deliberately leaves other boxes' state
queued: the taps lane's `ssh thor-lan` surveys of ~/dory-lab on
the Thor sat operator-held under it. This ruling is the
compiled form of the forensics-pass approvals of those surveys.
It is a scope test over the ssh command itself, consulted
through the same sequencer rule hook:

- it only ever lifts a QUEUE outcome to allow; it never
  overrides a suspension or any other deny, and it never
  manufactures a queue;
- it fires only for producer zcode-agent and class agent-shell,
  and only when the lane's standing-rules.json carries this
  rule id as a sibling rule, enabled, declaring a workdir that
  canonicalises to the workdir the kernel log lives in (the
  same binding charter_scope uses -- a copied or stale file
  cannot widen scope) and naming the remote path trees, per
  host alias, that the lane's charter covers;
- the local command may consist solely of: sleep prefixes,
  echo of literals, and ssh survey invocations (optionally
  discarding output to /dev/null), sequenced with ; or &&.
  Anything else in the local command leaves the queue standing;
- an ssh invocation's remote command must parse COMPLETELY
  into a closed read-only survey vocabulary (below). Any
  construct outside the vocabulary -- a remote write or
  mutation, a redirect to a file, sudo, an interpreter or any
  other program execution, a nested shell, an expansion, a
  flag this module does not model -- leaves the queue
  standing. Unparseable is queued, never guessed;
- every remote path a survey references must lie inside one
  of the trees the lane file names for that host alias (paths
  are resolved lexically against the remote home and the
  remote working directory threaded through `cd`s; the trees
  are named in both ~/ and absolute form because the test is
  lexical and cannot know the remote home's expansion).

The survey vocabulary (remote programs): cat, head, tail (no
follow modes -- a follow never terminates as a survey), ls,
grep / egrep / fgrep, wc, stat, find (print-only predicates),
du, df, ps, pgrep, nvidia-smi (no -f, no -l loop), systemctl
(read-only verbs only: status, is-active, is-enabled, show),
sha256sum, file, echo, sleep, cd. NOT in the vocabulary, by
the ruling's own terms: git (even read-only verbs), which,
and arbitrary program execution such as `thor-admit --help`.

Its decisions are recorded by the sequencer exactly like the
sibling rule's: outcome allow, reasons
["standing-rule:charter-survey-2026-11-05"], decided_by the
rule id, and the policy outcome (queued) preserved alongside.
"""
import json
import os
import re
import shlex

from jacquard.charter_scope import _REDIRECT, _path_token_ok

RULE_ID = "charter-survey-2026-11-05"
RULE_FILE = "standing-rules.json"

# Ceilings: the lane file may narrow these, never widen them.
PRODUCERS = ("zcode-agent",)
CLASSES = ("agent-shell",)

_SHELLS = {"sh", "bash", "dash", "zsh", "ksh"}
_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_NUMBER = re.compile(r"^\d+(\.\d+)?$")


def _split_shell(script, operators):
    """Split a shell script on the given operators, honouring
    single quotes, double quotes and backslash escapes (an
    operator inside quotes is text, not a separator). This
    matters: the ssh surveys carry their remote command as one
    quoted string full of operators."""
    parts = []
    buf = []
    in_single = in_double = escaped = False
    index = 0
    ops = sorted(operators, key=len, reverse=True)
    while index < len(script):
        ch = script[index]
        if escaped:
            buf.append(ch)
            escaped = False
            index += 1
            continue
        if ch == "\\" and not in_single:
            buf.append(ch)
            escaped = True
            index += 1
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
            buf.append(ch)
            index += 1
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
            buf.append(ch)
            index += 1
            continue
        if not in_single and not in_double:
            matched = None
            for op in ops:
                if script.startswith(op, index):
                    matched = op
                    break
            if matched:
                parts.append("".join(buf))
                buf = []
                index += len(matched)
                continue
        buf.append(ch)
        index += 1
    parts.append("".join(buf))
    return parts


def _basename(path):
    return str(path).rsplit("/", 1)[-1]


# ------------------------------------------------- remote paths

def _norm_remote(path, cwd=None):
    """Lexically normalise a remote path to symbolic form:
    "~" or "~/a/b" or "/a/b". Relative paths resolve against
    `cwd` (a normalised symbolic path). Returns None when the
    path escapes its anchor via .. or is malformed."""
    if not path or "$" in path or "`" in path:
        return None
    if path == "~" or path.startswith("~/"):
        anchor, rest = "~", path[1:]
    elif path.startswith("~"):
        return None  # ~user form: unmodelled
    elif path.startswith("/"):
        anchor, rest = "", path
    else:
        if cwd is None:
            return None
        anchor, base = ("~", cwd[1:]) if cwd.startswith("~") \
            else ("", cwd)
        rest = base + "/" + path
    parts = []
    for comp in rest.split("/"):
        if comp in ("", "."):
            continue
        if comp == "..":
            if not parts:
                return None
            parts.pop()
        else:
            parts.append(comp)
    if anchor == "~":
        return "~" + ("/" + "/".join(parts) if parts else "")
    return "/" + "/".join(parts)


def _in_trees(path, trees):
    if path is None:
        return False
    return any(path == tree or path.startswith(tree + "/")
               for tree in trees)


def _remote_path_ok(token, cwd, trees):
    """A referenced remote path must resolve inside a tree.
    A glob token is judged by the literal directory prefix
    before its first glob character."""
    if "$" in token or "`" in token:
        return False
    glob = re.search(r"[*?\[]", token)
    if glob:
        token = token[:glob.start()]
        token = token.rsplit("/", 1)[0] if "/" in token else "."
        if token in ("", "~"):
            token = token or "~"
    return _in_trees(_norm_remote(token, cwd), trees)


# ------------------------------------------------- token plumbing

def _extract_redirects(tokens, target_ok):
    """Split redirect operators out of a token list. Returns
    (clean_tokens, stdin_from_path) or None when a redirect
    target is not acceptable. `target_ok(kind, target)` judges
    targets: kind is "write" or "read". Attached fd dups
    (2>&1) are always benign."""
    clean = []
    stdin_from_path = False
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token in (">", ">>", "<", "2>", "2>>", "&>", "&>>"):
            if index + 1 >= len(tokens):
                return None
            kind = "read" if token == "<" else "write"
            if not target_ok(kind, tokens[index + 1]):
                return None
            if kind == "read":
                stdin_from_path = True
            index += 2
            continue
        match = _REDIRECT.match(token)
        if match and (match.group(3) or token in (">", "<")):
            target = match.group(3)
            if target.startswith("&"):
                index += 1
                continue  # fd dup
            if not target:
                return None
            kind = "read" if match.group(2) == "<" else "write"
            if not target_ok(kind, target):
                return None
            if kind == "read":
                stdin_from_path = True
            index += 1
            continue
        clean.append(token)
        index += 1
    return clean, stdin_from_path


def _devnull_only(kind, target):
    return target == "/dev/null"


def _is_flag(token):
    return token.startswith("-") and token not in ("-", "--")


# ------------------------------------------------- remote vocabulary

def _operands_in_trees(args, cwd, trees, stdin_ok,
                       value_flags=(), pattern_flags=(),
                       path_flags=(), glob_flags=(),
                       numeric_flags=(), plain_flags="",
                       long_value=(), long_path=(), long_glob=(),
                       long_numeric=(), long_plain=(),
                       stdin_dash=True):
    """Generic flag/operand walker for the simple readers
    (cat, wc, sha256sum, file, du...). Flags not modelled here
    fail the stage. Returns True when every operand resolves
    inside the trees (or is the stdin dash with stdin_ok)."""
    operands = []
    index = 0
    end_flags = False
    while index < len(args):
        token = args[index]
        if not end_flags and token == "--":
            end_flags = True
            index += 1
            continue
        if not end_flags and _is_flag(token):
            if token.startswith("--"):
                name, eq, val = token[2:].partition("=")
                if name in long_value or name in long_numeric:
                    value = val if eq else (
                        args[index + 1] if index + 1 < len(args)
                        else None)
                    if value is None:
                        return False
                    if name in long_numeric \
                            and not _NUMBER.match(value.lstrip("+-")):
                        return False
                    index += 1 if eq else 2
                    continue
                if name in long_path:
                    value = val if eq else (
                        args[index + 1] if index + 1 < len(args)
                        else None)
                    if value is None or not _remote_path_ok(
                            value, cwd, trees):
                        return False
                    index += 1 if eq else 2
                    continue
                if name in long_glob:
                    value = val if eq else (
                        args[index + 1] if index + 1 < len(args)
                        else None)
                    if value is None or not _remote_path_ok(
                            value, cwd, trees):
                        return False
                    index += 1 if eq else 2
                    continue
                if name in long_plain:
                    index += 1
                    continue
                return False
            chars = token[1:]
            consumed_next = False
            pos = 0
            ok = True
            while pos < len(chars):
                c = chars[pos]
                if c in plain_flags:
                    pos += 1
                    continue
                if c in value_flags or c in numeric_flags \
                        or c in pattern_flags or c in path_flags \
                        or c in glob_flags:
                    value = chars[pos + 1:]
                    if not value:
                        if index + 1 >= len(args):
                            return False
                        value = args[index + 1]
                        consumed_next = True
                    if c in numeric_flags \
                            and not _NUMBER.match(value.lstrip("+-")):
                        return False
                    if c in path_flags and not _remote_path_ok(
                            value, cwd, trees):
                        return False
                    if c in glob_flags and not _remote_path_ok(
                            value, cwd, trees):
                        return False
                    pos = len(chars)
                    continue
                ok = False
                break
            if not ok:
                return False
            index += 2 if consumed_next else 1
            continue
        operands.append(token)
        index += 1
    for operand in operands:
        if operand == "-":
            if not (stdin_dash and stdin_ok):
                return False
            continue
        if not _remote_path_ok(operand, cwd, trees):
            return False
    return operands is not None and (
        bool(operands) or stdin_ok)


def _cat_ok(args, cwd, trees, stdin_ok):
    return _operands_in_trees(
        args, cwd, trees, stdin_ok, plain_flags="nbetAvETsu")


def _wc_ok(args, cwd, trees, stdin_ok):
    return _operands_in_trees(
        args, cwd, trees, stdin_ok, plain_flags="lwcmL",
        path_flags=(), long_path=("files0-from",),
        long_plain=("bytes", "chars", "lines", "words",
                    "max-line-length"),
        long_value=("total",))


def _sha256sum_ok(args, cwd, trees, stdin_ok):
    return _operands_in_trees(
        args, cwd, trees, stdin_ok, plain_flags="btcwz",
        long_plain=("binary", "text", "check", "tag",
                    "ignore-missing", "quiet", "status", "strict",
                    "warn", "zero"))


def _file_ok(args, cwd, trees, stdin_ok):
    return _operands_in_trees(
        args, cwd, trees, stdin_ok,
        plain_flags="bikLlnNprsvz0h",
        path_flags="f", long_path=("files-from", "magic-file"),
        value_flags="e", long_value=("exclude", "separator",
                                     "ext"),
        long_plain=("mime", "mime-type", "mime-encoding",
                    "apple", "brief", "dereference",
                    "no-dereference", "keep-going", "list",
                    "print0", "raw", "special-files", "uncompress",
                    "version"))


def _stat_ok(args, cwd, trees, stdin_ok):
    operands = [t for t in args]
    index = 0
    end_flags = False
    files = []
    while index < len(operands):
        token = operands[index]
        if not end_flags and token == "--":
            end_flags = True
            index += 1
            continue
        if not end_flags and _is_flag(token):
            if token.startswith("--"):
                name, eq, _val = token[2:].partition("=")
                if name in ("format", "printf"):
                    index += 1 if eq else 2
                    if not eq and index > len(operands):
                        return False
                    continue
                if name in ("file-system", "terse"):
                    index += 1
                    continue
                return False
            chars = token[1:]
            pos = 0
            ok = True
            consumed_next = False
            while pos < len(chars):
                c = chars[pos]
                if c in "ft":
                    pos += 1
                    continue
                if c == "c":
                    if pos + 1 >= len(chars):
                        if index + 1 >= len(operands):
                            return False
                        consumed_next = True
                    pos = len(chars)
                    continue
                ok = False
                break
            if not ok:
                return False
            index += 2 if consumed_next else 1
            continue
        files.append(token)
        index += 1
    if not files:
        return False
    return all(_remote_path_ok(f, cwd, trees) for f in files)


def _head_tail_ok(program, args, cwd, trees, stdin_ok):
    operands = []
    index = 0
    end_flags = False
    while index < len(args):
        token = args[index]
        if not end_flags and token == "--":
            end_flags = True
            index += 1
            continue
        if not end_flags and token.startswith("-") \
                and re.match(r"^-\d+$", token):
            index += 1  # old-style count: head -60
            continue
        if not end_flags and _is_flag(token):
            if program == "tail" and (
                    token in ("-f", "--follow")
                    or token.startswith("--follow")
                    or token in ("--retry", "--pid")
                    or token.startswith("--pid")):
                return False  # never terminates as a survey
            if token.startswith("--"):
                name, eq, val = token[2:].partition("=")
                if name in ("lines", "bytes"):
                    value = val if eq else (
                        args[index + 1] if index + 1 < len(args)
                        else None)
                    if value is None or not re.match(
                            r"^[+-]?\d+[a-zA-Z]?$", value):
                        return False
                    index += 1 if eq else 2
                    continue
                if name in ("verbose", "quiet", "silent",
                            "zero-terminated"):
                    index += 1
                    continue
                return False
            chars = token[1:]
            pos = 0
            ok = True
            consumed_next = False
            while pos < len(chars):
                c = chars[pos]
                if c in "qvz":
                    pos += 1
                    continue
                if c in "nc":
                    value = chars[pos + 1:]
                    if not value:
                        if index + 1 >= len(args):
                            return False
                        value = args[index + 1]
                        consumed_next = True
                    if not re.match(r"^[+-]?\d+[a-zA-Z]?$", value):
                        return False
                    pos = len(chars)
                    continue
                if c == "f" and program == "tail":
                    return False
                ok = False
                break
            if not ok:
                return False
            index += 2 if consumed_next else 1
            continue
        operands.append(token)
        index += 1
    if not operands:
        return stdin_ok
    for operand in operands:
        if operand == "-":
            if not stdin_ok:
                return False
            continue
        if not _remote_path_ok(operand, cwd, trees):
            return False
    return True


def _ls_ok(args, cwd, trees, stdin_ok):
    ok = _operands_in_trees(
        args, cwd, trees, stdin_ok,
        plain_flags="aAbBcCdDfFgGhHiklLmnoOpqQrRsStTuUvVxX1Z",
        glob_flags="I", value_flags="w",
        long_glob=("ignore",), long_value=("time-style", "format",
                                          "indicator-style",
                                          "quoting-style", "sort",
                                          "time", "block-size",
                                          "color", "width"),
        long_plain=("all", "almost-all", "author", "escape",
                    "block-size", "ignore-backups", "color",
                    "directory", "dired", "classify",
                    "file-type", "format", "full-time",
                    "group-directories-first", "no-group",
                    "human-readable", "si", "inode",
                    "ignore", "kibibytes", "dereference",
                    "dereference-command-line",
                    "dereference-command-line-symlink-to-dir",
                    "hide", "hyperlink", "indicator-style",
                    "literal", "hide-control-chars",
                    "show-control-chars", "quote-name",
                    "quoting-style", "recursive", "reverse",
                    "size", "sort", "time", "tabsize",
                    "width", "context", "zero", "version",
                    "help"))
    if ok:
        return True
    # ls with no operands lists the working directory: only
    # in scope when the cwd itself is inside a tree.
    operands = [t for t in args if not _is_flag(t) and t != "--"]
    value_taken = {"-I", "-w", "--ignore", "--time-style",
                   "--format", "--indicator-style",
                   "--quoting-style", "--sort", "--time",
                   "--block-size", "--color", "--width"}
    has_operand = False
    skip = False
    for t in args:
        if skip:
            skip = False
            continue
        if t in value_taken:
            skip = True
            continue
        if not _is_flag(t) and t != "--":
            has_operand = True
    return not has_operand and _in_trees(cwd, trees)


def _grep_ok(args, cwd, trees, stdin_ok):
    pattern_seen = False
    recursive = False
    files = []
    operands = []
    index = 0
    end_flags = False
    numeric = {"A", "B", "C", "m"}
    long_numeric = {"after-context", "before-context", "context",
                    "max-count"}
    long_plain = {"line-number", "ignore-case", "invert-match",
                  "word-regexp", "line-regexp", "count",
                  "files-with-matches", "files-without-match",
                  "with-filename", "no-filename", "quiet",
                  "silent", "no-messages", "recursive",
                  "dereference-recursive", "extended-regexp",
                  "fixed-strings", "basic-regexp",
                  "perl-regexp", "line-buffered", "byte-offset",
                  "initial-tab", "null", "text", "binary",
                  "with-null", "only-matching"}
    while index < len(args):
        token = args[index]
        if not end_flags and token == "--":
            end_flags = True
            index += 1
            continue
        if not end_flags and _is_flag(token):
            if token.startswith("--"):
                name, eq, val = token[2:].partition("=")
                if name in ("regexp",):
                    pattern_seen = True
                    if not eq and index + 1 >= len(args):
                        return False
                    index += 1 if eq else 2
                    continue
                if name in ("file",):
                    value = val if eq else (
                        args[index + 1] if index + 1 < len(args)
                        else None)
                    if value is None or not _remote_path_ok(
                            value, cwd, trees):
                        return False
                    index += 1 if eq else 2
                    continue
                if name in long_numeric:
                    value = val if eq else (
                        args[index + 1] if index + 1 < len(args)
                        else None)
                    if value is None or not _NUMBER.match(value):
                        return False
                    index += 1 if eq else 2
                    continue
                if name in ("include", "exclude", "exclude-dir"):
                    value = val if eq else (
                        args[index + 1] if index + 1 < len(args)
                        else None)
                    if value is None:
                        return False
                    if "/" in value and not _remote_path_ok(
                            value, cwd, trees):
                        return False
                    index += 1 if eq else 2
                    continue
                if name in ("exclude-from",):
                    value = val if eq else (
                        args[index + 1] if index + 1 < len(args)
                        else None)
                    if value is None or not _remote_path_ok(
                            value, cwd, trees):
                        return False
                    index += 1 if eq else 2
                    continue
                if name in ("label", "color", "colour",
                            "binary-files", "devices",
                            "directories", "group-separator"):
                    if not eq and index + 1 >= len(args):
                        return False
                    index += 1 if eq else 2
                    continue
                if name in long_plain:
                    if name in ("recursive",
                                "dereference-recursive"):
                        recursive = True
                    index += 1
                    continue
                if name == "directories":
                    index += 1
                    continue
                return False
            chars = token[1:]
            pos = 0
            ok = True
            consumed_next = False
            while pos < len(chars):
                c = chars[pos]
                if c in "nivwxclLHhsqrRIP" + "EFGabozUuZ":
                    if c in "rR":
                        recursive = True
                    pos += 1
                    continue
                if c in numeric or c in "dD":
                    value = chars[pos + 1:]
                    if not value:
                        if index + 1 >= len(args):
                            return False
                        value = args[index + 1]
                        consumed_next = True
                    if c in numeric and not _NUMBER.match(value):
                        return False
                    pos = len(chars)
                    continue
                if c == "e":
                    pattern_seen = True
                    if pos + 1 >= len(chars):
                        if index + 1 >= len(args):
                            return False
                        consumed_next = True
                    pos = len(chars)
                    continue
                if c == "f":
                    value = chars[pos + 1:]
                    if not value:
                        if index + 1 >= len(args):
                            return False
                        value = args[index + 1]
                        consumed_next = True
                    if not _remote_path_ok(value, cwd, trees):
                        return False
                    pos = len(chars)
                    continue
                ok = False
                break
            if not ok:
                return False
            index += 2 if consumed_next else 1
            continue
        operands.append(token)
        index += 1
    if pattern_seen:
        files = operands
    elif operands:
        files = operands[1:]
    if not files:
        if recursive:
            return _in_trees(cwd, trees)
        return stdin_ok
    for f in files:
        if f == "-":
            if not stdin_ok:
                return False
            continue
        if not _remote_path_ok(f, cwd, trees):
            return False
    return True


_FIND_VALUE = {"-name", "-iname", "-path", "-ipath", "-regex",
               "-iregex", "-lname", "-ilname", "-type", "-size",
               "-mtime", "-atime", "-ctime", "-mmin", "-amin",
               "-cmin", "-maxdepth", "-mindepth", "-user",
               "-group", "-uid", "-gid", "-perm", "-printf",
               "-regextype"}
_FIND_PATH_VALUE = {"-newer", "-samefile"}
_FIND_PLAIN = {"-print", "-print0", "-ls", "-empty", "-prune",
               "-depth", "-mount", "-xdev", "-follow", "-not",
               "-a", "-o", "-and", "-or", "(", ")", "!",
               "-true", "-false", "-readable", "-writable",
               "-executable", "-nogroup", "-nouser", "-daystart",
               "-H", "-L", "-P"}


def _find_ok(args, cwd, trees, stdin_ok):
    index = 0
    paths = []
    while index < len(args) and not args[index].startswith("-") \
            and args[index] not in ("(", ")", "!"):
        paths.append(args[index])
        index += 1
    if paths:
        if not all(_remote_path_ok(p, cwd, trees) for p in paths):
            return False
    elif not _in_trees(cwd, trees):
        return False
    while index < len(args):
        token = args[index]
        if token in _FIND_VALUE:
            if index + 1 >= len(args):
                return False
            index += 2
            continue
        if token in _FIND_PATH_VALUE:
            if index + 1 >= len(args) or not _remote_path_ok(
                    args[index + 1], cwd, trees):
                return False
            index += 2
            continue
        if token in _FIND_PLAIN:
            index += 1
            continue
        return False
    return True


def _du_ok(args, cwd, trees, stdin_ok):
    ok = _operands_in_trees(
        args, cwd, trees, stdin_ok,
        plain_flags="abchHkLmsSxX0",
        glob_flags=(), long_glob=("exclude",),
        long_value=("max-depth", "threshold", "time-style",
                    "block-size"),
        long_plain=("all", "apparent-size", "bytes",
                    "count-links", "dereference", "files",
                    "human-readable", "si", "inodes",
                    "summarize", "grand-total", "one-file-system",
                    "separate-dirs", "total", "null"))
    if ok:
        return True
    operands = [t for t in args if not _is_flag(t) and t != "--"]
    return not operands and _in_trees(cwd, trees)


def _df_ok(args, cwd, trees, stdin_ok):
    operands = []
    index = 0
    end_flags = False
    while index < len(args):
        token = args[index]
        if not end_flags and token == "--":
            end_flags = True
            index += 1
            continue
        if not end_flags and _is_flag(token):
            if token.startswith("--"):
                name = token[2:].partition("=")[0]
                if name in ("output", "type", "exclude-type",
                            "block-size", "sync", "no-sync",
                            "human-readable", "si", "inodes",
                            "local", "portability", "print-type",
                            "total", "help", "version"):
                    index += 1
                    continue
                return False
            if re.match(r"^-[a-zA-Z]+$", token):
                index += 1
                continue
            return False
        operands.append(token)
        index += 1
    return all(_remote_path_ok(o, cwd, trees) for o in operands)


def _ps_ok(args, cwd, trees, stdin_ok):
    value_flags = set("oputUTCgG")
    index = 0
    while index < len(args):
        token = args[index]
        if _is_flag(token):
            chars = token.lstrip("-")
            pos = 0
            consumed_next = False
            ok = True
            while pos < len(chars):
                c = chars[pos]
                if c in value_flags:
                    value = chars[pos + 1:]
                    if not value:
                        if index + 1 >= len(args):
                            return False
                        value = args[index + 1]
                        consumed_next = True
                    if "/" in value:
                        return False
                    pos = len(chars)
                    continue
                if c.isalpha() or c in "+,":
                    pos += 1
                    continue
                ok = False
                break
            if not ok:
                return False
            index += 2 if consumed_next else 1
            continue
        if re.match(r"^[A-Za-z]+$", token):
            index += 1  # BSD-style letter cluster: ps aux
            continue
        return False
    return True


def _pgrep_ok(args, cwd, trees, stdin_ok):
    value_flags = set("udPgst")
    operands = []
    index = 0
    while index < len(args):
        token = args[index]
        if _is_flag(token):
            chars = token[2:] if token.startswith("--") else token[1:]
            if token.startswith("--"):
                index += 1
                continue
            pos = 0
            consumed_next = False
            ok = True
            while pos < len(chars):
                c = chars[pos]
                if c in value_flags:
                    if pos + 1 >= len(chars):
                        if index + 1 >= len(args):
                            return False
                        consumed_next = True
                    pos = len(chars)
                    continue
                if c.isalpha():
                    pos += 1
                    continue
                ok = False
                break
            if not ok:
                return False
            index += 2 if consumed_next else 1
            continue
        operands.append(token)
        index += 1
    return all("/" not in o for o in operands)


def _nvidia_smi_ok(args, cwd, trees, stdin_ok):
    for token in args:
        if token in ("-f", "--filename") \
                or token.startswith("--filename") \
                or token in ("-l", "--loop") \
                or token.startswith("--loop"):
            return False  # writes a file / never terminates
        if "/" in token:
            return False
    return True


_SYSTEMCTL_VERBS = {"status", "is-active", "is-enabled", "show"}


def _systemctl_ok(args, cwd, trees, stdin_ok):
    words = []
    for token in args:
        if _is_flag(token):
            if "root" in token or token.startswith("--host") \
                    or token.startswith("--machine"):
                return False
            continue
        words.append(token)
    if not words or words[0] not in _SYSTEMCTL_VERBS:
        return False
    return all("/" not in w for w in words[1:])


def _echo_remote_ok(args, cwd, trees):
    for token in args:
        if token in ("-n", "-e", "-E"):
            continue
        if token.startswith("-"):
            return False
        if "/" in token and not _remote_path_ok(token, cwd, trees):
            return False
    return True


def _remote_stage_ok(tokens, cwd, trees, stdin_ok):
    """One remote pipeline stage. Returns the cwd after the
    stage (only `cd` changes it), or None when the stage is
    outside the survey vocabulary."""
    extracted = _extract_redirects(
        tokens,
        lambda kind, target: target == "/dev/null" or (
            kind == "read" and _remote_path_ok(target, cwd,
                                               trees)))
    if extracted is None:
        return None
    tokens, stdin_file = extracted
    stdin_ok = stdin_ok or stdin_file
    if not tokens:
        return cwd
    if _ASSIGN.match(tokens[0]):
        return None
    head = tokens[0]
    if "$" in head or "`" in head or head.startswith("~"):
        return None
    program = _basename(head)
    args = tokens[1:]
    if program == "cd":
        if len(args) != 1:
            return None
        target = _norm_remote(args[0], cwd)
        if target is None:
            return None
        if target == "~" or _in_trees(target, trees):
            return target
        return None
    if program == "sleep":
        if len(args) == 1 and _NUMBER.match(args[0]):
            return cwd
        return None
    if program == "echo":
        return cwd if _echo_remote_ok(args, cwd, trees) else None
    if program == "cat":
        ok = _cat_ok(args, cwd, trees, stdin_ok)
    elif program in ("head", "tail"):
        ok = _head_tail_ok(program, args, cwd, trees, stdin_ok)
    elif program == "ls":
        ok = _ls_ok(args, cwd, trees, stdin_ok)
    elif program in ("grep", "egrep", "fgrep"):
        ok = _grep_ok(args, cwd, trees, stdin_ok)
    elif program == "wc":
        ok = _wc_ok(args, cwd, trees, stdin_ok)
    elif program == "stat":
        ok = _stat_ok(args, cwd, trees, stdin_ok)
    elif program == "find":
        ok = _find_ok(args, cwd, trees, stdin_ok)
    elif program == "du":
        ok = _du_ok(args, cwd, trees, stdin_ok)
    elif program == "df":
        ok = _df_ok(args, cwd, trees, stdin_ok)
    elif program == "ps":
        ok = _ps_ok(args, cwd, trees, stdin_ok)
    elif program == "pgrep":
        ok = _pgrep_ok(args, cwd, trees, stdin_ok)
    elif program == "nvidia-smi":
        ok = _nvidia_smi_ok(args, cwd, trees, stdin_ok)
    elif program == "systemctl":
        ok = _systemctl_ok(args, cwd, trees, stdin_ok)
    elif program == "sha256sum":
        ok = _sha256sum_ok(args, cwd, trees, stdin_ok)
    elif program == "file":
        ok = _file_ok(args, cwd, trees, stdin_ok)
    else:
        return None
    return cwd if ok else None


def _remote_script_in_scope(script, trees):
    """A remote command string: units separated by ; && ||
    or newline; each unit a pipeline of survey stages. The
    working directory threads across units (a single-stage cd
    unit persists, as in a real shell); pipeline stages each
    start from the unit's cwd."""
    if not script or "$" in script or "`" in script:
        return False
    cwd = "~"
    for raw_unit in _split_shell(script, ("&&", "||", ";", "\n")):
        unit = raw_unit.strip()
        if not unit:
            continue
        stage_texts = _split_shell(unit, ("|",))
        stages = []
        for text in stage_texts:
            text = text.strip()
            if not text:
                return False
            try:
                stages.append(shlex.split(text))
            except ValueError:
                return False
        if len(stages) == 1:
            after = _remote_stage_ok(stages[0], cwd, trees, False)
            if after is None:
                return False
            cwd = after
            continue
        for position, stage in enumerate(stages):
            after = _remote_stage_ok(stage, cwd, trees,
                                     stdin_ok=position > 0)
            if after is None:
                return False
            # a cd inside a pipeline runs in a subshell: its
            # effect does not propagate (see module docstring
            # in charter_scope for the same conservatism).
    return True


# ------------------------------------------------- local command

_SSH_VALUE_OPTS = {"-p", "-l", "-i", "-F", "-o"}
_SSH_FLAGS = {"-q", "-T", "-n", "-v", "-4", "-6"}
_SSH_BENIGN_O = re.compile(
    r"^(ConnectTimeout|BatchMode|StrictHostKeyChecking|"
    r"ServerAliveInterval|ServerAliveCountMax|LogLevel)=")


def _ssh_segment_ok(tokens, workdir, trees_by_host):
    """One local ssh invocation (redirects already extracted).
    Returns True when it is a survey of a chartered host."""
    args = tokens[1:]
    index = 0
    host = None
    while index < len(args):
        token = args[index]
        if token == "--":
            index += 1
            break
        if token in _SSH_FLAGS:
            index += 1
            continue
        if token in _SSH_VALUE_OPTS:
            if index + 1 >= len(args):
                return False
            value = args[index + 1]
            if token == "-o" and not _SSH_BENIGN_O.match(value):
                return False
            if token in ("-F", "-i") and not _path_token_ok(
                    value, workdir, workdir, allow_root=True):
                return False
            index += 2
            continue
        if token.startswith("-"):
            return False
        host = token
        index += 1
        break
    if host is None:
        if index >= len(args):
            return False
        host = args[index]
        index += 1
    if "@" in host:
        user, host = host.rsplit("@", 1)
        if not re.match(r"^[A-Za-z0-9._-]+$", user):
            return False
    trees = trees_by_host.get(host)
    if trees is None:
        return False
    remote_words = args[index:]
    if not remote_words:
        return False  # interactive session: not a survey
    if len(remote_words) == 1:
        script = remote_words[0]
    else:
        script = " ".join(remote_words)
    return _remote_script_in_scope(script, trees)


def _local_segment_ok(raw, workdir, trees_by_host):
    try:
        tokens = shlex.split(raw)
    except ValueError:
        return False
    if not tokens:
        return True
    if "|" in tokens:
        return False  # local pipelines are not covered
    extracted = _extract_redirects(tokens, _devnull_only)
    if extracted is None:
        return False
    tokens, _stdin = extracted
    if not tokens:
        return False
    head = tokens[0]
    if "$" in head or "`" in head or head.startswith("~"):
        return False
    program = _basename(head)
    if program == "sleep":
        return len(tokens) == 2 and bool(_NUMBER.match(tokens[1]))
    if program == "echo":
        return all(
            "/" not in t or _path_token_ok(t, workdir, workdir)
            for t in tokens[1:])
    if program == "ssh":
        return _ssh_segment_ok(tokens, workdir, trees_by_host)
    return False


def _shell_is_survey(cmd, workdir, trees_by_host):
    if not cmd:
        return False
    argv = [str(part) for part in cmd]
    if _basename(argv[0]) == "ssh":
        extracted = _extract_redirects(argv, _devnull_only)
        if extracted is None:
            return False
        tokens, _ = extracted
        return bool(tokens) and _ssh_segment_ok(
            tokens, workdir, trees_by_host)
    if _basename(argv[0]) not in _SHELLS:
        return False
    if len(argv) < 3 or argv[1] != "-c":
        return False
    script = argv[2]
    if "$" in script or "`" in script:
        return False
    saw_ssh = False
    for raw in _split_shell(script, ("&&", "||", ";", "\n")):
        raw = raw.strip()
        if not raw:
            continue
        if not _local_segment_ok(raw, workdir, trees_by_host):
            return False
        if _basename(shlex.split(raw)[0]) == "ssh":
            saw_ssh = True
    return saw_ssh


def survey_requests_in_scope(tool_class, requests, workdir,
                             trees_by_host):
    """The survey scope test over a proposal's request list.
    Mirrors charter_scope.requests_in_scope: the profile's
    notify gate request is ignored; anything that is not a
    dispatch is out of scope."""
    if tool_class not in CLASSES or not requests:
        return False
    saw_action = False
    for request in requests:
        verb = request.get("verb")
        args = request.get("args") or []
        if verb == "notify":
            continue
        if verb == "dispatch":
            cmd = args[0].get("cmd") if args \
                and isinstance(args[0], dict) else None
            if not _shell_is_survey(cmd, workdir, trees_by_host):
                return False
            saw_action = True
        else:
            return False
    return saw_action


# ------------------------------------------------------ the rule

def _load_survey_rule(log_path):
    """The lane-local standing-rule file, sibling stanza,
    validated against the log's own location exactly as
    charter_scope validates its stanza. Returns {root,
    producers, trees_by_host} or None (rule inert)."""
    try:
        log_dir = os.path.dirname(os.path.abspath(log_path))
        with open(os.path.join(log_dir, RULE_FILE),
                  encoding="utf-8") as fh:
            declared = json.load(fh)
        stanza = None
        for entry in declared.get("sibling_rules", []):
            if entry.get("rule_id") == RULE_ID:
                stanza = entry
                break
        if stanza is None or stanza.get("enabled") is not True:
            return None
        scope = stanza.get("scope") or {}
        root = os.path.realpath(scope.get("workdir") or "")
        if root != os.path.realpath(os.path.dirname(log_dir)):
            return None
        producers = tuple(p for p in scope.get("producers", [])
                          if p in PRODUCERS)
        if not producers:
            return None
        trees_by_host = {}
        for host, trees in (scope.get("remote_trees")
                            or {}).items():
            normalised = []
            for tree in trees:
                norm = _norm_remote(str(tree))
                if norm in (None, "~", "/"):
                    continue
                normalised.append(norm)
            if normalised:
                trees_by_host[host] = tuple(normalised)
        return {"root": root, "producers": producers,
                "trees_by_host": trees_by_host}
    except Exception:
        return None


def install_charter_survey(seq, log_path):
    """Wrap the sequencer's rule decider with the charter
    survey rule, on top of whatever decider is installed (the
    learner's, charter_scope's). The prior decider remains the
    fallback for everything this rule does not lift. Returns
    the sequencer."""
    rule = _load_survey_rule(log_path)
    if rule is None:
        return seq
    prior = seq.rule_decider

    def decide_by_survey(producer, cls, effects, policy_outcome,
                         policy_reasons, requests=None):
        if policy_outcome == "queue" \
                and "producer-suspended" not in policy_reasons \
                and producer in rule["producers"] \
                and cls in CLASSES \
                and rule["trees_by_host"] \
                and survey_requests_in_scope(
                    cls, requests, rule["root"],
                    rule["trees_by_host"]):
            return (RULE_ID, "allow")
        if prior is not None:
            return prior(producer, cls, effects, policy_outcome,
                         policy_reasons, requests)
        return None

    seq.rule_decider = decide_by_survey
    return seq
