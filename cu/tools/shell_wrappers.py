"""What stands before a program in a command: keywords, assignments, and the programs
that start another one (`sudo`, `timeout`, `docker exec`) (US-427)."""

from __future__ import annotations

import re
import shlex

KEYWORDS = {"{", "}", "!", "if", "then", "else", "elif", "fi", "do", "done", "while"}
KEYWORDS |= {"until", "coproc"}
ASSIGNED = re.compile(r"([A-Za-z_]\w*)\+?=(.*)", re.DOTALL)
# the options that take a value, the words before the program and, for `npx -c <text>`,
# the options that a text for a shell follows
Shape = tuple
CALL = {"-c", "--call"}
PLAIN: Shape = (set(), 0)
SPLITS = {"-S", "--split-string"}  # of `env`
WRAPPERS: dict[str, Shape] = {
    **{n: PLAIN for n in ("command", "builtin", "nohup", "setsid")},
    "caffeinate": ({"-t", "-w"}, 0),
    **{n: PLAIN for n in ("busybox", "winpty", "rtk")},
    "exec": ({"-a"}, 0),
    "sudo": (
        {"-u", "-g", "-C", "-D", "-h", "-p", "-r", "-t", "-U"}
        | {"--user", "--group", "--close-from", "--chdir", "--host", "--prompt"}
        | {"--role", "--type", "--other-user"},
        0,
    ),
    "doas": ({"-u", "-C"}, 0),
    "env": ({"-u", "-C", "--unset", "--chdir"} | SPLITS, 0),
    "nice": ({"-n", "--adjustment"}, 0),
    "ionice": ({"-c", "-n", "-p", "--class", "--classdata"}, 0),
    "stdbuf": ({"-i", "-o", "-e", "--input", "--output", "--error"}, 0),
    "time": ({"-f", "-o", "--format", "--output"}, 0),
    "timeout": ({"-s", "-k", "--signal", "--kill-after"}, 1),
    "gtimeout": ({"-s", "-k", "--signal", "--kill-after"}, 1),
    "flock": ({"-w", "-E", "--timeout", "--wait", "--conflict-exit-code"}, 1),
    **{n: ({"-p", "--package"}, 0, CALL) for n in ("npx", "bunx")},
    "strace": (
        {"-a", "-b", "-e", "-E", "-I", "-o", "-O", "-p", "-P", "-s", "-S", "-u", "-X"},
        0,
    ),
}
IN_CONTAINER = {"-e", "-u", "-w", "--env", "--env-file", "--user", "--workdir"}
RUN_CONTAINER = IN_CONTAINER | {"-v", "--volume", "--name", "--network", "--mount"}
RUN_CONTAINER |= {"-p", "--publish", "--entrypoint", "--platform", "-h", "--hostname"}
RUN_CONTAINER |= {"-m", "--memory", "--memory-swap", "--cpus", "-c", "--cpu-shares"}
RUN_CONTAINER |= {"-l", "--label", "--label-file", "-a", "--attach", "--net", "--ip"}
RUN_CONTAINER |= {"--add-host", "--annotation", "--cap-add", "--cap-drop", "--cidfile"}
RUN_CONTAINER |= {"--device", "--dns", "--expose", "--gpus", "--group-add", "--ipc"}
RUN_CONTAINER |= {"--link", "--log-driver", "--log-opt", "--network-alias", "--pid"}
RUN_CONTAINER |= {"--pids-limit", "--pull", "--restart", "--runtime", "--security-opt"}
RUN_CONTAINER |= {
    "--shm-size",
    "--stop-signal",
    "--stop-timeout",
    "--sysctl",
    "--tmpfs",
}
RUN_CONTAINER |= {"--ulimit", "--userns", "--uts", "--volume-driver", "--volumes-from"}
CONTAINERS = {"exec": (IN_CONTAINER, 1), "run": (RUN_CONTAINER, 1)}
IN_POD = ({"-c", "-n", "--container", "--namespace"}, 1)
WITH_PYTHON = {"--with", "-p", "--python", "--extra", "--group", "--directory"}
# the subcommands that start another program
RUNS_NEXT: dict[str, dict[str, Shape]] = {
    "rtk": {"bypass": PLAIN, "proxy": PLAIN, "run": PLAIN},
    "uv": {"run": (WITH_PYTHON | {"--env-file", "--project"}, 0)},
    "npm": {"exec": ({"-p", "--package"}, 0, CALL)},
    "pnpm": {"exec": PLAIN, "dlx": PLAIN},
    "yarn": {"exec": PLAIN, "run": PLAIN, "dlx": PLAIN},
    "poetry": {"run": PLAIN},
    "pipenv": {"run": PLAIN},
    "docker": CONTAINERS,
    "docker-compose": CONTAINERS,
    "podman": CONTAINERS,
    "kubectl": {"exec": IN_POD},
}
# their options before the subcommand that take a value
FIRST: dict[str, set[str]] = {
    "uv": {"--directory", "--project", "--config-file", "--cache-dir", "--color"},
    "npm": {"--prefix", "-w", "--workspace", "--loglevel"},
    "pnpm": {"-C", "--dir", "-F", "--filter"},
    "yarn": {"--cwd"},
    "poetry": {"-C", "--directory", "-P", "--project"},
    "docker": {"-c", "--context", "--config", "-H", "--host", "-l", "--log-level"},
    "docker-compose": {"-f", "--file", "-p", "--project-name", "--profile"}
    | {"--env-file", "--project-directory", "--parallel", "--ansi", "--progress"},
    "podman": {"-c", "--connection", "--url", "--log-level"},
    "kubectl": {"-n", "--namespace", "--context", "--kubeconfig", "--cluster"}
    | {"--user", "-s", "--server"},
}
# their options that name the folder the program runs in
PLACES: dict[str, set[str]] = {
    "env": {"-C", "--chdir"},
    "sudo": {"-D", "--chdir"},
    "uv": {"--directory"},
    "pnpm": {"-C", "--dir"},
    "yarn": {"--cwd"},
    "poetry": {"-C", "--directory"},
}


SAME = {"gfind": "find", "fdfind": "fd"}  # Homebrew's name, and Debian's


def name_of(word: str) -> str:
    """A program by its name: no folder, no `.exe`, in any case."""
    name = re.split(r"[/\\]", word)[-1].lower()
    name = name[:-4] if name.endswith(".exe") else name
    return SAME.get(name, name)


def _value_at(word: str, takes: set[str]) -> int:
    """Where the value starts of an option in `takes` that the word holds, as `getopt`
    reads it: `-iu` ends in `-u`, whose value is the next word; 0: none."""
    if word in takes:
        return len(word)
    if word.startswith("--"):
        return word.find("=") + 1 if word.partition("=")[0] in takes else 0
    letters = range(1, len(word))
    return next((at + 1 for at in letters if "-" + word[at] in takes), 0)


def options(words: list[str], i: int, takes: set[str], stops: set = frozenset()) -> int:
    """The index past the options that start at `i` and their `--`, or of one in
    `stops`."""
    while i < len(words) and words[i].startswith("-") and words[i] not in stops:
        if words[i] == "--":
            return i + 1
        i += 2 if _value_at(words[i], takes) == len(words[i]) else 1
    return i


def folder(prefix: list[str]) -> str | None:
    """The folder that a wrapper starts its program in: `env -C x`, `sudo -D x`."""
    found, takes = None, set()
    for word, after in zip(prefix, [*prefix[1:], ""]):
        takes = PLACES.get(name_of(word), takes)
        at = _value_at(word, takes) if word.startswith("-") else 0
        if at:
            found = word[at:] or after
    return found


def _past(words: list[str], i: int, shape: Shape) -> int:
    i = options(words, i, shape[0], *shape[2:]) + shape[1]
    return i + 1 if words[i : i + 1] == ["--"] else i


def _split_text(words: list[str], i: int) -> list[str]:
    """`env -S 'git push'`: the text becomes words of the command."""
    for at in range(i, min(len(words), options(words, i, WRAPPERS["env"][0]))):
        start = _value_at(words[at], SPLITS) if words[at].startswith("-") else 0
        if not start:
            continue
        joined = words[at][start:]
        text = joined or "".join(words[at + 1 : at + 2])
        try:
            return [*words[:at], *shlex.split(text), *words[at + 1 + (not joined) :]]
        except ValueError:
            return words
    return words


def _program(words: list[str], i: int, name: str) -> int | None:
    """Where the program starts that `uv run` or `docker exec` starts."""
    at = options(words, i + 1, FIRST.get(name, set()))
    if name == "docker" and words[at : at + 1] == ["compose"]:
        return _program(words, at, "docker-compose")
    shape = RUNS_NEXT.get(name, {}).get("".join(words[at : at + 1]))
    return _past(words, at + 1, shape) if shape else None


def unwrap(words: list[str]) -> tuple[list[str], list[str]]:
    """The keywords, assignments and wrappers, then the program and its words."""
    i = 0
    while i < len(words):
        name, after = name_of(words[i]), words[i + 1 : i + 2]
        if words[i] in KEYWORDS or ASSIGNED.fullmatch(words[i]):
            i += 1
        elif words[i] == "function":  # `function f { git push; }`
            i += 2
        elif name in WRAPPERS and after:
            words = _split_text(words, i + 1) if name == "env" else words
            i = _past(words, i + 1, WRAPPERS[name])
            shape = RUNS_NEXT.get(name, {}).get("".join(words[i : i + 1]))
            i = _past(words, i + 1, shape) if shape else i
        else:
            at = _program(words, i, name)
            if at is None:
                break
            i = at
    return words[:i], words[i:]
